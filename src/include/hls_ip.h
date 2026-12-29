// SPDX-License-Identifier: MIT
// What hls_ip_fir.h and hls_ip_fft.h share: reading arrays and streams alike, and the bits of
// ap_fixed.
#pragma once

#include <complex>
#include <iomanip>
#include <iostream>
#include <type_traits>
#include <utility>

#include "hls_types.h"

#if defined(HLS_TYPES_FOR_SMARTHLS)
// Both stand before a loop.
#define HLS_IP_PIPELINE _Pragma("HLS loop pipeline")
#define HLS_IP_UNROLL _Pragma("HLS loop unroll")
#elif defined(HLS_TYPES_FOR_CATAPULT)
#define HLS_IP_PIPELINE _Pragma("hls_pipeline_init_interval 1")
#define HLS_IP_UNROLL _Pragma("hls_unroll yes")
#elif defined(HLS_TYPES_ALTERA)
#define HLS_IP_PIPELINE  // icpx does it by itself
#define HLS_IP_UNROLL _Pragma("unroll")
#else
#define HLS_IP_PIPELINE
#define HLS_IP_UNROLL
#endif

namespace hls_ip {

constexpr int bits_for(unsigned long long n) {  // to count from 0 to n - 1
    int bits = 0;
    while ((1ULL << bits) < n) {
        bits++;
    }
    return bits;
}

// Width and integer bits of a fixed-point type.
template <class T>
struct shape;
#if defined(HLS_TYPES_FOR_ALTERA) || defined(HLS_TYPES_FOR_CATAPULT)
#define HLS_IP_SHAPE(NAME)                            \
    template <int W, int I, ac_q_mode Q, ac_o_mode O> \
    struct shape<NAME<W, I, Q, O>> {                  \
        static constexpr int width = W, whole = I;    \
    };
HLS_IP_SHAPE(ap_fixed)
HLS_IP_SHAPE(ap_ufixed)
#undef HLS_IP_SHAPE
#elif defined(HLS_TYPES_FOR_SMARTHLS) && !defined(__AP_INT_H__)
template <template <int, int, auto, auto> class FIXED, int W, int I, auto Q, auto O>
struct shape<FIXED<W, I, Q, O>> {
    static constexpr int width = W, whole = I;
};
#else
#define HLS_IP_SHAPE(NAME)                                   \
    template <int W, int I, ap_q_mode Q, ap_o_mode O, int N> \
    struct shape<NAME<W, I, Q, O, N>> {                      \
        static constexpr int width = W, whole = I;           \
    };
HLS_IP_SHAPE(ap_fixed)
HLS_IP_SHAPE(ap_ufixed)
#undef HLS_IP_SHAPE
#endif

// A fixed-point number's bits as an integer that keeps the sign, and back.
template <class T>
ap_int<shape<T>::width + 1> to_bits(const T& v) {
    constexpr int W = shape<T>::width;
    const ap_uint<W> bits = v.range(W - 1, 0);
    ap_int<W + 1> all = bits;
    if (v < T(0)) {
        const ap_int<W + 2> wrap = ap_int<W + 2>(1) << W;
        all = ap_int<W + 1>(all - wrap);
    }
    return all;
}
template <class T, int W>
T from_bits(const ap_int<W>& bits) {
    T v = 0;
    const ap_uint<shape<T>::width> kept = bits;
    v.range(shape<T>::width - 1, 0) = kept;
    return v;
}

// An array, a pointer, or anything with read(): channel<T>, or a pipe's port in an Altera kernel.
template <class S>
struct source {
    typedef typename std::decay<decltype(std::declval<S&>().read())>::type item;
    static item get(S& s, int) { return s.read(); }
};
template <class T>
struct source<T*> {
    typedef typename std::remove_const<T>::type item;
    static item get(T* p, int i) { return p[i]; }
};
template <class T, size_t N>
struct source<T[N]> : source<T*> {};
template <class T>
struct source<T* const> : source<T*> {};

template <class D>
struct sink {
    template <class T>
    static void put(D& s, int, const T& v) {
        s.write(v);
    }
};
template <class T>
struct sink<T*> {
    template <class V>
    static void put(T* p, int i, const V& v) {
        p[i] = v;
    }
};
template <class T, size_t N>
struct sink<T[N]> : sink<T*> {};
template <class T>
struct sink<T* const> : sink<T*> {};

// Tells data from a number, such as a length that comes first.
template <class S>
class is_data {
    template <class X>
    static char test(decltype(std::declval<X&>().read())*);
    template <class X>
    static int test(...);

public:
    static constexpr bool value = std::is_pointer<S>::value || std::is_array<S>::value ||
                                  sizeof(test<S>(nullptr)) == sizeof(char);
};
}  // namespace hls_ip
