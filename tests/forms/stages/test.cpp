// SPDX-License-Identifier: MIT
#include "design.h"

#include <cstdio>

int main() {
    words in;
    totals out;
    for (int run = 0; run < 3; run++) {
        for (int i = 0; i < COUNT; i++) {
            in.write(word((i * 91 + run * 17) & 255));
        }
        stages(in, out, 3 + run);
        for (int i = 0; i < COUNT; i++) {
            std::printf("%d ", int(out.read().to_int()));
        }
        std::printf("\n");
    }
    return 0;
}
