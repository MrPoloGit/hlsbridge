// SPDX-License-Identifier: MIT
#include <sycl/ext/intel/fpga_extensions.hpp>
#include <sycl/sycl.hpp>
#include <sycl/ext/intel/ac_types/ac_int.hpp>
#include <cstdio>

struct Packet {
    ac_int<24, false> data;
    bool last;
};
struct Report {
    int count;
    int low;
    int high;
    int flags;
};

class IdPackets;
class IdReports;
using PacketPipe = sycl::ext::intel::pipe<IdPackets, Packet, 32>;
using ReportPipe = sycl::ext::intel::pipe<IdReports, Report, 4>;

static int Bits(int x) {
    int n = 0;
#pragma unroll
    for (int i = 0; i < 16; i++) {
        n += (x >> i) & 1;
    }
    return n;
}

struct Split {
    void operator()() const {
        Report r = {0, 0, 0, 0};
        bool last = false;
        [[intel::initiation_interval(1)]]
        while (!last) {
            const Packet p = PacketPipe::read();
            const ac_int<10, false> low = p.data.slc<10>(0);
            const ac_int<14, false> high = p.data.slc<14>(10);
            r.low += low.to_int();
            r.high ^= high.to_int();
            r.flags += Bits(high.to_int());
            r.count++;
            last = p.last;
        }
        ReportPipe::write(r);
    }
};

int main() {
    sycl::queue q{sycl::ext::intel::fpga_emulator_selector_v};
    Report* report = sycl::malloc_shared<Report>(1, q);
    for (int run = 0; run < 4; run++) {
        q.single_task<class IdSend>([=] {
            for (int i = 0; i <= run * 5; i++) {
                Packet p;
                p.data = (i * 2654435 + run * 77) & 0xffffff;
                p.last = i == run * 5;
                PacketPipe::write(p);
            }
        });
        q.single_task<class IdSplit>(Split{});
        q.single_task<class IdTake>([=] { *report = ReportPipe::read(); });
        q.wait();
        std::printf("%d %d %d %d\n", report->count, report->low, report->high, report->flags);
    }
    sycl::free(report, q);
    return 0;
}
