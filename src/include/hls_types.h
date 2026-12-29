// SPDX-License-Identifier: MIT
// Types of code that hlsbridge read from a vendor's dialect: channel<T> for hls::stream, and
// ap_int, ap_fixed, ap_axiu and hls:: math under their own names. HLSBRIDGE_TARGET_* selects a
// tool's types; without one, AMD's open simulation headers. Copied beside the converted code.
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

#include <algorithm>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <initializer_list>
#include <type_traits>

#ifndef HLS_TYPES_STAND_IN  // hlsbridge itself reads every design with AMD's types
#ifdef HLSBRIDGE_TARGET_VITIS
#define HLS_TYPES_FOR_VITIS 1
#endif
#ifdef HLSBRIDGE_TARGET_SMARTHLS
#define HLS_TYPES_FOR_SMARTHLS 1
#endif
#ifdef HLSBRIDGE_TARGET_CATAPULT
#define HLS_TYPES_FOR_CATAPULT 1
#endif
#ifdef HLSBRIDGE_TARGET_ALTERA
#define HLS_TYPES_FOR_ALTERA 1
#endif
#endif
#if defined(HLS_TYPES_FOR_VITIS) && defined(__has_include)
#if __has_include(<hls_stream.h>)
#define HLS_TYPES_VITIS 1
#endif
#endif
#if defined(HLS_TYPES_FOR_ALTERA) && defined(__has_include)
#if __has_include(<sycl/ext/altera/fpga_extensions.hpp>)
#define HLS_TYPES_ALTERA 1
#endif
#endif

// Output for the C test only: a kernel for a chip cannot print.
#ifdef __SYCL_DEVICE_ONLY__
#define HLS_HOST(...)
#else
#define HLS_HOST(...) __VA_ARGS__
#endif

// Numbers.
#if defined(HLS_TYPES_FOR_ALTERA) || defined(HLS_TYPES_FOR_CATAPULT)
#ifdef HLS_TYPES_ALTERA
#include <sycl/ext/altera/ac_types/ac_fixed.hpp>
#include <sycl/ext/altera/ac_types/ac_int.hpp>
#include <sycl/ext/altera/fpga_extensions.hpp>
#include <sycl/sycl.hpp>
#else
#include <ac_fixed.h>
#include <ac_int.h>
#endif

// Bits hi to lo of an ac_int or ac_fixed of W bits; assigning changes them.
template <int W, class V>
class hls_bits {
public:
    typedef ac_int<W, false> bits;
    hls_bits(V& v, int hi, int lo) : v_(v), hi_(hi), lo_(lo) {}
    hls_bits(const hls_bits&) = default;
    bits get() const { return bits(all() >> lo_) & mask(); }
    int length() const { return hi_ - lo_ + 1; }
    operator bits() const { return get(); }
    operator unsigned long long() const { return get().to_uint64(); }
    int to_int() const { return get().to_int(); }
    unsigned to_uint() const { return get().to_uint(); }
    template <class T>
    hls_bits& operator=(const T& x) {
        return set(bits(x));
    }
    hls_bits& operator=(const hls_bits& x) { return set(x.get()); }
    template <int W2, class V2>
    hls_bits& operator=(const hls_bits<W2, V2>& x) {
        return set(bits(x.get()));
    }

private:
    bits all() const { return v_.template slc<W>(0); }
    bits mask() const {
        const bits ones = ~bits(0);
        return ones >> (W - 1 - (hi_ - lo_));
    }
    hls_bits& set(const bits& x) {
        const bits place = mask() << lo_;
        const bits kept = all() & bits(~place);
        const bits added = bits(x & mask()) << lo_;
        v_.set_slc(0, bits(kept | added));
        return *this;
    }
    V& v_;
    int hi_;
    int lo_;
};

