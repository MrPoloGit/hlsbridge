// SPDX-License-Identifier: MIT
#include "blend.h"

#include <cstdio>

int main() {
    hls::stream<packet> in("in");
    hls::stream<packet, 8> out;
    int weights[N];
    short table[N];
    for (int run = 0; run < 3; run++) {
        for (int i = 0; i < N; i++) {
            packet p;
            p.data = (i * 611 + run * 77) & 0xffff;
            in.write(p);
            weights[i] = (i * 13 + run) % 31 - 15;
        }
        blend(in, weights, table, 3 + run, out);
        while (!out.empty()) {
            packet p = out.read();
            std::printf("%d%s", int(ap_int<16>(p.data)), p.last ? "\n" : " ");
        }
        stats s;
        const int mean = measure(table, s);
        std::printf("mean %d sum %d peak %d\n", mean, s.sum, int(s.peak));
    }
    return in.empty() ? 0 : 1;
}
