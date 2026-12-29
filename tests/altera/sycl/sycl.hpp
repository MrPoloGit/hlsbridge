// SPDX-License-Identifier: MIT
// Stands in for the parts of SYCL that code from hlskernel.py uses. Kernels run as threads and
// pipes have their real capacity, so a design that would hang does so here too.
#pragma once

#include <atomic>
#include <cmath>
#include <condition_variable>
#include <cstdlib>
#include <deque>
#include <memory>
#include <mutex>
#include <thread>
#include <type_traits>

namespace sycl {

using std::atan, std::ceil, std::cos, std::exp, std::fabs, std::floor, std::log, std::round,
    std::sin, std::sqrt, std::tan, std::tanh;

template <class T>
struct is_device_copyable : std::is_trivially_copyable<T> {};

namespace info {
enum class event_command_status { running, complete };
namespace event {
struct command_execution_status {};
}  // namespace event
}  // namespace info

class event {
public:
    explicit event(std::shared_ptr<std::atomic<bool>> done) : done_(std::move(done)) {}
    template <class What>
    info::event_command_status get_info() const {
        return *done_ ? info::event_command_status::complete : info::event_command_status::running;
    }

private:
    std::shared_ptr<std::atomic<bool>> done_;
};

class queue {
public:
    template <class Kernel>
    event single_task(const Kernel& kernel) {
        const auto done = std::make_shared<std::atomic<bool>>(false);
        std::thread([kernel, done] {
            kernel();
            *done = true;
        }).detach();
        return event(done);
    }
};

template <class T>
T* malloc_shared(size_t n, const queue&) {
    return static_cast<T*>(std::calloc(n, sizeof(T)));
}
inline void free(void* p, const queue&) { std::free(p); }

namespace ext::oneapi::experimental {

struct device_image_scope_t {};
struct host_access_none_t {};
inline constexpr device_image_scope_t device_image_scope;
inline constexpr host_access_none_t host_access_none;
template <class... Property>
struct properties {
    explicit properties(Property...) {}
};

template <class T, class Properties>
class device_global {
public:
    template <class... First>
    consteval explicit device_global(First... first) : value_{first...} {}
    T& get() { return value_; }

private:
    T value_;
};

template <class T, class Properties>
class annotated_arg {
public:
    annotated_arg(T v) : value_(v) {}
    operator T() const { return value_; }

private:
    T value_;
};

}  // namespace ext::oneapi::experimental

namespace ext::altera::experimental {

template <int N>
struct number {};
template <int N>
inline constexpr number<N> buffer_location{};
template <int N>
inline constexpr number<N> awidth{};
template <int N>
inline constexpr number<N> dwidth{};
template <int N>
inline constexpr number<N> maxburst{};
inline constexpr number<0> wait_request_requested{};

template <class Id, class T, int CAPACITY>
class pipe {
public:
    // In kernels.
    static T read() {
        std::unique_lock<std::mutex> lock(mutex_);
        changed_.wait(lock, [] { return !fifo_.empty(); });
        return take();
    }
    static T read(bool& ok) {
        const std::lock_guard<std::mutex> lock(mutex_);
        ok = !fifo_.empty();
        return ok ? take() : T();
    }
    static void write(const T& v) {
        std::unique_lock<std::mutex> lock(mutex_);
        changed_.wait(lock, [] { return fifo_.size() < SIZE; });
        put(v);
    }
    static void write(const T& v, bool& ok) {
        const std::lock_guard<std::mutex> lock(mutex_);
        ok = fifo_.size() < SIZE;
        if (ok) {
            put(v);
        }
    }
    // On the host.
    static T read(queue&, bool& ok) { return read(ok); }
    static void write(queue&, const T& v, bool& ok) {
        const std::lock_guard<std::mutex> lock(mutex_);
        ok = fifo_.size() < SIZE;
        if (ok) {
            put(v);
        }
    }

private:
    static constexpr size_t SIZE = CAPACITY > 0 ? CAPACITY : 1;
    static T take() {
        const T v = fifo_.front();
        fifo_.pop_front();
        changed_.notify_all();
        return v;
    }
    static void put(const T& v) {
        fifo_.push_back(v);
        changed_.notify_all();
    }
    // Never deleted: kernels that never end still wait when the program ends.
    static inline std::mutex& mutex_ = *new std::mutex;
    static inline std::condition_variable& changed_ = *new std::condition_variable;
    static inline std::deque<T>& fifo_ = *new std::deque<T>;
};

// Tasks run as threads too.
template <auto& f>
class task_sequence;
template <class... T, void (&f)(T...)>
class task_sequence<f> {
public:
    task_sequence() = default;
    task_sequence(const task_sequence&) = delete;
    task_sequence& operator=(const task_sequence&) = delete;
    ~task_sequence() {
        while (!running_.empty()) {
            get();
        }
    }
    void async(T... v) { running_.emplace_back(f, v...); }
    void get() {
        running_.front().join();
        running_.pop_front();
    }

private:
    std::deque<std::thread> running_;
};

}  // namespace ext::altera::experimental
namespace ext::altera {
using experimental::pipe;
}
}  // namespace sycl
