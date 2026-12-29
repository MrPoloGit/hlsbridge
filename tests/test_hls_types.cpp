// SPDX-License-Identifier: MIT
// Prints what ap_int and ap_fixed expressions give. test_convert.py compares the ac_types versions
// of src/include/hls_types.h, for Altera and Catapult, with AMD's own.
#include <cinttypes>
#include <cstdio>
#include <random>

#include "hls_types.h"

#ifdef HLSBRIDGE_TARGET_CATAPULT
typedef ac_q_mode ap_q_mode;
typedef ac_o_mode ap_o_mode;
#endif

static std::mt19937 rng(1);

template <class T>
static void show(const char* what, const T& v) {
    std::printf("%s %.17g\n", what, static_cast<double>(v));
}

template <int A, int B>
static void integers() {
    const int64_t x = static_cast<int32_t>(rng());
    const int64_t y = static_cast<int32_t>(rng());
    const ap_int<A> a = x;
    const ap_uint<B> b = y;
    const auto wide = [](const char* what, const ap_int<A + B + 4>& v) {
        std::printf("%s<%d,%d> %" PRId64 "\n", what, A, B, static_cast<int64_t>(v.to_int64()));
    };
    wide("a", a);
    wide("b", b);
    wide("a+b", a + b);
    wide("a-b", a - b);
    wide("a*b", a * b);
    wide("-b", -b);
    wide("~a", ~a);
    wide("a+3", a + 3);
    wide("a<<2", a << 2);
    wide("a>>3", a >> 3);
    wide("b>>3", b >> 3);
    wide("a&b", a & b);
    wide("a|b", a | b);
    wide("a^b", a ^ b);
    if (b != 0) {
        // AMD's open simulation headers divide wrongly if a is narrower: -1 / 905 gives -14.
        if (A >= B) {
            wide("a/b", a / b);
            wide("a%b", a % b);
        }
#ifdef HLSBRIDGE_TARGET_CATAPULT
        const int64_t p = static_cast<int64_t>(a.to_int64());
        const int64_t q = static_cast<int64_t>(b.to_int64());
        if ((a / b).to_int64() != p / q || (a % b).to_int64() != p % q) {
            std::printf("wrong division: %" PRId64 " by %" PRId64 "\n", p, q);
        }
#endif
    }
    wide("a<b", ap_int<2>(a < b ? 1 : 0));
    const int hi = static_cast<int>(rng() % B);
    const int lo = static_cast<int>(rng() % static_cast<unsigned>(hi + 1));
    ap_uint<B> c = b;
    wide("b(hi,lo)", ap_uint<B>(b.range(hi, lo)));
    wide("b[hi]", ap_int<2>(b[hi] ? 1 : 0));
    c.range(hi, lo) = a;
    wide("c(hi,lo)=a", c);
    c(hi, lo) = b(hi, lo);
    wide("c=b", c);
    ap_int<A> d = a;
    d += b;
    wide("d+=b", d);
    d <<= 1;
    wide("d<<=1", d);
    const int plain = a;
    wide("int", plain);
}

template <int W, int I, ap_q_mode Q, ap_o_mode O>
static void fixed() {
    typedef ap_fixed<W, I, Q, O> number;
    const double x = static_cast<int32_t>(rng()) / 4194304.0;
    const double y = static_cast<int32_t>(rng()) / 16777216.0;
    number a = x;
    const ap_ufixed<W, I, Q, O> b = y;
    show("a", a.to_double());
    show("b", b.to_double());
    show("a+b", ap_fixed<40, 20>(a + b).to_double());
    show("a*b", ap_fixed<60, 30>(a * b).to_double());
    show("a*b rounded", number(a * b).to_double());
    show("a>>1", number(a >> 1).to_double());
    std::printf("int %d\n", a.to_int());
    ap_uint<W> bits = a.range(W - 1, 0);
    std::printf("bits %u\n", bits.to_uint());
    a.range(W / 2, 1) = bits.range(W / 2 - 1, 0);
    show("a(..)=", a.to_double());
}

// (a, b): bits of all pieces, one after the other.
static void joined() {
    ap_uint<8> a = rng();
    ap_int<5> b = rng();
    const ap_uint<20> c = rng();
    const int hi = 8 + static_cast<int>(rng() % 12);
    const auto print = [](const ap_uint<60>& v) {
        std::printf("joined %" PRIu64 "\n", v.to_uint64());
    };
    print((a, b, c));
    print((c.range(hi, 3), a(6, 2), b));
    print((a, (b, c(hi, 8))));
    print((a[0], b[4], a));
    print((c[0], c[1]));  // a constant's bits are plain bools, and this is C++'s comma
    print((rng() % 2 == 0, a));
    const int number = (a, b);
    a[3] = b[1];
    a[2] = 1;
    print((a, ap_uint<32>(number)));
}

int main() {
    for (int n = 0; n < 200; n++) {
        joined();
        integers<8, 8>();
        integers<5, 13>();
        integers<31, 17>();
        integers<3, 24>();
        fixed<16, 8, AP_TRN, AP_WRAP>();
        fixed<12, 5, AP_RND, AP_SAT>();
        fixed<18, 10, AP_RND_CONV, AP_SAT_SYM>();
        fixed<9, 4, AP_TRN_ZERO, AP_SAT_ZERO>();
    }
    return 0;
}
