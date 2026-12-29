// SPDX-License-Identifier: MIT
#include "design.h"

#pragma hls_design top
int accumulate(const int data[SIZE], int sums[SIZE], int n) {
    int buffer[SIZE];
#pragma hls_pipeline_init_interval 1
FETCH:
    for (int i = 0; i < n; i++) {
        buffer[i] = data[i];
    }
    int sum = 0;
#pragma hls_pipeline_init_interval 1
ADD:
    for (int i = 0; i < n; i++) {
        sum += buffer[i];
        sums[i] = sum;
    }
    return sum;
}
