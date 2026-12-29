// SPDX-License-Identifier: MIT
#include "design.h"

result fir(sample x) {
#pragma HLS PIPELINE II=1
    static const int weights[TAPS] = {3, -5, 7, 11, 11, 7, -5, 3};
    static sample line[TAPS];
#pragma HLS ARRAY_PARTITION variable=line type=complete dim=1
    result sum = 0;
SHIFT:
    for (int i = TAPS - 1; i >= 0; i--) {
        #pragma HLS UNROLL
        line[i] = i == 0 ? x : line[i - 1];
        sum += line[i] * weights[i];
    }
    return sum;
}
