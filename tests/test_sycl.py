#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""SYCL forms that need more than one step, such as task_sequence and arrays of pipes: test_sycl.py CXX."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from test_convert import FLAGS, ROOT

from hlssycl import constant_value  # test_convert.py adds its folder

CXX = "c++"
DESIGN = ROOT / "tests/sycl"


class Sycl(unittest.TestCase):
    maxDiff = None

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def output(self, target: str, design: Path = DESIGN, *arguments: str) -> str:
        out = self.folder / f"{design.name}{len(arguments)}-{target}"
        done = subprocess.run([sys.executable, str(ROOT / "src/hlsbridge.py"), "--from", "altera", "--target", target,
                               "--root", str(design), "--out", str(out),
                               str(design / "design.cpp")], capture_output=True, text=True)
        if done.returncode:
            return done.stderr[-900:]
        kernels = "design_altera.cpp" if target == "altera" else "kernels.cpp"
        built = subprocess.run([CXX, "-std=c++20", "-w", f"-I{out}", *FLAGS[target], str(out / "design.cpp"),
                                str(out / kernels), "-o", str(out / "program")], capture_output=True, text=True)
        if built.returncode:
            return built.stderr[:1500]
        done = subprocess.run([str(out / "program"), *arguments], capture_output=True, text=True, timeout=30)
        return done.stdout + done.stderr

    def test_every_tool(self) -> None:
        with ThreadPoolExecutor(5) as pool:
            for target, result in zip(FLAGS, [pool.submit(self.output, t) for t in FLAGS]):
                with self.subTest(target):
                    self.assertEqual(result.result(), (DESIGN / "expected.txt").read_text())

    def test_together(self) -> None:
        """Kernels that work while the test answers them, or that wait for each other."""
        design = DESIGN / "together"
        with ThreadPoolExecutor(5) as pool:
            for target, result in zip(FLAGS, [pool.submit(self.output, t, design) for t in FLAGS]):
                with self.subTest(target):
                    self.assertEqual(result.result(), (design / "expected.txt").read_text())
        self.assertEqual(self.output("vitis", design, "more"), (design / "expected.txt").read_text()
                         + "deadlock: a kernel waits for data, and the test for the kernel\n")

    def test_classes(self) -> None:
        """Kernels in class templates, pointers in pipes, 10,000 values between kernels, and buffers."""
        design = DESIGN / "classes"
        with ThreadPoolExecutor(5) as pool:
            for target, result in zip(FLAGS, [pool.submit(self.output, t, design) for t in FLAGS]):
                with self.subTest(target):
                    self.assertEqual(result.result(), (design / "expected.txt").read_text())

    def test_constants(self) -> None:
        self.assertEqual(constant_value("(LANES + 4) - 3 * 2", {"LANES": "12"}), 10)
        for text in ("2 ** 3", "7 // 2", "1 / 0", "1 % 0"):
            with self.subTest(text):
                self.assertIsNone(constant_value(text, {}))


if __name__ == "__main__":
    if len(sys.argv) > 1:
        CXX = sys.argv.pop(1)
    try:
        import clang.cindex  # noqa: F401
    except ImportError:
        print("clang's Python bindings are missing")
        sys.exit(77)
    unittest.main()
