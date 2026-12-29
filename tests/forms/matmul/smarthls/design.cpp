// SPDX-License-Identifier: MIT
#include "design.h"

void matmul(const short a[N][N], const short b[N][N], int c[N][N], int n) {
#pragma HLS function top
#pragma HLS memory partition variable(row) type(cyclic) factor(2) dim(1)
    short row[N];
#pragma HLS memory partition variable(sum) type(complete) dim(1)
    int sum[N];
#pragma HLS loop bounds lower(1) upper(8)
ROWS:
    for (int i = 0; i < n; i++) {
#pragma HLS loop pipeline II(1)
    LOAD:
        for (int k = 0; k < n; k++) {
            row[k] = a[i][k];
            sum[k] = 0;
        }
#pragma HLS loop pipeline II(1)
#pragma HLS loop dependence variable(sum) type(inter) dependent(false)
    TERMS:
        for (int k = 0; k < n; k++) {
#pragma HLS loop unroll
        COLUMNS:
            for (int j = 0; j < N; j++) {
                sum[j] += row[k] * b[k][j];
            }
        }
#pragma HLS loop pipeline II(2)
    STORE:
        for (int j = 0; j < n; j++) {
            c[i][j] = sum[j];
        }
    }
}
