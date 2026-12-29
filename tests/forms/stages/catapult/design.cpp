// SPDX-License-Identifier: MIT
#include "design.h"

static void scale(words& in, totals& out, int gain) {
#pragma hls_pipeline_init_interval 1
SCALE:
    for (int i = 0; i < COUNT; i++) {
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
    static ac_channel<total> scaled;
    static ac_channel<total> smoothed;
    scale(in, scaled, gain);
    smooth(scaled, smoothed);
    limit(smoothed, out);
}
