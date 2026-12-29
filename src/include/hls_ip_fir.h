// SPDX-License-Identifier: MIT
// hls::FIR for every tool. Vitis HLS uses AMD's FIR Compiler; the other tools get this filter, with
// AMD's parameters (UG1399) and exact sums. Parameters about speed or area are accepted and unused.
// What it cannot do does not compile: hilbert_filter, maximize_dynamic_range and chan_seq other
// than basic. AMD's own C simulation mixes up the rounding modes: it takes the numbers of these
// names for those of its model, which counts differently. Here the names decide.
#pragma once

#include "hls_types.h"
#ifdef HLS_TYPES_VITIS
#include <hls_fir.h>
#else
#include "hls_ip.h"

namespace hls {
namespace ip_fir {
enum filter_type { single_rate, interpolation, decimation, hilbert_filter, interpolated };
enum rate_change { integer, fixed_fractional };
enum rate_specification { frequency, period };
enum quantization { integer_coefficients, quantize_only, maximize_dynamic_range };
enum coeff_structure { inferred, non_symmetric, symmetric, negative_symmetric, half_band, hilbert };
enum output_rounding_mode {
    full_precision,
    truncate_lsbs,
    non_symmetric_rounding_down,
    non_symmetric_rounding_up,
    symmetric_rounding_to_zero,
    symmetric_rounding_to_infinity,
    convergent_rounding_to_even,
    convergent_rounding_to_odd
};
enum filter_arch { systolic_multiply_accumulate, transpose_multiply_accumulate };
enum optimization_goal { area, speed };
enum config_method { single, by_channel };
enum chan_seq { basic, advanced };

struct params_t {
    static const unsigned input_width = 16;
    static const unsigned input_fractional_bits = 0;
    static const unsigned output_width = 24;
    static const unsigned output_fractional_bits = 0;
    static const unsigned coeff_width = 16;
    static const unsigned coeff_fractional_bits = 0;
    static const unsigned num_coeffs = 21;
    static const unsigned coeff_sets = 1;
    static const unsigned input_length = 21;
    static const unsigned output_length = 21;
    static const unsigned num_channels = 1;
    static const unsigned total_num_coeff = 21;
    static const unsigned filter_type = single_rate;
    static const unsigned rate_change = integer;
    static const unsigned interp_rate = 1;
    static const unsigned decim_rate = 1;
    static const unsigned zero_pack_factor = 1;
    static const unsigned rate_specification = period;
    static const unsigned hardware_oversampling_rate = 1;
    static constexpr double sample_period = 1;
    static constexpr double sample_frequency = 0.001;
    static const unsigned quantization = integer_coefficients;
    static const bool best_precision = false;
    static const unsigned coeff_structure = non_symmetric;
    static const unsigned output_rounding_mode = full_precision;
    static const unsigned filter_arch = systolic_multiply_accumulate;
    static const unsigned optimization_goal = area;
    static const unsigned inter_column_pipe_length = 4;
    static const unsigned column_config = 1;
    static const unsigned config_method = single;
    static const unsigned chan_seq = basic;
    static const bool coeff_padding = false;
};
}  // namespace ip_fir

template <class CONFIG>
class FIR {
    static constexpr int kind = int(CONFIG::filter_type);
    static constexpr bool fraction = int(CONFIG::rate_change) == ip_fir::fixed_fractional;
    static constexpr int up =
        kind == ip_fir::interpolation || fraction ? int(CONFIG::interp_rate) : 1;
    static constexpr int down =
        kind == ip_fir::decimation || fraction ? int(CONFIG::decim_rate) : 1;
    static constexpr int spacing = kind == ip_fir::interpolated ? int(CONFIG::zero_pack_factor) : 1;
    static constexpr int taps = int(CONFIG::num_coeffs);
    static constexpr int held = (taps + up - 1) / up;  // coefficients that one output uses
    static constexpr int length = (held - 1) * spacing + 1;
    static constexpr int channels =
        int(CONFIG::num_channels);  // samples of all channels take turns
    static_assert(int(CONFIG::input_length) % channels == 0,
                  "input_length counts the samples of all channels");
    static constexpr int coeff_width = int(CONFIG::coeff_width);
    static_assert(kind != ip_fir::hilbert_filter, "hls_ip_fir.h has no hilbert_filter");
    static_assert(int(CONFIG::chan_seq) == ip_fir::basic,
                  "hls_ip_fir.h has only the basic chan_seq");
    static_assert(int(CONFIG::quantization) != ip_fir::maximize_dynamic_range,
                  "hls_ip_fir.h does not scale coefficients");

public:
    template <class IN, class OUT>
    void run(IN& in, OUT& out) {
        int sets[channels] = {};
        filter(in, out, sets);
    }
    // config picks the set of coefficients, for all channels or for each one.
    template <class IN, class OUT, class SET>
    void run(IN& in, OUT& out, SET& config) {
        int sets[channels];
        for (int c = 0; c < channels; c++) {
            sets[c] = c > 0 && int(CONFIG::config_method) == ip_fir::single
                          ? sets[0]
                          : int(hls_ip::source<SET>::get(config, c));
        }
        filter(in, out, sets);
    }

private:
    static constexpr int bytes(int bits) { return (bits + 7) / 8 * 8; }
    static ap_int<coeff_width + 1> coefficient(int set, int i) {
        double scale = 1;
        HLS_IP_UNROLL
        for (int b = 0; b < int(CONFIG::coeff_fractional_bits); b++) {
            scale *= 2;
        }
        const double v = CONFIG::coeff_vec[set * taps + i] * scale;
        return ap_int<coeff_width + 1>((long long)(v + (v < 0 ? -0.5 : 0.5)));
    }

