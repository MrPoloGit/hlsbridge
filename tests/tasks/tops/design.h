// SPDX-License-Identifier: MIT
// Top functions that start themselves, and ap_float.
#pragma once
#define N 12  // also a name in hlsbridge's headers
#include <ap_float.h>
#include <hls_directio.h>
#include <hls_stream.h>
#include <hls_top.h>

typedef ap_float<16, 5> small;

HLS_TOP_TASK(add, hls::ap_hs<int>& in, hls::ap_ack<int>& out, int& by);
HLS_TOP_AUTORESTART(scale, hls::stream<int>& in, hls::stream<int>& out, int& by);
HLS_TOP_AUTORESTART(rounds, hls::stream<int>& in, hls::stream<int>& out);
void third(const float in[N], float out[N]);
