// SPDX-License-Identifier: MIT
#include "design.h"

static void scale(words& in, totals& out, int gain) {
#pragma HLS loop bounds lower(32) upper(32)
#pragma HLS loop pipeline II(1)
SCALE:
    for (int i = 0; i < COUNT; i++) {
        const word x = in.read();
        out.write(total(x * gain));
    }
}

static void smooth(totals& in, totals& out) {
    total before = 0;
#pragma HLS loop pipeline II(1)
SMOOTH:
    for (int i = 0; i < COUNT; i++) {
        const total x = in.read();
        out.write(total(x + before));
        before = x;
    }
}

static void limit(totals& in, totals& out) {
#pragma HLS loop pipeline II(1)
LIMIT:
    for (int i = 0; i < COUNT; i++) {
        const total x = in.read();
        out.write(x > 900 ? total(900) : x);
    }
}

void stages(words& in, totals& out, int gain) {
#pragma HLS function top
#pragma HLS interface argument(gain) type(axi_target)
#pragma HLS interface control type(axi_target)
#pragma HLS function dataflow
    hls::FIFO<total> scaled(4);
    hls::FIFO<total> smoothed(2);
    scale(in, scaled, gain);
    smooth(scaled, smoothed);
    limit(smoothed, out);
}
