// SPDX-License-Identifier: MIT
#include <sycl/ext/intel/fpga_extensions.hpp>
#include <sycl/sycl.hpp>
#include <sycl/ext/intel/ac_types/ac_fixed.hpp>
#include <cstdio>

using Level = ac_fixed<12, 5, true, AC_RND, AC_SAT>;
using Share = ac_fixed<9, 1, false>;
using Output = ac_fixed<10, 4, true, AC_TRN, AC_SAT>;

static Level Weigh(Level x, Share part) {
    return Level(x * part);
}

struct Mix {
    Level a;
    Level b;
    Share part;
    Output* mixed;
    void operator()() const {
        const Share rest = Share(1) - part;
        const Level sum = Weigh(a, part) + Weigh(b, rest);
        *mixed = Output(sum * 2);
    }
};

int main() {
    sycl::queue q{sycl::ext::intel::fpga_emulator_selector_v};
    Output* mixed = sycl::malloc_shared<Output>(1, q);
    for (int i = -12; i <= 12; i++) {
        const Level a = Level(i * 0.734375);
        const Level b = Level(3.25 - i * 0.40625);
        q.single_task<class IdMix>(Mix{a, b, Share(0.3), mixed}).wait();
        std::printf("%.6f ", mixed->to_double());
    }
    std::printf("\n");
    sycl::free(mixed, q);
    return 0;
}
