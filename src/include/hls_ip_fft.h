// SPDX-License-Identifier: MIT
// hls::fft for every tool. Vitis HLS uses AMD's FFT core; the other tools get this
// transform with AMD's parameters (UG1399). Its stages, their order and where they round are
// chosen so that results equal those of AMD's core. Known exceptions: blocks for which the core
// reports an overflow, and native float with 16 samples a beat or more (up to rounding). It
// transforms one block at a time: AMD's pipelined_streaming_io starts the next one meanwhile.
#pragma once

#include "hls_types.h"
#ifdef HLS_TYPES_VITIS
#include <hls_fft.h>
#else
#include "hls_ip.h"

namespace hls {
namespace ip_fft {
enum arch {
    automatically_select = 0,
    radix_4_burst_io = 1,
    radix_2_burst_io = 2,
    pipelined_streaming_io = 3,
    radix_2_lite_burst_io = 4
};
enum scaling { scaled, unscaled, block_floating_point };
enum rounding { truncation, convergent_rounding };
enum mem { block_ram, distributed_ram };
enum opt { use_luts, use_mults_resources, use_mults_performance, use_xtremedsp_slices };
enum ordering { bit_reversed_order, natural_order };

struct params_t {
    static const unsigned input_width = 16;
    static const unsigned output_width = 16;
    static const unsigned status_width = 8;
    static const unsigned config_width = 16;
    static const unsigned max_nfft = 10;
    static const bool has_nfft = false;
    static const unsigned channels = 1;
    static const unsigned arch_opt = pipelined_streaming_io;
    static const unsigned phase_factor_width = 16;
    static const unsigned ordering_opt = bit_reversed_order;
    static const unsigned output_ordering = bit_reversed_order;  // its newer name
    static const bool ovflo = true;
    static const unsigned scaling_opt = scaled;
    static const unsigned rounding_opt = truncation;
    static const unsigned mem_data = block_ram;
    static const unsigned mem_phase_factors = block_ram;
    static const unsigned mem_reorder = block_ram;
    static const unsigned stages_block_ram = 1;
    static const bool mem_hybrid = false;
    static const unsigned complex_mult_type = use_mults_resources;
    static const unsigned butterfly_type = use_luts;
    static const bool cyclic_prefix_insertion = false;
    static const bool xk_index = false;
    static const unsigned super_sample_rate = 1;
    static const bool use_native_float = false;
    static const bool systolicfft_inv = false;
};
struct ssr_params_t : params_t {
    static const unsigned phase_factor_width = 32;
    static const unsigned output_ordering = natural_order;
    static const bool ovflo = false;
    static const unsigned complex_mult_type = use_mults_performance;
    static const unsigned butterfly_type = use_xtremedsp_slices;
};

template <class CONFIG>
class config_t {
public:
    void setNfft(int n) { nfft_ = n; }
    void setDir(bool forward) { forward_ = forward; }
    void setSch(unsigned schedule) { schedule_ = int(schedule); }
    void setCpLen(int n) { prefix_ = n; }
    int getNfft() const { return nfft_; }
    bool getDir() const { return forward_; }
    int getSch() const { return schedule_; }
    int getCpLen() const { return prefix_; }

private:
    int nfft_ = int(CONFIG::max_nfft);
    int schedule_ = -1;
    int prefix_ = -1;
    bool forward_ = false;
};
template <class CONFIG>
class status_t {
public:
    bool* getOvflo() { return &overflow_; }
    unsigned* getBlkExp() { return &exponent_; }

private:
    bool overflow_ = false;
    unsigned exponent_ = 0;
};
}  // namespace ip_fft
}  // namespace hls

namespace hls_ip {

// cos and sin of i / 2^LOG of a turn, for half a turn, times SCALE; 0 keeps them as they are.
template <class V, int LOG, long long SCALE>
struct twiddles {
    static constexpr int half = 1 << (LOG - 1);
    static constexpr int coarse = 1 << (LOG / 2);
    V re[half];
    V im[half];

