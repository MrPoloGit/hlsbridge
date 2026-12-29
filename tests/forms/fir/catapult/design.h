// SPDX-License-Identifier: MIT
#pragma once
#include <ac_int.h>

#define TAPS 8
typedef ac_int<12, true> sample;
typedef ac_int<28, true> result;

result fir(sample x);
