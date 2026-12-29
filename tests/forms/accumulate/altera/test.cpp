// SPDX-License-Identifier: MIT
#include <sycl/ext/intel/fpga_extensions.hpp>
#include <sycl/sycl.hpp>
#include <cstdio>

constexpr int kSize = 64;

// Returns the sum of the first n numbers, and all sums on the way there.
int Accumulate(sycl::queue& q, const int* data, int* sums, int* total, int n) {
    q.single_task<class IdAccumulate>([=]() [[intel::kernel_args_restrict]] {
        int copy[kSize];
        [[intel::initiation_interval(1)]]
        for (int i = 0; i < n; i++) {
            copy[i] = data[i];
        }
        int sum = 0;
        [[intel::initiation_interval(1)]]
        for (int i = 0; i < n; i++) {
            sum += copy[i];
            sums[i] = sum;
        }
        *total = sum;
    }).wait();
    return *total;
}

int main() {
    sycl::queue q{sycl::ext::intel::fpga_emulator_selector_v};
    int* data = sycl::malloc_shared<int>(kSize, q);
    int* sums = sycl::malloc_shared<int>(kSize, q);
    int* total = sycl::malloc_shared<int>(1, q);
    for (int i = 0; i < kSize; i++) {
        data[i] = i * 7919 % 1000 - 500;
        sums[i] = -1;
    }
    for (int n = 1; n <= kSize; n *= 4) {
        std::printf("%d:", Accumulate(q, data, sums, total, n));
        for (int i = 0; i < n; i += 5) {
            std::printf(" %d", sums[i]);
        }
        std::printf("\n");
    }
    sycl::free(data, q);
    sycl::free(sums, q);
    sycl::free(total, q);
    return 0;
}
