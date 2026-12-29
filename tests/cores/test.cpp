// SPDX-License-Identifier: MIT
// Compares each core with the formula that it computes.
#include <cmath>
#include <cstdio>

#include "design.h"

static int errors = 0;

static void check(const char* what, int i, double got, double want, double allowed) {
    if (std::fabs(got - want) > allowed) {
        errors++;
        std::printf("%s %d: %.9g instead of %.9g\n", what, i, got, want);
    }
}

static const int first_set[COEFFICIENTS] = {3, -1, 4, 1, -5};
static const int second_set[COEFFICIENTS] = {9, 2, -6, 5, 3};

static int value(int i) { return i < 0 ? 0 : (i * 7919 + 13) % 4001 - 2000; }

static void test_filters() {
    // The core keeps its samples from one call to the next.
    for (int run = 0; run < 3; run++) {
        sample in[SAMPLES];
        result out[SAMPLES];
        for (int i = 0; i < SAMPLES; i++) {
            in[i] = value(run * SAMPLES + i);
        }
        choice set = run % 2;
        filter(in, out, &set);
        for (int i = 0; i < SAMPLES; i++) {
            double want = 0;
            for (int k = 0; k < COEFFICIENTS; k++) {
                want +=
                    double((run % 2 ? second_set : first_set)[k]) * value(run * SAMPLES + i - k);
            }
            check("filter", i, out[i].to_double(), want, 0);
        }
    }
    sample in[SAMPLES];
    result more[SAMPLES * UP];
    hls::stream<sample> some_in;
    hls::stream<result> fewer;
    for (int i = 0; i < SAMPLES; i++) {
        in[i] = value(i);
        some_in.write(value(i));
    }
    raise_rate(in, more);
    lower_rate(some_in, fewer);
    for (int i = 0; i < SAMPLES * UP; i++) {
        double want = 0;
        for (int k = 0; k < COEFFICIENTS; k++) {
            want += (i - k) % UP == 0
                        ? double(first_set[k]) * value((i - k) / UP) * (i >= k ? 1 : 0)
                        : 0;
        }
        check("raise_rate", i, more[i].to_double(), want, 0);
    }
    for (int i = 0; i < SAMPLES / DOWN; i++) {
        double want = 0;
        for (int k = 0; k < COEFFICIENTS; k++) {
            want += double(first_set[k]) * value(i * DOWN + DOWN - 1 - k);
        }
        check("lower_rate", i, fewer.read().to_double(), want, 0);
    }
}

static double part(int i, bool imaginary) {
    return imaginary ? 0.3 * std::cos(i * 1.7) : 0.4 * std::sin(i * 0.9) + 0.1;
}

static void exact(int k, bool forward, double& re, double& im) {
    re = im = 0;
    for (int i = 0; i < POINTS; i++) {
        const double angle =
            (forward ? -2 : 2) * 3.14159265358979323846 * ((i * k) % POINTS) / POINTS;
        const double x = part(i, false), y = part(i, true);
        re += x * std::cos(angle) - y * std::sin(angle);
        im += x * std::sin(angle) + y * std::cos(angle);
    }
}

static int bits_reversed(int i) {
    int r = 0;
    for (int b = 0; b < LOG_POINTS; b++) {
        r |= ((i >> b) & 1) << (LOG_POINTS - 1 - b);
    }
    return r;
}

static void test_transforms() {
    for (int forward = 0; forward < 2; forward++) {
        point in[POINTS], out[POINTS];
        wide_point wide[POINTS];
        hls::stream<float_point> floats_in, floats_out;
        for (int i = 0; i < POINTS; i++) {
            in[i] = point(part(i, false), part(i, true));
            floats_in.write(float_point(float(part(i, false)), float(part(i, true))));
        }
        bool overflow = true;
        transform_scaled(in, out, forward != 0, &overflow);
        transform_unscaled(in, wide);
        transform_float(floats_in, floats_out, forward != 0);
        check("overflow", 0, overflow, 0, 0);
        for (int k = 0; k < POINTS; k++) {
            double re, im;
            exact(k, forward != 0, re, im);
            // The schedule divides by 4 three times. 16 bits leave steps of 2^-15.
            check("scaled re", k, out[k].real().to_double(), re / POINTS, 8.0 / 32768);
            check("scaled im", k, out[k].imag().to_double(), im / POINTS, 8.0 / 32768);
            const float_point f = floats_out.read();
            check("float re", k, f.real(), re, 1e-4);
            check("float im", k, f.imag(), im, 1e-4);
            exact(bits_reversed(k), true, re, im);
            check("unscaled re", k, wide[k].real().to_double(), re, 0.02);
            check("unscaled im", k, wide[k].imag().to_double(), im, 0.02);
        }
    }
}

static void test_intrinsics() {
    long coefficients[TAPS] = {5, -7, 11, 2}, in[SAMPLES], out[SAMPLES];
    for (int i = 0; i < SAMPLES; i++) {
        in[i] = value(i);
    }
    systolic(coefficients, in, out);
    for (int i = 0; i < SAMPLES; i++) {
        double want = -9;
        for (int k = 0; k < TAPS; k++) {
            want += double(coefficients[k]) * value(i - k);
        }
        check("systolic", i, double(out[i]), want, 0);
    }
}

int main() {
    test_filters();
    test_transforms();
    test_intrinsics();
    std::printf(errors ? "%d errors\n" : "pass\n", errors);
    return errors != 0;
}
