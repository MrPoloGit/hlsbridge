// SPDX-License-Identifier: MIT
// Kernels that work while the test does: it answers them over pipes, or stops them.
#include <cstdio>
#include <sycl/ext/intel/fpga_extensions.hpp>
#include <sycl/ext/intel/prototype/pipes_ext.hpp>
#include <sycl/sycl.hpp>

namespace host = sycl::ext::intel::experimental;
using ToDouble = host::pipe<class ToDoubleId, int, 4>;
using Doubled = host::pipe<class DoubledId, int, 4>;
using Count = host::pipe<class CountId, int, 4>;
using Stop = host::pipe<class StopId, bool, 1>;
using Forward = sycl::ext::intel::pipe<class ForwardId, int, 4>;
using Back = sycl::ext::intel::pipe<class BackId, int, 4>;

class DoubleId;
sycl::event Double(sycl::queue& q, int n) {
    return q.single_task<DoubleId>([=] {
        for (int i = 0; i < n; i++) {
            Doubled::write(2 * ToDouble::read());
        }
    });
}

namespace counter {
struct Counter {
    int first;
    void operator()() const {
        int n = first;
        bool on = true;
        while (on) {
            bool written = false;
            Count::write(n, written);
            if (written) {
                n++;
            }
            bool told = false;
            const bool stop = Stop::read(told);
            on = !(told && stop);
        }
    }
};
}  // namespace counter
class CounterId;

// Two kernels that need each other in turn.
class AskId;
class AnswerId;
sycl::event Ask(sycl::queue& q, int* sum, int n) {
    return q.single_task<AskId>([=] {
        int v = 1;
        for (int i = 0; i < n; i++) {
            Forward::write(v);
            v = Back::read();
        }
        *sum = v;
    });
}
void Answer(sycl::queue& q, int n) {
    q.single_task<AnswerId>([=] {
        for (int i = 0; i < n; i++) {
            Back::write(3 * Forward::read() + 1);
        }
    });
}

int main(int argc, char**) {
    sycl::queue q;
    sycl::event e = Double(q, 6);
    int v = 1;
    for (int i = 0; i < 6; i++) {  // each value needs the one before
        ToDouble::write(q, v + 1);
        v = Doubled::read(q);
    }
    e.wait();
    std::printf("double %d\n", v);

    for (int first : {10, 500}) {
        sycl::event run = q.single_task<CounterId>(counter::Counter{first});
        while (Count::read(q) != first) {
        }
        int sum = 0;
        for (int i = 0; i < 100; i++) {
            sum += Count::read(q);
        }
        Stop::write(q, true);
        run.wait();
        std::printf("count %d\n", sum);
    }

    int* sum = sycl::malloc_shared<int>(1, q);
    sycl::event asked = Ask(q, sum, 5);
    Answer(q, 5);
    asked.wait();
    std::printf("answer %d\n", *sum);
    sycl::free(sum, q);

    if (argc > 1) {  // nobody writes
        Double(q, 1).wait();
        std::printf("no deadlock\n");
    }
    q.wait();
}
