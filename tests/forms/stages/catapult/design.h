// SPDX-License-Identifier: MIT
#pragma once
#include <ac_channel.h>
#include <ac_int.h>

#define COUNT 32
typedef ac_int<8, false> word;
typedef ac_int<20, true> total;
typedef ac_channel<word> words;
typedef ac_channel<total> totals;

void stages(words& in, totals& out, int gain);
