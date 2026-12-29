// SPDX-License-Identifier: MIT
// Stands in for the SmartHLS header of this name (see ap_int.hpp). Depth is not enforced, because
// the host tests run dataflow functions one after another.
#pragma once

#include <cstdio>
#include <cstdlib>
#include <deque>

namespace hls {

template <class T, bool PACK = false>
class FIFO {
public:
    FIFO() {}
    explicit FIFO(unsigned) {}
    void setDepth(unsigned) {}
    void write(T v) { fifo_.push_back(v); }
    T read() {
        if (fifo_.empty()) {
            std::fputs("read from an empty FIFO\n", stderr);
            std::abort();
        }
        const T v = fifo_.front();
        fifo_.pop_front();
        return v;
    }
    bool empty() const { return fifo_.empty(); }
    bool full() const { return false; }

private:
    std::deque<T> fifo_;
};

}  // namespace hls