    template <class T, int MODE, class NONE = void>
    struct rounded {  // drops the last bits
        typedef ap_fixed<hls_ip::shape<T>::width, hls_ip::shape<T>::whole> type;
    };
#define HLS_IP_ROUNDED(MODE, HOW)                                                     \
    template <class T, class NONE>                                                    \
    struct rounded<T, ip_fir::MODE, NONE> {                                           \
        typedef ap_fixed<hls_ip::shape<T>::width, hls_ip::shape<T>::whole, HOW> type; \
    };
    HLS_IP_ROUNDED(non_symmetric_rounding_down, AP_RND_MIN_INF)
    HLS_IP_ROUNDED(non_symmetric_rounding_up, AP_RND)
    HLS_IP_ROUNDED(symmetric_rounding_to_zero, AP_RND_ZERO)
    HLS_IP_ROUNDED(symmetric_rounding_to_infinity, AP_RND_INF)
    HLS_IP_ROUNDED(convergent_rounding_to_even, AP_RND_CONV)
#undef HLS_IP_ROUNDED

    // Halves go to the odd neighbour: the even one, which rounding down gives, plus one step.
    template <int MODE, class SHORT, class EXACT>
    static SHORT to_odd(const SHORT& down_, const EXACT& exact) {
        if (MODE != ip_fir::convergent_rounding_to_odd) {
            return down_;
        }
        typedef ap_fixed<hls_ip::shape<EXACT>::width + 2, hls_ip::shape<EXACT>::whole + 2> wide;
        const auto last = hls_ip::to_bits(down_);
        const SHORT up_ = hls_ip::from_bits<SHORT>(decltype(last)(last + 1));
        const wide below = wide(exact) - wide(down_);
        const wide above = wide(up_) - wide(exact);
        const bool odd = (last & 1) != 0;
        return below < above || (below == above && odd) ? down_ : up_;
    }

    template <class IN, class OUT>
    void filter(IN& in, OUT& out, const int (&sets)[channels]) {
        typedef typename hls_ip::source<IN>::item sample;
        typedef typename hls_ip::source<OUT>::item result;
        constexpr int width = hls_ip::shape<sample>::width;
        constexpr int point =
            width - hls_ip::shape<sample>::whole + int(CONFIG::coeff_fractional_bits);
        constexpr int all = width + 1 + coeff_width + 1 + hls_ip::bits_for(held) + 1;
        static_assert(
            width == bytes(int(CONFIG::input_width)) &&
                hls_ip::shape<result>::width == bytes(int(CONFIG::output_width)),
            "hls::FIR takes ap_fixed with input_width and output_width rounded up to whole bytes");
        static_assert(width + 1 <= line_width, "hls_ip_fir.h: samples of up to 63 bits");
        int written = 0;
        HLS_IP_PIPELINE
        for (int n = 0; n < int(CONFIG::input_length); n++) {
            HLS_IP_UNROLL
            for (int i = length * channels - 1; i > 0; i--) {
                line_[i] = line_[i - 1];
            }
            line_[0] = hls_ip::to_bits(hls_ip::source<IN>::get(in, n));
            if (n % channels < channels - 1) {
                continue;
            }
            // Of up * inputs steps, every down-th one gives an output.
            for (int k = 0; k < up * channels; k++) {
                const int phase = k / channels;
                const int channel = k % channels;
                if (turn_ < down - 1) {
                    turn_ += channel == channels - 1 ? 1 : 0;
                    continue;
                }
                turn_ = channel == channels - 1 ? 0 : turn_;
                ap_int<all> sum = 0;
                HLS_IP_UNROLL
                for (int i = 0; i < held; i++) {
                    if (i * up + phase < taps) {
                        const ap_int<width + 1> x =
                            line_[i * spacing * channels + channels - 1 - channel];
                        const ap_int<width + 1 + coeff_width + 1> term =
                            x * coefficient(sets[channel], i * up + phase);
                        sum = ap_int<all>(sum + term);
                    }
                }
                const ap_fixed<all, all - point> exact =
                    hls_ip::from_bits<ap_fixed<all, all - point> >(sum);
                const typename rounded<result, int(CONFIG::output_rounding_mode)>::type short_one =
                    exact;
                hls_ip::sink<OUT>::put(
                    out, written++,
                    result(to_odd<int(CONFIG::output_rounding_mode)>(short_one, exact)));
            }
        }
    }

    // The type of the samples is only known in run().
    static constexpr int line_width = 64;
    ap_int<line_width> line_[length * channels] = {};
    int turn_ = fraction && kind == ip_fir::interpolation ? down - 1 : 0;
};
}  // namespace hls
#endif
