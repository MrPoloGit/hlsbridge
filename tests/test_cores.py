#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""AMD's FIR and FFT cores, its DSP intrinsics, and libraries outside the design: test_cores.py CXX."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from test_convert import FLAGS, ROOT

CXX = "c++"
DESIGN = ROOT / "tests/cores"
TOPS = ("filter", "raise_rate", "lower_rate", "transform_scaled", "transform_unscaled", "transform_float", "systolic")


def convert(target: str, out: Path, *options: str) -> None:
    done = subprocess.run([sys.executable, str(ROOT / "src/hlsbridge.py"), "--from", "vitis", "--target", target,
                           "--out", str(out), *options], capture_output=True, text=True)
    if done.returncode:
        raise AssertionError(f"{target}: {done.stderr[-900:]}")


def run(target: str, out: Path, *sources: str) -> str:
    built = subprocess.run([CXX, "-std=c++20", "-O1", "-w", f"-I{out}", *FLAGS[target], *(str(out / s) for s in sources),
                            "-o", str(out / "program")], capture_output=True, text=True)
    if built.returncode:
        raise AssertionError(f"{target}: {built.stderr[:1500]}")
    return subprocess.run([str(out / "program")], capture_output=True, text=True, timeout=60).stdout


# As in AMD's vision library: a guard with two spellings, a constant member, and an int from ap_ints.
LIMITS = """#ifndef LIMITS_HPP__
#define LIMITS_HPP_
#include <ap_int.h>
struct unit {
    static const int value = 1;
};
template <class T>
int product(int a, int b) {
#pragma HLS INLINE
    ap_uint<16> x = a, y = b;
    ap_uint<32> both;
#pragma HLS BIND_OP variable=both op=mul impl=dsp
    both = x * y;
    return (both * T::value + 1) - 1;
}
inline int area(int a, int b) {
#pragma HLS INLINE
    return product<unit>(a, b);
}
"""

# What the bit-accurate model of AMD's FIR Compiler gives for tests/cores/rates.cpp.
RATES = {
    "one": 4018858012,
    "three": 2159844779,
    "up2x2": 2015142942,
    "down3x2": 3091063559,
    "zeropack": 2449943812,
    "up5d3": 2203292642,
    "up2d3": 3623895269,
    "up3d4x2": 762649502,
    "zero": 3671184741,
    "inf": 629878244,
    "even": 3986313925,
    "odd": 314749060,
    "down": 1240434276,
    "up": 3060628709,
}

# What the bit-accurate model of AMD's FFT core (9.1) gives for tests/cores/transforms.cpp.
TRANSFORMS = {
    "pipelined": 2987756250,
    "pipelined-even": 4147914514,
    "pipelined-grows": 1624616705,
    "pipelined-block": 2241931693,
    "pipelined-float": 1467169141,
    "odd": 586124469,
    "odd-even": 2519821167,
    "odd-grows": 3176763744,
    "odd-block": 2758390402,
    "odd-float": 2467421330,
    "radix4": 4006706944,
    "radix4-even": 2061062225,
    "radix4-grows": 995720659,
    "radix4-block": 817087938,
    "radix4-float": 31743247,
    "radix2": 3373482148,
    "radix2-even": 2515639145,
    "radix2-grows": 3519378644,
    "radix2-block": 3740567859,
    "radix2-float": 1165488333,
    "lite": 3373482148,
    "lite-even": 2515639145,
    "lite-grows": 3519378644,
    "lite-block": 3740567859,
    "lite-float": 1165488333,
    "native2": 2279983929,
    "native4": 1320729457,
    "native8": 964406413,
}


