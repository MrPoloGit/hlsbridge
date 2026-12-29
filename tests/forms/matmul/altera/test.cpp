// SPDX-License-Identifier: MIT
#include <sycl/ext/intel/fpga_extensions.hpp>
#include <sycl/sycl.hpp>
#include <cstdio>

constexpr int kSize = 8;

class IdMatmul;

// Matrices row by row in memory.
struct Matmul {
    const short* a;
    const short* b;
    int* c;
    int n;

    void operator()() const {
        [[intel::numbanks(2)]] short row[kSize];
        [[intel::fpga_register]] int sum[kSize];
        for (int i = 0; i < n; i++) {
            [[intel::initiation_interval(1)]]
            for (int k = 0; k < n; k++) {
                row[k] = a[i * kSize + k];
                sum[k] = 0;
            }
            [[intel::ivdep(sum)]]
            for (int k = 0; k < n; k++) {
#pragma unroll
                for (int j = 0; j < kSize; j++) {
                    sum[j] += row[k] * b[k * kSize + j];
                }
            }
            for (int j = 0; j < n; j++) {
                c[i * kSize + j] = sum[j];
            }
        }
    }
};

int main() {
    sycl::queue q{sycl::ext::intel::fpga_emulator_selector_v};
    short* a = sycl::malloc_shared<short>(kSize * kSize, q);
    short* b = sycl::malloc_shared<short>(kSize * kSize, q);
    int* c = sycl::malloc_shared<int>(kSize * kSize, q);
    for (int i = 0; i < kSize * kSize; i++) {
        a[i] = short(i * 29 % 201 - 100);
        b[i] = short(i * 53 % 255 - 127);
    }
    for (int n = kSize; n > 0; n -= 3) {
        q.single_task<IdMatmul>(Matmul{a, b, c, n}).wait();
        for (int i = 0; i < n; i++) {
            std::printf("%d %d\n", c[i * kSize], c[i * kSize + n - 1]);
        }
    }
    sycl::free(a, q);
    sycl::free(b, q);
    sycl::free(c, q);
    return 0;
}
