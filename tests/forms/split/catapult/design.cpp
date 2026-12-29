// SPDX-License-Identifier: MIT
#include "design.h"

#pragma hls_design ccore
static int bits(int x) {
    int n = 0;
#pragma hls_unroll yes
BITS:
    for (int i = 0; i < 16; i++) {
        n += (x >> i) & 1;
    }
    return n;
}

#pragma hls_design top
void split(packets& in, reports& out) {
    report r = {0, 0, 0, 0};
    bool last = false;
#pragma hls_pipeline_init_interval 1
TAKE:
    while (!last) {
        const packet p = in.read();
        const ac_int<10, false> low = p.data.slc<10>(0);
        const ac_int<14, false> high = p.data.slc<14>(10);
        r.low += low.to_int();
        r.high ^= high.to_int();
        r.flags += bits(high.to_int());
        r.count++;
        last = p.last;
    }
    out.write(r);
}
