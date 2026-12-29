// SPDX-License-Identifier: MIT
// hls_ip_fir.h: several channels, rates that are fractions, and the ways to round. The checksums
// in test_cores.py come from the bit-accurate model of AMD's FIR Compiler with the same input.
#include <cstdio>

#include "hls_ip_fir.h"

using namespace hls::ip_fir;
template <int KIND, int UP, int DOWN, int CHANNELS, int LENGTH, int MODE = full_precision>
struct config : params_t {
    static const unsigned input_width = 16;
    static const unsigned coeff_width = 8;
    static const unsigned coeff_fractional_bits = MODE != full_precision ? 6 : 0;
    static const unsigned num_coeffs = 12;
    static const unsigned total_num_coeff = 12;
    static const unsigned output_width = MODE != full_precision ? 24 : 32;
    static const unsigned input_length = LENGTH;
    static const unsigned output_length = LENGTH * UP / DOWN;
    static const unsigned num_channels = CHANNELS;
    static const unsigned filter_type = KIND;
    static const unsigned rate_change = UP > 1 && DOWN > 1 ? fixed_fractional : integer;
    static const unsigned interp_rate = UP;
    static const unsigned decim_rate = DOWN;
    static const unsigned zero_pack_factor = KIND == interpolated ? 2 : 1;
    static const unsigned output_rounding_mode = MODE;
    static const double coeff_vec[12];
};
template <int K, int U, int D, int C, int L, int M>
const double config<K, U, D, C, L, M>::coeff_vec[12] = {M ? 6 / 64. : 6,   0,
                                                        M ? -4 / 64. : -4, M ? -3 / 64. : -3,
                                                        M ? 5 / 64. : 5,   M ? 6 / 64. : 6,
                                                        M ? -6 / 64. : -6, M ? -13 / 64. : -13,
                                                        M ? 7 / 64. : 7,   M ? 44 / 64. : 44,
                                                        M ? 64 / 64. : 64, M ? 44 / 64. : 44};

template <class CONFIG>
void go(const char* name) {
    static constexpr int width = (CONFIG::output_width + 7) / 8 * 8;
    typedef ap_fixed<width, width> result;
    static ap_fixed<16, 16> in[CONFIG::input_length];
    static result out[CONFIG::output_length];
    static hls::FIR<CONFIG> filter;
    unsigned s = 7, sum = 0;
    for (int round = 0; round < 2; round++) {
        for (auto& v : in) {
            s = s * 1103515245u + 12345;
            v = int(s >> 16) % 20001 - 10000;
        }
        filter.run(in, out);
        for (const auto& v : out) {
            sum = sum * 31 + unsigned(v.to_int());
        }
    }
    std::printf("%s %u\n", name, sum);
}

int main() {
    go<config<single_rate, 1, 1, 1, 24> >("one");
    go<config<single_rate, 1, 1, 3, 24> >("three");
    go<config<interpolation, 2, 1, 2, 24> >("up2x2");
    go<config<decimation, 1, 3, 2, 24> >("down3x2");
    go<config<interpolated, 1, 1, 2, 24> >("zeropack");
    go<config<interpolation, 5, 3, 1, 24> >("up5d3");
    go<config<decimation, 2, 3, 1, 24> >("up2d3");
    go<config<decimation, 3, 4, 2, 24> >("up3d4x2");
    go<config<single_rate, 1, 1, 1, 240, symmetric_rounding_to_zero> >("zero");
    go<config<single_rate, 1, 1, 1, 240, symmetric_rounding_to_infinity> >("inf");
    go<config<single_rate, 1, 1, 1, 240, convergent_rounding_to_even> >("even");
    go<config<single_rate, 1, 1, 1, 240, convergent_rounding_to_odd> >("odd");
    go<config<single_rate, 1, 1, 1, 240, non_symmetric_rounding_down> >("down");
    go<config<single_rate, 1, 1, 1, 240, non_symmetric_rounding_up> >("up");
}