// One bit, which can be a piece of (a, b, c) too.
template <class V>
struct hls_bit : V::ac_bitref {
    typedef typename V::ac_bitref base;
    hls_bit(const base& b) : base(b) {}
    hls_bit(const hls_bit&) = default;
    template <class T>
    hls_bit& operator=(const T& x) {
        base::operator=(x);
        return *this;
    }
    hls_bit& operator=(const hls_bit& x) { return *this = bool(x); }
};
// ac_int with ap_int's ranges and its implicit conversion to a C integer. An expression such as a +
// b is a plain ac_int: it has neither, and the compiler says so.
#define HLS_TYPES_INT(NAME, SIGNED, C_INT, TO_C)                                     \
    template <int W>                                                                 \
    struct NAME : ac_int<W, SIGNED> {                                                \
        typedef ac_int<W, SIGNED> base;                                              \
        NAME() {}                                                                    \
        template <class T>                                                           \
        NAME(const T& v) : base(v) {}                                                \
        template <int W2, class V2>                                                  \
        NAME(const hls_bits<W2, V2>& v) : base(v.get()) {}                           \
        template <int W2, int I2, bool S2, ac_q_mode Q2, ac_o_mode O2>               \
        NAME(const ac_fixed<W2, I2, S2, Q2, O2>& v) : base(v.to_ac_int()) {}         \
        operator C_INT() const { return this->TO_C(); }                              \
        hls_bits<W, base> range(int hi, int lo) const {                              \
            return hls_bits<W, base>(const_cast<NAME&>(*this), hi, lo);              \
        }                                                                            \
        hls_bits<W, base> operator()(int hi, int lo) const { return range(hi, lo); } \
        void b_not() { *this = base(this->bit_complement()); }                       \
        hls_bit<base> operator[](int i) { return base::operator[](i); }              \
        bool operator[](int i) const { return base::operator[](i); }                 \
        static constexpr int length() { return W; }                                  \
        bool test(int i) const { return (*this)[i]; }                                \
        bool get_bit(int i) const { return (*this)[i]; }                             \
        void set_bit(int i, bool v) { (*this)[i] = v; }                              \
        void set(int i) { set_bit(i, true); }                                        \
        void clear(int i) { set_bit(i, false); }                                     \
        void invert(int i) { set_bit(i, !test(i)); }                                 \
    };
HLS_TYPES_INT(ap_int, true, long long, to_int64)
HLS_TYPES_INT(ap_uint, false, unsigned long long, to_uint64)
#undef HLS_TYPES_INT

// (a, b, c) joins bits, a at the top. Without this, C++ would take c alone.
template <class T, class NONE = void>
struct hls_piece {
    static constexpr int width = 0;
};
template <class T>
struct hls_piece<T, typename std::enable_if<std::is_integral<T>::value>::type> {
    static constexpr int width = std::is_same<T, bool>::value ? 1 : 8 * int(sizeof(T));
    static constexpr bool own = false;
    static ac_int<width, false> get(T v) { return v; }
    static int length(T) { return width; }
};
template <int W, bool S>
struct hls_piece<ac_int<W, S>, void> {
    static constexpr int width = W;
    static constexpr bool own = true;
    static ac_int<W, false> get(const ac_int<W, S>& v) { return v; }
    static int length(const ac_int<W, S>&) { return W; }
};
template <int W>
struct hls_piece<ap_int<W>, void> : hls_piece<ac_int<W, true>> {};
template <int W>
struct hls_piece<ap_uint<W>, void> : hls_piece<ac_int<W, false>> {};
template <int W, class V>
struct hls_piece<hls_bits<W, V>, void> {
    static constexpr int width = W;
    static constexpr bool own = true;
    static ac_int<W, false> get(const hls_bits<W, V>& v) { return v.get(); }
    static int length(const hls_bits<W, V>& v) { return v.length(); }
};
template <class V>
struct hls_piece<hls_bit<V>, void> {
    static constexpr int width = 1;
    static constexpr bool own = true;
    static ac_int<1, false> get(const hls_bit<V>& v) { return bool(v); }
    static int length(const hls_bit<V>&) { return 1; }
};
// The length can be less than the type tells: a range's is only known when the code runs.
template <int W>
struct hls_joined : ap_uint<W> {
    int bits;
    template <class T>
    hls_joined(const T& v, int n) : ap_uint<W>(v), bits(n) {}
    hls_joined(const hls_joined&) = default;
    template <class T>
    void operator=(const T&) = delete;  // (a, b) = c: write one assignment for each
};
template <int W>
struct hls_piece<hls_joined<W>, void> {
    static constexpr int width = W;
    static constexpr bool own = true;
    static ac_int<W, false> get(const hls_joined<W>& v) { return v; }
    static int length(const hls_joined<W>& v) { return v.bits; }
};
template <
    class A, class B, class PA = hls_piece<A>, class PB = hls_piece<B>,
    class = typename std::enable_if<(PA::width > 0 && PB::width > 0 && (PA::own || PB::own))>::type>
