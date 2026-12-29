// SPDX-License-Identifier: MIT
// Stands in for the SmartHLS header of this name (see ap_int.hpp), on top of AMD's open ap_fixed.
#pragma once

#include <ap_fixed.h>

namespace hls {
template <int W, int I, ap_q_mode Q = AP_TRN, ap_o_mode O = AP_WRAP>
using ap_fixpt = ::ap_fixed<W, I, Q, O>;
template <int W, int I, ap_q_mode Q = AP_TRN, ap_o_mode O = AP_WRAP>
using ap_ufixpt = ::ap_ufixed<W, I, Q, O>;
}  // namespace hls