    constexpr twiddles() : re(), im() {
        double fine_c[coarse] = {}, fine_s[coarse] = {}, step_c[(half + coarse - 1) / coarse] = {},
               step_s[(half + coarse - 1) / coarse] = {};
        const double turn = 6.283185307179586476925286766559 / double(1 << LOG);
        for (int i = 0; i < coarse; i++) {
            series(turn * i, fine_c[i], fine_s[i]);
        }
        for (int i = 0; i < (half + coarse - 1) / coarse; i++) {
            series(turn * i * coarse, step_c[i], step_s[i]);
        }
        for (int i = 0; i < half; i++) {
            if (2 * i == half) {  // a quarter turn, without what the series leave
                re[i] = V(0);
                im[i] = number(1);
                continue;
            }
            const int a = i / coarse, b = i % coarse;
            re[i] = number(step_c[a] * fine_c[b] - step_s[a] * fine_s[b]);
            im[i] = number(step_s[a] * fine_c[b] + step_c[a] * fine_s[b]);
        }
    }

private:
    static constexpr V number(double x) {
        if (SCALE != 0) {
            return V(x * double(SCALE) + (x < 0 ? -0.5 : 0.5));
        }
        // AMD's native float core cuts its factors towards zero.
        const double near = double(V(x));
        const bool more = x < 0 ? near < x : near > x;
        return more && sizeof(V) == 4 ? V(near * (1 - 1 / 16777216.0)) : V(x);
    }
    static constexpr void series(double x, double& c, double& s) {  // for 0 to pi
        double term = 1;
        c = 1;
        s = 0;
        for (int n = 1; n < 30; n++) {
            term *= x / n;
            if (n % 2 == 1) {
                s += n % 4 == 1 ? term : -term;
            } else {
                c += n % 4 == 0 ? term : -term;
            }
        }
    }
};

template <int LOG>
int reversed(int i, int log) {
    int r = 0;
    HLS_IP_UNROLL
    for (int b = 0; b < LOG; b++) {
        if (b < log) {
            r |= ((i >> b) & 1) << (log - 1 - b);
        }
    }
    return r;
}

// v / 2^by
template <int W>
ap_int<W> shrink(const ap_int<W>& v, int by, bool to_even) {
    ap_int<W> low = v >> by;
    if (to_even && by > 0) {
        const ap_int<W> back = low << by;
        const ap_int<W> rest = v - back;
        const ap_int<W> half = ap_int<W>(1) << (by - 1);
        if (rest > half || (rest == half && (low & 1) != 0)) {
            low = ap_int<W>(low + 1);
        }
    }
    return low;
}
template <int TO, int W>
bool fits(const ap_int<W>& v) {
    const ap_int<TO> kept = v;
    const ap_int<W> again = kept;
    return again == v;
}

// The values of one beat: one complex number, or a vector of them.
template <class T>
struct beat {
    typedef T number;
    static constexpr int lanes = 1;
    static number get(const T& b, int) { return b; }
    static void set(T& b, int, const number& v) { b = v; }
};
template <class T, size_t N>
struct beat<hls::vector<T, N> > {
    typedef T number;
    static constexpr int lanes = int(N);
    static number get(const hls::vector<T, N>& b, int i) { return b[i]; }
    static void set(hls::vector<T, N>& b, int i, const number& v) { b[i] = v; }
};

struct fft_settings {
    int log;
    bool forward;
    int schedule;
    int prefix;
};
struct fft_report {
    bool overflow;
    unsigned exponent;
};

// Native float, and double: radix 2, or 4 or 8 with as many samples a beat. Each operation rounds.
template <class CONFIG, class REAL>
struct fft_plain_core {
    typedef REAL value;
    static_assert(std::is_floating_point<REAL>::value,
                  "hls_ip_fft.h: complex numbers of float, double or ap_fixed");
    static constexpr bool pipelined = true;  // input in its own order, output bit-reversed
    static constexpr int max = int(CONFIG::max_nfft);
    static constexpr int points = 1 << max;
    static constexpr int together = CONFIG::super_sample_rate >= 8   ? 3
                                    : CONFIG::super_sample_rate >= 4 ? 2
                                                                     : 1;
    static value read(const REAL& v) { return v; }
    template <class OUT>
    static OUT write(const value& v) {
        return OUT(v);
    }
    static void turn(REAL& r, REAL& i, int angle, bool forward,
                     const twiddles<REAL, max, 0>& table) {
        const int at = angle & (points / 2 - 1);
        const bool other = (angle & (points / 2)) != 0;
        const REAL c = other ? -table.re[at] : table.re[at];
        const REAL s = other != forward ? -table.im[at] : table.im[at];
        const REAL rc = r * c, is = i * s, rs = r * s, ic = i * c;
        r = rc - is;
        i = rs + ic;
    }
    static fft_report run(value re[points], value im[points], const fft_settings& set) {
        static constexpr twiddles<REAL, max, 0> table = {};
        for (int log = set.log; log > 0; log -= together) {
            const int stages = log < together ? log : together, low = log - stages;
            for (int stage = 0; stage < stages; stage++) {
                const int apart = log - 1 - stage;
                HLS_IP_PIPELINE
                for (int j = 0; j < (1 << (set.log - 1)); j++) {
                    const int within = j & ((1 << apart) - 1);
                    const int a = ((j >> apart) << (apart + 1)) | within, b = a + (1 << apart);
                    const REAL ar = re[a], ai = im[a], br = re[b], bi = im[b];
                    REAL sr = ar + br, si = ai + bi, dr = ar - br, di = ai - bi;
                    // Between the stages of a block: only the part of the angle above `low`.
                    const int part = (within >> low) << (low + max - 1 - apart);
                    turn(dr, di, part, set.forward, table);
                    if (stage + 1 == stages && low > 0) {  // the factors behind the block
                        const int first = reversed<3>((a >> low) & ((1 << stages) - 1), stages);
                        const int second = first + (1 << (stages - 1));
                        const int k = a & ((1 << low) - 1);
                        turn(sr, si, (first * k) << (max - log), set.forward, table);
                        turn(dr, di, (second * k) << (max - log), set.forward, table);
                    }
                    re[a] = sr;
                    im[a] = si;
                    re[b] = dr;
                    im[b] = di;
                }
            }
        }
        return {false, 0};
    }
};

// The transform on integers of IN bits.
template <class CONFIG, int IN>
struct fft_integers {
    static constexpr int max = int(CONFIG::max_nfft);
    static constexpr int points = 1 << max;
    static constexpr bool grows = int(CONFIG::scaling_opt) == hls::ip_fft::unscaled;
    static constexpr bool floats = int(CONFIG::scaling_opt) == hls::ip_fft::block_floating_point;
    static constexpr bool to_even = int(CONFIG::rounding_opt) == hls::ip_fft::convergent_rounding;
    static constexpr int point = int(CONFIG::phase_factor_width) - 1;  // places of the factors
    static constexpr bool radix2 = int(CONFIG::arch_opt) == hls::ip_fft::radix_2_burst_io ||
                                   int(CONFIG::arch_opt) == hls::ip_fft::radix_2_lite_burst_io;
    // Decimation in frequency, input in its own order; the burst cores decimate in time.
    static constexpr bool pipelined =
        !radix2 && int(CONFIG::arch_opt) != hls::ip_fft::radix_4_burst_io;
    static constexpr int work = IN + max + 3;
    typedef ap_int<work> value;
    static constexpr int places = 6;  // at most, that a product keeps
    typedef ap_int<work + places + 2> longer;
    typedef twiddles<long long, max, (1LL << point)> table_t;

