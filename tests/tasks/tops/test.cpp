// SPDX-License-Identifier: MIT
#include <cstdio>

#include "design.h"

int main() {
    hls::ap_hs<int> a;
    hls::ap_ack<int> b;
    hls::stream<int> c, d, e, f;
    int by = 5;
    add one;
    one.launch(a, b, by);
    scale two;
    two.launch(-1, c, d, by);
    for (int i = 0; i < N; i++) {
        a.write(i);
        c.write(i);
        e.write(i);
    }
    rounds three;
    three.launch(3, e, f);
    three.wait_for_done();
    int sums[3] = {};
    for (int i = 0; i < N; i++) {
        sums[0] += b.read();
        sums[1] += d.read();
    }
    for (int i = 0; i < 3; i++) {
        sums[2] = 10 * sums[2] + f.read();
    }
    std::printf("%d %d %d\n", sums[0], sums[1], sums[2]);
    // The largest half is 65504, the smallest normal one 2^-14.
    const float in[N] = {1, 2, 3, 10, 0.1f, 65504, 70000, -1, 0.0001f, 0.0002f, 2049, 100};
    float out[N];
    third(in, out);
    for (int i = 0; i < N; i++) {
        std::printf("%.9g ", out[i]);
    }
    std::printf("\n");
}