hls_joined<PA::width + PB::width> operator,(const A& a, const B& b) {
    typedef ac_int<PA::width + PB::width, false> all;
    return {all((all(PA::get(a)) << PB::length(b)) | all(PB::get(b))),
            PA::length(a) + PB::length(b)};
}

#define AP_RND AC_RND
#define AP_RND_ZERO AC_RND_ZERO
#define AP_RND_MIN_INF AC_RND_MIN_INF
#define AP_RND_INF AC_RND_INF
#define AP_RND_CONV AC_RND_CONV
#define AP_TRN AC_TRN
#define AP_TRN_ZERO AC_TRN_ZERO
#define AP_WRAP AC_WRAP
#define AP_SAT AC_SAT
#define AP_SAT_ZERO AC_SAT_ZERO
#define AP_SAT_SYM AC_SAT_SYM
#define HLS_TYPES_FIXED(NAME, SIGNED)                                                           \
    template <int W, int I, ac_q_mode Q = AC_TRN, ac_o_mode O = AC_WRAP>                        \
    struct NAME : ac_fixed<W, I, SIGNED, Q, O> {                                                \
        typedef ac_fixed<W, I, SIGNED, Q, O> base;                                              \
        NAME() {}                                                                               \
        template <class T>                                                                      \
        NAME(const T& v) : base(v) {}                                                           \
        template <int W2>                                                                       \
        NAME(const ap_int<W2>& v) : base(ac_int<W2, true>(v)) {}                                \
        template <int W2>                                                                       \
        NAME(const ap_uint<W2>& v) : base(ac_int<W2, false>(v)) {}                              \
        hls_bits<W, base> range(int hi, int lo) const {                                         \
            return hls_bits<W, base>(const_cast<NAME&>(*this), hi, lo);                         \
        }                                                                                       \
        hls_bits<W, base> operator()(int hi, int lo) const { return range(hi, lo); }            \
        /* ac_fixed rounds down here, ap_fixed towards zero. */                                 \
        int to_int() const {                                                                    \
            return ac_fixed<(I > 0 ? I : 0) + 2, (I > 0 ? I : 0) + 2, true, AC_TRN_ZERO>(*this) \
                .to_int();                                                                      \
        }                                                                                       \
        float to_float() const { return static_cast<float>(this->to_double()); }                \
        template <class Out>                                                                    \
        friend auto operator<<(Out& out, const NAME& v) -> decltype(out.flush()) {              \
            char text[64];                                                                      \
            std::snprintf(text, sizeof(text), "%.17g", v.to_double()); /* as ap_fixed prints */ \
            out << text;                                                                        \
            return out;                                                                         \
        }                                                                                       \
    };