    static ap_int<point + 2> factor(const long long half_turn[points / 2], int i) {
        const int at = i & (points - 1);
        const long long v = half_turn[at & (points / 2 - 1)];
        return at < points / 2 ? v : -v;
    }
    // A number times a factor, to the nearest with KEPT places; the lower one if both are as near.
    template <int KEPT>
    static void turn(const value& r, const value& i, int angle, bool forward, const table_t& table,
                     longer& to_r, longer& to_i) {
        if (angle == 0) {
            to_r = longer(r) << KEPT;
            to_i = longer(i) << KEPT;
            return;
        }
        typedef ap_int<work + point + 4> wide;
        const ap_int<point + 2> c = factor(table.re, angle), sine = factor(table.im, angle);
        const ap_int<point + 2> s = forward ? ap_int<point + 2>(-sine) : sine;
        const wide below = (wide(1) << (point - KEPT - 1)) - 1;
        const wide pr = wide(r * c) - wide(i * s) + below;
        const wide pi = wide(r * s) + wide(i * c) + below;
        to_r = pr >> (point - KEPT);
        to_i = pi >> (point - KEPT);
    }
    // The sums of four numbers, times powers of the imaginary unit: for 0, 1, 2 and 3 quarters.
    static void quarters(const longer r[4], const longer i[4], bool forward, longer to_r[4],
                         longer to_i[4]) {
        const longer sr = r[0] + r[2], si = i[0] + i[2], dr = r[0] - r[2], di = i[0] - i[2];
        const longer tr = r[1] + r[3], ti = i[1] + i[3], er = r[1] - r[3], ei = i[1] - i[3];
        const longer xr = forward ? ei : longer(-ei), xi = forward ? longer(-er) : er;
        to_r[0] = sr + tr;
        to_i[0] = si + ti;
        to_r[1] = dr + xr;
        to_i[1] = di + xi;
        to_r[2] = sr - tr;
        to_i[2] = si - ti;
        to_r[3] = dr - xr;
        to_i[3] = di - xi;
    }
    static int shift_of(const fft_settings& set, int step) {
        const int schedule = set.schedule == -1 ? 0x2AA : set.schedule;  // as in AMD's core
        return step < 16 ? (schedule >> (2 * step)) & 3 : 0;
    }
    // The largest size of the numbers; -x - 1 for those below 0.
    static value largest(const value re[points], const value im[points], int log) {
        value most = 0;
        HLS_IP_PIPELINE
        for (int i = 0; i < (1 << log); i++) {
            const value r = re[i] < 0 ? value(-re[i] - 1) : re[i];
            const value m = im[i] < 0 ? value(-im[i] - 1) : im[i];
            const value more = r > m ? r : m;
            most = more > most ? more : most;
        }
        return most;
    }

