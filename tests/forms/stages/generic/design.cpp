// SPDX-License-Identifier: MIT
#include "design.h"

static void scale(words& in, totals& out, int gain) {
#pragma hls_pipeline_init_interval 1
SCALE:
    for (int i = 0; i < COUNT; i++) {
#pragma hlsbridge tripcount min=32 max=32
        const word x = in.read();
        out.write(total(x * gain));
    }
}

static void smooth(totals& in, totals& out) {
    total before = 0;
#pragma hls_pipeline_init_interval 1
SMOOTH:
    for (int i = 0; i < COUNT; i++) {
        const total x = in.read();
        out.write(total(x + before));
        before = x;
    }
}

static void limit(totals& in, totals& out) {
#pragma hls_pipeline_init_interval 1
LIMIT:
    for (int i = 0; i < COUNT; i++) {
        const total x = in.read();
        out.write(x > 900 ? total(900) : x);
    }
}

#pragma hls_design top
void stages(words& in, totals& out, int gain) {
#pragma hlsbridge interface stream port=in
#pragma hlsbridge interface stream port=out
#pragma hlsbridge interface control port=gain
#pragma hlsbridge interface control port=return
#pragma hlsbridge dataflow
    channel<total> scaled;
#pragma hlsbridge stream var=scaled depth=4
    channel<total> smoothed;
#pragma hlsbridge stream var=smoothed depth=2
    scale(in, scaled, gain);
    smooth(scaled, smoothed);
    limit(smoothed, out);
}
