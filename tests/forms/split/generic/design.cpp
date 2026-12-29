// SPDX-License-Identifier: MIT
#include "design.h"

static int bits(int x) {
#pragma hlsbridge noinline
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
#pragma hlsbridge interface stream port=in
#pragma hlsbridge interface stream port=out
#pragma hlsbridge interface none port=return
    report r = {0, 0, 0, 0};
    bool last = false;
#pragma hls_pipeline_init_interval 1
TAKE:
    while (!last) {
#pragma hlsbridge tripcount min=1 max=16
        const packet p = in.read();
        const ap_uint<10> low = p.data.range(9, 0);
        const ap_uint<14> high = p.data.range(23, 10);
        r.low += low.to_int();
        r.high ^= high.to_int();
        r.flags += bits(high.to_int());
        r.count++;
        last = p.last;
    }
    out.write(r);
}
