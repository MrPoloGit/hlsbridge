// SPDX-License-Identifier: MIT
#pragma once
#include "hls_types.h"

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
typedef channel<packet> packets;
typedef channel<report> reports;

void split(packets& in, reports& out);
