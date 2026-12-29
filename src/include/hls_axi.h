// SPDX-License-Identifier: MIT
// AXI4 masters for Catapult, written by hlsaxi.py: each AXI4 channel is a stream, whose
// valid, ready and data wires are those of the channel. The block fetches its data from memory
// outside.
//   ar, aw: address in bytes, beats - 1    r: data    w: data, last    b: response
// Fixed, so without wires: INCR bursts, size = one element, all bytes valid, ID 0.
// In a C test, the memory behind the port is the test's own: the address is a pointer.
#pragma once

#include <ac_channel.h>
#include <ac_fixed.h>
#include <ac_int.h>

#include <cstdint>
#ifndef __SYNTHESIS__
#include <cstdio>
#include <cstdlib>
#endif

struct hls_axi_address {
    uint64_t address;
    uint8_t beats_minus_1;
};
template <class T>
struct hls_axi_write {
    T data;
    bool last;
};
struct hls_axi_response {
    uint8_t code;  // 0: fine
};

// Bytes of one element on the bus, and from one element to the next in memory. They differ in a C
// test only: there an ac_int of 128 bits takes 20 bytes.
constexpr int hls_axi_round(int bits, int bytes = 1) {
    return bytes * 8 >= bits ? bytes : hls_axi_round(bits, bytes * 2);
}
template <class T>
constexpr int hls_axi_bytes(const void*) {
    return sizeof(T);
}
template <class T, int W, bool S>
constexpr int hls_axi_bytes(const ac_int<W, S>*) {
    return hls_axi_round(W);
}
template <class T, int W, int I, bool S, ac_q_mode Q, ac_o_mode O>
constexpr int hls_axi_bytes(const ac_fixed<W, I, S, Q, O>*) {
    return hls_axi_round(W);
}
template <class T>
constexpr int hls_axi_step() {
#ifdef __SYNTHESIS__
    return hls_axi_bytes<T>(static_cast<const T*>(nullptr));
#else
    return sizeof(T);
#endif
}

constexpr int HLS_AXI_4K = 4096;   // a burst must not cross such a boundary
constexpr int HLS_AXI_BEATS = 64;  // at most, of the 256 that AXI4 allows
constexpr int HLS_AXI_OPEN = 4;    // write bursts without a response yet

// Beats of the next burst.
template <class T>
int hls_axi_burst(uint64_t address, int64_t left) {
    constexpr int BYTES = hls_axi_bytes<T>(static_cast<const T*>(nullptr));
    static_assert(BYTES <= 128 && (BYTES & (BYTES - 1)) == 0, "no such width in AXI4");
    const int room = (HLS_AXI_4K - static_cast<int>(address % HLS_AXI_4K)) / hls_axi_step<T>();
    const int most = room < 1 ? 1 : room < HLS_AXI_BEATS ? room : HLS_AXI_BEATS;
    return left < most ? static_cast<int>(left) : most;
}

#ifndef __SYNTHESIS__
inline void hls_axi_check(bool good, const char* what) {
    if (!good) {
        std::fprintf(stderr, "AXI4: %s\n", what);
        std::abort();
    }
}
// The memory's side, right after a request. What is announced has to come.
template <class T>
void hls_axi_check(const hls_axi_address& a) {
    const uint64_t last = a.address + (a.beats_minus_1 + 1ull) * hls_axi_step<T>() - 1;
    hls_axi_check(a.beats_minus_1 == 0 || a.address / HLS_AXI_4K == last / HLS_AXI_4K,
                  "a burst crosses 4 KB");
}
template <class T>
void hls_axi_serve_read(ac_channel<hls_axi_address>& ar, ac_channel<T>& r) {
    const hls_axi_address a = ar.read();
    hls_axi_check<T>(a);
    for (int i = 0; i <= a.beats_minus_1; i++) {
        r.write(const_cast<const T*>(reinterpret_cast<T*>(a.address))[i]);
    }
}
template <class T>
void hls_axi_serve_write(ac_channel<hls_axi_address>& aw, ac_channel<hls_axi_write<T>>& w,
                         ac_channel<hls_axi_response>& b) {
    const hls_axi_address a = aw.read();
    hls_axi_check<T>(a);
    for (int i = 0; i <= a.beats_minus_1; i++) {
        const hls_axi_write<T> beat = w.read();
        hls_axi_check(beat.last == (i == a.beats_minus_1), "last is at the wrong beat");
        reinterpret_cast<T*>(a.address)[i] = beat.data;
    }
    b.write(hls_axi_response{0});
}
#endif

