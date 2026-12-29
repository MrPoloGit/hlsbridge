// SPDX-License-Identifier: MIT
#include "design.h"

#pragma hls_design top
#pragma hls_pipeline_init_interval 1
result fir(sample x) {
    static const int weights[TAPS] = {3, -5, 7, 11, 11, 7, -5, 3};
    static sample line[TAPS];
#pragma hlsbridge partition var=line dim=1
    result sum = 0;
#pragma hls_unroll yes
SHIFT:
    for (int i = TAPS - 1; i >= 0; i--) {
        line[i] = i == 0 ? x : line[i - 1];
        sum += line[i] * weights[i];
    }
    return sum;
}
