// SPDX-License-Identifier: MIT
#include "design.h"

void brighter(const ap_uint<8>* in, ap_uint<8>* out, int rows, int cols, int by) {
#pragma HLS INTERFACE m_axi port = in offset = slave bundle = a depth = 128
#pragma HLS INTERFACE m_axi port = out offset = slave bundle = b depth = 128
#pragma HLS DATAFLOW
    image<ap_uint<8>, ROWS, COLS> first(rows, cols);
    image<ap_uint<8>, ROWS, COLS> second(rows, cols);
    image<ap_uint<8>, ROWS, COLS> third(rows, cols);
    load(in, first);
    brighten(first, second, by);
    brighten(second, third, 1);
    store<ap_uint<8>, ROWS, COLS>::run(third, out, 0);
    return;
}
