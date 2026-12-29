// SPDX-License-Identifier: MIT
#include "design.h"

result fir(sample x) {
#pragma HLS function top
#pragma HLS function pipeline II(1)
    static const int weights[TAPS] = {3, -5, 7, 11, 11, 7, -5, 3};
#pragma HLS memory partition variable(line) type(complete) dim(1)
    static sample line[TAPS];
    result sum = 0;
#pragma HLS loop unroll
SHIFT:
    for (int i = TAPS - 1; i >= 0; i--) {
        line[i] = i == 0 ? x : line[i - 1];
        sum += line[i] * weights[i];
    }
    return sum;
}
