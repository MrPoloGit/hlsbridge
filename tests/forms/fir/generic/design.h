// SPDX-License-Identifier: MIT
#pragma once
#include "hls_types.h"

#define TAPS 8
typedef ap_int<12> sample;
typedef ap_int<28> result;

result fir(sample x);
