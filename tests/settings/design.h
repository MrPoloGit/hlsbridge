// SPDX-License-Identifier: MIT
#ifndef DESIGN_H
#define DESIGN_H
#include <ap_int.h>
#include <hls_stream.h>
#define STR(x) #x
#define DO_PRAGMA(x) _Pragma(STR(x))
#define UNROLL_BY(n) \
    DO_PRAGMA(HLS UNROLL factor = n)
#ifdef __SYNTHESIS__
#define KEEP _Pragma("HLS INLINE off")
#else
#define KEEP
#endif
#define LANES 4
#define EACH(i, n) for (int i = 0; i < (n); i++)
#define FAST_LOOP(i, n) EACH(i, n) { _Pragma("HLS PIPELINE II=1")
#ifndef MODE
#define MODE 2
#endif
#define DEEP 1
int work(const int a[16], int b[16]);
#endif
