// SPDX-License-Identifier: MIT
// AMD's IP cores and DSP intrinsics, for test_cores.py.
#pragma once

#include <ap_fixed.h>
#include <ap_int.h>
#include <hls_dsp_builtins.h>
#include <hls_fft.h>
#include <hls_fir.h>
#include <hls_stream.h>

#include <complex>

constexpr int SAMPLES = 24;
constexpr int COEFFICIENTS = 5;
constexpr int UP = 3;
constexpr int DOWN = 2;
constexpr int LOG_POINTS = 6;
constexpr int POINTS = 1 << LOG_POINTS;
constexpr int TAPS = 4;

typedef ap_fixed<16, 16> sample;
typedef ap_fixed<40, 40> result;  // the output width, in whole bytes
typedef ap_uint<8> choice;
typedef std::complex<ap_fixed<16, 1>> point;
typedef std::complex<ap_fixed<24, 9>> wide_point;
typedef std::complex<float> float_point;

void filter(sample in[SAMPLES], result out[SAMPLES], choice* set);
void raise_rate(sample in[SAMPLES], result out[SAMPLES * UP]);
void lower_rate(hls::stream<sample>& in, hls::stream<result>& out);
void transform_scaled(point in[POINTS], point out[POINTS], bool forward, bool* overflow);
void transform_unscaled(point in[POINTS], wide_point out[POINTS]);
void transform_float(hls::stream<float_point>& in, hls::stream<float_point>& out, bool forward);
void systolic(long coefficients[TAPS], long in[SAMPLES], long out[SAMPLES]);
