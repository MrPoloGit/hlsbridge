// SPDX-License-Identifier: MIT
#include "design.h"

int accumulate(const int data[SIZE], int sums[SIZE], int n) {
#pragma HLS function top
#pragma HLS interface argument(data) type(axi_initiator) ptr_addr_interface(axi_target) num_elements(64)
#pragma HLS interface argument(sums) type(axi_initiator) ptr_addr_interface(axi_target) num_elements(64)
#pragma HLS interface argument(n) type(axi_target)
#pragma HLS interface control type(axi_target)
    int buffer[SIZE];
#pragma HLS loop pipeline II(1)
#pragma HLS loop bounds lower(1) upper(64)
FETCH:
    for (int i = 0; i < n; i++) {
        buffer[i] = data[i];
    }
    int sum = 0;
#pragma HLS loop pipeline II(1)
#pragma HLS loop bounds lower(1) upper(64)
ADD:
    for (int i = 0; i < n; i++) {
        sum += buffer[i];
        sums[i] = sum;
    }
    return sum;
}
