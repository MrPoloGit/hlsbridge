// SPDX-License-Identifier: MIT
#pragma once
#include <hls/ap_int.hpp>
#include <hls/streaming.hpp>

struct packet {
    hls::ap_uint<24> data;
    bool last;
};
struct report {
    int count;
    int low;
    int high;
    int flags;
};
typedef hls::FIFO<packet> packets;
typedef hls::FIFO<report> reports;

void split(packets& in, reports& out);
