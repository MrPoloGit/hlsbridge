// SPDX-License-Identifier: MIT
#include <sycl/ext/intel/fpga_extensions.hpp>
#include <sycl/sycl.hpp>
#include <sycl/ext/intel/ac_types/ac_int.hpp>
#include <cstdio>

constexpr int kTaps = 8;
constexpr int kCount = 40;
using Sample = ac_int<12, true>;
using Result = ac_int<28, true>;

class IdSamples;
class IdResults;
class IdFir;
using SamplePipe = sycl::ext::intel::pipe<IdSamples, Sample, 64>;
using ResultPipe = sycl::ext::intel::pipe<IdResults, Result, 64>;

// Reads the samples from memory, so that the filter has pipes only.
struct Feed {
    Sample* data;
    void operator()() const {
        [[intel::initiation_interval(1)]]
        for (int i = 0; i < kCount; i++) {
            SamplePipe::write(data[i]);
        }
    }
};

struct Fir {
    int count;
    void operator()() const {
        constexpr int weights[kTaps] = {3, -5, 7, 11, 11, 7, -5, 3};
        [[intel::fpga_register]] Sample line[kTaps];
#pragma unroll
        for (int i = 0; i < kTaps; i++) {
            line[i] = 0;
        }
        [[intel::initiation_interval(1)]]
        for (int n = 0; n < count; n++) {
            const Sample x = SamplePipe::read();
            Result sum = 0;
#pragma unroll
            for (int i = kTaps - 1; i >= 0; i--) {
                line[i] = i == 0 ? x : line[i - 1];
                sum += line[i] * weights[i];
            }
            ResultPipe::write(sum);
        }
    }
};

int main() {
    sycl::queue q{sycl::ext::intel::fpga_emulator_selector_v};
    Sample* data = sycl::malloc_shared<Sample>(kCount, q);
    Result* results = sycl::malloc_shared<Result>(kCount, q);
    for (int i = 0; i < kCount; i++) {
        data[i] = Sample((i * 37) % 101 - 50);
    }
    q.single_task<class IdFeed>(Feed{data});
    q.single_task<IdFir>(Fir{kCount});
    q.single_task<class IdDrain>([=]() [[intel::kernel_args_restrict]] {
        for (int i = 0; i < kCount; i++) {
            results[i] = ResultPipe::read();
        }
    });
    q.wait();
    for (int i = 0; i < kCount; i++) {
        std::printf("%d ", int(results[i].to_int()));
    }
    std::printf("\n");
    sycl::free(data, q);
    sycl::free(results, q);
    return 0;
}
