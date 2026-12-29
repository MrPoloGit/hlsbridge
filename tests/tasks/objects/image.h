// SPDX-License-Identifier: MIT
// A class template that holds a stream, as the images of AMD's Vitis Vision do.
#pragma once
#include <ap_int.h>
#include <hls_stream.h>

constexpr int DEPTH = 4;

template <class T, int ROWS, int COLS, int PLACES = DEPTH>
class image {
public:
    typedef T pixel;
    int rows, cols;
    hls::stream<T, PLACES> data;

    image() : rows(ROWS), cols(COLS) {}
    image(int r, int c) : rows(r), cols(c) {}
    T read() { return data.read(); }
    void write(const T& v);
    int size() const;
};
template <class T, int ROWS, int COLS, int PLACES>
void image<T, ROWS, COLS, PLACES>::write(const T& v) {
    data.write(v);
}
template <class T, int ROWS, int COLS, int PLACES>
int image<T, ROWS, COLS, PLACES>::size() const {
    return rows * cols;
}

template <class T, int ROWS, int COLS, int PLACES>
void load(const T* in, image<T, ROWS, COLS, PLACES>& out) {
    for (int i = 0; i < out.size(); i++) {
#pragma HLS PIPELINE II = 1
        out.write(in[i]);
    }
}
template <class T, int ROWS, int COLS, int PLACES>
void brighten(image<T, ROWS, COLS, PLACES>& in, image<T, ROWS, COLS, PLACES>& out, int by) {
    for (int i = 0; i < in.size(); i++) {
#pragma HLS PIPELINE II = 1
        out.write(in.read() + by);
    }
}

// Members that only differ in what the stream carries, and a region with an 'if' before its calls.
template <class T, int ROWS, int COLS>
struct store {
    static void take(hls::stream<T>& in, hls::stream<int>& out, int n) {
        for (int i = 0; i < n; i++) {
#pragma HLS PIPELINE II = 1
            out.write(int(in.read()));
        }
    }
    static void put(hls::stream<int>& in, T* out, int n, int step) {
        for (int i = 0; i < n; i++) {
#pragma HLS PIPELINE II = 1
            out[i * step] = in.read();
        }
    }
    template <int PLACES>
    static void run(image<T, ROWS, COLS, PLACES>& in, T* out, int step) {
#pragma HLS DATAFLOW
        int used;
        if (step == 0)
            used = 1;
        else
            used = step;
        hls::stream<int> wide;
        take(in.data, wide, in.size());
        put(wide, out, in.rows * in.cols, used);
    }
};