// A pointer's address without its port: for functions that only pass it on.
template <class T>
struct hls_pointer {
    uint64_t address;
    explicit hls_pointer(uint64_t a) : address(a) {}
    void operator+=(int64_t n) { address += static_cast<uint64_t>(n) * hls_axi_step<T>(); }
    void operator-=(int64_t n) { *this += -n; }
    void operator++(int) { *this += 1; }
    void operator--(int) { *this += -1; }
    hls_pointer operator+(int64_t n) const {
        return hls_pointer(address + static_cast<uint64_t>(n) * hls_axi_step<T>());
    }
};

template <class T>
T hls_axi_read(ac_channel<hls_axi_address>& ar, ac_channel<T>& r, uint64_t address) {
    ar.write(hls_axi_address{address, 0});
#ifndef __SYNTHESIS__
    hls_axi_serve_read<T>(ar, r);
#endif
    return r.read();
}
template <class T>
void hls_axi_store(ac_channel<hls_axi_address>& aw, ac_channel<hls_axi_write<T>>& w,
                   ac_channel<hls_axi_response>& b, uint64_t address, const T& v) {
    aw.write(hls_axi_address{address, 0});
    w.write(hls_axi_write<T>{v, true});
#ifndef __SYNTHESIS__
    hls_axi_serve_write<T>(aw, w, b);
#endif
    b.read();
}

// One element of memory outside: reads and writes when the code does.
template <class T>
struct hls_axi_element {
    ac_channel<hls_axi_address>& ar;
    ac_channel<T>& r;
    ac_channel<hls_axi_address>& aw;
    ac_channel<hls_axi_write<T>>& w;
    ac_channel<hls_axi_response>& b;
    uint64_t address;
    operator T() const { return hls_axi_read<T>(ar, r, address); }
    T operator=(const T& v) const {
        hls_axi_store<T>(aw, w, b, address, v);
        return v;
    }
    T operator=(const hls_axi_element& other) const { return *this = static_cast<T>(other); }
    template <class V>
    T operator+=(const V& v) const {
        return *this = static_cast<T>(static_cast<T>(*this) + v);
    }
    template <class V>
    T operator-=(const V& v) const {
        return *this = static_cast<T>(static_cast<T>(*this) - v);
    }
};

// Pointers with a port: to read, to write, or both.
template <class T>
struct hls_reader : hls_pointer<T> {
    ac_channel<hls_axi_address>& ar;
    ac_channel<T>& r;
    hls_reader(ac_channel<hls_axi_address>& ar_, ac_channel<T>& r_, uint64_t a)
        : hls_pointer<T>(a), ar(ar_), r(r_) {}
    hls_reader operator+(int64_t n) const {
        return hls_reader(ar, r, this->address + static_cast<uint64_t>(n) * hls_axi_step<T>());
    }
    T operator[](int64_t i) const { return hls_axi_read<T>(ar, r, (*this + i).address); }
    T operator*() const { return (*this)[0]; }
};
template <class T>
struct hls_writer : hls_pointer<T> {
    ac_channel<hls_axi_address>& aw;
    ac_channel<hls_axi_write<T>>& w;
    ac_channel<hls_axi_response>& b;
    struct element {
        ac_channel<hls_axi_address>& aw;
        ac_channel<hls_axi_write<T>>& w;
        ac_channel<hls_axi_response>& b;
        uint64_t address;
        T operator=(const T& v) const {
            hls_axi_store<T>(aw, w, b, address, v);
            return v;
        }
    };
    hls_writer(ac_channel<hls_axi_address>& aw_, ac_channel<hls_axi_write<T>>& w_,
               ac_channel<hls_axi_response>& b_, uint64_t a)
        : hls_pointer<T>(a), aw(aw_), w(w_), b(b_) {}
    hls_writer operator+(int64_t n) const {
        return hls_writer(aw, w, b, this->address + static_cast<uint64_t>(n) * hls_axi_step<T>());
    }
    element operator[](int64_t i) const { return element{aw, w, b, (*this + i).address}; }
    element operator*() const { return (*this)[0]; }
};
template <class T>
struct hls_memory : hls_pointer<T> {
    ac_channel<hls_axi_address>& ar;
    ac_channel<T>& r;
    ac_channel<hls_axi_address>& aw;
    ac_channel<hls_axi_write<T>>& w;
    ac_channel<hls_axi_response>& b;
    typedef hls_axi_element<T> element;
    hls_memory(ac_channel<hls_axi_address>& ar_, ac_channel<T>& r_,
               ac_channel<hls_axi_address>& aw_, ac_channel<hls_axi_write<T>>& w_,
               ac_channel<hls_axi_response>& b_, uint64_t a)
        : hls_pointer<T>(a), ar(ar_), r(r_), aw(aw_), w(w_), b(b_) {}
    hls_memory operator+(int64_t n) const {
        return hls_memory(ar, r, aw, w, b,
                          this->address + static_cast<uint64_t>(n) * hls_axi_step<T>());
    }
    T read(int64_t i) const { return read(*this + i); }
    T read(hls_pointer<T> from) const { return hls_axi_read<T>(ar, r, from.address); }
    element operator[](int64_t i) const { return element{ar, r, aw, w, b, (*this + i).address}; }
    element operator*() const { return (*this)[0]; }
};

