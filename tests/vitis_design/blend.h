// SPDX-License-Identifier: MIT
// A small Vitis HLS design written in a mixed style on purpose.
#include <ap_axi_sdata.h>
#include <ap_fixed.h>
#include <ap_int.h>
#include <hls_stream.h>

#define N 32

typedef ap_uint<12> pixel;
typedef ap_fixed<18, 14, AP_RND, AP_SAT> level;
typedef hls::stream<pixel> pixels;
typedef ap_axiu<16, 1, 1, 1> packet;

struct stats {
    int sum;
    pixel peak;
};

void blend(hls::stream<packet> &in, const int* weights, short table[N], int gain,
           hls::stream<packet, 8>& out);
int measure(const short table[N], stats& result);
