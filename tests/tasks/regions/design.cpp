// SPDX-License-Identifier: MIT
// Endless tasks in a region below the top function: they keep their state from call to call.
#include "design.h"

static void pass(ints& in, ints& out) {
    for (int i = 0; i < VALUES; i++) {
#pragma HLS PIPELINE II = 1
        out.write(in.read());
    }
}
static void running_total(ints& in, ints& out) {
    int total = 0;
    while (true) {
#pragma HLS PIPELINE II = 1
        total += in.read();
        out.write(total);
    }
}

template <typename ID>
void region(ints& in, ints& out) {
#pragma HLS DATAFLOW
    hls_thread_local ints before, after;
    hls_thread_local hls::task total(running_total, before, after);
    pass(in, before);
    pass(after, out);
}

static void both(ints& in1, ints& out1, ints& in2, ints& out2) {
#pragma HLS DATAFLOW
    region<class first>(in1, out1);
    region<class second>(in2, out2);
}

void totals(ints& in1, ints& out1, ints& in2, ints& out2) {
    both(in1, out1, in2, out2);
    both(in1, out1, in2, out2);
}
