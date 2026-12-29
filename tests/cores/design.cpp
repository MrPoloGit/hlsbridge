// SPDX-License-Identifier: MIT
#include "design.h"

struct filter_settings : hls::ip_fir::params_t {
    static const unsigned input_length = SAMPLES;
    static const unsigned output_length = SAMPLES;
    static const unsigned output_width = 34;
    static const unsigned num_coeffs = COEFFICIENTS;
    static const unsigned coeff_sets = 2;
    static constexpr double coeff_vec[COEFFICIENTS * 2] = {3, -1, 4, 1, -5, 9, 2, -6, 5, 3};
};
struct raise_settings : hls::ip_fir::params_t {
    static const unsigned input_length = SAMPLES;
    static const unsigned output_length = SAMPLES * UP;
    static const unsigned output_width = 34;
    static const unsigned num_coeffs = COEFFICIENTS;
    static const unsigned filter_type = hls::ip_fir::interpolation;
    static const unsigned interp_rate = UP;
    static constexpr double coeff_vec[COEFFICIENTS] = {3, -1, 4, 1, -5};
};
struct lower_settings : hls::ip_fir::params_t {
    static const unsigned input_length = SAMPLES;
    static const unsigned output_length = SAMPLES / DOWN;
    static const unsigned output_width = 34;
    static const unsigned num_coeffs = COEFFICIENTS;
    static const unsigned filter_type = hls::ip_fir::decimation;
    static const unsigned decim_rate = DOWN;
    static constexpr double coeff_vec[COEFFICIENTS] = {3, -1, 4, 1, -5};
};

void filter(sample in[SAMPLES], result out[SAMPLES], choice* set) {
#pragma HLS INTERFACE ap_fifo port = in
#pragma HLS INTERFACE ap_fifo port = out
#pragma HLS INTERFACE ap_fifo port = set
#pragma HLS DATAFLOW
    static hls::FIR<filter_settings> core;
    core.run(in, out, set);
}

void raise_rate(sample in[SAMPLES], result out[SAMPLES * UP]) {
#pragma HLS DATAFLOW
    static hls::FIR<raise_settings> core;
    core.run(in, out);
}

void lower_rate(hls::stream<sample>& in, hls::stream<result>& out) {
#pragma HLS INTERFACE ap_fifo port = in
#pragma HLS INTERFACE ap_fifo port = out
#pragma HLS DATAFLOW
    static hls::FIR<lower_settings> core;
    core.run(in, out);
}

struct scaled_settings : hls::ip_fft::params_t {
    static const unsigned max_nfft = LOG_POINTS;
    static const unsigned ordering_opt = hls::ip_fft::natural_order;
    static const unsigned rounding_opt = hls::ip_fft::convergent_rounding;
};
struct unscaled_settings : hls::ip_fft::params_t {
    static const unsigned max_nfft = LOG_POINTS;
    static const unsigned output_width = 23;
    static const unsigned scaling_opt = hls::ip_fft::unscaled;
};
struct float_settings : hls::ip_fft::params_t {
    static const unsigned max_nfft = LOG_POINTS;
    static const unsigned input_width = 32;
    static const unsigned output_width = 32;
    static const unsigned phase_factor_width = 24;
    static const unsigned ordering_opt = hls::ip_fft::natural_order;
};

void transform_scaled(point in[POINTS], point out[POINTS], bool forward, bool* overflow) {
#pragma HLS DATAFLOW
    hls::fft<scaled_settings>(in, out, forward, 0x2A, -1, overflow);
}

void transform_unscaled(point in[POINTS], wide_point out[POINTS]) {
#pragma HLS DATAFLOW
    hls::fft<unscaled_settings>(in, out, true);
}

void transform_float(hls::stream<float_point>& in, hls::stream<float_point>& out, bool forward) {
#pragma HLS INTERFACE axis port = in
#pragma HLS INTERFACE axis port = out
#pragma HLS DATAFLOW
    hls::fft<float_settings>(in, out, forward);
}

// Each stage gets the samples one call later than the stage before it.
void systolic(long coefficients[TAPS], long in[SAMPLES], long out[SAMPLES]) {
    using namespace hls::dsp48e2;
    cascade<REG_A1 | REG_B1 | REG_M | REG_P> first;
    cascade<REG_A1 | REG_B1 | REG_B2 | REG_M | REG_P> others[TAPS - 1];
#pragma HLS ARRAY_PARTITION variable = others complete dim = 1
FILTER:
    for (int i = 0; i < SAMPLES; i++) {
#pragma HLS PIPELINE II = 1
        R_t r = first.mul_add(coefficients[0], in[i], 0);
        for (int j = 1; j < TAPS; j++) {
#pragma HLS UNROLL
            r = others[j - 1].mul_add(coefficients[j], r.bcout, r.pcout);
        }
        const C_t less = add_mul_sub<REG_P>(1, 2, 3, r.pcout);  // (1 + 2) * 3 - r
        out[i] = -long(less);
    }
}
