// SPDX-License-Identifier: MIT
#include "design.h"

static level weigh(level x, share part) {
#pragma HLS function inline
    return level(x * part);
}

output mix(level a, level b, share part) {
#pragma HLS function top
    const share rest = share(1) - part;
    const level sum = weigh(a, part) + weigh(b, rest);
    return output(sum * 2);
}
