// SPDX-License-Identifier: MIT
// For the SYCL code that hlskernel.py writes: pipes that pass as streams, tasks for the calls
// of a dataflow function, static variables, and hls_run, which runs kernels for a C test.
#pragma once

#include <algorithm>
#include <cstddef>
#include <functional>
#include <sycl/ext/altera/fpga_extensions.hpp>
#include <sycl/sycl.hpp>
#include <type_traits>
#include <vector>
#ifdef HLS_TASKS
#include "hls_tasks.h"
#endif
#if __has_include(<sycl/ext/altera/experimental/task_sequence.hpp>)
#include <sycl/ext/altera/experimental/task_sequence.hpp>
#endif

// Between kernels and tasks. Id can be a type inside a function.
template <class Id, class T, int CAPACITY>
using hls_pipe = sycl::ext::altera::pipe<Id, T, CAPACITY>;
// The host can use it too. Id has to be a type outside all functions.
template <class Id, class T, int CAPACITY>
using hls_host_pipe = sycl::ext::altera::experimental::pipe<Id, T, CAPACITY>;
// Such a pipe under a name of its own. Intel's emulator (2025.0) fails on a kernel with tasks if
// the name of a port's type contains Id.
template <class Pipe>
struct hls_named_pipe {
    template <class... Args>
    static auto read(Args&&... args) {
        return Pipe::read(args...);
    }
    template <class... Args>
    static void write(Args&&... args) {
        Pipe::write(args...);
    }
};
template <auto N>
using hls_value = std::integral_constant<decltype(N), N>;

template <class T, size_t N>
using hls_row = T[N];

// A static variable of a function: on-chip memory that keeps its value from one run to the next. Id
// is a type of its own for each variable. First values need C++20.
template <class T>
using hls_kept = sycl::ext::oneapi::experimental::device_global<
    T, decltype(sycl::ext::oneapi::experimental::properties(
           sycl::ext::oneapi::experimental::device_image_scope,
           sycl::ext::oneapi::experimental::host_access_none))>;
template <class Id, class T, auto... FIRST>  // outside the struct: SYCL refuses it as a member
inline hls_kept<T> hls_static_memory{static_cast<std::remove_all_extents_t<T>>(FIRST)...};
template <class Id, class T, auto... FIRST>
struct hls_static {
    static T& get() { return hls_static_memory<Id, T, FIRST...>.get(); }
};
template <class T>
void hls_copy(T& to, const T& from) {
    to = from;
}
template <class T, size_t N>
void hls_copy(T (&to)[N], const T (&from)[N]) {
    for (size_t i = 0; i < N; i++) {
        hls_copy(to[i], from[i]);
    }
}
// The same for a class whose first value is all zero bits. For any other first value, the first run
// calls ``set``, as C++ does.
template <class Id>
class hls_done;
template <class T>
struct hls_words {
    unsigned long long word[(sizeof(T) + 7) / 8];
};
template <class Id, class T>
struct hls_static_object {
    static_assert(alignof(T) <= alignof(hls_words<T>), "write this variable by hand");
    static_assert(std::is_trivially_destructible_v<T>, "write this variable by hand");
    static T& get() { return reinterpret_cast<T&>(hls_static_memory<Id, hls_words<T>>.get()); }
    template <class F>
    static T& first(const F& set) {
        bool& done = hls_static<hls_done<Id>, bool>::get();
        if (!done) {
            set(get());
            done = true;
        }
        return get();
    }
};

// A pointer to memory outside: one interface for each number, as wide as one element. Without this,
// Altera's compiler gives all pointers one interface of 64 bits, and cuts wider elements up.
template <class T, int INTERFACE>
struct hls_outside_of {
    static constexpr int BITS = 8 * sizeof(T);
    static constexpr bool FITS = BITS <= 1024 && (BITS & (BITS - 1)) == 0;
    static auto pick() {
        namespace intel = sycl::ext::altera::experimental;
        namespace oneapi = sycl::ext::oneapi::experimental;
        if constexpr (FITS) {
            using all = decltype(oneapi::properties(
                intel::buffer_location<INTERFACE>, intel::dwidth<BITS>, intel::awidth<41>,
                intel::maxburst<16>, intel::wait_request_requested));
            return std::type_identity<oneapi::annotated_arg<T*, all>>();
        } else {
            return std::type_identity<T*>();
        }
    }
    using type = typename decltype(pick())::type;
};
template <class T, int INTERFACE>
using hls_outside = typename hls_outside_of<T, INTERFACE>::type;

