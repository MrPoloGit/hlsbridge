// SPDX-License-Identifier: MIT
// One small kernel for each form of SYCL that hlssycl.py and hlsaltera.py treat specially.
#include <cstdio>
#include <sycl/ext/intel/fpga_extensions.hpp>
#include <sycl/sycl.hpp>
#include <vector>

#include "tools.hpp"

namespace intel_exp = sycl::ext::intel::experimental;
namespace oneapi_exp = sycl::ext::oneapi::experimental;
constexpr int kSize = 8;
constexpr std::size_t kLanes = 2;

// Tasks, with pipes between them and with results.
using Middle = sycl::ext::intel::pipe<class MiddleId, int, 8>;
void First(const int* in, int n) {
    for (int i = 0; i < n; i++) {
        Middle::write(in[i] + 1);
    }
}
void Second(int* out, int n) {
    for (int i = 0; i < n; i++) {
        out[i] = Middle::read() * 2;
    }
}
int Square(int x) { return x * x; }
class TasksId;
class ResultsId;
void Tasks(sycl::queue& q, int* in, int* out) {
    q.single_task<TasksId>([=] {
         intel_exp::task_sequence<First> first;
         intel_exp::task_sequence<Second> second;
         first.async(in, kSize);
         second.async(out, kSize);
         first.get();
         second.get();
     }).wait();
    q.single_task<ResultsId>([=] {
         intel_exp::task_sequence<Square> square;
         for (int i = 0; i < kSize; i++) {
             square.async(out[i]);
             square.async(i);
             out[i] = square.get() + square.get();
         }
     }).wait();
}

// Memory of the device.
oneapi_exp::device_global<int[kSize],
                          decltype(oneapi_exp::properties(oneapi_exp::device_image_scope))>
    weights;
class WeighId;
void Weigh(sycl::queue& q, int* data) {
    q.single_task<WeighId>([=] {
         for (int i = 0; i < kSize; i++) {
             data[i] += weights[i];
         }
     }).wait();
}

// Blocks around loops and calculations, and loads with a latency.
class BlocksId;
void Blocks(sycl::queue& q, int* data) {
    q.single_task<BlocksId>([=] {
         int left[kSize], right[kSize];
         sycl::ext::intel::fpga_loop_fuse<1>([&] {
             for (int i = 0; i < kSize; i++) {
                 left[i] = data[i];
             }
             for (int i = 0; i < kSize; i++) {
                 right[i] = i;
             }
         });
         sycl::ext::intel::math_dsp_control<>([&] { left[0] = left[0] * 3; });
         using Unit = intel_exp::lsu<>;
         for (int i = 0; i < kSize; i++) {
             Unit::store(
                 data + i, left[i] - right[i],
                 oneapi_exp::properties(
                     intel_exp::latency_constraint<0, intel_exp::latency_control_type::exact, 5>));
         }
     }).wait();
}

// Pipes in an array, one kernel for each lane, and kernels that start by themselves.
using Lanes = fpga_tools::PipeArray<class LanesId, int, 8, kLanes, 2>;
class SpreadId;
template <std::size_t LANE>
class LaneId;
class JoinId;
template <std::size_t LANE>
void Lane(sycl::queue& q) {
    q.single_task<LaneId<LANE>>([=] {
        constexpr std::size_t in = LANE * 1;
        for (int i = 0; i < kSize / 2; i++) {
            Lanes::PipeAt<in, 1>::write(Lanes::PipeAt<in, 0>::read() + 100 * int(LANE));
        }
    });
}
void Spread(sycl::queue& q, int* data) {
    q.single_task<SpreadId>([=] {
        for (int i = 0; i < kSize; i += 2) {
            fpga_tools::UnrolledLoop<kLanes>(
                [&](auto lane) { Lanes::PipeAt<lane, 0>::write(data[i + lane]); });
        }
    });
    fpga_tools::UnrolledLoop<kLanes>([&](auto lane) { Lane<lane>(q); });
    q.single_task<JoinId>([=] {
         for (int i = 0; i < kSize; i += 2) {
             data[i] = Lanes::PipeAt<0, 1>::read();
             data[i + 1] = Lanes::PipeAt<1, 1>::read();
         }
     }).wait();
}

