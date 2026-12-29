// SPDX-License-Identifier: MIT
// The part of SYCL that C tests of Altera designs use, without a device: a kernel is a call of its
// converted function. hlsaltera.py also reads the designs with it. Kernels take turns
// (hls_turns.h). One that has to wait for data stops there, also for data that the test writes
// later.
#pragma once

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <exception>
#include <functional>
#include <initializer_list>
#include <iterator>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <string_view>
#include <system_error>
#include <type_traits>
#include <typeinfo>
#include <utility>
#include <vector>

#include "hls_turns.h"
#include "hls_types.h"
#ifdef HLS_TYPES_STAND_IN
#include <hls_stream.h>
#endif

#ifndef HLS_SYCL_NAMESPACE
#define HLS_SYCL_NAMESPACE hls_sycl
#endif
#ifndef CL_DEVICE_NOT_FOUND
#define CL_DEVICE_NOT_FOUND (-1)
#endif

#ifndef SYCL_EXTERNAL
#define SYCL_EXTERNAL
#endif

// For hlsaltera.py: an assertion that fails, so that Clang says what these types are.
template <class...>
struct hls_ask {
    static constexpr bool ok = false;
};
template <auto>
struct hls_answer {};

namespace HLS_SYCL_NAMESPACE {

// What waits to run.
// A pipe with pointers carries their addresses.
template <class T>
using carried = std::conditional_t<std::is_pointer_v<T>, uint64_t, T>;
#ifdef HLS_TYPES_STAND_IN
template <class T>
using stream_of = hls::stream<carried<T>>;
#else
template <class T>
using stream_of = channel<carried<T>>;
#endif
template <class T>
const carried<T>& carry(const T& v) {
    return v;
}
template <class T>
uint64_t carry(T* v) {
    return reinterpret_cast<uint64_t>(v);
}
template <class T>
T carried_back(const carried<T>& v) {
    if constexpr (std::is_pointer_v<T>) {
        return reinterpret_cast<T>(v);
    } else {
        return v;
    }
}
struct fifo_base {
    virtual ~fifo_base() = default;
    virtual bool is_empty() = 0;
};
struct waiting_kernel {
    std::vector<fifo_base*> reads, writes;
    std::function<void()> code;
    bool forever;  // code is one round of a kernel that never ends
    size_t number;
    std::vector<size_t> after;  // kernels that have to end first
};
inline std::deque<waiting_kernel>& waiting() {
    static std::deque<waiting_kernel> list;
    return list;
}
inline std::vector<waiting_kernel>& running_forever() {
    static std::vector<waiting_kernel> list;
    return list;
}
// A test may start kernels from several threads.
inline std::recursive_mutex& turn() {
    static std::recursive_mutex m;
    return m;
}
struct started_kernel {
    std::unique_ptr<hls_tasks::kernel> runs;
    waiting_kernel its;
};
inline std::deque<started_kernel>& started() {  // and not ended: they wait for data
    static auto* list = new std::deque<started_kernel>;
    return *list;
}
inline size_t& last_number() {
    static size_t n = 0;
    return n;
}
inline std::vector<size_t>& comes_after() {  // what the next kernel waits for
    static std::vector<size_t> list;
    return list;
}
// Whether a kernel has not ended; for number 0, any.
inline bool is_left(size_t number) {
    const auto same = [number](const waiting_kernel& k) {
        return number == 0 || k.number == number;
    };
    return std::any_of(waiting().begin(), waiting().end(), same) ||
           std::any_of(started().begin(), started().end(),
                       [&](const started_kernel& k) { return same(k.its); });
}
constexpr size_t NONE = ~size_t(0);
// Runs the kernels until ``enough``, or until all have ended or wait for the test. Kernels without
// an end run as long as data waits for them. The test waits for the end of one kernel, of all (0)
// or of none: if that one still waits for data then, it is an error.
inline void run_all(size_t needed = 0, const std::function<bool()>& enough = {}) {
    const std::lock_guard<std::recursive_mutex> lock(turn());
    static bool busy = false;
    if (busy || hls_tasks::kernel::now() != nullptr) {
        return;
    }
    busy = true;
    bool looked = false;
    int looks = 0;                      // in a row, without any data
    const auto go_on = [&](size_t i) {  // true if something happened
        const unsigned long before = hls_tasks::moves();
        if (started()[i].runs->go_on()) {
            if (hls_tasks::moves() != before) {
                looks = 0;
                return true;
            }
            looked = looked || started()[i].runs->only_looked();
            return false;
        }
        started().erase(started().begin() + static_cast<std::ptrdiff_t>(i));
        return true;
    };
    while (!enough || !enough()) {
        bool any = false;
        looked = false;
        for (waiting_kernel& k : running_forever()) {
            const auto ready = [&k] {
                return !k.reads.empty() && std::all_of(k.reads.begin(), k.reads.end(),
                                                       [](fifo_base* f) { return !f->is_empty(); });
            };
            while (ready()) {
                k.code();
                any = true;
            }
        }
        for (size_t i = 0; i < started().size(); i++) {
            const size_t left = started().size();
            any = go_on(i) || any;
            i -= left - started().size();  // it ended
            if (enough && enough()) {
                break;
            }
        }
        if (any) {
            continue;
        }
        auto& list = waiting();
        // A kernel that still runs cannot start again: there is one of it on the chip.
        const auto can_start = [](const waiting_kernel& k) {
            return std::none_of(started().begin(), started().end(),
                                [&k](const started_kernel& s) {
                                    return s.its.code.target_type() == k.code.target_type();
                                }) &&
                   std::none_of(k.after.begin(), k.after.end(), is_left);
        };
        const auto first = std::find_if(list.begin(), list.end(), can_start);
        if (first == list.end()) {
            const bool all_to_do = enough || (needed != NONE && is_left(needed));
            if (looked && ++looks < (all_to_do ? hls_tasks::LOOKS : 3)) {
                continue;
            }
            if (!is_left(needed)) {
                break;
            }
            if (hls_tasks::room() < (size_t(1) << 24)) {
                hls_tasks::room() *= 16;
                continue;
            }
            std::fflush(stdout);
            std::fputs("deadlock: a kernel waits for data, and the test for the kernel\n", stderr);
            std::abort();
        }
        // First those that write what others read.
        const auto next = std::find_if(list.begin(), list.end(), [&](const waiting_kernel& k) {
            return can_start(k) && std::none_of(k.reads.begin(), k.reads.end(), [&](fifo_base* f) {
                       return std::any_of(
                           list.begin(), list.end(), [&](const waiting_kernel& other) {
                               return &other != &k &&
                                      std::count(other.writes.begin(), other.writes.end(), f) != 0;
                           });
                   });
        });
        const auto chosen = next == list.end() ? first : next;
        const waiting_kernel k = *chosen;
        list.erase(chosen);
        started().push_back({std::make_unique<hls_tasks::kernel>(k.code), k});
        go_on(started().size() - 1);
    }
    busy = false;
}
// A test that sleeps gives the kernels time, also those that only look for data now and then.
template <class R, class P>
void sleep_for(const std::chrono::duration<R, P>& time) {
    const auto end = std::chrono::steady_clock::now() + time;
    for (int rounds = 0; rounds < 10 || std::chrono::steady_clock::now() < end; rounds++) {
        run_all(NONE, [] { return false; });
        std::this_thread::yield();
    }
}
inline void run(std::vector<fifo_base*> reads, std::vector<fifo_base*> writes,
                std::function<void()> code, bool forever = false) {
    const std::lock_guard<std::recursive_mutex> lock(turn());
    const waiting_kernel k{std::move(reads),
                           std::move(writes),
                           std::move(code),
                           forever,
                           forever ? 0 : ++last_number(),
                           std::exchange(comes_after(), {})};
    if (forever) {
        running_forever().push_back(k);
    } else {
        waiting().push_back(k);
    }
}
// The next value of a stream, in a stream of its own: for one round of a kernel without an end.
template <class S>
S& one_of(S& s) {
    static S one;
    if (one.empty() && !s.empty()) {
        one.write(s.read());
    }
    return one;
}
// A kernel started with template arguments that hlsbridge did not see.
[[noreturn]] inline void not_converted(const char* kernel) {
    std::fprintf(stderr, "%s: this kernel was not converted for these template arguments\n",
                 kernel);
    std::abort();
}
// Whether a pipe has this name, also where the name itself is not known.
template <class T>
constexpr bool is_named(std::string_view name) {
    const std::string_view all = __PRETTY_FUNCTION__;
    for (size_t at = all.find(name); at != all.npos; at = all.find(name, at + 1)) {
        const auto letter = [&](size_t i) {
            const char c = i < all.size() ? all[i] : ' ';
            return c == '_' || (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') ||
                   (c >= 'A' && c <= 'Z');
        };
        if (!letter(at + name.size()) && !letter(at - 1)) {
            return true;
        }
    }
    return false;
}
// The same for the whole name of a type that is not a template.
template <class T>
constexpr bool is_called(std::string_view name) {
    const std::string_view all = __PRETTY_FUNCTION__;
    const size_t at = all.find("T = ") + 4;
    return all.substr(at, name.size()) == name &&
           (all[at + name.size()] == ';' || all[at + name.size()] == ']');
}
template <class T>
T raw(const T& v) {
    return v;
}

// Errors, devices and properties: names that a test needs, without a meaning here.
class exception : public std::runtime_error {
public:
    exception() : std::runtime_error("SYCL") {}
    explicit exception(const std::string& what) : std::runtime_error(what) {}
    std::error_code code() const { return {}; }
};
using exception_list = std::vector<std::exception_ptr>;
struct any_selector {};
inline constexpr any_selector default_selector_v, cpu_selector_v, accelerator_selector_v;
namespace info {
enum class event_command_status { submitted, running, complete };
namespace event {
struct command_execution_status {
    using type = event_command_status;
};
}  // namespace event
namespace event_profiling {
struct command_submit {
    using type = uint64_t;
};
struct command_start {
    using type = uint64_t;
};
struct command_end {
    using type = uint64_t;
};
}  // namespace event_profiling
namespace device {
struct name {
    using type = std::string;
};
struct usm_device_allocations {
    using type = bool;
};
struct usm_host_allocations {
    using type = bool;
};
struct usm_shared_allocations {
    using type = bool;
};
}  // namespace device
namespace platform {
struct name {
    using type = std::string;
};
}  // namespace platform
}  // namespace info
enum class aspect {
    usm_host_allocations,
    usm_shared_allocations,
    usm_device_allocations,
    fpga,
    cpu,
    accelerator
};
namespace usm {
enum class alloc { host, device, shared, unknown };
}
class platform {
public:
    template <class What>
    typename What::type get_info() const {
        return "C test";
    }
};
class device {
public:
    device() = default;
    template <class S>
    explicit device(const S&) {}
    bool has(aspect) const { return true; }
    platform get_platform() const { return {}; }
    template <class What>
    typename What::type get_info() const {
        if constexpr (std::is_same_v<typename What::type, bool>) {
            return true;
        } else {
            return "C test";
        }
    }
};
struct property_list {
    property_list() = default;
    template <class... P>
    property_list(const P&...) {}
};
namespace property {
namespace queue {
struct enable_profiling {};
struct in_order {};
}  // namespace queue
namespace buffer {
struct use_host_ptr {};
struct mem_channel {
    explicit mem_channel(int) {}
};
}  // namespace buffer
struct no_init {};
}  // namespace property
inline constexpr property::no_init no_init;

// Memory.
class event {
public:
    event() = default;
    explicit event(size_t kernel) : kernel_(kernel) {}
    size_t number() const { return kernel_; }
    void wait() const { run_all(kernel_); }
    void wait_and_throw() const { run_all(kernel_); }
    static void wait(const std::vector<event>& all) {
        for (const event& e : all) {
            e.wait();
        }
    }
    template <class What>
    typename What::type get_profiling_info() const {
        run_all(kernel_);
        static uint64_t clock = 0;
        return clock += 1000000;
    }
    template <class What>
    typename What::type get_info() const {
        run_all(NONE);
        return is_left(kernel_) ? info::event_command_status::running
                                : info::event_command_status::complete;
    }

private:
    size_t kernel_ = NONE;  // memory that was copied at once
};
template <int D = 1>
class range {
public:
    template <class... N, class = std::enable_if_t<sizeof...(N) == D &&
                                                   (std::is_convertible_v<N, size_t> && ...)>>
    range(N... n) : n_{static_cast<size_t>(n)...} {}
    size_t get(int i) const { return n_[i]; }
    size_t operator[](int i) const { return n_[i]; }
    size_t size() const {
        size_t all = 1;
        for (size_t n : n_) {
            all *= n;
        }
        return all;
    }

private:
    size_t n_[D];
};
template <class... N>
range(N...) -> range<sizeof...(N)>;
namespace access {
enum class mode { read, write, read_write, discard_write, discard_read_write };
enum class target { device, host_buffer };
enum class placeholder { false_t, true_t };
enum class decorated { no, yes, legacy };
enum class address_space {
    global_space,
    local_space,
    private_space,
    ext_intel_global_device_space,
    ext_intel_global_host_space
};
}  // namespace access
using access_mode = access::mode;
using target = access::target;
template <access::mode M>
struct mode_tag {};
inline constexpr mode_tag<access::mode::read> read_only;
inline constexpr mode_tag<access::mode::write> write_only;
inline constexpr mode_tag<access::mode::read_write> read_write;

// The memory of a buffer. A kernel without pipes runs as soon as it is submitted and its results go
// back at once: 'return result;' may copy the result before the buffer ends.
struct written_back {
    written_back() { all().push_back(this); }
    written_back(const written_back&) = delete;
    virtual ~written_back() { all().erase(std::find(all().begin(), all().end(), this)); }
    virtual void write_back() = 0;
    static std::vector<written_back*>& all() {
        static auto* list = new std::vector<written_back*>;
        return *list;
    }
};
inline void run_now() {
    const std::lock_guard<std::recursive_mutex> lock(turn());
    if (started().empty() && waiting().size() == 1 && waiting()[0].reads.empty() &&
        waiting()[0].writes.empty()) {
        run_all(NONE);
        for (written_back* m : written_back::all()) {
            m->write_back();
        }
    }
}

template <class T, int D = 1, class A = void>
class buffer {
public:
    using value_type = T;
    explicit buffer(const range<D>& n, const property_list& = {}) : data_(make(n.size())) {}
    template <class P, class = std::enable_if_t<std::is_same_v<std::remove_const_t<P>, T>>>
    buffer(P* from, const range<D>& n, const property_list& = {}) : data_(make(n.size())) {
        fill(from, n.size());
        back(from);
    }
    template <class C, class = decltype(std::declval<C&>().data()),
              class = decltype(std::declval<C&>().size())>
    explicit buffer(C& from, const property_list& = {}) : data_(make(from.size())) {
        fill(from.data(), from.size());
        back(from.data());
    }
    template <class I, class = typename std::iterator_traits<I>::iterator_category>
    buffer(I first, I last, const property_list& = {}) : data_(make(std::distance(first, last))) {
        std::copy(first, last, data_->values.begin());
    }
    size_t size() const { return data_->values.size(); }
    size_t get_count() const { return size(); }
    size_t byte_size() const { return size() * sizeof(T); }
    range<D> get_range() const { return range<D>(size()); }
    T* pointer() const { return data_->values.data(); }
    template <access::mode M = access::mode::read_write, class... X>
    auto get_access(X&...) const;
    auto get_host_access() const;

private:
    struct memory : written_back {
        std::vector<T> values;
        T* back = nullptr;
        void write_back() override {
            if (back != nullptr) {
                std::copy(values.begin(), values.end(), back);
            }
        }
        // As in SYCL, the last copy of a buffer waits and writes the data back.
        ~memory() {
            run_all();
            write_back();
        }
    };
    static std::shared_ptr<memory> make(size_t n) {
        auto m = std::make_shared<memory>();
        m->values.resize(n);
        return m;
    }
    void fill(const T* from, size_t n) { std::copy(from, from + n, data_->values.begin()); }
    void back(T* to) { data_->back = to; }
    void back(const T*) {}
    std::shared_ptr<memory> data_;
};
template <class C>
buffer(C&) -> buffer<typename C::value_type, 1>;
template <class C, class P>
buffer(C&, P) -> buffer<typename C::value_type, 1>;
template <class T, int D>
buffer(const T*, range<D>) -> buffer<T, D>;
template <class T, int D, class P>
buffer(const T*, range<D>, P) -> buffer<T, D>;
template <class T>
buffer(const T*, size_t) -> buffer<T, 1>;

template <class T, int D = 1, access::mode M = access::mode::read_write,
          access::target W = access::target::device,
          access::placeholder H = access::placeholder::false_t, class P = property_list>
class accessor {
public:
    using value_type = T;
    template <class A, class... X>
    explicit accessor(const buffer<std::remove_const_t<T>, D, A>& b, const X&...)
        : p_(b.pointer()), n_(b.size()) {}
    // A read-only accessor may be written with or without const.
    template <class U, access::mode N,
              class = std::enable_if_t<M == access::mode::read && std::is_same_v<U, const T>>>
    accessor(const accessor<U, D, N, W, H, P>& a)
        : p_(const_cast<T*>(a.get_pointer())), n_(a.size()) {}
    T& operator[](size_t i) const { return p_[i]; }
    T* get_pointer() const { return p_; }
    template <access::decorated X = access::decorated::no>
    T* get_multi_ptr() const {
        return p_;
    }
    size_t size() const { return n_; }
    size_t get_count() const { return n_; }
    T* begin() const { return p_; }
    T* end() const { return p_ + n_; }

protected:
    T* p_;
    size_t n_;
};
template <class T, int D, class A>
accessor(const buffer<T, D, A>&) -> accessor<T, D>;
template <class T, int D, class A, class H>
accessor(const buffer<T, D, A>&, const H&) -> accessor<T, D>;
template <class T, int D, class A, class H, access::mode M, class... X>
accessor(const buffer<T, D, A>&, const H&, const mode_tag<M>&, const X&...)
    -> accessor<std::conditional_t<M == access::mode::read, const T, T>, D, M>;
template <class T, int D = 1>
class host_accessor : public accessor<T, D> {
public:
    template <class A, class... X>
    explicit host_accessor(const buffer<std::remove_const_t<T>, D, A>& b, const X&...)
        : accessor<T, D>(ran(b)) {}

private:
    template <class B>
    static const B& ran(const B& b) {
        run_all();
        return b;
    }
};
template <class T, int D, class A, class... X>
host_accessor(const buffer<T, D, A>&, const X&...) -> host_accessor<T, D>;
template <class T, int D, class A>
template <access::mode M, class... X>
auto buffer<T, D, A>::get_access(X&...) const {
    if constexpr (sizeof...(X) == 0) {
        run_all();
    }
    return accessor<std::conditional_t<M == access::mode::read, const T, T>, D, M>(*this);
}
template <class T, int D, class A>
auto buffer<T, D, A>::get_host_access() const {
    return host_accessor<T, D>(*this);
}
template <class T, int D, access::mode M, access::target W, access::placeholder H, class P>
T* raw(const accessor<T, D, M, W, H, P>& a) {
    return a.get_pointer();
}

namespace ext::oneapi::experimental {
template <class T, class P>
class device_global;
}

using uchar = unsigned char;
using ushort = unsigned short;
using uint = unsigned int;
using ulong = unsigned long;
template <class T, int N>
using vec = hls_vec<T, N>;
#define HLS_SYCL_VECTORS(T) \
    using T##2 = vec<T, 2>; \
    using T##3 = vec<T, 3>; \
    using T##4 = vec<T, 4>; \
    using T##8 = vec<T, 8>; \
    using T##16 = vec<T, 16>;
HLS_SYCL_VECTORS(char)
HLS_SYCL_VECTORS(short)
HLS_SYCL_VECTORS(int)
HLS_SYCL_VECTORS(long)
HLS_SYCL_VECTORS(float)
HLS_SYCL_VECTORS(double)
HLS_SYCL_VECTORS(uchar)
HLS_SYCL_VECTORS(ushort)
HLS_SYCL_VECTORS(uint)
HLS_SYCL_VECTORS(ulong)
#undef HLS_SYCL_VECTORS

// Queues.
class handler {
public:
    template <class Name = void, class... X>
    void single_task(const X&... x) {
        const std::lock_guard<std::recursive_mutex> lock(turn());
        comes_after() = after_;
        std::get<sizeof...(X) - 1>(std::tie(x...))();
    }
    template <class A>
    void update_host(const A&) const {}
    void depends_on(const event& e) {
        if (e.number() != NONE) {
            after_.push_back(e.number());
        }
    }
    void depends_on(const std::vector<event>& all) {
        for (const event& e : all) {
            depends_on(e);
        }
    }
    void memcpy(void* to, const void* from, size_t n) const {
        const std::lock_guard<std::recursive_mutex> lock(turn());
        run_all(NONE);
        if (std::any_of(after_.begin(), after_.end(), is_left)) {
            comes_after() = after_;
            run({}, {}, [=] { std::memcpy(to, from, n); });
        } else {
            std::memcpy(to, from, n);
        }
    }
    template <class A, class B>
    void copy(const A& from, const B& to) const {
        run_all();
        for (size_t i = 0; i < from.size(); i++) {
            to[i] = from[i];
        }
    }

private:
    std::vector<size_t> after_;
};
class context {
public:
    platform get_platform() const { return {}; }
    std::vector<device> get_devices() const { return {device()}; }
};
class queue {
public:
    template <class... X>
    explicit queue(const X&...) {}
    ~queue() { run_all(NONE); }
    template <class Name = void, class... X>
    event single_task(const X&... x) {
        return submit([&](handler& h) { h.single_task<Name>(x...); });
    }
    template <class F>
    event submit(const F& f) {
        handler h;
        const size_t before = last_number();
        f(h);
        const event e = last_number() == before ? event() : event(last_number());
        run_now();
        return e;
    }
    event memcpy(void* to, const void* from, size_t n) {
        run_all(NONE);
        std::memcpy(to, from, n);
        return {};
    }
    event memcpy(void* to, const void* from, size_t n, const event&) { return memcpy(to, from, n); }
    template <class T>
    event copy(const T* from, T* to, size_t n) {
        run_all();
        std::copy(from, from + n, to);
        return {};
    }
    template <class T, class U, class P>
    event copy(const T* from, ext::oneapi::experimental::device_global<U, P>& to) {
        return copy(from, reinterpret_cast<T*>(to.get()), sizeof(U) / sizeof(T));
    }
    template <class T, class U, class P>
    event copy(ext::oneapi::experimental::device_global<U, P>& from, T* to) {
        return copy(reinterpret_cast<const T*>(from.get()), to, sizeof(U) / sizeof(T));
    }
    template <class T>
    event fill(T* to, const T& v, size_t n) {
        run_all();
        std::fill(to, to + n, v);
        return {};
    }
    event memset(void* to, int v, size_t n) {
        run_all();
        std::memset(to, v, n);
        return {};
    }
    void wait() { run_all(); }
    void wait_and_throw() { run_all(); }
    void throw_asynchronous() {}
    device get_device() const { return {}; }
    context get_context() const { return {}; }
};
template <class T>
T* allocate(size_t n) {
    return static_cast<T*>(std::aligned_alloc(4096, (n * sizeof(T) + 4095) / 4096 * 4096 + 4096));
}
template <class T, class... X>
T* malloc_shared(size_t n, const queue&, const X&...) {
    return allocate<T>(n);
}
template <class T, class... X>
T* malloc_host(size_t n, const queue&, const X&...) {
    return allocate<T>(n);
}
template <class T, class... X>
T* malloc_device(size_t n, const queue&, const X&...) {
    return allocate<T>(n);
}
template <class T, class... X>
T* aligned_alloc_shared(size_t, size_t n, const queue&, const X&...) {
    return allocate<T>(n);
}
template <class T, class... X>
T* aligned_alloc_host(size_t, size_t n, const queue&, const X&...) {
    return allocate<T>(n);
}
template <class T, class... X>
T* aligned_alloc_device(size_t, size_t n, const queue&, const X&...) {
    return allocate<T>(n);
}
template <class C>
void free(void* p, const C&) {
    run_all(NONE);
    std::free(p);
}

using std::ceil, std::cos, std::exp, std::fabs, std::floor, std::fmax, std::fmin, std::log,
    std::log2, std::log10, std::max, std::min, std::pow, std::sin, std::sqrt, std::tan, std::abs,
    std::round, std::trunc, std::atan, std::tanh;

namespace ext::oneapi {
struct no_alias_t {};
template <class... P>
struct accessor_property_list {
    accessor_property_list(const P&...) {}
};
inline constexpr struct {
} no_offset, no_alias;
namespace experimental {
template <class... P>
struct properties {
    constexpr properties(const P&...) {}
};
using empty_properties_t = properties<>;
template <int N>
struct aligned {};
namespace detail {
template <class... P>
using properties_t = properties<P...>;
template <class A, class B>
struct merged;
template <class... A, class... B>
struct merged<properties<A...>, properties<B...>> {
    using type = properties<A..., B...>;
};
template <class A, class B>
using merged_properties_t = typename merged<A, B>::type;
template <class P>
struct GetAlignFromPropList : std::integral_constant<size_t, 0> {};
template <int N, class... P>
struct GetAlignFromPropList<properties<aligned<N>, P...>> : std::integral_constant<size_t, N> {};
template <class A, class... P>
struct GetAlignFromPropList<properties<A, P...>> : GetAlignFromPropList<properties<P...>> {};
template <class P>
struct HasAlign : std::bool_constant<GetAlignFromPropList<P>::value != 0> {};
}  // namespace detail
template <class T, class P = properties<>>
class annotated_arg {
public:
    annotated_arg() = default;
    template <class... X>
    annotated_arg(const T& v, const X&...) : v_(v) {}
    operator T() const { return v_; }
    template <class I, class U = T>
    std::remove_pointer_t<U>& operator[](I i) const {
        return v_[i];
    }
    T operator->() const { return v_; }
    T get() const { return v_; }

private:
    T v_;
};
template <class T, class P = properties<>>
class annotated_ptr : public annotated_arg<T*, P> {
public:
    using annotated_arg<T*, P>::annotated_arg;
    T& operator*() const { return *this->get(); }
};
template <class T, class P = properties<>, class... X>
annotated_ptr<T, P> aligned_alloc_annotated(size_t, size_t n, const queue&, const X&...) {
    return allocate<T>(n);
}
// Memory of the device that the test fills with a copy.
template <class T, class P>
class device_global {
public:
    using memory = std::remove_extent_t<T>;
    memory* get() { return v_; }
    memory& operator[](size_t i) { return v_[i]; }

private:
    T v_ = {};
};
struct host_access_write_t {};
struct host_access_read_t {};
struct host_access_read_write_t {};
inline constexpr host_access_write_t host_access_write;
inline constexpr host_access_read_t host_access_read;
inline constexpr host_access_read_write_t host_access_read_write;
struct properties_tag {};
template <int N>
inline constexpr aligned<N> alignment;
struct device_image_scope_t {};
struct host_access_none_t {};
inline constexpr device_image_scope_t device_image_scope;
inline constexpr host_access_none_t host_access_none;
template <class... X>
int printf(const char* format, const X&... x) {
    return std::printf(format, x...);
}
}  // namespace experimental
}  // namespace ext::oneapi
template <class T, class P>
T raw(const ext::oneapi::experimental::annotated_arg<T, P>& a) {
    return a;
}
template <class T, class P>
T* raw(const ext::oneapi::experimental::annotated_ptr<T, P>& a) {
    return a;
}

inline namespace vendor {
struct fpga_selector_t : any_selector {};
namespace pipes {
template <class Id, class T, int CAPACITY = 0, class... P>
class pipe {
public:
    using value_type = T;
    struct fifo : fifo_base {
        stream_of<T> data;
        bool is_empty() override { return data.empty(); }
    };
    static fifo& own() {
        static fifo f;
        return f;
    }
    static stream_of<T>& stream() { return own().data; }
    // Between kernels, in a design that was not converted: they run in the order of the program.
    static T read() { return carried_back<T>(stream().read()); }
    static T read(bool& ok) {
        ok = !stream().empty();
        return ok ? read() : T();
    }
    static void write(const T& v) { stream().write(carry(v)); }
    static void write(const T& v, bool& ok) {
        stream().write(carry(v));
        ok = true;
    }
    // In the test.
    static T read(queue&) {
        run_all(NONE, [] { return !stream().empty(); });
        if (stream().empty()) {
            throw exception("a kernel wrote less than the test reads");
        }
        return read();
    }
    static T read(queue& q, bool& ok) {
        run_all(NONE);
        ok = !stream().empty();
        return ok ? read(q) : T();
    }
    static void write(queue&, const T& v) { write(v); }
    static void write(queue&, const T& v, bool& ok) {
        write(v);
        ok = true;
    }
};
template <class T, bool PACKETS, bool EMPTY>
using StreamingBeat = hls_beat<T, PACKETS, EMPTY>;
struct tag {};
template <int N>
struct value {};
template <int N>
inline constexpr value<N> latency_anchor_id;
enum class latency_control_type { none, exact, max, min };
template <int N, latency_control_type T, int CYCLES>
inline constexpr value<N> latency_constraint;
template <int N>
inline constexpr value<N> buffer_location;
template <int N>
inline constexpr value<N> awidth;
template <int N>
inline constexpr value<N> dwidth;
template <int N>
inline constexpr value<N> latency;
template <int N>
inline constexpr value<N> maxburst;
template <int N>
inline constexpr value<N> ready_latency;
template <int N>
inline constexpr value<N> bits_per_symbol;
template <int N = 1>
inline constexpr value<N> pipelined;
enum class protocol_name {
    AVALON_STREAMING,
    AVALON_STREAMING_USES_READY,
    AVALON_MM,
    AVALON_MM_USES_READY,
    avalon_streaming,
    avalon_streaming_uses_ready,
    avalon_mm,
    avalon_mm_uses_ready
};
template <protocol_name N>
inline constexpr tag protocol;
template <int N>
inline constexpr value<N> max_concurrency;
template <bool B>
inline constexpr value<B> uses_valid;
template <bool B>
inline constexpr value<B> first_symbol_in_high_order_bits;
template <class... X>
inline constexpr tag streaming_interface;
template <class... X>
inline constexpr tag register_map_interface;
inline constexpr tag wait_request_requested, wait_request_not_requested, read_write_mode_read,
    read_write_mode_write, read_write_mode_readwrite, register_map, conduit, stable,
    streaming_interface_accept_downstream_stall, streaming_interface_remove_downstream_stall,
    register_map_interface_wait_for_done_write, protocol_avalon_streaming,
    protocol_avalon_streaming_uses_ready, protocol_avalon_mm, protocol_avalon_mm_uses_ready;
// Loads and stores with a chosen interface.
template <class... P>
struct lsu {
    template <class T>
    static std::remove_const_t<T> load(T* p) {
        return *p;
    }
    template <class T, class X>
    static std::remove_const_t<T> load(T* p, const X&) {
        return *p;
    }
    template <class T, class U>
    static void store(T* p, const U& v) {
        *p = v;
    }
    template <class T, class U, class X>
    static void store(T* p, const U& v, const X&) {
        *p = v;
    }
};
template <bool B>
struct burst_coalesce {};
template <bool B>
struct prefetch {};
template <bool B>
struct statically_coalesce {};
template <int B>
struct cache {};
template <class T>
using host_ptr = T*;
template <class T>
using device_ptr = T*;
template <class T>
T fpga_reg(const T& v) {
    return v;
}
inline constexpr fpga_selector_t fpga_emulator_selector_v, fpga_simulator_selector_v,
    fpga_selector_v;
}  // namespace pipes
}  // namespace vendor
namespace ext::intel {
using namespace vendor::pipes;
namespace experimental {
using namespace vendor::pipes;
using namespace ext::oneapi::experimental;
namespace property::usm {
struct buffer_location {
    explicit buffer_location(int) {}
};
}  // namespace property::usm
}  // namespace experimental
}  // namespace ext::intel
namespace ext::altera {
using namespace ext::intel;
namespace experimental {
using namespace ext::intel::experimental;
}
}  // namespace ext::altera
using ext::intel::pipe;
// Calls that would run side by side; here they run when they start.
namespace ext::intel::experimental {
template <auto& F, class... P>
class task_sequence;
template <class R, class... A, R (&F)(A...), class... P>
class task_sequence<F, P...> {
public:
    void async(A... a) {
        if constexpr (std::is_void_v<R>) {
            F(a...);
        } else {
            results_.push_back(F(a...));
        }
    }
    R get() {
        if constexpr (!std::is_void_v<R>) {
            const R r = results_.front();
            results_.pop_front();
            return r;
        }
    }

private:
    std::deque<std::conditional_t<std::is_void_v<R>, int, R>> results_;
};
}  // namespace ext::intel::experimental
}  // namespace HLS_SYCL_NAMESPACE