HLS_TYPES_FIXED(ap_fixed, true)
HLS_TYPES_FIXED(ap_ufixed, false)
#undef HLS_TYPES_FIXED
#ifdef HLS_TYPES_ALTERA
// ac_fixed has a copy constructor of its own, so SYCL has to be told that copying its bytes is
// fine.
template <int W, int I, ac_q_mode Q, ac_o_mode O>
struct sycl::is_device_copyable<ap_fixed<W, I, Q, O>> : std::true_type {};
template <int W, int I, ac_q_mode Q, ac_o_mode O>
struct sycl::is_device_copyable<ap_ufixed<W, I, Q, O>> : std::true_type {};
#endif
#elif defined(HLS_TYPES_FOR_SMARTHLS)
#include <hls/ap_int.hpp>
#ifndef __AP_INT_H__  // the tests' stand-in brings the global names
#include <hls/ap_fixpt.hpp>
using hls::ap_int;
using hls::ap_uint;
#endif
#else
#include <ap_fixed.h>
#include <ap_int.h>
#endif

// Streams.
#if defined(HLS_TASKS) && !defined(__SYNTHESIS__) && !defined(__SYCL_DEVICE_ONLY__) && \
    !defined(HLS_TYPES_VITIS)
#define HLS_C_TEST 1
#include "hls_tasks.h"
#elif defined(HLS_KERNELS) && !defined(__SYNTHESIS__) && !defined(__SYCL_DEVICE_ONLY__) && \
    !defined(HLS_TYPES_VITIS) && !defined(HLS_TYPES_STAND_IN)
#define HLS_C_TEST 1
#include "hls_turns.h"
#endif
#ifdef HLS_TYPES_VITIS
#include <ap_axi_sdata.h>
#include <hls_math.h>
#include <hls_stream.h>
#include <hls_vector.h>
#ifdef HLS_TASKS
#include <hls_burst_maxi.h>
#if __has_include(<hls_directio.h>)
#include <hls_directio.h>
#endif
#include <hls_np_channel.h>
#include <hls_streamofblocks.h>
#include <hls_task.h>
#endif
template <class T>
using channel = hls::stream<T>;
#else
#if defined(HLS_TYPES_FOR_SMARTHLS)
#include <hls/streaming.hpp>
#if defined(HLS_TASKS) && !defined(HLS_C_TEST)
#include <hls/thread.hpp>
#endif
#ifdef HLS_C_TEST
template <class T>
class channel : public hls::FIFO<T> {
    typedef hls::FIFO<T> base;

public:
    using base::base;
    channel() {}
    T read() {
        while (base::empty() && hls_tasks::wait()) {
        }
        hls_tasks::moved();
        count_ -= count_ > 0;
        return base::read();
    }
    void write(const T& v) {
        hls_tasks::moved();
        hls_tasks::wait_for_room([this] { return count_; });
        base::write(v);
        count_++;
    }
    bool empty() {
        if (base::empty()) {
            hls_tasks::settle();
        }
        return base::empty();
    }

