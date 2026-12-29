// SPDX-License-Identifier: MIT
#include "design.h"

#include <cstdio>

int main() {
    int data[SIZE], sums[SIZE];
    for (int i = 0; i < SIZE; i++) {
        data[i] = i * 7919 % 1000 - 500;
        sums[i] = -1;
    }
    for (int n = 1; n <= SIZE; n *= 4) {
        std::printf("%d:", accumulate(data, sums, n));
        for (int i = 0; i < n; i += 5) {
            std::printf(" %d", sums[i]);
        }
        std::printf("\n");
    }
    return 0;
}