// A loop that reads count elements in a row. It asks for a burst while the one before still
// arrives.
template <class T>
class hls_read_burst {
public:
    hls_read_burst(ac_channel<hls_axi_address>& ar, ac_channel<T>& r, hls_pointer<T> from,
                   int64_t count)
        : ar_(ar), r_(r), next_(from.address), left_(count), open_(0), at_(from.address) {}
    // from: the element that the original reads here. Only the C test looks at it.
    T read(hls_pointer<T> from) {
#ifndef __SYNTHESIS__
        hls_axi_check(from.address == at_ && (open_ > 0 || left_ > 0),
                      "the loop reads other elements than announced");
        at_ += hls_axi_step<T>();
#endif
        if (left_ > 0 && open_ <= HLS_AXI_BEATS) {
            const int n = hls_axi_burst<T>(next_, left_);
            ar_.write(hls_axi_address{next_, static_cast<uint8_t>(n - 1)});
            next_ += static_cast<uint64_t>(n) * hls_axi_step<T>();
            left_ -= n;
            open_ += n;
#ifndef __SYNTHESIS__
            hls_axi_serve_read<T>(ar_, r_);
#endif
        }
        open_--;
        return r_.read();
    }
    void finish() {
#ifndef __SYNTHESIS__
        hls_axi_check(left_ <= 0 && open_ == 0, "the loop reads less than announced");
#endif
    }

private:
    ac_channel<hls_axi_address>& ar_;
    ac_channel<T>& r_;
    uint64_t next_;
    int64_t left_;
    int open_;
    uint64_t at_;
};
template <class T>
class hls_write_burst {
public:
    hls_write_burst(ac_channel<hls_axi_address>& aw, ac_channel<hls_axi_write<T>>& w,
                    ac_channel<hls_axi_response>& b, hls_pointer<T> to, int64_t count)
        : aw_(aw),
          w_(w),
          b_(b),
          next_(to.address),
          left_(count),
          beats_(0),
          waiting_(0),
          at_(to.address) {}
    void write(hls_pointer<T> to, const T& v) {
#ifndef __SYNTHESIS__
        hls_axi_check(to.address == at_ && (beats_ > 0 || left_ > 0),
                      "the loop writes other elements than announced");
        at_ += hls_axi_step<T>();
#endif
        if (beats_ == 0) {
            if (waiting_ == HLS_AXI_OPEN) {
                b_.read();
                waiting_--;
            }
            beats_ = hls_axi_burst<T>(next_, left_);
            aw_.write(hls_axi_address{next_, static_cast<uint8_t>(beats_ - 1)});
            next_ += static_cast<uint64_t>(beats_) * hls_axi_step<T>();
            left_ -= beats_;
            waiting_++;
        }
        beats_--;
        w_.write(hls_axi_write<T>{v, beats_ == 0});
#ifndef __SYNTHESIS__
        if (beats_ == 0) {
            hls_axi_serve_write<T>(aw_, w_, b_);
        }
#endif
    }
    void finish() {  // the data is in memory when the function ends
#ifndef __SYNTHESIS__
        hls_axi_check(left_ <= 0 && beats_ == 0, "the loop writes less than announced");
#endif
        while (waiting_ > 0) {
            b_.read();
            waiting_--;
        }
    }

private:
    ac_channel<hls_axi_address>& aw_;
    ac_channel<hls_axi_write<T>>& w_;
    ac_channel<hls_axi_response>& b_;
    uint64_t next_;
    int64_t left_;
    int beats_;
    int waiting_;
    uint64_t at_;
};

