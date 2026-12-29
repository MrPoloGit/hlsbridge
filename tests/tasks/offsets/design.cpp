// SPDX-License-Identifier: MIT
// Reads blocks of a memory. The test gives the place of each while the kernel runs.
#include "design.h"

void reader::top(hls::m_axi_buf<int, hls::ap_none<size_t> > parts, hls::stream<int>& out) {
#pragma HLS INTERFACE s_axilite autorestart port = return
#pragma HLS INTERFACE m_axi port = parts.base offset = off depth = 192
#pragma HLS INTERFACE s_axilite port = parts.offset
    for (int b = 0; b < BLOCKS; b++) {
        int* part = parts.read_offset();
        for (int i = 0; i < LENGTH; i++) {
#pragma HLS PIPELINE II = 1
            out.write(part[i]);
        }
    }
}
