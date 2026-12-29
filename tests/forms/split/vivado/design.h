// SPDX-License-Identifier: MIT
#pragma once
#include <ap_int.h>
#include <hls_stream.h>

struct packet {
    ap_uint<24> data;
    bool last;
};
struct report {
    int count;
    int low;
    int high;
    int flags;
};
typedef hls::stream<packet> packets;
typedef hls::stream<report> reports;

void split(packets& in, reports& out);
