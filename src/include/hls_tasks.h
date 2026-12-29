// SPDX-License-Identifier: MIT
// Functions that run all the time, in a C test. Each has a thread, but only one thread runs at a
// time: a read from an empty stream lets the next one go on. So results do not depend on chance,
// and a test whose functions all wait for each other ends with an error.
#pragma once

#include <chrono>
#include <condition_variable>
#include <cstddef>
#include <cstdio>
#include <cstdlib>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <set>
#include <thread>
#include <utility>
#include <vector>

#ifdef HLS_TYPES_FOR_ALTERA
// There the functions are kernels, which run by themselves. While the test waits, the data moves
// between its streams and the kernels' pipes. Nothing tells whether a kernel still computes, so
// after a time without any data the test goes on.
#ifndef HLS_TASKS_QUIET_MS
#define HLS_TASKS_QUIET_MS 200
#endif
namespace hls_tasks {
inline std::map<const void*, std::function<bool()>>& pumps() {
    static auto* all = new std::map<const void*, std::function<bool()>>;
    return *all;
}
inline bool& busy() {
    static bool now = false;
    return now;
}
// Threads of the test itself also run one at a time.
inline unsigned long& moves() {
    static unsigned long n = 0;
    return n;
}
inline std::mutex& turn() {
    static auto* m = new std::mutex;
    return *m;
}
inline bool& has_turn() {
    thread_local bool now = false;
    return now;
}
inline int& sleeping() {  // threads of the test that go on later
    static int n = 0;
    return n;
}
inline void let_others_run() {
    if (has_turn()) {
        turn().unlock();
        std::this_thread::sleep_for(std::chrono::microseconds(20));
        turn().lock();
    }
}
class thread {
public:
    template <class F, class... X>
    explicit thread(F code, X... x) {
        if (!has_turn()) {
            turn().lock();
            has_turn() = true;
        }
        runs_ = std::thread([this, code, x...]() mutable {
            turn().lock();
            has_turn() = true;
            code(x...);
            ended_ = true;
            turn().unlock();
        });
    }
    void join() {
        while (!ended_) {
            let_others_run();
        }
        runs_.join();
    }

private:
    bool ended_ = false;
    std::thread runs_;
};
struct pumping {  // while the pumps themselves use the streams
    bool before = busy();
    pumping() { busy() = true; }
    ~pumping() { busy() = before; }
};
// True if data moved.
inline bool wait() {
    if (busy() || (pumps().empty() && !has_turn())) {
        return false;
    }
    auto start = std::chrono::steady_clock::now();
    do {
        if (sleeping() > 0) {
            start = std::chrono::steady_clock::now();
        }
        bool any = false;
        {
            const pumping now;
            for (const auto& pump : pumps()) {
                any = pump.second() || any;
            }
        }
        const unsigned long before = moves();
        let_others_run();
        if (any || moves() != before) {
            return true;
        }
        std::this_thread::yield();
    } while (std::chrono::steady_clock::now() - start <
             std::chrono::milliseconds(HLS_TASKS_QUIET_MS));
    return false;
}
inline void settle() {
    while (wait()) {
    }
}
inline void moved() { moves()++; }
inline void not_moved() { moves()--; }
template <class SIZE>
void wait_for_room(const SIZE&) {}
template <class SIZE>
bool has_room(const SIZE&) {
    return true;
}
}  // namespace hls_tasks
#else
namespace hls_tasks {
struct state {
    std::mutex lock;
    std::condition_variable next;
    std::vector<bool> ended{false};  // by thread; the C test itself is number 0
    size_t turn = 0;
    unsigned long moves = 0;  // of data, in all streams
    unsigned long looks = 0;  // of functions that ask whether a stream is empty, and go on
};
inline state& all() {
    static state* s = new state;  // never deleted: threads still wait when the program ends
    return *s;
}
inline size_t& me() {
    thread_local size_t number = 0;
    return number;
}
inline void pass_on(state& s) {
    do {
        s.turn = (s.turn + 1) % s.ended.size();
    } while (s.ended[s.turn]);
    s.next.notify_all();
}
inline void let_others_run() {
    state& s = all();
    std::unique_lock<std::mutex> held(s.lock);
    pass_on(s);
    s.next.wait(held, [&s] { return s.turn == me(); });
}
inline void moved() { all().moves++; }
inline void not_moved() { all().moves--; }
constexpr int LOOKS = 1000;
// For a read from an empty stream. False if nothing can come any more.
inline bool wait() {
    if (all().ended.size() == 1) {
        return false;
    }
    // A function that only looks may find data in its next stream.
    const unsigned long before = all().moves;
    for (int round = 0; round < LOOKS; round++) {
        const unsigned long looks = all().looks;
        let_others_run();
        if (me() != 0 || all().moves != before) {
            return true;
        }
        if (all().looks == looks) {
            break;
        }
    }
    return false;
}
// Before the test asks whether a stream is empty: the functions first do all that they can.
inline void settle() {
    if (all().ended.size() == 1) {
        return;
    }
    if (me() != 0) {
        all().looks++;
        let_others_run();
        return;
    }
    while (wait()) {
    }
}
constexpr size_t ROOM = 4096;  // a function that never waits for data must not fill the memory
template <class SIZE>
void wait_for_room(const SIZE& size) {
    while (me() != 0 && size() >= ROOM) {
        let_others_run();
    }
}

template <class SIZE>
bool has_room(const SIZE& size) {
    if (me() != 0 && size() >= ROOM) {
        let_others_run();
    }
    return me() == 0 || size() < ROOM;
}

// Runs some code again and again, from now to the end of the program.
template <class F>
void start(F code) {
    state& s = all();
    size_t number;
    {
        std::unique_lock<std::mutex> held(s.lock);
        number = s.ended.size();
        s.ended.push_back(false);
    }
    std::thread([code, number, &s]() mutable {
        me() = number;
        {
            std::unique_lock<std::mutex> held(s.lock);
            s.next.wait(held, [&s, number] { return s.turn == number; });
        }
        for (;;) {
            const unsigned long before = s.moves;
            code();
            if (s.moves == before) {
                let_others_run();
            }
        }
    }).detach();
}
// A thread of the test itself.
class thread {
public:
    template <class F, class... X>
    explicit thread(F code, X... x) {
        state& s = all();
        {
            const std::lock_guard<std::mutex> held(s.lock);
            number_ = s.ended.size();
            s.ended.push_back(false);
        }
        std::thread([=, number = number_, &s]() mutable {
            me() = number;
            {
                std::unique_lock<std::mutex> held(s.lock);
                s.next.wait(held, [&s, number] { return s.turn == number; });
            }
            code(x...);
            const std::lock_guard<std::mutex> held(s.lock);
            s.moves++;
            s.ended[number] = true;
            pass_on(s);
        }).detach();
    }
    void join() const {
        while (!all().ended[number_]) {
            if (!wait() && !all().ended[number_]) {
                std::fputs("deadlock: a thread of the test waits for data\n", stderr);
                std::abort();
            }
        }
    }

private:
    size_t number_;
};

// The same, but only once for the same code with the same streams: a block starts its tasks each
// time it runs, and they are still there.
template <class F, class... ARGUMENTS>
void start_once(F code, const ARGUMENTS&... arguments) {
    static std::set<std::vector<const volatile void*>> running;
    if (running.insert({static_cast<const volatile void*>(&arguments)...}).second) {
        start(code);
    }
}
}  // namespace hls_tasks
#endif
namespace hls_tasks {
// Where a thread of the test sleeps, the others go on. A look at a clock is no reason to stop.
template <class TIME>
void sleep_for(const TIME& time) {
#ifdef HLS_TYPES_FOR_ALTERA
    const auto end = std::chrono::steady_clock::now() + time;
    sleeping()++;
    do {
        let_others_run();
    } while (std::chrono::steady_clock::now() < end);
    sleeping()--;
#else
    (void)time;
    all().looks++;
    let_others_run();
#endif
}
}  // namespace hls_tasks