    bool full() {
        return base::full() || !hls_tasks::has_room([this] { return count_; });
    }

private:
    size_t count_ = 0;
};
#else
template <class T>
using channel = hls::FIFO<T>;
#endif
#elif defined(HLS_TYPES_FOR_CATAPULT)
#include <ac_channel.h>
#ifdef HLS_C_TEST
template <class T>
class channel : public ac_channel<T> {
    typedef ac_channel<T> base;

public:
    channel() {}
    T read() {
        while (base::empty() && hls_tasks::wait()) {
        }
        hls_tasks::moved();
        return base::read();
    }
    void read(T& v) { v = read(); }
    bool nb_read(T& v) {
        if (empty()) {
            return false;
        }
        v = read();
        return true;
    }
    void write(const T& v) {
        hls_tasks::moved();
        hls_tasks::wait_for_room([this] { return size_t(base::size()); });
        base::write(v);
    }
    bool nb_write(const T& v) {
        if (!hls_tasks::has_room([this] { return size_t(base::size()); })) {
            return false;
        }
        write(v);
        return true;
    }
    bool available(unsigned n) {
        if (!base::available(n)) {
            hls_tasks::settle();
        }
        return base::available(n);
    }
    unsigned size() {
        hls_tasks::settle();
        return base::size();
    }
    bool empty() { return !available(1); }
};
#else
template <class T>
using channel = ac_channel<T>;
#endif
#else
// For Altera, only the C test uses these: streams between kernels are pipes.
#include <cstdlib>
#include <deque>
template <class T>
class channel {
public:
    channel() {}
    channel(const channel&) = delete;
    channel& operator=(const channel&) = delete;
    void write(const T& v) {
#ifdef HLS_C_TEST
        hls_tasks::moved();
        hls_tasks::wait_for_room([this] { return fifo_.size(); });
#endif
        fifo_.push_back(v);
    }
    T read() {
#ifdef HLS_C_TEST
        while (fifo_.empty() && hls_tasks::wait()) {
        }
        hls_tasks::moved();
#endif
        if (fifo_.empty()) {
            std::fputs("read from an empty stream\n", stderr);
            std::abort();
        }
        const T v = fifo_.front();
        fifo_.pop_front();
        return v;
    }
    void put_back(const T& v) {  // for hls_run: a pipe was full, so nothing moved
#ifdef HLS_C_TEST
        hls_tasks::not_moved();
#endif
        fifo_.push_front(v);
    }
    void read(T& v) { v = read(); }
    bool read_nb(T& v) {
        const bool some = !empty();
        if (some) {
            v = read();
        }
        return some;
    }
    bool write_nb(const T& v) {
#ifdef HLS_C_TEST
        if (!hls_tasks::has_room([this] { return fifo_.size(); })) {
            return false;
        }
#endif
        write(v);
        return true;
    }
    bool empty() const { return size() == 0; }
    bool full() const { return false; }
    size_t size() const {
#ifdef HLS_C_TEST
        if (fifo_.empty()) {
            hls_tasks::settle();
        }
#endif
        return fifo_.size();
    }

private:
    std::deque<T> fifo_;
};
#if defined(HLS_TYPES_ALTERA) && defined(__cpp_concepts)
// Of functions that only differ in what their streams carry, picks the one for this stream.
template <class Stream, class T>
concept hls_carries = std::is_same_v<std::decay_t<decltype(std::declval<Stream&>().read())>, T>;
#endif
#endif
template <class T>
void operator>>(channel<T>& s, T& v) {
    v = s.read();
}
template <class T, class U>
void operator<<(channel<T>& s, const U& v) {
    s.write(T(v));
}

// AXI streams with side channels.
template <class T, int U, int I, int D, int BYTES>
struct hls_axis {
    T data;
    ap_uint<BYTES> keep;
    ap_uint<BYTES> strb;
    ap_uint<(U > 0 ? U : 1)> user;
    ap_uint<1> last;
    ap_uint<(I > 0 ? I : 1)> id;
    ap_uint<(D > 0 ? D : 1)> dest;
};
template <int W, int U = 1, int I = 1, int D = 1>
using ap_axiu = hls_axis<ap_uint<W>, U, I, D, (W + 7) / 8>;
template <int W, int U = 1, int I = 1, int D = 1>
using ap_axis = hls_axis<ap_int<W>, U, I, D, (W + 7) / 8>;

