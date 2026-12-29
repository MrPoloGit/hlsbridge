// SPDX-License-Identifier: MIT
// Kernels beside a C test (hls_sycl.h). Each kernel has a thread, but only one thread runs at a
// time: a kernel goes on until it ends or waits for a stream, and then the test's side picks the
// next one. So the order is the same each time, and a deadlock is an error.
#pragma once

#include <chrono>
#include <condition_variable>
#include <cstddef>
#include <functional>
#include <mutex>
#include <thread>
#include <utility>

namespace hls_tasks {
class kernel {
public:
    explicit kernel(std::function<void()> code) : code_(std::move(code)) {}
    kernel(const kernel&) = delete;
    // For the test's side: runs the kernel until it waits. False if it has ended.
    bool go_on() {
        std::unique_lock<std::mutex> held(lock_);
        if (!started_) {
            started_ = true;
            std::thread([this] {
                now() = this;
                code_();
                const std::lock_guard<std::mutex> last(lock_);
                ended_ = true;
                its_turn_ = false;
                next_.notify_all();
            }).detach();
        }
        its_turn_ = true;
        next_.notify_all();
        next_.wait(held, [this] { return !its_turn_; });
        return !ended_;
    }
    // For the kernel's side.
    void rest(bool looks = false) {
        looks_ = looks;
        std::unique_lock<std::mutex> held(lock_);
        its_turn_ = false;
        next_.notify_all();
        next_.wait(held, [this] { return its_turn_; });
    }
    static kernel*& now() {  // null in the test
        thread_local kernel* k = nullptr;
        return k;
    }

    // It did not wait for data, but only asked whether there is some.
    bool only_looked() const { return looks_; }

private:
    bool looks_ = false;
    std::function<void()> code_;
    std::mutex lock_;
    std::condition_variable next_;
    bool started_ = false, its_turn_ = false, ended_ = false;
};

inline unsigned long& moves() {  // of data, in all streams
    static unsigned long n = 0;
    return n;
}
inline void moved() { moves()++; }
inline void not_moved() { moves()--; }  // it went back
// A kernel that writes without end must not fill the memory. More only if nothing else goes on.
inline size_t& room() {
    static size_t n = 4096;
    return n;
}
// While Altera's pipes take and give data, a stream that is empty is just that.
inline bool& busy() {
    thread_local bool now = false;
    return now;
}
struct pumping {
    bool before = busy();
    pumping() { busy() = true; }
    ~pumping() { busy() = before; }
};
inline bool wait() {
    if (kernel::now() == nullptr || busy()) {
        return false;
    }
    kernel::now()->rest();
    return true;
}
inline void settle() {
    if (kernel::now() != nullptr && !busy()) {
        kernel::now()->rest(true);
    }
}
template <class SIZE>
void wait_for_room(const SIZE& size) {
    while (size() >= room() && wait()) {
    }
}
template <class SIZE>
bool has_room(const SIZE& size) {
    if (size() >= room()) {
        settle();
    }
    return kernel::now() == nullptr || busy() || size() < room();
}
// How often in a row kernels may look for data without any, before that is a deadlock. Altera's
// compute between two looks, up to 10 s in all.
#ifdef HLS_TYPES_FOR_ALTERA
constexpr int LOOKS = 10000;
#else
constexpr int LOOKS = 1000;
#endif
// For a kernel on Altera's side, which computes by itself: it only waits after a time without data.
class patience {
public:
    void after(bool any) {
        const auto t = std::chrono::steady_clock::now();
        if (any) {
            last_ = t;
        }
        if (kernel::now() != nullptr && t - last_ > std::chrono::milliseconds(1)) {
            kernel::now()->rest(true);
            last_ = std::chrono::steady_clock::now();
        }
    }

private:
    std::chrono::steady_clock::time_point last_ = std::chrono::steady_clock::now();
};
}  // namespace hls_tasks
