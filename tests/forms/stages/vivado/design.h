// SPDX-License-Identifier: MIT
#pragma once
#include <ap_int.h>
#include <hls_stream.h>

#define COUNT 32
typedef ap_uint<8> word;
typedef ap_int<20> total;
typedef hls::stream<word> words;
typedef hls::stream<total> totals;

void stages(words& in, totals& out, int gain);
