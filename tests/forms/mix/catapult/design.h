// SPDX-License-Identifier: MIT
#pragma once
#include <ac_fixed.h>

typedef ac_fixed<12, 5, true, AC_RND, AC_SAT> level;
typedef ac_fixed<9, 1, false> share;
typedef ac_fixed<10, 4, true, AC_TRN, AC_SAT> output;

output mix(level a, level b, share part);
