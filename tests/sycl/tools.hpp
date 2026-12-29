// SPDX-License-Identifier: MIT
// The parts of Intel's fpga_tools that hlsbridge knows by name, as short as possible.
#pragma once
#include <sycl/sycl.hpp>
#include <type_traits>
#include <utility>

namespace fpga_tools {
template <class I, I... N, class F>
constexpr void UnrolledLoop(std::integer_sequence<I, N...>, F&& f) {
    (f(std::integral_constant<I, N>{}), ...);
}
template <std::size_t N, class F>
constexpr void UnrolledLoop(F&& f) {
    UnrolledLoop(std::make_index_sequence<N>{}, std::forward<F>(f));
}

template <class Id, class T, std::size_t DEPTH, std::size_t... DIMS>
struct PipeArray {
    template <std::size_t... I>
    struct StructId;
    template <std::size_t... I>
    struct Verify {
        using VerifiedPipe = sycl::ext::intel::pipe<StructId<I...>, T, DEPTH>;
    };
    template <std::size_t... I>
    using PipeAt = typename Verify<I...>::VerifiedPipe;
};

namespace detail {
template <bool FOREVER, class Id>
struct Autorun_impl {
    template <class S, class K>
    Autorun_impl(S selector, K kernel) {
        sycl::queue q{selector};
        q.single_task<Id>(kernel);
    }
};
}  // namespace detail
template <class Id = void>
using Autorun = detail::Autorun_impl<false, Id>;
template <class Id = void>
using AutorunForever = detail::Autorun_impl<true, Id>;
}  // namespace fpga_tools
