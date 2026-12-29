// SPDX-License-Identifier: MIT
#include "design.h"

#pragma hls_design top
void matmul(const short a[N][N], const short b[N][N], int c[N][N], int n) {
    short row[N];
    int sum[N];
ROWS:
    for (int i = 0; i < n; i++) {
#pragma hls_pipeline_init_interval 1
    LOAD:
        for (int k = 0; k < n; k++) {
            row[k] = a[i][k];
            sum[k] = 0;
        }
#pragma hls_pipeline_init_interval 1
    TERMS:
        for (int k = 0; k < n; k++) {
#pragma hls_unroll yes
        COLUMNS:
            for (int j = 0; j < N; j++) {
                sum[j] += row[k] * b[k][j];
            }
        }
#pragma hls_pipeline_init_interval 2
    STORE:
        for (int j = 0; j < n; j++) {
            c[i][j] = sum[j];
        }
    }
}
