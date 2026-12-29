// SPDX-License-Identifier: MIT
#include <chrono>
#include <cstdio>
#include <thread>

#include "design.h"

static const int ORDER[BLOCKS] = {2, 0, 1, 1, 2};

static void give(hls::m_axi_buf<int, hls::ap_none<size_t> >* parts, const size_t* places) {
    for (int b = 0; b < BLOCKS; b++) {
        std::this_thread::sleep_for(std::chrono::milliseconds(30));
        parts->write_offset(places[ORDER[b]]);
    }
}

int main() {
    hls::m_axi_buf<int, hls::ap_none<size_t> > parts;
    hls::stream<int> out;
    static int data[PARTS][LENGTH];
    size_t places[PARTS];
    for (int p = 0; p < PARTS; p++) {
        for (int i = 0; i < LENGTH; i++) {
            data[p][i] = 1000 * p + i;
        }
        places[p] = parts.allocate(data[p], LENGTH);
    }
    reader kernel;
    kernel.launch(1, parts, out);
    std::thread giver(give, &parts, places);
    for (int b = 0; b < BLOCKS; b++) {
        int sum = 0, first = 0;
        for (int i = 0; i < LENGTH; i++) {
            const int v = out.read();
            first = i == 0 ? v : first;
            sum += v;
        }
        printf("%d %d\n", first, sum);
    }
    giver.join();
    kernel.wait_for_done();
    return 0;
}