using RunIn = sycl::ext::intel::pipe<class RunInId, int, 8>;
using RunOut = sycl::ext::intel::pipe<class RunOutId, int, 8>;
struct Halve {
    void operator()() const { RunOut::write(RunIn::read() / 2); }
};
class HalveId;
fpga_tools::AutorunForever<HalveId> halve{sycl::ext::intel::fpga_emulator_selector_v, Halve{}};

// Template arguments that the call does not name, pipes that depend on them, and pipes for objects.
template <class T>
using Numbers = sycl::ext::intel::pipe<class NumbersId, T, 8>;
class SendId;
class TakeId;
class RunId;
template <class T>
void Send(sycl::queue& q, T* data, int n) {
    q.single_task<SendId>([=] {
        sycl::ext::intel::host_ptr<T> from(data);
        for (int i = 0; i < n; i++) {
            Numbers<T>::write(from[i]);
        }
    });
}
template <int KIND, class IN, class OUT>
struct Add {
    void operator()(int by) const;
};
template <class IN, class OUT>
struct Add<0, IN, OUT> {
    void operator()(int by) const { OUT::write(IN::read() + by); }
};
template <class T>
void Take(sycl::queue& q, T* data, int n) {
    q.single_task<TakeId>([=] {
        Add<0, Numbers<T>, RunIn> add;
        for (int i = 0; i < n; i++) {
            add(4);
        }
    });
    q.single_task<RunId>([=] {
         for (int i = 0; i < n; i++) {
             data[i] = RunOut::read();
         }
     }).wait();
}

// Accessors as arguments, and vectors.
using In = sycl::accessor<int, 1, sycl::access::mode::read>;
using Out = sycl::accessor<int, 1, sycl::access::mode::write>;
void Copy(const In& in, const Out& out) {
    for (int i = 0; i < kSize; i++) {
        out[i] = in[kSize - 1 - i];
    }
}
class CopyId;
void Turn(sycl::queue& q, std::vector<int>& from, std::vector<int>& to) {
    sycl::buffer a(from);
    sycl::buffer b(to);
    q.submit([&](sycl::handler& h) {
        sycl::accessor in(a, h, sycl::read_only);
        sycl::accessor out(b, h, sycl::write_only, sycl::no_init);
        h.single_task<CopyId>([=] { Copy(in, out); });
    });
}
class VectorId;
void Vectors(sycl::queue& q, sycl::int4* data) {
    q.single_task<VectorId>([=] { data[1] = data[0] * data[1] + data[0]; }).wait();
}

void Show(const char* name, const int* v) {
    std::printf("%s", name);
    for (int i = 0; i < kSize; i++) {
        std::printf(" %d", v[i]);
    }
    std::printf("\n");
}

int main() {
    sycl::queue q;
    std::vector<int> in(kSize), out(kSize);
    for (int i = 0; i < kSize; i++) {
        in[i] = 3 * i;
    }
    Tasks(q, in.data(), out.data());
    Show("tasks", out.data());
    std::vector<int> w{1, 2, 3, 4, 5, 6, 7, 8};
    q.copy(w.data(), weights).wait();
    Weigh(q, out.data());
    Show("memory", out.data());
    Blocks(q, out.data());
    Show("blocks", out.data());
    Spread(q, out.data());
    Show("lanes", out.data());
    Send(q, out.data(), kSize);
    Take(q, out.data(), kSize);
    Show("objects", out.data());
    Turn(q, out, in);
    Show("accessors", in.data());
    Vectors(q, reinterpret_cast<sycl::int4*>(in.data()));
    Show("vectors", in.data());
}
