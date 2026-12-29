// SPDX-License-Identifier: MIT
#include "design.h"

template <int PIPE, int N>
static int sum(const int a[N]);

struct unit {
    int gain;
};
template <int W>
struct scaler {
    int run(int x) {
#pragma HLS if (W > 4) INLINE off
#pragma HLS if (W <= 4) INLINE
        return x * W;
    }
};

static int twice(int x) {
    KEEP
    return 2 * x;  // "HLS"
}

template <int PIPE, int N>
static int sum(const int a[N]) {
    int s = 0;
#pragma HLS if (PIPE != 0) ARRAY_PARTITION variable=a complete
ADD:
    for (int i = 0; i < N; i++) {
#pragma HLS if (PIPE == 0) pipeline off
#pragma HLS if (PIPE != 0) pipeline II=PIPE
        s += a[i];
    }
    return s;
}

int work(const int a[16], int b[16]) {
    int part[16];
#if DEEP
#pragma HLS ARRAY_PARTITION variable=part cyclic factor=4
#endif
    FAST_LOOP(i, 16)
        part[i] = twice(a[i]);
    }
LAST:
    for (int i = 0; i < 16; i++) {
#if MODE == 1
#pragma HLS PIPELINE II=1
#elif MODE == 2
#pragma HLS UNROLL factor=2
#else
        UNROLL_BY(LANES)
#endif
#ifdef EXTRA
#pragma HLS LOOP_TRIPCOUNT min=16 max=16
        part[i] += 3;
#endif
        b[i] = part[i] + MODE;
    }
    scaler<3> x;
    scaler<8> y;
    return sum<0, 16>(b) + sum<2, 16>(part) + x.run(1) + y.run(2);
}
