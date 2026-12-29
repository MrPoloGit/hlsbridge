// SPDX-License-Identifier: MIT
#include "design.h"

#include <cstdio>

int main() {
    for (int i = -12; i <= 12; i++) {
        const level a = level(i * 0.734375);
        const level b = level(3.25 - i * 0.40625);
        std::printf("%.6f ", mix(a, b, share(0.3)).to_double());
    }
    std::printf("\n");
    return 0;
}
