// SPDX-License-Identifier: MIT
#include "design.h"

#include <cstdio>

int main() {
    packets in;
    reports out;
    for (int run = 0; run < 4; run++) {
        for (int i = 0; i <= run * 5; i++) {
            packet p;
            p.data = (i * 2654435 + run * 77) & 0xffffff;
            p.last = i == run * 5;
            in.write(p);
        }
        split(in, out);
        const report r = out.read();
        std::printf("%d %d %d %d\n", r.count, r.low, r.high, r.flags);
    }
    return 0;
}
