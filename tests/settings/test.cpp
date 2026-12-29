// SPDX-License-Identifier: MIT
#include "design.h"
#include <cstdio>
int main() {
    int a[16], b[16];
    for (int i = 0; i < 16; i++) a[i] = i * i - 9;
    std::printf("%d", work(a, b));
    for (int x : b) std::printf(" %d", x);
    std::printf("\n");
}
