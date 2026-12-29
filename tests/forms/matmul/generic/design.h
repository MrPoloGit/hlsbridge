// SPDX-License-Identifier: MIT
#pragma once
#include "hls_types.h"
#define N 8

void matmul(const short a[N][N], const short b[N][N], int c[N][N], int n);
