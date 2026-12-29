// SPDX-License-Identifier: MIT
#include <cstdio>

#include "design.h"

int main() {
    ints in1, out1, in2, out2;
    for (int i = 0; i < 2 * VALUES; i++) {
        in1.write(i);
        in2.write(100 - i);
    }
    totals(in1, out1, in2, out2);
    for (int i = 0; i < 2 * VALUES; i++) {
        const int a = out1.read();
        printf("%d %d\n", a, out2.read());
    }
    return 0;
}
