// SPDX-License-Identifier: MIT
#pragma once
#include <hls/ap_fixpt.hpp>

typedef hls::ap_fixpt<12, 5, AP_RND, AP_SAT> level;
typedef hls::ap_ufixpt<9, 1> share;
typedef hls::ap_fixpt<10, 4, AP_TRN, AP_SAT> output;

output mix(level a, level b, share part);
