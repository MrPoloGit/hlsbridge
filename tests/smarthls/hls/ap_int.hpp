// SPDX-License-Identifier: MIT
// Stands in for the SmartHLS header of this name, which only comes with the tool. It offers what
// the manual documents and the kernels use, on top of AMD's open ap_int. Shifting a signed value
// right does not compile, because SmartHLS shifts in zeros where every other tool shifts in signs.
#pragma once

#include <ap_int.h>

namespace hls {

template <int W>
struct ap_uint : ::ap_uint<W> {
    ap_uint() {}
    template <class T>
    ap_uint(const T& v) : ::ap_uint<W>(v) {}
};

template <int W>
struct ap_int : ::ap_int<W> {
    ap_int() {}
    template <class T>
    ap_int(const T& v) : ::ap_int<W>(v) {}
    template <class T>
    void operator>>(const T&) const = delete;
    template <class T>
    void operator>>=(const T&) = delete;
};

}  // namespace hls
