// SPDX-License-Identifier: MIT
#pragma once
#include <hls_stream.h>
#include <hls_task.h>

constexpr int VALUES = 8;

typedef hls::stream<int> ints;
void totals(ints& in1, ints& out1, ints& in2, ints& out2);
