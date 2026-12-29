// SPDX-License-Identifier: MIT
#include "design.h"

void add::top(hls::ap_hs<int>& in, hls::ap_ack<int>& out, int& by) {
#pragma HLS INTERFACE ap_ctrl_none port = return
#pragma HLS STABLE variable = by
    out.write(in.read() + by);
}
void scale::top(hls::stream<int>& in, hls::stream<int>& out, int& by) {
#pragma HLS INTERFACE s_axilite port = return autorestart
#pragma HLS STABLE variable = by
    out.write(in.read() * by);
}
void rounds::top(hls::stream<int>& in, hls::stream<int>& out) {
#pragma HLS INTERFACE s_axilite port = return autorestart
    int sum = 0;
    for (int i = 0; i < 4; i++) {
#pragma HLS PIPELINE II = 1
        sum += in.read();
    }
    out.write(sum);
}
void third(const float in[N], float out[N]) {
#pragma HLS INTERFACE m_axi port = in bundle = in depth = 12
#pragma HLS INTERFACE m_axi port = out bundle = out depth = 12
    for (int i = 0; i < N; i++) {
#pragma HLS PIPELINE II = 1
        out[i] = (small(in[i]) / small(3.0f)).to_float();
    }
}
