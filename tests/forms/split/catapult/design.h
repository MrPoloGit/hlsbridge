// SPDX-License-Identifier: MIT
#pragma once
#include <ac_channel.h>
#include <ac_int.h>

struct packet {
    ac_int<24, false> data;
    bool last;
};
struct report {
    int count;
    int low;
    int high;
    int flags;
};
typedef ac_channel<packet> packets;
typedef ac_channel<report> reports;

void split(packets& in, reports& out);
