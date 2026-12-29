// SPDX-License-Identifier: MIT
#include "design.h"

#include <cstdio>

int main() {
    for (int i = 0; i < 40; i++) {
        const sample x = sample((i * 37) % 101 - 50);
        std::printf("%d ", int(fir(x).to_int()));
    }
    std::printf("\n");
    return 0;
}
