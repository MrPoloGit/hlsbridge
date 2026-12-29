// SPDX-License-Identifier: MIT
// hls_ip_fft.h on its own: prints a checksum of the results for each architecture, scaling and
// rounding. test_cores.py has what the bit-accurate model of AMD's FFT core gives.
#include <cstdio>
#include <cstring>

#include "hls_ip_fft.h"

namespace fft = hls::ip_fft;

template <int LOG, int WIDTH, int OUT, unsigned FACTOR, unsigned ARCH, unsigned SCALING,
          unsigned ROUNDING>
struct settings : fft::params_t {
    static const unsigned max_nfft = LOG;
    static const unsigned input_width = WIDTH;
    static const unsigned output_width = OUT;
    static const unsigned phase_factor_width = FACTOR;
    static const unsigned arch_opt = ARCH;
    static const unsigned scaling_opt = SCALING;
    static const unsigned rounding_opt = ROUNDING;
    static const unsigned ordering_opt = fft::natural_order;
};

template <int LOG, unsigned SAMPLES, bool INVERSE>
struct native : fft::ssr_params_t {
    static const unsigned max_nfft = LOG;
    static const unsigned super_sample_rate = SAMPLES;
    static const bool use_native_float = true;
    static const bool systolicfft_inv = INVERSE;
};

struct checksum {
    unsigned state = 2166136261U;
    void add(unsigned v) {
        for (int i = 0; i < 4; i++) {
            state = (state ^ ((v >> (8 * i)) & 255U)) * 16777619U;
        }
    }
    void add(float v) {
        unsigned bits;
        std::memcpy(&bits, &v, 4);
        add(bits);
    }
    template <class T>
    void add(const T& v) {
        add(unsigned((long long)(hls_ip::to_bits(v))));
    }
};

// Whole numbers of 12 bits.
static int number(unsigned& state) {
    state = state * 1664525U + 1013904223U;
    return int(state >> 20) - 2048;
}
static void set(float& to, int v) { to = float(v) / 2048.0F; }
template <class T>
void set(T& to, int v) {
    to = hls_ip::from_bits<T>(ap_int<16>(v * 5));
}

template <class CONFIG, class IN, class OUT>
void run(const char* name, int schedule) {
    constexpr int points = 1 << CONFIG::max_nfft;
    static std::complex<IN> in[points];
    static std::complex<OUT> out[points];
    checksum sum;
    unsigned state = 1;
    for (int block = 0; block < 4; block++) {
        for (int i = 0; i < points; i++) {
            IN re, im;
            set(re, number(state) >> block);
            set(im, number(state) >> block);
            in[i] = std::complex<IN>(re, im);
        }
        bool overflow = false;
        unsigned exponent = 0;
        hls::fft<CONFIG>(in, out, block % 2 == 0, schedule, -1, &overflow, &exponent);
        for (int i = 0; i < points; i++) {
            sum.add(OUT(out[i].real()));
            sum.add(OUT(out[i].imag()));
        }
        if (CONFIG::scaling_opt == fft::scaled) {
            sum.add(unsigned(overflow));
        }
        if (CONFIG::scaling_opt == fft::block_floating_point) {
            sum.add(exponent);
        }
    }
    printf("%s %u\n", name, sum.state);
}

template <unsigned ARCH, int LOG>
void all(const char* scaled, const char* even, const char* grows, const char* floats,
         const char* real, int schedule) {
    typedef ap_fixed<16, 1> number_t;
    typedef ap_fixed<16 + LOG + 1, LOG + 2> wide_t;
    run<settings<LOG, 16, 16, 16, ARCH, fft::scaled, fft::truncation>, number_t, number_t>(
        scaled, schedule);
    run<settings<LOG, 16, 16, 18, ARCH, fft::scaled, fft::convergent_rounding>, number_t, number_t>(
        even, schedule);
    run<settings<LOG, 16, 16 + LOG + 1, 16, ARCH, fft::unscaled, fft::convergent_rounding>,
        number_t, wide_t>(grows, 0);
    run<settings<LOG, 16, 16, 16, ARCH, fft::block_floating_point, fft::truncation>, number_t,
        number_t>(floats, 0);
    run<settings<LOG, 32, 32, 24, ARCH, fft::unscaled, fft::truncation>, float, float>(real, 0);
}

int main() {
    // By 2, 1, 3 and by 2, 2, 1, 1 places.
    all<fft::pipelined_streaming_io, 6>("pipelined", "pipelined-even", "pipelined-grows",
                                        "pipelined-block", "pipelined-float", 0x36);
    all<fft::pipelined_streaming_io, 7>("odd", "odd-even", "odd-grows", "odd-block", "odd-float",
                                        0x5A);
    all<fft::radix_4_burst_io, 7>("radix4", "radix4-even", "radix4-grows", "radix4-block",
                                  "radix4-float", 0x5A);
    all<fft::radix_2_burst_io, 5>("radix2", "radix2-even", "radix2-grows", "radix2-block",
                                  "radix2-float", 0x165);
    all<fft::radix_2_lite_burst_io, 5>("lite", "lite-even", "lite-grows", "lite-block",
                                       "lite-float", 0x165);
    run<native<6, 2, false>, float, float>("native2", 0);
    run<native<7, 4, true>, float, float>("native4", 0);
    run<native<7, 8, false>, float, float>("native8", 0);
}
