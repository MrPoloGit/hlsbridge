// SPDX-License-Identifier: MIT
#include "design.h"

static int bits(int x) {
    int n = 0;
BITS:
    for (int i = 0; i < 16; i++) {
        n += (x >> i) & 1;
    }
    return n;
}

void split(packets& in, reports& out) {
    report r = {0, 0, 0, 0};
    bool last = false;
TAKE:
    while (!last) {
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
