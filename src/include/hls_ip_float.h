// SPDX-License-Identifier: MIT
// AMD's ap_float<W, E>: a floating-point number with W bits, E of them for the exponent. Vitis HLS
// uses AMD's. The other tools compute with float or double and round to the format afterwards, to
// the nearest number, or the even one of two. For up to 26 bits without the exponent that is the
// same as rounding once. Numbers below the smallest normal one become 0, as in AMD's cores.
// Left out: ap_float_acc, half, and conversions of infinite numbers to integers.
#pragma once

// A design may use these names for macros; here they are types and numbers.
#pragma push_macro("A")
#undef A
#pragma push_macro("D")
#undef D
#pragma push_macro("E")
#undef E
#pragma push_macro("F")
#undef F
#pragma push_macro("I")
#undef I
#pragma push_macro("N")
#undef N
#pragma push_macro("O")
#undef O
#pragma push_macro("Q")
#undef Q
#pragma push_macro("S")
#undef S
#pragma push_macro("T")
#undef T
#pragma push_macro("U")
#undef U
#pragma push_macro("V")
#undef V
#pragma push_macro("W")
#undef W

#include "hls_types.h"
#ifdef HLS_TYPES_VITIS
#include <ap_float.h>
#else
#include <cstdint>
#include <ostream>
#include <type_traits>

template <int W, int E>
class ap_float {
    static_assert((E <= 8 && W - E <= 24) || (E <= 11 && W - E <= 26) || (W == 64 && E == 11),
                  "ap_float: this format is too large for double");
    static const bool SINGLE = W == 32 && E == 8;
    static const bool DOUBLE = W == 64 && E == 11;

public:
    typedef typename std::conditional<SINGLE, float, double>::type number;
    static const int width = W;

    ap_float() {}
    template <class T, typename std::enable_if<std::is_arithmetic<T>::value, int>::type = 0>
    ap_float(T v) : v_(fit(double(v))) {}
    template <int W2, int E2>
    explicit ap_float(const ap_float<W2, E2>& v) : v_(fit(double(v.get()))) {}

    number get() const { return v_; }
    float to_float() const { return float(v_); }
    double to_double() const { return double(v_); }
    template <class T, typename std::enable_if<std::is_arithmetic<T>::value, int>::type = 0>
    explicit operator T() const {
        return T(v_);
    }

    ap_float& operator+=(const ap_float& o) { return set(v_ + o.v_); }
    ap_float& operator-=(const ap_float& o) { return set(v_ - o.v_); }
    ap_float& operator*=(const ap_float& o) { return set(v_ * o.v_); }
    ap_float& operator/=(const ap_float& o) { return set(v_ / o.v_); }
    ap_float& operator++() { return *this += ap_float(1); }
    ap_float& operator--() { return *this -= ap_float(1); }
    ap_float operator++(int) {
        const ap_float old = *this;
        ++*this;
        return old;
    }
    ap_float operator--(int) {
        const ap_float old = *this;
        --*this;
        return old;
    }
    friend ap_float operator+(ap_float a) { return a; }
    friend ap_float operator-(ap_float a) {
        a.v_ = -a.v_;
        return a;
    }
    friend ap_float operator+(ap_float a, const ap_float& b) { return a += b; }
    friend ap_float operator-(ap_float a, const ap_float& b) { return a -= b; }
    friend ap_float operator*(ap_float a, const ap_float& b) { return a *= b; }
    friend ap_float operator/(ap_float a, const ap_float& b) { return a /= b; }
    friend bool operator==(const ap_float& a, const ap_float& b) { return a.v_ == b.v_; }
    friend bool operator!=(const ap_float& a, const ap_float& b) { return a.v_ != b.v_; }
    friend bool operator<(const ap_float& a, const ap_float& b) { return a.v_ < b.v_; }
    friend bool operator>(const ap_float& a, const ap_float& b) { return a.v_ > b.v_; }
    friend bool operator<=(const ap_float& a, const ap_float& b) { return a.v_ <= b.v_; }
    friend bool operator>=(const ap_float& a, const ap_float& b) { return a.v_ >= b.v_; }
    friend std::ostream& operator<<(std::ostream& o, const ap_float& a) { return o << a.v_; }

private:
    ap_float& set(number v) {
        v_ = fit(double(v));
        return *this;
    }
    static number fit(double v) {
        const int BIAS = (1 << (E - 1)) - 1;
        const int DROP = 53 - (W - E);  // bits of double's mantissa that the format has not
        const uint64_t ONE = 1;
        union {
            double d;
            uint64_t bits;
        } x;
        x.d = v;
        const uint64_t sign = x.bits >> 63 << 63;
        uint64_t rest = x.bits ^ sign;
        const uint64_t INF = uint64_t(0x7ff) << 52;
        if (rest > INF) {  // no number
            return number(v);
        }
        if (DROP > 0) {
            const int N = DROP > 0 ? DROP : 1;
            const uint64_t odd = rest >> N & 1;
            rest = (rest + (ONE << (N - 1)) - 1 + odd) >> N << N;
        }
        const int exponent = int(rest >> 52) - 1023;
        if (exponent > BIAS) {
            rest = INF;
        } else if (exponent < 1 - BIAS) {
            rest = 0;
        }
        x.bits = sign | rest;
        return number(x.d);
    }
    number v_;
};
typedef ap_float<16, 5> ap_float_half;
typedef ap_float<32, 8> ap_float_single;
typedef ap_float<64, 11> ap_float_double;
#endif

#pragma pop_macro("A")
#pragma pop_macro("D")
#pragma pop_macro("E")
#pragma pop_macro("F")
#pragma pop_macro("I")
#pragma pop_macro("N")
#pragma pop_macro("O")
#pragma pop_macro("Q")
#pragma pop_macro("S")
#pragma pop_macro("T")
#pragma pop_macro("U")
#pragma pop_macro("V")
#pragma pop_macro("W")
