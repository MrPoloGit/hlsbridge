// SPDX-License-Identifier: MIT
#pragma once
#include "hls_types.h"

typedef ap_fixed<12, 5, AP_RND, AP_SAT> level;
typedef ap_ufixed<9, 1> share;
typedef ap_fixed<10, 4, AP_TRN, AP_SAT> output;

output mix(level a, level b, share part);
