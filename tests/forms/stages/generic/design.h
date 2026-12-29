// SPDX-License-Identifier: MIT
#pragma once
#include "hls_types.h"

#define COUNT 32
typedef ap_uint<8> word;
typedef ap_int<20> total;
typedef channel<word> words;
typedef channel<total> totals;

void stages(words& in, totals& out, int gain);
