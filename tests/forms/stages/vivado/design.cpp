// SPDX-License-Identifier: MIT
#include "design.h"

static void scale(words& in, totals& out, int gain) {
SCALE:
    for (int i = 0; i < COUNT; i++) {
        const word x = in.read();
        out.write(total(x * gain));
    }
}

static void smooth(totals& in, totals& out) {
    total before = 0;
SMOOTH:
    for (int i = 0; i < COUNT; i++) {
        const total x = in.read();
        out.write(total(x + before));
        before = x;
    }
}

static void limit(totals& in, totals& out) {
LIMIT:
    for (int i = 0; i < COUNT; i++) {
        const total x = in.read();
        out.write(x > 900 ? total(900) : x);
    }
}

void stages(words& in, totals& out, int gain) {
    totals scaled("scaled");
    totals smoothed;
    scale(in, scaled, gain);
    smooth(scaled, smoothed);
    limit(smoothed, out);
}