    static fft_report run(value re[points], value im[points], const fft_settings& set) {
        static constexpr table_t table = {};
        return pipelined ? in_frequency(re, im, set, table) : in_time(re, im, set, table);
    }

    // Two stages at a time, then the factors.
    static fft_report in_frequency(value re[points], value im[points], const fft_settings& set,
                                   const table_t& table) {
        constexpr bool scales = !grows && !floats;
        constexpr int kept = scales ? 5 : 6;
        fft_report report = {false, 0};
        for (int step = 0, log = set.log; log > 0; step++, log -= 2) {
            const bool two = log > 1;
            const int by = scales ? shift_of(set, step) : 0;
            const int quarter = two ? 1 << (log - 2) : 1;
            // A shift by 3 in the last step drops one place first.
            const int first = to_even && log == 2 && by == 3 ? kept + 1 : 0;
            bool over = false;
            HLS_IP_PIPELINE
            for (int j = 0; j < (1 << (set.log - (two ? 2 : 1))); j++) {
                const int k = j & (quarter - 1);
                const int base = two ? ((j >> (log - 2)) << log) | k : 2 * j;
                longer r[4], i[4], sum_r[4], sum_i[4];
                HLS_IP_UNROLL
                for (int q = 0; q < 4; q++) {
                    const bool used = two || q < 2;
                    r[q] = used ? longer(re[base + (used ? q * quarter : 0)]) : longer(0);
                    i[q] = used ? longer(im[base + (used ? q * quarter : 0)]) : longer(0);
                }
                quarters(r, i, set.forward, sum_r, sum_i);
                HLS_IP_UNROLL
                for (int q = 0; q < (two ? 4 : 2); q++) {
                    const int turns = two ? ((q & 1) << 1) | (q >> 1) : q;
                    const value vr = two      ? sum_r[turns]
                                     : q == 0 ? longer(r[0] + r[1])
                                              : longer(r[0] - r[1]);
                    const value vi = two      ? sum_i[turns]
                                     : q == 0 ? longer(i[0] + i[1])
                                              : longer(i[0] - i[1]);
                    longer pr, pi;
                    turn<kept>(vr, vi, (turns * k) << (max - log), set.forward, table, pr, pi);
                    const value tr =
                        shrink<work + places + 2>(pr >> first, kept + by - first, to_even);
                    const value ti =
                        shrink<work + places + 2>(pi >> first, kept + by - first, to_even);
                    over = over || !fits<IN>(tr) || !fits<IN>(ti);
                    re[base + q * quarter] = tr;
                    im[base + q * quarter] = ti;
                }
            }
            report.overflow = report.overflow || (scales && over);
        }
        if (floats) {  // once, at the end
            const value most = largest(re, im, set.log);
            int by = 0;
            HLS_IP_UNROLL
            for (int s = 0; s <= max + 2; s++) {
                by += (most >> s) >= (value(1) << (IN - 1)) ? 1 : 0;
            }
            report.exponent = unsigned(by);
            HLS_IP_PIPELINE
            for (int i = 0; i < (1 << set.log); i++) {
                re[i] = shrink(re[i], by, true);
                im[i] = shrink(im[i], by, true);
            }
        }
        return report;
    }

