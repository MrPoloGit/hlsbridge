// SPDX-License-Identifier: MIT
// AMD's DSP intrinsics (UG1399) for every tool. Vitis HLS uses AMD's; the other tools get the same
// arithmetic, with the widths of AMD's DSP blocks, and choose their own multipliers.
// The register flags do not change a single operation. In a cascade, both registers of an input
// (REG_B1 and REG_B2) make it one call older than with one: that is how such a filter delays its
// data. Left out: sub_mul_*, because the documentation contradicts itself about which operand is
// subtracted.
#pragma once

#include "hls_types.h"
#ifdef HLS_TYPES_VITIS
#include <hls_dsp_builtins.h>
#else
#include <complex>
#include <cstdint>

namespace hls {
namespace ip_dsp {
constexpr int64_t REG_A1 = 1, REG_A2 = 2, REG_B1 = 4, REG_B2 = 8, REG_C = 16, REG_D = 32,
                  REG_AD = 64, REG_M = 128, REG_P = 256;

}  // namespace ip_dsp

namespace ip_dsp_state {
template <class T>
struct zero {
    static T get() { return T(0); }
};
template <int W>
struct zero<std::complex<ap_int<W> > > {
    static std::complex<ap_int<W> > get() {
        return std::complex<ap_int<W> >(ap_int<W>(0), ap_int<W>(0));
    }
};
// A value, or the one of the call before.
template <class T, bool LATE>
class delay {
public:
    T next(const T& v) { return v; }
};
template <class T>
class delay<T, true> {
public:
    T next(const T& v) {
        const T before = first_ ? zero<T>::get() : v_;
        v_ = v;
        first_ = false;
        return before;
    }

private:
    T v_;
    bool first_ = true;
};
}  // namespace ip_dsp_state

#define HLS_IP_DSP(NAME, A, B, C)                                                                \
    namespace NAME {                                                                             \
    using namespace ip_dsp;                                                                      \
    typedef ap_int<A> A_t;                                                                       \
    typedef ap_int<B> B_t;                                                                       \
    typedef ap_int<C> C_t;                                                                       \
    typedef ap_int<A> D_t;                                                                       \
    struct R_t {                                                                                 \
        A_t acout;                                                                               \
        B_t bcout;                                                                               \
        C_t pcout;                                                                               \
    };                                                                                           \
    template <int64_t FLAGS = 0>                                                                 \
    C_t mul_add(A_t a, B_t b, C_t c) {                                                           \
        return C_t(a * b + c);                                                                   \
    }                                                                                            \
    template <int64_t FLAGS = 0>                                                                 \
    C_t mul_sub(A_t a, B_t b, C_t c) {                                                           \
        return C_t(a * b - c);                                                                   \
    }                                                                                            \
    template <int64_t FLAGS = 0>                                                                 \
    C_t mul_rev_sub(A_t a, B_t b, C_t c) {                                                       \
        return C_t(c - a * b);                                                                   \
    }                                                                                            \
    /* The sum in front of the multiplier has the width of its operands. */                      \
    template <int64_t FLAGS = 0>                                                                 \
    C_t add_mul_add(D_t d, A_t a, B_t b, C_t c) {                                                \
        return mul_add<FLAGS>(A_t(a + d), b, c);                                                 \
    }                                                                                            \
    template <int64_t FLAGS = 0>                                                                 \
    C_t add_mul_sub(D_t d, A_t a, B_t b, C_t c) {                                                \
        return mul_sub<FLAGS>(A_t(a + d), b, c);                                                 \
    }                                                                                            \
    template <int64_t FLAGS = 0>                                                                 \
    C_t add_mul_rev_sub(D_t d, A_t a, B_t b, C_t c) {                                            \
        return mul_rev_sub<FLAGS>(A_t(a + d), b, c);                                             \
    }                                                                                            \
    template <int64_t FLAGS>                                                                     \
    class cascade {                                                                              \
        static_assert((FLAGS & (REG_A1 | REG_A2)) != 0 && (FLAGS & (REG_B1 | REG_B2)) != 0 &&    \
                          (FLAGS & REG_P) != 0 && (FLAGS & (REG_AD | REG_D | REG_C)) == 0,       \
                      "a cascade needs registers for A, B and P, and has none for C, D and AD"); \
                                                                                                 \
    public:                                                                                      \
        R_t mul_add(A_t a, B_t b, C_t c) {                                                       \
            R_t r;                                                                               \
            r.acout = a_.next(a);                                                                \
            r.bcout = b_.next(b);                                                                \
            r.pcout = NAME::mul_add<FLAGS>(r.acout, r.bcout, c);                                 \
            return r;                                                                            \
        }                                                                                        \
        R_t mul_sub(A_t a, B_t b, C_t c) {                                                       \
            R_t r;                                                                               \
            r.acout = a_.next(a);                                                                \
            r.bcout = b_.next(b);                                                                \
            r.pcout = NAME::mul_sub<FLAGS>(r.acout, r.bcout, c);                                 \
            return r;                                                                            \
        }                                                                                        \
                                                                                                 \
    private:                                                                                     \
        ip_dsp_state::delay<A_t, (FLAGS & REG_A1) != 0 && (FLAGS & REG_A2) != 0> a_;             \
        ip_dsp_state::delay<B_t, (FLAGS & REG_B1) != 0 && (FLAGS & REG_B2) != 0> b_;             \
    };                                                                                           \
    }
HLS_IP_DSP(dsp48e1, 25, 18, 48)
HLS_IP_DSP(dsp48e2, 27, 18, 48)
HLS_IP_DSP(dsp58, 27, 24, 58)
#undef HLS_IP_DSP

namespace dspcplx {
using namespace ip_dsp;
constexpr int64_t BALANCED_PIPELINE = REG_A1 | REG_B1,
                  FULL_PIPELINE = REG_A1 | REG_A2 | REG_B1 | REG_B2;
typedef std::complex<ap_int<18> > A_t;
typedef std::complex<ap_int<18> > B_t;
typedef std::complex<ap_int<58> > C_t;
struct R_t {
    A_t acout;
    B_t bcout;
    C_t pcout;
};
template <int64_t FLAGS = 0>
C_t mul_add(A_t a, B_t b, C_t c) {
    const ap_int<18> ar = a.real(), ai = a.imag(), br = b.real(), bi = b.imag();
    const ap_int<58> cr = c.real(), ci = c.imag();
    return C_t(ap_int<58>(ar * br - ai * bi + cr), ap_int<58>(ar * bi + ai * br + ci));
}
template <int64_t FLAGS = 0>
C_t mul(A_t a, B_t b) {
    return mul_add<FLAGS>(a, b, C_t(ap_int<58>(0), ap_int<58>(0)));
}
template <int64_t FLAGS>
class acc {
public:
    C_t mul_acc(A_t a, B_t b, bool init) {
        const C_t none(ap_int<58>(0), ap_int<58>(0));
        sum_ = mul_add<FLAGS>(a, b, init || first_ ? none : sum_);
        first_ = false;
        return sum_;
    }

private:
    C_t sum_;
    bool first_ = true;
};
template <int64_t FLAGS>
class cascade {
public:
    R_t mul_add(A_t a, B_t b, C_t c) {
        R_t r;
        r.acout = a_.next(a);
        r.bcout = b_.next(b);
        r.pcout = dspcplx::mul_add<FLAGS>(r.acout, r.bcout, c);
        return r;
    }

private:
    ip_dsp_state::delay<A_t, (FLAGS & REG_A1) != 0 && (FLAGS & REG_A2) != 0> a_;
    ip_dsp_state::delay<B_t, (FLAGS & REG_B1) != 0 && (FLAGS & REG_B2) != 0> b_;
};
}  // namespace dspcplx
}  // namespace hls
#endif
