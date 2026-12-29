// SPDX-License-Identifier: MIT
#include "design.h"

#pragma hls_design top
int accumulate(const int data[SIZE], int sums[SIZE], int n) {
#pragma hlsbridge interface m_axi port=data bundle=data depth=64
#pragma hlsbridge interface control port=data
#pragma hlsbridge interface m_axi port=sums bundle=sums depth=64
#pragma hlsbridge interface control port=sums
#pragma hlsbridge interface control port=n
#pragma hlsbridge interface control port=return
    int buffer[SIZE];
#pragma hls_pipeline_init_interval 1
FETCH:
    for (int i = 0; i < n; i++) {
#pragma hlsbridge tripcount min=1 max=64
        buffer[i] = data[i];
    }
    int sum = 0;
#pragma hls_pipeline_init_interval 1
ADD:
    for (int i = 0; i < n; i++) {
#pragma hlsbridge tripcount min=1 max=64
        sum += buffer[i];
        sums[i] = sum;
    }
    return sum;
}