    // The factors, then one stage or two.
    static fft_report in_time(value re[points], value im[points], const fft_settings& set,
                              const table_t& table) {
        constexpr int kept = 3;
        fft_report report = {false, 0};
        int done = 0;
        for (int step = 0; done < set.log; step++) {
            const bool two = !radix2 && set.log - done > 1;
            const int log = done + (two ? 2 : 1), part = 1 << done;
            int by = grows ? 0 : shift_of(set, step);
            if (floats) {  // so much that the largest number cannot overflow
                const ap_int<work + 8> most = ap_int<work + 8>(largest(re, im, set.log)) << 7;
                const ap_int<work + 8> full = ap_int<work + 8>(1) << (IN - 1);
                const int limit = done == 0 ? (radix2 ? 64 : 32) : (radix2 ? 53 : 24);
                by = (most >= full * limit ? 1 : 0) + (most >= full * (2 * limit) ? 1 : 0) +
                     (!radix2 && done > 0 && most >= full * 97 ? 1 : 0);
                report.exponent += unsigned(by);
            }
            bool over = false;
            HLS_IP_PIPELINE
            for (int j = 0; j < (1 << (set.log - (two ? 2 : 1))); j++) {
                const int k = j & (part - 1), base = ((j >> done) << log) | k;
                longer r[4], i[4], sum_r[4], sum_i[4];
                HLS_IP_UNROLL
                for (int q = 0; q < 4; q++) {
                    const bool used = two || q < 2;
                    const int turns = two ? ((q & 1) << 1) | (q >> 1) : q & 1;
                    longer pr, pi;
                    const int at = base + (used ? q * part : 0);
                    turn<kept>(re[at], im[at], (turns * k) << (max - log), set.forward, table, pr,
                               pi);
                    r[turns | (used ? 0 : 2)] = used ? pr : longer(0);
                    i[turns | (used ? 0 : 2)] = used ? pi : longer(0);
                }
                quarters(r, i, set.forward, sum_r, sum_i);
                HLS_IP_UNROLL
                for (int q = 0; q < (two ? 4 : 2); q++) {
                    const longer vr = two      ? sum_r[q]
                                      : q == 0 ? longer(r[0] + r[1])
                                               : longer(r[0] - r[1]);
                    const longer vi = two      ? sum_i[q]
                                      : q == 0 ? longer(i[0] + i[1])
                                               : longer(i[0] - i[1]);
                    const value tr = shrink<work + places + 2>(vr, kept + by, to_even);
                    const value ti = shrink<work + places + 2>(vi, kept + by, to_even);
                    over = over || !fits<IN>(tr) || !fits<IN>(ti);
                    const ap_int<IN> kept_r = tr, kept_i = ti;
                    re[base + q * part] = grows || floats ? tr : value(kept_r);
                    im[base + q * part] = grows || floats ? ti : value(kept_i);
                }
            }
            report.overflow = report.overflow || (!grows && !floats && over);
            done = log;
        }
        return report;
    }
};

template <class CONFIG, class FIXED>
struct fft_fixed_core : fft_integers<CONFIG, shape<FIXED>::width> {
    typedef typename fft_integers<CONFIG, shape<FIXED>::width>::value value;
    static value read(const FIXED& v) { return value(to_bits(v)); }
    template <class OUT>
    static OUT write(const value& v) {
        return from_bits<OUT>(v);
    }
};

// AMD's core for float: integers with one exponent for the block.
template <class CONFIG>
struct fft_block_config : CONFIG {
    static const unsigned rounding_opt = hls::ip_fft::truncation;
    static const unsigned scaling_opt =
        int(CONFIG::arch_opt) == hls::ip_fft::radix_4_burst_io ||
                int(CONFIG::arch_opt) == hls::ip_fft::radix_2_burst_io ||
                int(CONFIG::arch_opt) == hls::ip_fft::radix_2_lite_burst_io
            ? hls::ip_fft::block_floating_point
            : hls::ip_fft::unscaled;
};
template <class CONFIG>
struct fft_float_core {
    static constexpr int arch = int(CONFIG::arch_opt);
    static constexpr int width =
        arch == hls::ip_fft::radix_4_burst_io                                                 ? 29
        : arch == hls::ip_fft::radix_2_burst_io || arch == hls::ip_fft::radix_2_lite_burst_io ? 28
                                                                                              : 27;
    typedef fft_integers<fft_block_config<CONFIG>, width> integers;
    static constexpr bool pipelined = integers::pipelined;
    static constexpr int points = integers::points;
    typedef typename integers::value number;
    typedef float value;
    union bits {
        float f;
        unsigned u;
    };
    static value read(float v) { return v; }
    template <class OUT>
    static OUT write(value v) {
        return OUT(v);
    }
    static int exponent(float v) {
        bits b;
        b.f = v;
        return int((b.u >> 23) & 255U);
    }
    // v / 2^(top - 126) with width - 1 places, to the nearest.
    static number whole(float v, int top) {
        bits b;
        b.f = v;
        const int e = int((b.u >> 23) & 255U), by = top - e;
        const number m = e == 0 || by > 30
                             ? number(0)
                             : number(ap_int<34>((b.u & 0x7FFFFFU) | 0x800000U) << (width - 25));
        const number s = (b.u >> 31) != 0 ? number(-m) : m;
        return shrink(s, by > 30 ? 0 : by, true);
    }
    static float fraction(const number& v, int top) {
        const bool below = v < 0;
        const number m = below ? number(-v) : v;
        int high = 0;
        HLS_IP_UNROLL
        for (int i = 0; i < integers::work; i++) {
            high = ((m >> i) & 1) != 0 ? i : high;
        }
        const number left = high < 23 ? number(m << (23 - high)) : shrink(m, high - 23, true);
        const int e = top - 126 + 127 - (width - 1) + high;
        bits b;
        // Rounding up to 2^24 carries into the exponent, as it should.
        b.u = (unsigned(e) << 23) + unsigned((long long)(left)-0x800000LL);
        b.u = m == 0 || e <= 0 ? 0U : e >= 255 ? 0x7F800000U : b.u;
        b.u |= below ? 0x80000000U : 0U;
        return b.f;
    }
    static fft_report run(value re[points], value im[points], const fft_settings& set) {
        number whole_re[points], whole_im[points];
        int top = 0;
        HLS_IP_PIPELINE
        for (int i = 0; i < (1 << set.log); i++) {
            const int a = exponent(re[i]), b = exponent(im[i]), more = a > b ? a : b;
            top = more > top ? more : top;
        }
        HLS_IP_PIPELINE
        for (int i = 0; i < (1 << set.log); i++) {
            whole_re[i] = whole(re[i], top);
            whole_im[i] = whole(im[i], top);
        }
        const fft_report report = integers::run(whole_re, whole_im, set);
        HLS_IP_PIPELINE
        for (int i = 0; i < (1 << set.log); i++) {
            re[i] = fraction(whole_re[i], top + int(report.exponent));
            im[i] = fraction(whole_im[i], top + int(report.exponent));
        }
        return {false, 0};
    }
};
template <class CONFIG, class REAL>
struct fft_core : std::conditional<std::is_same<REAL, float>::value && !CONFIG::use_native_float,
                                   fft_float_core<CONFIG>, fft_plain_core<CONFIG, REAL> >::type {};
#if defined(HLS_TYPES_FOR_ALTERA) || defined(HLS_TYPES_FOR_CATAPULT)
template <class CONFIG, int W, int I, ac_q_mode Q, ac_o_mode O>
struct fft_core<CONFIG, ap_fixed<W, I, Q, O> > : fft_fixed_core<CONFIG, ap_fixed<W, I, Q, O> > {};
#elif defined(HLS_TYPES_FOR_SMARTHLS) && !defined(__AP_INT_H__)
template <class CONFIG, template <int, int, auto, auto> class FIXED, int W, int I, auto Q, auto O>
struct fft_core<CONFIG, FIXED<W, I, Q, O> > : fft_fixed_core<CONFIG, FIXED<W, I, Q, O> > {};
#else
template <class CONFIG, int W, int I, ap_q_mode Q, ap_o_mode O, int N>
struct fft_core<CONFIG, ap_fixed<W, I, Q, O, N> >
    : fft_fixed_core<CONFIG, ap_fixed<W, I, Q, O, N> > {};
#endif

template <class CONFIG, class S, class D>
fft_report transform(S& in, D& out, const fft_settings& set) {
    typedef typename source<S>::item in_beat;
    typedef typename source<D>::item out_beat;
    typedef typename beat<in_beat>::number::value_type in_real;
    typedef typename beat<out_beat>::number::value_type out_real;
    typedef fft_core<CONFIG, in_real> core;
    constexpr int log_max = int(CONFIG::max_nfft);
    constexpr int lanes = beat<in_beat>::lanes;
    static_assert(lanes == beat<out_beat>::lanes, "input and output need as many numbers a beat");
    constexpr bool natural = int(CONFIG::output_ordering) == hls::ip_fft::natural_order ||
                             int(CONFIG::ordering_opt) == hls::ip_fft::natural_order;
    typename core::value re[core::points], im[core::points];
    const int points = 1 << set.log;
    HLS_IP_PIPELINE
    for (int i = 0; i < points; i += lanes) {
        const in_beat b = source<S>::get(in, i / lanes);
        HLS_IP_UNROLL
        for (int k = 0; k < lanes; k++) {
            const typename beat<in_beat>::number v = beat<in_beat>::get(b, k);
            const int at = core::pipelined ? i + k : reversed<log_max>(i + k, set.log);
            re[at] = core::read(v.real());
            im[at] = core::read(v.imag());
        }
    }
    const fft_report report = core::run(re, im, set);
    const int prefix = CONFIG::cyclic_prefix_insertion && set.prefix > 0 ? set.prefix : 0;
    HLS_IP_PIPELINE
    for (int i = -prefix; i < points; i += lanes) {
        out_beat b;
        HLS_IP_UNROLL
        for (int k = 0; k < lanes; k++) {
            const int n = i + k < 0 ? i + k + points : i + k;
            const int at = natural == core::pipelined ? reversed<log_max>(n, set.log) : n;
            beat<out_beat>::set(b, k,
                                std::complex<out_real>(core::template write<out_real>(re[at]),
                                                       core::template write<out_real>(im[at])));
        }
        sink<D>::put(out, (i + prefix) / lanes, b);
    }
    return report;
}
}  // namespace hls_ip