// Passes a pipe to a function that takes a stream.
template <class Pipe>
struct hls_port {
    auto read() const { return Pipe::read(); }
    template <class T>
    void read(T& v) const {
        v = Pipe::read();
    }
    template <class T>
    bool read_nb(T& v) const {
        bool some = false;
        const auto x = Pipe::read(some);
        if (some) {
            v = x;
        }
        return some;
    }
    template <class T>
    void write(const T& v) const {
        Pipe::write(v);
    }
    template <class T>
    bool write_nb(const T& v) const {
        bool ok = false;
        Pipe::write(v, ok);
        return ok;
    }
};
// The same for code that asks whether the stream is empty: that takes the next value and keeps it.
template <class Pipe>
struct hls_port_peek {
    decltype(Pipe::read()) next;
    bool some = false;
    bool empty() {
        if (!some) {
            next = Pipe::read(some);
        }
        return !some;
    }
    auto read() {
        if (some) {
            some = false;
            return next;
        }
        return Pipe::read();
    }
    template <class T>
    void read(T& v) {
        v = read();
    }
    template <class T>
    bool read_nb(T& v) {
        if (empty()) {
            return false;
        }
        v = read();
        return true;
    }
};
template <class Pipe, class T>
void operator>>(hls_port_peek<Pipe>& s, T& v) {
    v = s.read();
}

// An array of streams. A kernel picks the pipe when it runs.
template <class Id, int INDEX>
class hls_nth;
template <class Id, class T, int CAPACITY>
struct hls_pipes {
    template <int INDEX>
    using at = hls_pipe<hls_nth<Id, INDEX>, T, CAPACITY>;
};
template <class Id, class T, int CAPACITY>
struct hls_host_pipes {
    template <int INDEX>
    using at = hls_host_pipe<hls_nth<Id, INDEX>, T, CAPACITY>;
};
// Written without a function that calls a lambda with the pipe: that crashes Intel's emulator
// (2025.0).
template <class Pipes, int N>
struct hls_port_at {
    int index;
    template <int I = 0>
    auto read() const {
        if constexpr (I + 1 < N) {
            if (index != I) {
                return read<I + 1>();
            }
        }
        return Pipes::template at<I>::read();
    }
    template <class T>
    void read(T& v) const {
        v = read();
    }
    template <int I = 0, class T>
    bool read_nb(T& v) const {
        if constexpr (I + 1 < N) {
            if (index != I) {
                return read_nb<I + 1>(v);
            }
        }
        return hls_port<typename Pipes::template at<I>>().read_nb(v);
    }
    template <int I = 0, class T>
    void write(const T& v) const {
        if constexpr (I + 1 < N) {
            if (index != I) {
                write<I + 1>(v);
                return;
            }
        }
        Pipes::template at<I>::write(v);
    }
    template <int I = 0, class T>
    bool write_nb(const T& v) const {
        if constexpr (I + 1 < N) {
            if (index != I) {
                return write_nb<I + 1>(v);
            }
        }
        return hls_port<typename Pipes::template at<I>>().write_nb(v);
    }
};
template <class Pipes, int N>
struct hls_ports {
    hls_port_at<Pipes, N> operator[](int i) const { return {i}; }
    // In hls_parallel the index is a type, and so is the pipe.
    template <int I>
    hls_port<typename Pipes::template at<I>> operator[](std::integral_constant<int, I>) const {
        return {};
    }
};
template <class Pipes, int N, class T>
void operator>>(const hls_port_at<Pipes, N>& s, T& v) {
    v = s.read();
}
template <class Pipes, int N, class T>
void operator<<(const hls_port_at<Pipes, N>& s, const T& v) {
    s.write(v);
}
template <class Pipe, class T>
void operator>>(const hls_port<Pipe>& s, T& v) {
    v = s.read();
}
template <class Pipe, class T>
void operator<<(const hls_port<Pipe>& s, const T& v) {
    s.write(v);
}

// The calls of a dataflow function run at the same time, as tasks inside the kernel, and end with
// the function. ``code`` gets its own copy of what it uses.
template <class F>
void hls_run_task(F code) {
    code();
}
template <class F>
using hls_task = sycl::ext::altera::experimental::task_sequence<hls_run_task<F>>;
// On-chip memory belongs to one kernel or task: Altera's compiler (2025.0) gives a task that gets a
// pointer to its caller's array a port to outside memory instead, without a warning. So an array
// goes to a task, and back, over a pipe. Id names the pipe.
template <class A>
using hls_own = std::remove_cv_t<std::remove_reference_t<A>>;
template <class T>
using hls_element = std::remove_cv_t<std::remove_all_extents_t<T>>;
template <class Id, class T>
void hls_send(const T& v) {
    if constexpr (std::is_array_v<T>) {
        for (size_t i = 0; i < std::extent_v<T>; i++) {
            hls_send<Id>(v[i]);
        }
    } else {
        hls_pipe<Id, hls_element<T>, 2>::write(v);
    }
}
template <class Id, class T>
void hls_receive(T& v) {
    if constexpr (std::is_array_v<T>) {
        for (size_t i = 0; i < std::extent_v<T>; i++) {
            hls_receive<Id>(v[i]);
        }
    } else {
        v = hls_pipe<Id, hls_element<T>, 2>::read();
    }
}
// An unrolled loop of such calls: f(0) to f(N - 1), with the index as a type. Then the kernel runs
// rest beside them. Only a kernel can start tasks: Intel's compiler (2025.0) fails on tasks in
// tasks.
template <int N, int I = 0, class F, class Rest>
void hls_parallel(F f, const Rest& rest) {
    if constexpr (I < N) {
        auto code = [=]() mutable { f(hls_value<I>()); };
        hls_task<decltype(code)> task;
        task.async(code);
        hls_parallel<N, I + 1>(f, rest);
    } else {
        rest();
    }
}

