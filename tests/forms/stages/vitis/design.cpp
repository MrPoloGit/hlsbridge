// SPDX-License-Identifier: MIT
#include "design.h"

static void scale(words& in, totals& out, int gain) {
SCALE:
    for (int i = 0; i < COUNT; i++) {
#pragma HLS PIPELINE II=1
#pragma HLS LOOP_TRIPCOUNT min=32 max=32
        const word x = in.read();
        out.write(total(x * gain));
    }
}

static void smooth(totals& in, totals& out) {
    total before = 0;
SMOOTH:
    for (int i = 0; i < COUNT; i++) {
#pragma HLS PIPELINE II=1
        const total x = in.read();
        out.write(total(x + before));
        before = x;
    }
}

static void limit(totals& in, totals& out) {
LIMIT:
    for (int i = 0; i < COUNT; i++) {
#pragma HLS PIPELINE II=1
        const total x = in.read();
        out.write(x > 900 ? total(900) : x);
    }
}

void stages(words& in, totals& out, int gain) {
#pragma HLS INTERFACE axis port=in
#pragma HLS INTERFACE axis port=out
#pragma HLS INTERFACE s_axilite port=gain
#pragma HLS INTERFACE s_axilite port=return
#pragma HLS DATAFLOW
    totals scaled("scaled");
#pragma HLS STREAM variable=scaled depth=4
    hls::stream<total, 2> smoothed;
    scale(in, scaled, gain);
    smooth(scaled, smoothed);
    limit(smoothed, out);
}
