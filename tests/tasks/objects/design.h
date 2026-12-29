// SPDX-License-Identifier: MIT
#pragma once
#include "image.h"

constexpr int ROWS = 8, COLS = 16;
void brighter(const ap_uint<8>* in, ap_uint<8>* out, int rows, int cols, int by);