// memcpy. Whole elements only.
template <class T>
void hls_axi_load(T* to, const hls_reader<T>& from, int64_t bytes) {
    const int64_t n = bytes / static_cast<int64_t>(sizeof(T));
    hls_read_burst<T> burst(from.ar, from.r, from, n);
#pragma hls_pipeline_init_interval 1
hls_axi_load_loop:
    for (int64_t i = 0; i < n; i++) {
        to[i] = burst.read(from + i);
    }
    burst.finish();
}
template <class T>
void hls_axi_save(const hls_writer<T>& to, const T* from, int64_t bytes) {
    const int64_t n = bytes / static_cast<int64_t>(sizeof(T));
    hls_write_burst<T> burst(to.aw, to.w, to.b, to, n);
#pragma hls_pipeline_init_interval 1
hls_axi_save_loop:
    for (int64_t i = 0; i < n; i++) {
        burst.write(to + i, from[i]);
    }
    burst.finish();
}
template <class T>
void hls_axi_load(T* to, const hls_memory<T>& from, int64_t bytes) {
    hls_axi_load(to, hls_reader<T>(from.ar, from.r, from.address), bytes);
}
template <class T>
void hls_axi_save(const hls_memory<T>& to, const T* from, int64_t bytes) {
    hls_axi_save(hls_writer<T>(to.aw, to.w, to.b, to.address), from, bytes);
}

// Registers on an AXI4-Lite port of 32 bits, where Vitis HLS puts them: 0x00 control (bit 0 starts;
// bit 1 is done, until read; bit 2 idle; bit 3 ready), arguments from 0x10 on. No interrupt, no
// restart by itself.
struct hls_lite_address {
    uint16_t address;
};
struct hls_lite_write {
    uint32_t data;
    uint8_t strobe;
};
struct hls_lite_data {
    uint32_t data;
    uint8_t code;  // 0: fine
};

// A value as it stands in registers.
template <class T>
T hls_from_bits(uint64_t v, const void*) {
    return static_cast<T>(v);
}
template <class T>
T hls_from_bits(uint64_t v, const float*) {
    union {
        uint32_t bits;
        float value;
    } u;
    u.bits = static_cast<uint32_t>(v);
    return u.value;
}
template <class T>
T hls_from_bits(uint64_t v, const double*) {
    union {
        uint64_t bits;
        double value;
    } u;
    u.bits = v;
    return u.value;
}
template <class T, int W, bool S>
T hls_from_bits(uint64_t v, const ac_int<W, S>*) {
    return T(ac_int<W, S>(ac_int<64, false>(v)));
}
template <class T, int W, int I, bool S, ac_q_mode Q, ac_o_mode O>
T hls_from_bits(uint64_t v, const ac_fixed<W, I, S, Q, O>*) {
    ac_fixed<W, I, S, Q, O> x = 0;
    x.set_slc(0, ac_int<W, false>(ac_int<64, false>(v)));
    return T(x);
}
template <class T>
uint64_t hls_to_bits(const T& v, const void*) {
    return static_cast<uint64_t>(v);
}
template <class T>
uint64_t hls_to_bits(const T& v, const float*) {
    union {
        float value;
        uint32_t bits;
    } u;
    u.value = v;
    return u.bits;
}
template <class T>
uint64_t hls_to_bits(const T& v, const double*) {
    union {
        double value;
        uint64_t bits;
    } u;
    u.value = v;
    return u.bits;
}
template <class T, int W, bool S>
uint64_t hls_to_bits(const T& v, const ac_int<W, S>*) {
    return ac_int<64, S>(static_cast<const ac_int<W, S>&>(v)).to_uint64();
}
template <class T, int W, int I, bool S, ac_q_mode Q, ac_o_mode O>
uint64_t hls_to_bits(const T& v, const ac_fixed<W, I, S, Q, O>*) {
    return ac_int<64, false>(static_cast<const ac_fixed<W, I, S, Q, O>&>(v).template slc<W>(0))
        .to_uint64();
}