namespace hls {
#ifdef HLS_TYPES_ALTERA
namespace math = sycl;
#else
namespace math = std;
#endif
#define HLS_TYPES_MATH(NAME)                               \
    inline float NAME(float x) { return math::NAME(x); }   \
    inline double NAME(double x) { return math::NAME(x); } \
    inline float NAME##f(float x) { return math::NAME(x); }
HLS_TYPES_MATH(sqrt)
HLS_TYPES_MATH(exp)
HLS_TYPES_MATH(log)
HLS_TYPES_MATH(sin)
HLS_TYPES_MATH(cos)
HLS_TYPES_MATH(tan)
HLS_TYPES_MATH(atan)
HLS_TYPES_MATH(tanh)
HLS_TYPES_MATH(floor)
HLS_TYPES_MATH(ceil)
HLS_TYPES_MATH(fabs)
HLS_TYPES_MATH(round)
#undef HLS_TYPES_MATH
inline bool isnan(float x) { return x != x; }
inline bool isnan(double x) { return x != x; }
inline int __isnan(float x) { return x != x; }  // the name that AMD's vision library uses
inline int __isnan(double x) { return x != x; }

template <class T, size_t U = 0, size_t I = 0, size_t D = 0>
using axis = hls_axis<T, int(U), int(I), int(D), int(sizeof(T))>;

#ifndef AXIS_ENABLE_LAST
#define AXIS_ENABLE_DATA 0b00000001
#define AXIS_ENABLE_DEST 0b00000010
#define AXIS_ENABLE_ID 0b00000100
#define AXIS_ENABLE_KEEP 0b00001000
#define AXIS_ENABLE_LAST 0b00010000
#define AXIS_ENABLE_STRB 0b00100000
#define AXIS_ENABLE_USER 0b01000000
#endif
// A transfer with side channels only.
template <size_t U, int CHANNELS = AXIS_ENABLE_USER | AXIS_ENABLE_LAST>
struct axis_user {
    static_assert(CHANNELS == (AXIS_ENABLE_USER | AXIS_ENABLE_LAST),
                  "hls::axis_user: only with the channels user and last");
    ap_uint<U> user;
    ap_uint<1> last;
    ap_uint<U> get_user() const { return user; }
    void set_user(const ap_uint<U>& v) { user = v; }
    ap_uint<1> get_last() const { return last; }
    void set_last(const ap_uint<1>& v) { last = v; }
};

// N values, with operators on all of them at once.
template <class T, size_t N>
class vector {
public:
    vector() {}
    vector(const T& all) {
        for (size_t i = 0; i < N; i++) {
            v_[i] = all;
        }
    }
    vector(std::initializer_list<T> values) {
        size_t i = 0;
        for (const T& value : values) {
            v_[i++] = value;
        }
    }
    T& operator[](size_t i) { return v_[i]; }
    const T& operator[](size_t i) const { return v_[i]; }
    static constexpr size_t size() { return N; }
    T reduce_add() const {
        T sum = v_[0];
        for (size_t i = 1; i < N; i++) {
            sum += v_[i];
        }
        return sum;
    }
#define HLS_TYPES_VECTOR(OP)                               \
    vector& operator OP##=(const vector & b) {             \
        for (size_t i = 0; i < N; i++) {                   \
            v_[i] = v_[i] OP b.v_[i];                      \
        }                                                  \
        return *this;                                      \
    }                                                      \
    friend vector operator OP(vector a, const vector& b) { \
        a OP## = b;                                        \
        return a;                                          \
    }
    HLS_TYPES_VECTOR(+)
    HLS_TYPES_VECTOR(-)
    HLS_TYPES_VECTOR(*)
    HLS_TYPES_VECTOR(/)
#undef HLS_TYPES_VECTOR

private:
    T v_[N];
};
}  // namespace hls
#endif