class Cores(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.d = Path(folder.name)

    def test_every_tool(self) -> None:
        def one(target: str) -> str:
            out = self.d / target
            convert(target, out, *(x for t in TOPS for x in ("--top", t)), str(DESIGN / "design.cpp"),
                    str(DESIGN / "test.cpp"))
            return run(target, out, "design_altera.cpp" if target == "altera" else "design.cpp", "test.cpp")
        with ThreadPoolExecutor(4) as pool:
            for target, result in zip(FLAGS, [pool.submit(one, t) for t in FLAGS]):
                with self.subTest(target):
                    self.assertEqual(result.result(), "pass\n")

    def checksums(self, source: str, expected: dict[str, int]) -> None:
        def one(target: str) -> dict[str, int]:
            program = self.d / f"{source}-{target}"
            built = subprocess.run([CXX, "-std=c++20", "-O1", "-w", f"-I{ROOT}/src/include", *FLAGS[target], str(DESIGN / f"{source}.cpp"),
                                    "-o", str(program)], capture_output=True, text=True)
            self.assertEqual(built.returncode, 0, built.stderr[:1500])
            words = subprocess.run([str(program)], capture_output=True, text=True, timeout=60).stdout.split()
            return dict(zip(words[::2], map(int, words[1::2])))
        with ThreadPoolExecutor(4) as pool:
            for target, result in zip(FLAGS, [pool.submit(one, t) for t in FLAGS]):
                with self.subTest(target):
                    self.assertEqual(result.result(), expected)

    def test_rates(self) -> None:
        """Channels, fractional rates and rounding of hls_ip_fir.h against AMD's model."""
        self.checksums("rates", RATES)

    def test_transforms(self) -> None:
        """Architectures, scaling and rounding of hls_ip_fft.h against AMD's model."""
        self.checksums("transforms", TRANSFORMS)

    def test_library(self) -> None:
        """Headers from --library are converted too, and those that nothing includes stay away."""
        library, design = self.d / "blocks", self.d / "design"
        (library / "math").mkdir(parents=True)
        design.mkdir()
        (library / "math/scale.hpp").write_text("""#pragma once
#include "limits.hpp"
#include <hls_stream.h>
template <int DEPTH>
void pass(hls::stream<int, DEPTH>& in, hls::stream<int>& out, int by) {  // the depth is part of the type
#pragma HLS INLINE
    out.write(area(in.read(), by));
}
template <int N>
void scale(hls::stream<int>& in, hls::stream<int>& out, int by) {
    for (int i = 0; i < N; i++) {
#pragma HLS PIPELINE II=1
        hls::stream<int, 2> one;
        hls::stream<int, 2> two;
        one.write(in.read());
        pass(one, two, by);
        out.write(limit(two.read()));
    }
}
""")
        (library / "math/limits.hpp").write_text(LIMITS + "inline int limit(int x) {\n#pragma HLS INLINE\n    return x > 50 ? 50 : x;\n}\n#endif\n")
        (library / "math/unused.hpp").write_text("this is not C++\n")
        (design / "top.cpp").write_text("""#include <math/scale.hpp>
void top(hls::stream<int>& in, hls::stream<int>& out) {
    scale<8>(in, out, 9);
}
""")
        (design / "test.cpp").write_text("""#include <cstdio>
#include <hls_stream.h>
void top(hls::stream<int>& in, hls::stream<int>& out);
int main() {
    hls::stream<int> in, out;
    for (int i = 0; i < 8; i++) in.write(i);
    top(in, out);
    for (int i = 0; i < 8; i++) std::printf("%d ", out.read());
}
""")
        for target in FLAGS:
            with self.subTest(target):
                out = self.d / f"library-{target}"
                convert(target, out, "--library", str(library), "--top", "top", str(design / "top.cpp"), str(design / "test.cpp"))
                self.assertNotIn("#pragma HLS PIPELINE" if target != "vitis" else "hls_pipeline",
                                 (out / "blocks/math/scale.hpp").read_text())
                self.assertFalse((out / "blocks/math/unused.hpp").exists())
                built = subprocess.run([CXX, "-std=c++20", "-w", f"-I{out}", f"-I{out}/blocks", *FLAGS[target], str(
                    out / ("design_altera.cpp" if target == "altera" else "top.cpp")), str(out / "test.cpp"), "-o",
                    str(out / "program")], capture_output=True, text=True)
                self.assertEqual(built.returncode, 0, built.stderr[:900])
                self.assertEqual(subprocess.run([str(out / "program")], capture_output=True, text=True, timeout=30).stdout,
                                 "0 9 18 27 36 45 50 50 ")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        CXX = sys.argv.pop(1)
    try:
        import clang.cindex  # noqa: F401
    except ImportError:
        print("clang's Python bindings are missing")
        sys.exit(77)
    unittest.main()
