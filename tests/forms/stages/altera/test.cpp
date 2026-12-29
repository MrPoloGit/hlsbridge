// SPDX-License-Identifier: MIT
#include <sycl/ext/intel/fpga_extensions.hpp>
#include <sycl/sycl.hpp>
#include <sycl/ext/intel/ac_types/ac_int.hpp>
#include <cstdio>

constexpr int kCount = 32;
using Word = ac_int<8, false>;
using Total = ac_int<20, true>;

template <int N>
class IdPipe;
using InPipe = sycl::ext::intel::pipe<IdPipe<0>, Word, 32>;
using ScaledPipe = sycl::ext::intel::pipe<IdPipe<1>, Total, 4>;
using SmoothedPipe = sycl::ext::intel::pipe<IdPipe<2>, Total, 4>;
using OutPipe = sycl::ext::intel::pipe<IdPipe<3>, Total, 32>;

struct Scale {
    int gain;
    void operator()() const {
        [[intel::initiation_interval(1)]]
        for (int i = 0; i < kCount; i++) {
            const Word x = InPipe::read();
            ScaledPipe::write(Total(x * gain));
        }
    }
};

// Works between any two pipes.
template <typename From, typename To>
void SmoothPipes() {
    Total before = 0;
    [[intel::initiation_interval(1)]]
    for (int i = 0; i < kCount; i++) {
        const Total x = From::read();
        To::write(Total(x + before));
        before = x;
    }
}

struct Smooth {
    void operator()() const { SmoothPipes<ScaledPipe, SmoothedPipe>(); }
};

struct Limit {
    void operator()() const {
        [[intel::initiation_interval(1)]]
        for (int i = 0; i < kCount; i++) {
            const Total x = SmoothedPipe::read();
            OutPipe::write(x > 900 ? Total(900) : x);
        }
    }
};

int main() {
    sycl::queue q{sycl::ext::intel::fpga_emulator_selector_v};
    int* words = sycl::malloc_shared<int>(kCount, q);
    int* totals = sycl::malloc_shared<int>(kCount, q);
    for (int run = 0; run < 3; run++) {
        for (int i = 0; i < kCount; i++) {
            words[i] = (i * 91 + run * 17) & 255;
        }
        q.single_task<class IdLoad>([=] {
            for (int i = 0; i < kCount; i++) {
                InPipe::write(Word(words[i]));
            }
        });
        q.single_task<class IdScale>(Scale{3 + run});
        q.single_task<class IdSmooth>(Smooth{});
        q.single_task<class IdLimit>(Limit{});
        q.single_task<class IdStore>([=] {
            for (int i = 0; i < kCount; i++) {
                totals[i] = OutPipe::read().to_int();
            }
        });
        q.wait();
        for (int i = 0; i < kCount; i++) {
            std::printf("%d ", totals[i]);
        }
        std::printf("\n");
    }
    sycl::free(words, q);
    sycl::free(totals, q);
    return 0;
}