class hls_run {
public:
#ifdef HLS_TASKS
    // For kernels that never end: the first run starts them, and later ones find them running.
    // Their streams also move while the test waits for data.
    template <class Kernel>
    void forever(const Kernel& kernel) {
        if (!running_) {
            starts_.push_back([this, kernel] { queue_.single_task(kernel); });
        }
    }
    void keep_moving() {
        hls_tasks::pumps()[this] = [this] {
            bool any = false;
            for (const auto& move : moves_) {
                any = move() || any;
            }
            return any;
        };
    }
#endif
    // A copy of memory where the kernels reach it; wait() copies it back. With HLS_RUN_IN_PLACE the
    // kernels use the C test's own memory: for kernels that run on the host, if arrays in the test
    // are shorter than the depth that the design gives.
    template <class T>
    std::remove_cv_t<T>* memory(T* from, size_t n) {
#ifdef HLS_RUN_IN_PLACE
        return const_cast<std::remove_cv_t<T>*>(from);
#endif
        return from == nullptr ? nullptr
                               : copy(const_cast<std::remove_cv_t<T>*>(from), n,
                                      !std::is_const_v<std::remove_all_extents_t<T>>);
    }
    template <class Pipe, class STREAM>
    void feed(STREAM& s) {
        moves_.push_back([this, &s] {
            bool any = false;
            for (bool ok = true; ok && !s.empty(); any = any || ok) {
                auto v = s.read();
                Pipe::write(queue_, v, ok);
                if (!ok) {
                    s.put_back(v);
                }
            }
            return any;
        });
    }
    template <class Pipe, class STREAM>
    void drain(STREAM& s) {
        moves_.push_back([this, &s] {
            bool any = false;
            for (bool ok = true; ok && has_room(s); any = any || ok) {
                const auto v = Pipe::read(queue_, ok);
                if (ok) {
                    s.write(v);
                }
            }
            return any;
        });
    }
    template <class Kernel>
    void start(const Kernel& kernel) {
        starts_.push_back([this, kernel] { events_.push_back(queue_.single_task(kernel)); });
    }
    void wait() {
        move_all();  // what is there already, as in the C test
        for (const auto& start : starts_) {
            start();
        }
#if defined(HLS_C_TEST) && defined(HLS_KERNELS)
        hls_tasks::patience others;
#endif
        for (bool running = true; running;) {
            running = false;
#if defined(HLS_C_TEST) && defined(HLS_TASKS)
            hls_tasks::let_others_run();
#endif
            for (sycl::event& e : events_) {
                running = running || e.get_info<sycl::info::event::command_execution_status>() !=
                                         sycl::info::event_command_status::complete;
            }
            ended_ = !running;
            const bool any = move_all();
#if defined(HLS_C_TEST) && defined(HLS_KERNELS)
            if (running) {
                others.after(any);
            }
#else
            (void)any;
#endif
        }
        for (const auto& finish : finish_) {
            finish();
        }
        running_ = true;
        starts_.clear();
        events_.clear();
        finish_.clear();
    }
    // Before a run of an hls_run that stays: the streams of this run replace the last one's.
    hls_run& again() {
        moves_.clear();
        return *this;
    }

private:
    // A kernel that writes until the test stops it must not fill the memory.
    template <class STREAM>
    bool has_room(const STREAM& s) const {
#if defined(HLS_C_TEST) && defined(HLS_KERNELS)
        return ended_ || s.size() < hls_tasks::room();
#else
        return true;
#endif
    }
    bool move_all() {
#if defined(HLS_TASKS) || (defined(HLS_C_TEST) && defined(HLS_KERNELS))
        const hls_tasks::pumping now;
#endif
        bool any = false;
        for (const auto& move : moves_) {
            while (move()) {
                any = true;
            }
        }
        return any;
    }
    template <class T>
    T* copy(T* from, size_t n, bool back) {
        T* mine = sycl::malloc_shared<T>(n, queue_);
        std::copy_n(reinterpret_cast<const char*>(from), n * sizeof(T),
                    reinterpret_cast<char*>(mine));
        finish_.push_back([this, from, mine, n, back] {
            if (back) {
                std::copy_n(reinterpret_cast<const char*>(mine), n * sizeof(T),
                            reinterpret_cast<char*>(from));
            }
            sycl::free(mine, queue_);
        });
        return mine;
    }
    bool running_ = false;
    bool ended_ = false;
    sycl::queue queue_;
    std::vector<sycl::event> events_;
    std::vector<std::function<void()>> starts_;
    std::vector<std::function<bool()>> moves_;
    std::vector<std::function<void()>> finish_;
};
