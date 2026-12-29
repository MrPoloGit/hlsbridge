// SPDX-License-Identifier: MIT
#include "design.h"

void matmul(const short a[N][N], const short b[N][N], int c[N][N], int n) {
    short row[N];
    int sum[N];
ROWS:
    for (int i = 0; i < n; i++) {
    LOAD:
        for (int k = 0; k < n; k++) {
            row[k] = a[i][k];
            sum[k] = 0;
        }
    TERMS:
        for (int k = 0; k < n; k++) {
        COLUMNS:
            for (int j = 0; j < N; j++) {
                sum[j] += row[k] * b[k][j];
            }
        }
    STORE:
        for (int j = 0; j < n; j++) {
            c[i][j] = sum[j];
        }
    }
}
