// SPDX-License-Identifier: MIT
#include "design.h"

#include <cstdio>

int main() {
    short a[N][N], b[N][N];
    int c[N][N];
    for (int i = 0; i < N * N; i++) {
        a[i / N][i % N] = short(i * 29 % 201 - 100);
        b[i / N][i % N] = short(i * 53 % 255 - 127);
    }
    for (int n = N; n > 0; n -= 3) {
        matmul(a, b, c, n);
        for (int i = 0; i < n; i++) {
            std::printf("%d %d\n", c[i][0], c[i][n - 1]);
        }
    }
    return 0;
}
