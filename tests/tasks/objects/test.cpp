// SPDX-License-Identifier: MIT
#include <cstdio>

#include "design.h"

int main() {
    static ap_uint<8> in[ROWS * COLS], out[ROWS * COLS];
    for (int size = COLS; size > 8; size -= 5) {
        for (int i = 0; i < ROWS * COLS; i++) {
            in[i] = i * 7;
            out[i] = 0;
        }
        brighter(in, out, ROWS, size, 20);
        unsigned sum = 0;
        for (int i = 0; i < ROWS * COLS; i++) {
            sum = sum * 31 + unsigned(out[i]);
        }
        printf("%d %u %u\n", size, unsigned(out[5]), sum);
    }
    return 0;
}
