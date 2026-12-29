// SPDX-License-Identifier: MIT
#include "design.h"

#pragma hls_design inline
static level weigh(level x, share part) {
    return level(x * part);
}

#pragma hls_design top
output mix(level a, level b, share part) {
    const share rest = share(1) - part;
    const level sum = weigh(a, part) + weigh(b, rest);
    return output(sum * 2);
}
