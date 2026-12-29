// SPDX-License-Identifier: MIT
#pragma once
#include <hls/ap_int.hpp>
#include <hls/streaming.hpp>

#define COUNT 32
typedef hls::ap_uint<8> word;
typedef hls::ap_int<20> total;
typedef hls::FIFO<word> words;
typedef hls::FIFO<total> totals;

void stages(words& in, totals& out, int gain);
