// SPDX-License-Identifier: MIT
#include "design.h"

int accumulate(const int data[SIZE], int sums[SIZE], int n) {
    int buffer[SIZE];
FETCH:
    for (int i = 0; i < n; i++) {
        buffer[i] = data[i];
    }
    int sum = 0;
ADD:
    for (int i = 0; i < n; i++) {
        sum += buffer[i];
        sums[i] = sum;
    }
    return sum;
}
