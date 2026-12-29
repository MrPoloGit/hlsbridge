// SPDX-License-Identifier: MIT
#include "blend.h"

static void unpack(hls::stream<packet>& in, pixels& data, int n) {
  LOAD: for(int i=0;i<n;i++)
        #pragma HLS pipeline
        data.write(pixel(in.read().data.range(11, 0)));
}

static void weigh(pixels &data, const int* weights, short table[N], int gain,
                  hls::stream<level, 4>& result) {
#pragma HLS INLINE off
    int copy[N], history[4];
#pragma HLS ARRAY_PARTITION variable=copy cyclic factor=2
#pragma HLS array_partition variable = history complete
#pragma HLS RESOURCE variable=copy core=RAM_2P_BRAM
    for (int i = 0; i < N; ++i) copy[i] = weights[i];
    CLEAR:
    for (int k = 0; k < 4; k++) history[k] = 0;
    WEIGH: for (int i = 0; i < N; i++) { // one pixel at a time
        #pragma HLS PIPELINE II = 2 rewind
        #pragma HLS LOOP_TRIPCOUNT min = N/2 \
            max = N*(1 + 0)
        pixel p;
        data >> p;
        for (int k = 3; k > 0; k--) { history[k] = history[k - 1]; }
        history[0] = p;
        int sum = 0;
        for (int k = 0; k < 4; k++) sum += history[k] * copy[(i + k) % N];
        table[i] = short(sum >> 6);
        result << level(sum * gain / 64.0 + 0.3);
    }
}

static void pack(hls::stream<level>& result, hls::stream<packet>& out) {
    int i = 0;
    while(i < N) {
#pragma HLS PIPELINE II=1
#pragma HLS DEPENDENCE variable=i inter false
        packet p;
        level v;
        result.read(v);
        p.data = ap_uint<16>(ap_int<16>(v.to_int()));
        p.keep = p.strb = 3;
        p.last = i == N - 1;
        out.write(p);
        i++;
    }
}

void blend(hls::stream<packet> &in, const int *weights, short table[N], int gain,
           hls::stream<packet, 8> &out) {
#pragma HLS INTERFACE axis port=in
#pragma HLS INTERFACE mode=axis port=out
#pragma HLS INTERFACE m_axi port=weights offset=slave bundle=mem depth=N latency=20
#pragma HLS INTERFACE m_axi port=table bundle=mem depth=N
#pragma HLS INTERFACE s_axilite port=gain
#pragma HLS DATAFLOW
    const int n = N;
    pixels data("data");
    hls::stream<level, 4> result("result");
#pragma HLS STREAM variable=data depth=3
    unpack(in, data, n);
    weigh(data, weights, table, gain, result);
    pack(result, out);
}

int measure(const short table[N], stats &result) {
    int total = 0;
    result.sum = 0;
    result.peak = 0;
SUM:
    for (int i = 0; i < N; i++) {
        total += table[i];
        if (table[i] > int(result.peak)) result.peak = table[i];
    }
    result.sum = total;
    return total / N;
}
