// SPDX-License-Identifier: MIT
#include "design.h"

static void load(const int in[N], hls::stream<int>& out) {
    for (int i = 0; i < N; i++) {
#pragma HLS PIPELINE II = 1
        out.write(in[i]);
    }
}
static void store(hls::stream<int>& in, int out[N]) {
    for (int i = 0; i < N; i++) {
#pragma HLS PIPELINE II = 1
        out[i] = in.read();
    }
}
static void add_up(hls::stream<int>& in, int* sum) {
    int total = 0;
    for (int i = 0; i < N; i++) {
#pragma HLS PIPELINE II = 1
        total += in.read();
    }
    *sum = total;
}
void square(hls::stream<int>& in, hls::stream<int>& out) {
#pragma HLS PIPELINE II = 1
    const int x = in.read();
    out.write(x * x + 1);
}

// Tasks in an array, between channels that keep the order.
void spread(const int in[N], int out[N]) {
#pragma HLS INTERFACE m_axi port = in bundle = in depth = 32
#pragma HLS INTERFACE m_axi port = out bundle = out depth = 32
#pragma HLS DATAFLOW
    hls_thread_local hls::split::round_robin<int, WORKERS> to;
    hls_thread_local hls::merge::round_robin<int, WORKERS> from;
    hls_thread_local hls::task work[WORKERS];
    load(in, to.in);
    for (int i = 0; i < WORKERS; i++) {
#pragma HLS UNROLL
        work[i](square, to.out[i], from.in[i]);
    }
    store(from.out, out);
}

// The order is open here, the sum is not.
template <int ADD>
void plus(hls::stream<int>& in, hls::stream<int>& out) {
    out.write(in.read() + ADD);
}
void any_order(const int in[N], int* sum) {
#pragma HLS INTERFACE m_axi port = in depth = 32
#pragma HLS INTERFACE s_axilite port = sum
#pragma HLS DATAFLOW
    HLS_TASK_SPLIT::load_balance<int, 2> to;
    HLS_TASK_MERGE::load_balance<int, 2, 4> from;
    load(in, to.in);
    HLS_TASK first(plus<3>, to.out[0], from.in[0]);
    HLS_TASK second(plus<3>, to.out[1], from.in[1]);
    add_up(from.out, sum);
}

// Nothing but tasks: the block never ends.
void sort(hls::stream<int>& in, hls::stream<int>& even, hls::stream<int>& odd) {
    const int x = in.read();
    if (x % 2 == 0) {
        even.write(x);
    } else {
        odd.write(x);
    }
}
void sorted(hls::stream<int>& in, hls::stream<int>& even, hls::stream<int>& odd) {
#pragma HLS INTERFACE ap_ctrl_none port = return
    hls_thread_local hls::stream<int, 4> evens;  // to the second task
    hls_thread_local hls::task first(sort, in, evens, odd);
    hls_thread_local hls::task second(square, evens, even);
}

static void fill(const int in[N], hls::stream_of_blocks<block>& out) {
    for (int b = 0; b < N / BLOCK; b++) {
        hls::write_lock<block> to(out);
        for (int i = 0; i < BLOCK; i++) {
#pragma HLS PIPELINE II = 1
            to[BLOCK - 1 - i] = in[b * BLOCK + i];
        }
    }
}
static void empty_out(hls::stream_of_blocks<block>& in, int out[N]) {
    for (int b = 0; b < N / BLOCK; b++) {
        hls::read_lock<block> from(in);
        for (int i = 0; i < BLOCK; i++) {
#pragma HLS PIPELINE II = 1
            out[b * BLOCK + i] = from[i];
        }
    }
}
void reversed(const int in[N], int out[N]) {
#pragma HLS INTERFACE m_axi port = in bundle = in depth = 32
#pragma HLS INTERFACE m_axi port = out bundle = out depth = 32
#pragma HLS DATAFLOW
    hls::stream_of_blocks<block, 3> blocks;
    fill(in, blocks);
    empty_out(blocks, out);
}

// Two requests at a time; the last block comes first.
void bursts(hls::burst_maxi<int> from, hls::burst_maxi<int> to, int blocks) {
#pragma HLS INTERFACE m_axi port = from bundle = from depth = 32
#pragma HLS INTERFACE m_axi port = to bundle = to depth = 32
    for (int b = 0; b < blocks; b += 2) {
        from.read_request((blocks - 1 - b) * BLOCK, BLOCK);
        from.read_request((blocks - 2 - b) * BLOCK, BLOCK);
        to.write_request(b * BLOCK, 2 * BLOCK);
        for (int i = 0; i < 2 * BLOCK; i++) {
#pragma HLS PIPELINE II = 1
            to.write(from.read() + i);
        }
        to.write_response();
    }
}
