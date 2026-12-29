// SPDX-License-Identifier: MIT
#include "design.h"

void matmul(const short a[N][N], const short b[N][N], int c[N][N], int n) {
    short row[N];
#pragma HLS ARRAY_PARTITION variable=row type=cyclic factor=2 dim=1
    int sum[N];
#pragma HLS ARRAY_PARTITION variable=sum type=complete dim=1
ROWS:
    for (int i = 0; i < n; i++) {
#pragma HLS LOOP_TRIPCOUNT min=1 max=8
    LOAD:
        for (int k = 0; k < n; k++) {
#pragma HLS PIPELINE II=1
            row[k] = a[i][k];
            sum[k] = 0;
        }
    TERMS:
        for (int k = 0; k < n; k++) {
#pragma HLS PIPELINE II=1
#pragma HLS DEPENDENCE variable=sum type=inter dependent=false
        COLUMNS:
            for (int j = 0; j < N; j++) {
#pragma HLS UNROLL
                sum[j] += row[k] * b[k][j];
            }
        }
    STORE:
        for (int j = 0; j < n; j++) {
#pragma HLS PIPELINE II=2
            c[i][j] = sum[j];
        }
    }
}
