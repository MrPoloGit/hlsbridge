// SPDX-License-Identifier: MIT
#include "design.h"

int accumulate(const int data[SIZE], int sums[SIZE], int n) {
#pragma HLS INTERFACE m_axi port=data offset=slave bundle=data depth=64
#pragma HLS INTERFACE s_axilite port=data
#pragma HLS INTERFACE m_axi port=sums offset=slave bundle=sums depth=64
#pragma HLS INTERFACE s_axilite port=sums
#pragma HLS INTERFACE s_axilite port=n
#pragma HLS INTERFACE s_axilite port=return
    int buffer[SIZE];
FETCH:
    for (int i = 0; i < n; i++) {
#pragma HLS PIPELINE II=1
#pragma HLS LOOP_TRIPCOUNT min=1 max=64
        buffer[i] = data[i];
    }
    int sum = 0;
ADD:
    for (int i = 0; i < n; i++) {
#pragma HLS PIPELINE II=1
#pragma HLS LOOP_TRIPCOUNT min=1 max=64
        sum += buffer[i];
        sums[i] = sum;
    }
    return sum;
}
