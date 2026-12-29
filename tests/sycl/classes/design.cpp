// SPDX-License-Identifier: MIT
// Kernels in class templates, pointers in pipes, more data than a pipe holds, and results that are
// in a buffer's array as soon as the buffer is gone.
#include <chrono>
#include <cstdio>
#include <sycl/ext/intel/fpga_extensions.hpp>
#include <sycl/sycl.hpp>
#include <thread>
#include <vector>

constexpr int kMany = 10000;

template <class Id, class T, int Add>
struct Adder {
    using In = sycl::ext::intel::pipe<class InId, T, 4>;
    using Out = sycl::ext::intel::pipe<class OutId, T, 4>;

    static sycl::event Feed(sycl::queue& q, const T* data, int n) {
        return q.single_task<class FeedId>([=] {
            for (int i = 0; i < n; i++) {
                In::write(data[i]);
            }
        });
    }
    static sycl::event Run(sycl::queue& q, int n) {
        return q.single_task<class RunId>([=] {
            for (int i = 0; i < n; i++) {
                Out::write(In::read() + Add);
            }
        });
    }
    static sycl::event Collect(sycl::queue& q, T* data, int n) {
        return q.single_task<class CollectId>([=] {
            for (int i = 0; i < n; i++) {
                data[i] = Out::read();
            }
        });
    }
};

// The addresses go through a pipe, the data stays where it is.
using Blocks = sycl::ext::intel::experimental::pipe<class BlocksId, int*, 4>;
class ClearId;
void Clear(sycl::queue& q, int* data, int blocks, int length) {
    sycl::event done = q.single_task<ClearId>([=] {
        for (int b = 0; b < blocks; b++) {
            int* block = Blocks::read();
            for (int i = 0; i < length; i++) {
                block[i] = -b;
            }
        }
    });
    for (int b = 0; b < blocks; b++) {
        Blocks::write(q, data + b * 2 * length);
    }
    done.wait();
}

class TwiceId;
void Twice(sycl::queue& q, const std::vector<int>& in, std::vector<int>& out) {
    sycl::buffer from(in);
    sycl::buffer to(out);
    q.submit([&](sycl::handler& h) {
        sycl::accessor a(from, h, sycl::read_only);
        sycl::accessor b(to, h, sycl::write_only, sycl::no_init);
        h.single_task<TwiceId>([=]() [[intel::kernel_args_restrict]] {
            for (int i = 0; i < 4; i++) {
                b[i] = 2 * a[i];
            }
        });
    });
}

template <class A>
long Through(sycl::queue& q, int n) {
    int* in = sycl::malloc_shared<int>(n, q);
    int* out = sycl::malloc_shared<int>(n, q);
    for (int i = 0; i < n; i++) {
        in[i] = i;
    }
    A::Feed(q, in, n);
    A::Run(q, n);
    std::this_thread::sleep_for(std::chrono::milliseconds(5));
    A::Collect(q, out, n).wait();
    long sum = 0;
    for (int i = 0; i < n; i++) {
        sum += long(out[i]) * (i % 7);
    }
    sycl::free(in, q);
    sycl::free(out, q);
    return sum;
}

int main() {
    sycl::queue q;
    std::printf("five %ld\n", Through<Adder<class FiveId, int, 5>>(q, 20));
    std::printf("many %ld\n", Through<Adder<class OneId, int, 1>>(q, kMany));

    int* data = sycl::malloc_shared<int>(24, q);
    for (int i = 0; i < 24; i++) {
        data[i] = i;
    }
    Clear(q, data, 3, 4);
    std::printf("blocks");
    for (int i = 0; i < 24; i++) {
        std::printf(" %d", data[i]);
    }
    std::printf("\n");
    sycl::free(data, q);

    std::vector<int> in = {3, 1, 4, 1}, out(4);
    Twice(q, in, out);
    std::printf("twice %d %d %d %d\n", out[0], out[1], out[2], out[3]);
}
