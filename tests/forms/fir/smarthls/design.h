// SPDX-License-Identifier: MIT
#pragma once
#include <hls/ap_int.hpp>

#define TAPS 8
typedef hls::ap_int<12> sample;
typedef hls::ap_int<28> result;

result fir(sample x);
