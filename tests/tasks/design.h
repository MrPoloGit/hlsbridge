// SPDX-License-Identifier: MIT
// What only Vitis has: tasks, split and merge channels, streams of blocks, bursts by hand.
#pragma once
#include <ap_int.h>
#include <hls_burst_maxi.h>
#include <hls_np_channel.h>
#include <hls_stream.h>
#include <hls_streamofblocks.h>
#include <hls_task.h>

constexpr int N = 32;
constexpr int WORKERS = 4;
constexpr int BLOCK = 8;
typedef int block[BLOCK];

void spread(const int in[N], int out[N]);
void any_order(const int in[N], int* sum);
void sorted(hls::stream<int>& in, hls::stream<int>& even, hls::stream<int>& odd);
void reversed(const int in[N], int out[N]);
void bursts(hls::burst_maxi<int> from, hls::burst_maxi<int> to, int blocks);