template <int BYTES>
class hls_registers {
public:
    hls_registers() : running_(false), done_(false) {
#pragma hls_unroll yes
        for (int i = 0; i < BYTES / 4; i++) {
            word_[i] = 0;
        }
    }
    // Answers at most one access. True if it starts the block.
    bool step(ac_channel<hls_lite_address>& aw, ac_channel<hls_lite_write>& w,
              ac_channel<hls_axi_response>& b, ac_channel<hls_lite_address>& ar,
              ac_channel<hls_lite_data>& r) {
        hls_lite_address a;
        bool start = false;
        if (aw.nb_read(a)) {
            const hls_lite_write d = w.read();
            const int at = a.address / 4;
            if (at == 0) {
                start = (d.strobe & 1) != 0 && (d.data & 1) != 0 && !running_;
                running_ = running_ || start;
            } else if (at < BYTES / 4) {
                uint32_t mask = 0;
#pragma hls_unroll yes
                for (int i = 0; i < 4; i++) {
                    mask |= ((d.strobe >> i) & 1) != 0 ? 0xffu << (8 * i) : 0u;
                }
                word_[at] = (word_[at] & ~mask) | (d.data & mask);
            }
            b.write(hls_axi_response{0});
        } else if (ar.nb_read(a)) {
            const int at = a.address / 4;
            uint32_t v = 0;
            if (at == 0) {
                v = (running_ ? 1u : 4u) | (done_ ? 10u : 0u);
                done_ = false;
            } else if (at < BYTES / 4) {
                v = word_[at];
            }
            r.write(hls_lite_data{v, 0});
        }
        return start;
    }
    void finish() {
        running_ = false;
        done_ = true;
    }
    template <class T>
    T get(int address) const {
        const uint64_t high = address / 4 + 1 < BYTES / 4 ? word_[address / 4 + 1] : 0;
        return hls_from_bits<T>(high << 32 | word_[address / 4], static_cast<const T*>(nullptr));
    }
    template <class T>
    void put(int address, const T& v) {
        const uint64_t bits = hls_to_bits(v, static_cast<const T*>(nullptr));
        word_[address / 4] = static_cast<uint32_t>(bits);
        if (address / 4 + 1 < BYTES / 4 && sizeof(T) > 4) {
            word_[address / 4 + 1] = static_cast<uint32_t>(bits >> 32);
        }
    }

private:
    uint32_t word_[BYTES / 4];
    bool running_, done_;
};

#ifndef __SYNTHESIS__
// The host's side in a C test. run() lets the design work once.
template <class RUN>
struct hls_lite_host {
    ac_channel<hls_lite_address>& aw;
    ac_channel<hls_lite_write>& w;
    ac_channel<hls_axi_response>& b;
    ac_channel<hls_lite_address>& ar;
    ac_channel<hls_lite_data>& r;
    RUN& run;
    void write(int address, uint32_t v) {
        aw.write(hls_lite_address{static_cast<uint16_t>(address)});
        w.write(hls_lite_write{v, 15});
        run();
        b.read();
    }
    uint32_t read(int address) {
        ar.write(hls_lite_address{static_cast<uint16_t>(address)});
        run();
        return r.read().data;
    }
    template <class T>
    void put(int address, const T& v) {
        const uint64_t bits = hls_to_bits(v, static_cast<const T*>(nullptr));
        write(address, static_cast<uint32_t>(bits));
        if (sizeof(T) > 4) {
            write(address + 4, static_cast<uint32_t>(bits >> 32));
        }
    }
    template <class T>
    T get(int address) {
        const uint64_t low = read(address);
        const uint64_t high = sizeof(T) > 4 ? read(address + 4) : 0;
        return hls_from_bits<T>(high << 32 | low, static_cast<const T*>(nullptr));
    }
    void start_and_wait() {
        write(0, 1);
        while ((read(0) & 2) == 0) {
        }
    }
};
#endif
