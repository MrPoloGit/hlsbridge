// SPDX-License-Identifier: MIT
#include "design.h"

static int bits(int x) {
#pragma HLS function noinline
    int n = 0;
#pragma HLS loop unroll
BITS:
    for (int i = 0; i < 16; i++) {
        n += (x >> i) & 1;
    }
    return n;
}

void split(packets& in, reports& out) {
#pragma HLS function top
    report r = {0, 0, 0, 0};
    bool last = false;
#pragma HLS loop pipeline II(1)
#pragma HLS loop bounds lower(1) upper(16)
TAKE:
    while (!last) {
        const packet p = in.read();
        const hls::ap_uint<10> low = p.data(9, 0);
        const hls::ap_uint<14> high = p.data(23, 10);
        r.low += low.to_int();
        r.high ^= high.to_int();
        r.flags += bits(high.to_int());
        r.count++;
        last = p.last;
    }
    out.write(r);
}