#if defined(HLS_TASKS) && !defined(HLS_TYPES_VITIS)
namespace hls {
// Runs a function several times. On a chip, the block has to start itself again.
class autorestart {
public:
    autorestart() {}
    template <class F, class... ARGUMENTS>
    autorestart(int count, F f, ARGUMENTS&&... arguments) {
        (*this)(count, f, arguments...);
    }
    template <class F, class... ARGUMENTS>
    void operator()(int count, F f, ARGUMENTS&&... arguments) {
        for (int i = 0; i < count; i++) {
            f(arguments...);
        }
    }
    bool is_done() const { return true; }
    void wait_for_done() const {}
};
}  // namespace hls
#if defined(HLS_TASKS) && !defined(__SYNTHESIS__) && !defined(__SYCL_DEVICE_ONLY__)
#include <memory>
#include <thread>
#include <vector>
#if defined(HLS_TYPES_VITIS) || !defined(HLS_C_TEST)
namespace hls_tasks {
using std::thread;
using std::this_thread::sleep_for;
}  // namespace hls_tasks
#endif
namespace hls_tasks {
// The runs of a top function that starts itself, beside the test.
class runs {
public:
    template <class F>
    void launch(F code) {
        threads_.push_back(std::make_unique<thread>(code));
    }
    void wait_for_done() {
        for (const auto& t : threads_) {
            t->join();
        }
        threads_.clear();
    }

private:
    std::vector<std::unique_ptr<thread>> threads_;
};
}  // namespace hls_tasks
// The test's side of memory that a top function gets with places in it: each run, or part of one,
// takes the next place from a stream.
template <class T, class PLACES>
class hls_test_memory {
public:
    T* base = nullptr;
    PLACES offset;
    size_t size = 0;

    hls_test_memory() {}
    hls_test_memory(const hls_test_memory&) = delete;
    // Adds a copy of some values. Returns where they start. Call it before a run starts.
    size_t allocate(const T* from, size_t n) {
        const size_t at = held_.size();
        held_.insert(held_.end(), from, from + n);
        base = held_.data();
        size = held_.size();
        return at;
    }
    T* add(const T* from, size_t n) {
        const size_t at = allocate(from, n);
        write_offset(at);
        return base + at;
    }
    void write_offset(size_t at) { offset.write(at); }
    bool valid_offset() { return !offset.empty(); }
    size_t read_size() const { return size; }

private:
    std::vector<T> held_;
};
#endif
// An element of a stream that was an hls::stream_of_blocks.
template <class BLOCK>
struct hls_block {
    BLOCK data;
    operator BLOCK&() { return data; }
    template <class I>
    auto& operator[](I i) {
        return data[i];
    }
    template <class I>
    const auto& operator[](I i) const {
        return data[i];
    }
};
// Where the requests of an hls::burst_maxi are: each read or write takes the next place.
template <int REQUESTS = 16>
class hls_burst {
public:
    void request(size_t at, unsigned n) {
#ifdef HLS_C_TEST
        if (++open_ > REQUESTS) {
            std::fputs("hls_burst: too many requests at a time\n", stderr);
            std::abort();
        }
#endif
        at_[last_] = at;
        left_[last_] = n;
        last_ = last_ == REQUESTS - 1 ? 0 : last_ + 1;
    }
    size_t next() {
        const size_t at = at_[first_]++;
        if (--left_[first_] == 0) {
#ifdef HLS_C_TEST
            open_--;
#endif
            first_ = first_ == REQUESTS - 1 ? 0 : first_ + 1;
        }
        return at;
    }

private:
    size_t at_[REQUESTS];
    unsigned left_[REQUESTS];
    int first_ = 0;
    int last_ = 0;
#ifdef HLS_C_TEST
    int open_ = 0;
#endif
};
#endif
#if defined(HLS_C_TEST) && defined(HLS_TASKS) && !defined(HLS_TYPES_STAND_IN) && \
    !defined(HLS_TYPES_FOR_ALTERA) && !defined(HLS_TYPES_FOR_SMARTHLS) &&        \
    !defined(HLS_TYPES_FOR_CATAPULT)
#include "hls_tasks_amd.h"
#endif
#ifdef HLS_TYPES_STAND_IN  // hlsbridge reads what a chip does
#undef HLS_C_TEST
#endif

// Altera's pipes tell in an argument whether there was a value, or room for one.
template <class STREAM, class OK>
auto hls_try_read(STREAM& s, OK& ok) {
    decltype(s.read()) v{};
#ifdef HLS_TYPES_FOR_SMARTHLS
    ok = !s.empty();
    if (ok) {
        v = s.read();
    }
#elif defined(HLS_TYPES_FOR_CATAPULT)
    ok = s.nb_read(v);
#else
    ok = s.read_nb(v);
#endif
    return v;
}
template <class STREAM, class T, class OK>
void hls_try_write(STREAM& s, const T& v, OK& ok) {
#ifdef HLS_TYPES_FOR_SMARTHLS
    ok = !s.full();
    if (ok) {
        s.write(v);
    }
#elif defined(HLS_TYPES_FOR_CATAPULT)
    ok = s.nb_write(v);
#else
    ok = s.write_nb(v);
#endif
}