namespace hls {
// The length comes first if it is chosen while the block runs.
template <
    class CONFIG = ip_fft::params_t, class S, class D,
    typename std::enable_if<hls_ip::is_data<S>::value && hls_ip::is_data<D>::value, int>::type = 0>
void fft(int log2_transform_length, S& in, D& out, bool fwd_inv = false, int scale_sch = -1,
         int cp_len = -1, bool* ovflo = nullptr, unsigned* blk_exp = nullptr) {
    // With several numbers a beat, the direction is a parameter of the core.
    const bool forward = CONFIG::super_sample_rate > 1 ? !CONFIG::systolicfft_inv : fwd_inv;
    const hls_ip::fft_report report =
        hls_ip::transform<CONFIG>(in, out, {log2_transform_length, forward, scale_sch, cp_len});
    if (ovflo != nullptr) {
        *ovflo = report.overflow;
    }
    if (blk_exp != nullptr) {
        *blk_exp = report.exponent;
    }
}
template <
    class CONFIG = ip_fft::params_t, class S, class D,
    typename std::enable_if<hls_ip::is_data<S>::value && hls_ip::is_data<D>::value, int>::type = 0>
void fft(S& in, D& out, bool fwd_inv = false, int scale_sch = -1, int cp_len = -1,
         bool* ovflo = nullptr, unsigned* blk_exp = nullptr) {
    fft<CONFIG>(int(CONFIG::max_nfft), in, out, fwd_inv, scale_sch, cp_len, ovflo, blk_exp);
}
// The older form.
template <class CONFIG, class S, class D>
void fft(S& in, D& out, ip_fft::status_t<CONFIG>* status, ip_fft::config_t<CONFIG>* config) {
    fft<CONFIG>(CONFIG::has_nfft ? config->getNfft() : int(CONFIG::max_nfft), in, out,
                config->getDir(), config->getSch(), config->getCpLen(), status->getOvflo(),
                status->getBlkExp());
}
// Several channels, one array for each.
template <class CONFIG, class S, class D, size_t N>
void fft(S& in, D& out, const vector<bool, N>& fwd_inv, const vector<int, N>& scale_sch,
         int cp_len = -1, vector<bool, N>* ovflo = nullptr,
         vector<unsigned, N>* blk_exp = nullptr) {
    for (size_t c = 0; c < N; c++) {
        bool overflow = false;
        unsigned exponent = 0;
        fft<CONFIG>(in[c], out[c], fwd_inv[c], scale_sch[c], cp_len, &overflow, &exponent);
        if (ovflo != nullptr) {
            (*ovflo)[c] = overflow;
        }
        if (blk_exp != nullptr) {
            (*blk_exp)[c] = exponent;
        }
    }
}
}  // namespace hls
#endif
