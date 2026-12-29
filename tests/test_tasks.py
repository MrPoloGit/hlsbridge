#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""hls::task, split and merge channels, streams of blocks and burst_maxi in every tool: test_tasks.py CXX."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from test_convert import FLAGS, ROOT

CXX = "c++"
DESIGN = ROOT / "tests/tasks"
TOPS = ("spread", "any_order", "sorted", "reversed", "bursts")


def convert(target: str, out: Path, *sources: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(ROOT / "src/hlsbridge.py"), "--from", "vitis", "--target", target,
                           "--out", str(out), *sources], capture_output=True, text=True)


class Tasks(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.d = Path(folder.name)

    def test_every_tool(self) -> None:
        def one(target: str) -> list[tuple[int, str, str]]:
            out = self.d / target
            done = convert(target, out, *(x for t in TOPS for x in ("--top", t)), str(DESIGN / "design.cpp"),
                           str(DESIGN / "test.cpp"))
            self.assertEqual(done.returncode, 0, done.stderr[-900:])
            source = out / ("design_altera.cpp" if target == "altera" else "design.cpp")
            built = subprocess.run([CXX, "-std=c++20", "-O0", "-w", "-pthread", f"-I{out}", *FLAGS[target], str(source),
                                    str(out / "test.cpp"), "-o", str(out / "program")], capture_output=True, text=True)
            self.assertEqual(built.returncode, 0, built.stderr[:1500])
            results = []
            for more in ([], ["more"]):
                ran = subprocess.run([str(out / "program"), *more], capture_output=True, text=True, timeout=60)
                results.append((ran.returncode, ran.stdout, ran.stderr))
            return results
        with ThreadPoolExecutor(4) as pool:
            for target, result in zip(FLAGS, [pool.submit(one, t) for t in FLAGS]):
                with self.subTest(target):
                    whole, one_more = result.result()
                    self.assertEqual(whole, (0, "pass\n", ""))
                    self.assertNotEqual(one_more[0], 0)  # all functions wait: an error, no hang
                    self.assertNotIn("nothing", one_more[1])

    def outputs(self, folder: str, *tops: str) -> None:
        def one(target: str) -> str:
            out = self.d / f"{folder}-{target}"
            done = convert(target, out, *(x for t in tops for x in ("--top", t)),
                           str(DESIGN / folder / "design.cpp"), str(DESIGN / folder / "test.cpp"))
            self.assertEqual(done.returncode, 0, done.stderr[-900:])
            source = out / ("design_altera.cpp" if target == "altera" else "design.cpp")
            built = subprocess.run([CXX, "-std=c++20", "-O0", "-w", "-pthread", f"-I{out}", *FLAGS[target], str(source),
                                    str(out / "test.cpp"), "-o", str(out / "program")], capture_output=True, text=True)
            self.assertEqual(built.returncode, 0, built.stderr[:1500])
            return subprocess.run([str(out / "program")], capture_output=True, text=True, timeout=60).stdout
        with ThreadPoolExecutor(4) as pool:
            for target, result in zip(FLAGS, [pool.submit(one, t) for t in FLAGS]):
                with self.subTest(target):
                    self.assertEqual(result.result(), (DESIGN / folder / "expected.txt").read_text())

    def test_tops(self) -> None:
        """HLS_TOP_TASK, HLS_TOP_AUTORESTART and ap_float; the last line is as with AMD's own headers."""
        self.outputs("tops", "add", "scale", "rounds", "third")

    def test_regions(self) -> None:
        """Endless tasks below the top function."""
        self.outputs("regions", "totals")

    def test_offsets(self) -> None:
        """hls::m_axi_buf, whose offsets the test gives from a thread while the kernel runs."""
        self.outputs("offsets", "reader")

    def test_objects(self) -> None:
        """Class templates that hold streams, and members that only differ in what a stream carries."""
        self.outputs("objects", "brighter")

    def test_hardware(self) -> None:
        """What the tools' compilers see: endless functions, and in SmartHLS threads for them."""
        for target, words in {"smarthls": ["hls::thread<void>(square_task, hls::ref("], "catapult": ["while (true)"],
                              "vitis": ["hls::task work[WORKERS]", "hls::split::round_robin"]}.items():
            with self.subTest(target):
                out = self.d / target
                done = convert(target, out, "--top", "spread", str(DESIGN / "design.cpp"))
                self.assertEqual(done.returncode, 0, done.stderr[-900:])
                for word in words:
                    self.assertIn(word, (out / "design.cpp").read_text())

    def test_refused(self) -> None:
        """Code that would change its meaning gets an error, or a note."""
        start = "#include <hls_streamofblocks.h>\n#include <hls_burst_maxi.h>\n#include <hls_task.h>\ntypedef int block[4];\n"
        for code, error in {
            "void top(hls::stream_of_blocks<block>& s, int n) {\n    hls::write_lock<block> b(s);\n    if (n) return;\n    b[0] = n;\n}\n":
                "x.cpp:7: cannot read 'return' while a write_lock is held",
            "int part(hls::burst_maxi<int> p) { return p.read(); }\nint top(hls::burst_maxi<int> p) {\n"
            "    p.read_request(0, 1);\n    return part(p);\n}\n":
                "x.cpp:5: burst_maxi 'p': the requests and the data of its reads are in different functions",
        }.items():
            with self.subTest(error):
                source = self.d / "x.cpp"
                source.write_text(start + code)
                done = convert("catapult", self.d / "x", "--top", "top", str(source))
                self.assertEqual(done.returncode, 1)
                self.assertIn(error, done.stderr)
        inner = self.d / "deep" / "inner.cpp"
        inner.parent.mkdir()
        inner.write_text("""#include <hls_task.h>
void one(hls::stream<int>& in, hls::stream<int>& out) { out.write(in.read()); }
void put(int v, hls::stream<int>& out) { out.write(v); }
void get(hls::stream<int>& in, int* v) { *v = in.read(); }
void region(int v, int* w) {
#pragma HLS DATAFLOW
    hls_thread_local hls::stream<int> a, b;
    hls_thread_local hls::task t(one, a, b);
    put(v, a);
    get(b, w);
}
void top(int v, int* w) { region(v, w); region(*w, w); }
""")
        done = convert("altera", self.d / "inner", "--top", "top", str(inner))
        self.assertEqual(done.returncode, 0, done.stderr[-900:])
        self.assertIn("a function that never ends runs inside a function that ends", (self.d / "inner/HAND_WORK.txt").read_text())


if __name__ == "__main__":
    if len(sys.argv) > 1:
        CXX = sys.argv.pop(1)
    try:
        import clang.cindex  # noqa: F401
    except ImportError:
        print("clang's Python bindings are missing")
        sys.exit(77)
    unittest.main()