// A C integer from any number: sums and products of ac_int do not convert by themselves.
template <class To, class T>
To hls_to(const T& v) {
    return static_cast<To>(v);
}
#if defined(HLS_TYPES_FOR_ALTERA) || defined(HLS_TYPES_FOR_CATAPULT)
template <class To, int W, bool S>
To hls_to(const ac_int<W, S>& v) {
    return static_cast<To>(v.to_int64());
}
#endif

// ac_int's set_slc: as many bits as the value has, from bit low on.
template <class A, int W>
void hls_set_bits(A&& a, int low, const ap_int<W>& v) {
    a.range(low + W - 1, low) = ap_uint<W>(v);
}
template <class A, int W>
void hls_set_bits(A&& a, int low, const ap_uint<W>& v) {
    a.range(low + W - 1, low) = v;
}

// One transfer of an Avalon stream, from Altera's code.
template <class T, bool PACKETS, bool EMPTY>
struct hls_beat {
    T data;
    bool sop;
    bool eop;
    int empty;
    hls_beat() {}
    hls_beat(T d, bool s = false, bool e = false, int n = 0) : data(d), sop(s), eop(e), empty(n) {}
};

#ifdef HLS_TYPES_ALTERA
#include "hls_kernel.h"
#endif

// A vector of SYCL (long8) with its elements one after the other.
template <class T, int N>
struct hls_vec {
    T s[N];
    hls_vec() = default;
    hls_vec(const T& v) {
        for (int i = 0; i < N; i++) {
            s[i] = v;
        }
    }
    T& operator[](int i) { return s[i]; }
    const T& operator[](int i) const { return s[i]; }
#define HLS_VEC_OPERATOR(OP)                                  \
    friend hls_vec operator OP(hls_vec a, const hls_vec& b) { \
        for (int i = 0; i < N; i++) {                         \
            a.s[i] = a.s[i] OP b.s[i];                        \
        }                                                     \
        return a;                                             \
    }
    HLS_VEC_OPERATOR(+)
    HLS_VEC_OPERATOR(-)
    HLS_VEC_OPERATOR(*)
    HLS_VEC_OPERATOR(/)
#undef HLS_VEC_OPERATOR
    static constexpr int size() { return N; }
    friend hls_vec<long, N> operator==(const hls_vec& a, const hls_vec& b) {
        hls_vec<long, N> same;
        for (int i = 0; i < N; i++) {
            same.s[i] = a.s[i] == b.s[i] ? -1 : 0;
        }
        return same;
    }
};

// Results of the calls that a task_sequence made, in their order.
template <class T, int N>
struct hls_results {
    T v[N];
    int first = 0;
    int next = 0;
    void write(const T& x) {
        v[next] = x;
        next = next == N - 1 ? 0 : next + 1;
    }
    T read() {
        const T x = v[first];
        first = first == N - 1 ? 0 : first + 1;
        return x;
    }
};

// Functions of Altera's ac_fixed_math.hpp, calculated with float.
#define HLS_FIXED_FUNCTION(NAME)                             \
    template <class T>                                       \
    float NAME##_fixed(const T& x) {                         \
        return std::NAME(static_cast<float>(x.to_double())); \
    }
HLS_FIXED_FUNCTION(sqrt)
HLS_FIXED_FUNCTION(sin)
HLS_FIXED_FUNCTION(cos)
HLS_FIXED_FUNCTION(exp)
HLS_FIXED_FUNCTION(log)
#undef HLS_FIXED_FUNCTION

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
