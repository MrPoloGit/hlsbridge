// SPDX-License-Identifier: MIT
#include <cstdio>

#include "design.h"

static int errors = 0;
static void same(const char* what, int i, int got, int expected) {
    if (got != expected) {
        std::printf("%s %d: %d, expected %d\n", what, i, got, expected);
        errors++;
    }
}

// With an argument it reads more than there is.
int main(int argc, char**) {
    int in[N], out[N], sum;
    for (int run = 0; run < 2; run++) {  // tasks and their streams stay from one run to the next
        int expected = 0;
        for (int i = 0; i < N; i++) {
            in[i] = 7 * i - 40 * run;
            expected += in[i] + 3;
        }
        spread(in, out);
        for (int i = 0; i < N; i++) {
            same("spread", i, out[i], in[i] * in[i] + 1);
        }
        any_order(in, &sum);
        same("any_order", run, sum, expected);
        reversed(in, out);
        for (int i = 0; i < N; i++) {
            same("reversed", i, out[i], in[i / BLOCK * BLOCK + BLOCK - 1 - i % BLOCK]);
        }
        bursts(in, out, N / BLOCK);
        for (int i = 0; i < N; i++) {
            same("bursts", i, out[i],
                 in[N - BLOCK - i / BLOCK * BLOCK + i % BLOCK] + i % (2 * BLOCK));
        }
    }
    hls::stream<int> all, even, odd;
    sorted(all, even, odd);  // before there is any data
    for (int i = 0; i < N; i++) {
        all.write(i);
    }
    for (int i = 0; i < N; i += 2) {
        same("even", i, even.read(), i * i + 1);
        same("odd", i, odd.read(), i + 1);
    }
    same("left", 0, even.empty() && odd.empty(), 1);
    if (argc > 1) {
        odd.read();
        std::puts("read something from nothing");
    }
    std::puts(errors ? "FAIL" : "pass");
    return errors != 0;
}
