// SPDX-License-Identifier: MIT
// AXI4 masters for Catapult (src/include/hls_axi.h), with the memory that their C test puts behind
// them: it stops the program at a burst across 4 KB or a wrong last beat. test_convert.py runs
// this.
#include <ac_channel.h>
#include <ac_int.h>

#include <cstdio>

#include "hls_axi.h"

typedef ac_int<128, false> word;

constexpr int SIZE = 2048;
alignas(4096) static word from[SIZE], to[SIZE];

struct ports {
    ac_channel<hls_axi_address> ar, aw;
    ac_channel<word> r;
    ac_channel<hls_axi_write<word>> w;
    ac_channel<hls_axi_response> b;
    bool empty() { return ar.size() + aw.size() + r.size() + w.size() + b.size() == 0; }
};

static int copy(int first, int n) {
    for (word& x : to) {
        x = 0;
    }
    ports p;
    const hls_reader<word> in(p.ar, p.r, reinterpret_cast<uint64_t>(from));
    const hls_writer<word> out(p.aw, p.w, p.b, reinterpret_cast<uint64_t>(to));
    hls_read_burst<word> reads(p.ar, p.r, in + first, n);
    hls_write_burst<word> writes(p.aw, p.w, p.b, out + first, n);
    for (int i = 0; i < n; i++) {
        writes.write(out + (first + i), reads.read(in + (first + i)));
    }
    reads.finish();
    writes.finish();
    int bad = p.empty() ? 0 : 1;
    for (int i = 0; i < SIZE; i++) {
        bad += to[i] != (i >= first && i < first + n ? from[i] : word(0));
    }
    return bad;
}

static int single() {
    ports p;
    hls_memory<word> m(p.ar, p.r, p.aw, p.w, p.b, reinterpret_cast<uint64_t>(to));
    to[3] = 5;
    to[4] = 9;
    m[3] += 2;
    m[5] = m[4];
    *(m + 6) = word(11);
    int bad = to[3] != 7 || to[5] != 9 || to[6] != 11 || m.read(3) != 7 || m.read(m + 5) != 9;
    word buffer[70];
    hls_axi_load(buffer, m + 100, sizeof(buffer));
    hls_axi_save(m + 900, buffer, sizeof(buffer));
    for (int i = 0; i < 70; i++) {
        bad += to[900 + i] != to[100 + i];
    }
    m += 4;
    bad += m.read(0) != 9;
    return bad;
}

int main() {
    for (int i = 0; i < SIZE; i++) {
        from[i] = i * 7 + 1;
    }
    int bad = 0;
    for (int first : {0, 1, 200, 255, 256, 300}) {
        for (int n : {0, 1, 63, 64, 65, 257, 1000}) {
            bad += copy(first, n);
        }
    }
    bad += single();
    std::printf("%d wrong\n", bad);
    return bad != 0;
}
