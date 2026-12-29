// SPDX-License-Identifier: MIT
// AMD's tasks and channels under their own names, for a C test without AMD's headers.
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

#include <deque>
#include <memory>
#include <type_traits>
#include <utility>

#ifndef HLS_STREAM
#define HLS_STREAM channel
#endif
#ifndef hls_thread_local
#define hls_thread_local static
#endif
#define HLS_TASK hls_thread_local hls::task
#define HLS_TASK_STREAM hls_thread_local hls::stream
#define HLS_TASK_STREAM_OF_BLOCKS hls_thread_local hls::stream_of_blocks
#define HLS_TASK_MERGE hls_thread_local hls::merge
#define HLS_TASK_SPLIT hls_thread_local hls::split

namespace hls {
class task {
    template <class T>
    static typename std::enable_if<std::is_class<T>::value || std::is_array<T>::value,
                                   std::reference_wrapper<T>>::type
    keep(T& v) {
        return std::ref(v);
    }
    template <class T>
    static typename std::enable_if<!std::is_class<T>::value && !std::is_array<T>::value, T>::type
    keep(T& v) {
        return v;
    }
    template <class T, size_t N>
    static T* keep(T (&v)[N]) {
        return v;
    }

public:
    task() {}
    template <class F, class... ARGUMENTS>
    explicit task(F&& f, ARGUMENTS&&... arguments) {
        (*this)(f, arguments...);
    }
    template <class F, class... ARGUMENTS>
    void operator()(F&& f, ARGUMENTS&&... arguments) {
        if (!runs_) {
            runs_ = true;
            hls_tasks::start(std::bind(f, keep(arguments)...));
        }
    }

private:
    bool runs_ = false;
};

// Streams with only some of the wires; in a C test they are streams.
template <class T>
struct ap_hs : HLS_STREAM<T> {
    bool valid() { return !this->empty(); }
};
template <class T>
struct ap_vld : HLS_STREAM<T> {
    bool valid() { return !this->empty(); }
};
template <class T>
struct ap_ack : HLS_STREAM<T> {};
template <class T>
struct ap_none {  // no wires: whatever is there
    T read() const { return v_; }
    void write(const T& v) { v_ = v; }

private:
    T v_ = T();
};

// The streams live as long as the thread that serves them.
template <class T, int INS, int OUTS>
struct hls_junction {
    HLS_STREAM<T> in[INS];
    HLS_STREAM<T> out[OUTS];
};
template <class T, int N, bool ANY>
struct hls_split {
    std::shared_ptr<hls_junction<T, 1, N>> all = std::make_shared<hls_junction<T, 1, N>>();
    HLS_STREAM<T>& in = all->in[0];
    HLS_STREAM<T> (&out)[N] = all->out;
    hls_split() {
        auto s = all;
        int at = 0;
        hls_tasks::start([s, at]() mutable {
            s->out[at].write(s->in[0].read());
            at = at == N - 1 ? 0 : at + 1;
        });
    }
    explicit hls_split(const char*) : hls_split() {}
};
template <class T, int N, bool ANY>
struct hls_merge {
    std::shared_ptr<hls_junction<T, N, 1>> all = std::make_shared<hls_junction<T, N, 1>>();
    HLS_STREAM<T> (&in)[N] = all->in;
    HLS_STREAM<T>& out = all->out[0];
    hls_merge() {
        auto s = all;
        int at = 0;
        hls_tasks::start([s, at]() mutable {
            T v;
            if (!ANY) {
                s->out[0].write(s->in[at].read());
            } else if (s->in[at].read_nb(v)) {
                s->out[0].write(v);
            }
            at = at == N - 1 ? 0 : at + 1;
        });
    }
    explicit hls_merge(const char*) : hls_merge() {}
};
namespace split {
template <class T, unsigned N, unsigned DEPTH = 2, unsigned MORE = 0>
using round_robin = hls_split<T, int(N), false>;
template <class T, unsigned N, unsigned DEPTH = 2>
using load_balance = hls_split<T, int(N), true>;
}  // namespace split
namespace merge {
template <class T, unsigned N, unsigned DEPTH = 2, unsigned MORE = 0>
using round_robin = hls_merge<T, int(N), false>;
template <class T, unsigned N, unsigned DEPTH = 2>
using load_balance = hls_merge<T, int(N), true>;
}  // namespace merge

// A stream whose elements are arrays, filled and read in place.
template <class BLOCK>
struct hls_block_of {
    BLOCK data;
};
template <class BLOCK, int DEPTH = 2>
class stream_of_blocks;
template <class BLOCK>
class stream_of_blocks<BLOCK, 2> {
public:
    stream_of_blocks() {}
    explicit stream_of_blocks(const char*) {}
    bool empty() { return blocks.empty(); }
    bool full() { return false; }
    HLS_STREAM<hls_block_of<BLOCK>> blocks;
};
template <class BLOCK, int DEPTH>
class stream_of_blocks : public stream_of_blocks<BLOCK, 2> {
public:
    using stream_of_blocks<BLOCK, 2>::stream_of_blocks;
};
template <class BLOCK>
class write_lock {
public:
    explicit write_lock(stream_of_blocks<BLOCK>& s) : s_(s.blocks) {}
    ~write_lock() { s_.write(block_); }
    write_lock(const write_lock&) = delete;
    operator BLOCK&() { return block_.data; }
    template <class I>
    auto& operator[](I i) {
        return block_.data[i];
    }

private:
    HLS_STREAM<hls_block_of<BLOCK>>& s_;
    hls_block_of<BLOCK> block_;
};
template <class BLOCK>
class read_lock {
public:
    explicit read_lock(stream_of_blocks<BLOCK>& s) : block_(s.blocks.read()) {}
    read_lock(const read_lock&) = delete;
    operator BLOCK&() { return block_.data; }
    template <class I>
    auto& operator[](I i) {
        return block_.data[i];
    }

private:
    hls_block_of<BLOCK> block_;
};

// Memory with bursts that the design asks for itself. Copies share their requests.
template <class T>
class burst_maxi {
public:
    burst_maxi(T* memory) : memory_(memory) {}
    void read_request(size_t at, unsigned n) { add(asked_->reads, at, n); }
    T read() { return memory_[take(asked_->reads)]; }
    void write_request(size_t at, unsigned n) { add(asked_->writes, at, n); }
    void write(const T& v) { memory_[take(asked_->writes)] = v; }
    void write_response() {}

private:
    struct requests {
        std::deque<size_t> reads;
        std::deque<size_t> writes;
    };
    static void add(std::deque<size_t>& to, size_t at, unsigned n) {
        for (unsigned i = 0; i < n; i++) {
            to.push_back(at + i);
        }
    }
    static size_t take(std::deque<size_t>& from) {
        if (from.empty()) {
            std::fputs("hls::burst_maxi: more data than was asked for\n", stderr);
            std::abort();
        }
        const size_t at = from.front();
        from.pop_front();
        return at;
    }
    T* memory_;
    std::shared_ptr<requests> asked_ = std::make_shared<requests>();
};
}  // namespace hls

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
