#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Tests with a whole library in Vitis HLS: test_library.py CXX. It is not part of this repository;
HLSBRIDGE_LIBRARY names its folder. Returns 77 without it or clang's Python bindings."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from test_convert import FLAGS, ROOT

CXX = "c++"
LIBRARY = Path(os.environ.get("HLSBRIDGE_LIBRARY", ROOT.parent / "hwinfer")).resolve()
SIZES = {"narrow": 128, "one_channel": 512, "wide": 512}
TESTS = ("tests/test_tops.cpp", "tests/test_util.h")


def convert(target: str, size: str, out: Path) -> None:
    """The wrappers in tops/ with all that they include, and their test."""
    files = sorted((LIBRARY / "tops").glob("*.cpp"))
    tops = [t for f in files for t in re.findall(r'^extern "C".*?(\w+)\(', f.read_text(), re.MULTILINE)]
    subprocess.run([sys.executable, str(ROOT / "src/hlsbridge.py"), "--from", "vitis", "--root", str(LIBRARY),
                    "--target", target, "--out", str(out), f"-DHWINFER_LINE_BITS={SIZES[size]}",
                    '-DHWINFER_TEST_DATA=""', "-I", str(LIBRARY / "tests/params" / size), "-I", str(LIBRARY),
                    "-I", str(LIBRARY / "tests"), *(x for t in tops for x in ("--top", t)), *map(str, files),
                    str(LIBRARY / TESTS[0])], check=True, stdout=subprocess.DEVNULL)


def lines(text: str) -> list[str]:
    """Lines without indentation, and pragmas without the spaces and order that formatters choose."""
    out = []
    for line in text.replace("\\\n", " ").split("\n"):
        line = " ".join(line.split())
        if line.startswith("#pragma"):
            line = " ".join(sorted(re.sub(r"\s*=\s*", "=", line).split()))
        if line:
            out.append(line)
    return out


class Library(unittest.TestCase):
    def test_vitis_comes_back(self) -> None:
        """Vitis code through the generic form is what it was."""
        with tempfile.TemporaryDirectory() as d:
            convert("vitis", "wide", Path(d))
            files = [p.relative_to(d) for p in Path(d).rglob("*.*") if p.parent.name in ("modules", "tops")]
            self.assertGreater(len(files), 25)
            for name in files:
                if name.name == "config.h":  # names the vendor's headers
                    continue
                with self.subTest(str(name)):
                    want = [x for x in lines((LIBRARY / name).read_text()) if "hls_stream.h" not in x]
                    got = [x for x in lines(Path(d, name).read_text()) if "GENERATED" not in x and "hls_types.h" not in x]
                    self.assertEqual(sorted(got), sorted(re.sub(r"\bhls::stream<", "channel<", x) for x in want))

    def check(self, target: str, size: str) -> None:
        """The converted wrappers against the library's own test, which takes its references from the
        generic form of the same modules, with the tool's types."""
        flags = [*FLAGS[target], f"-DHWINFER_LINE_BITS={SIZES[size]}", f"-I{LIBRARY}/tests/params/{size}",
                 f'-DHWINFER_TEST_DATA="{LIBRARY}/tests/data"']
        with tempfile.TemporaryDirectory() as d:
            design, generic = Path(d, "design"), Path(d, "generic")
            for form, out in ((target, design), ("generic", generic)):
                convert(form, size, out)
            notes = design / "HAND_WORK.txt"
            self.assertNotIn("To do by hand", notes.read_text() if notes.exists() else "")
            sources = [str(design / "design_altera.cpp"), "-DHLS_RUN_IN_PLACE"] if target == "altera" else [
                "-include", str(design / "modules/layer_engine.h"), *map(str, sorted((design / "tops").glob("*.cpp")))]
            parts = [["-Dhwinfer=converted", f"-I{design}", *sources],
                     [f"-I{generic}", f"-I{generic}/tests", f"-I{ROOT}/src/include", str(generic / TESTS[0])]]
            objects = []
            for n, part in enumerate(parts):
                Path(d, str(n)).mkdir()
                objects.append(subprocess.Popen([CXX, "-std=c++20", "-O1", "-w", *flags, *part, "-c"], cwd=Path(d, str(n))))
            self.assertEqual([p.wait() for p in objects], [0, 0])
            program = Path(d, "test")
            subprocess.run([CXX, "-pthread", *map(str, Path(d).glob("[01]/*.o")), "-o", str(program)], check=True)
            subprocess.run([str(program)], check=True, stdout=subprocess.DEVNULL, timeout=60)

    def every_size(self, target: str) -> None:
        with ThreadPoolExecutor(2) as pool:
            for size, result in [(s, pool.submit(self.check, target, s)) for s in SIZES]:
                with self.subTest(size):
                    result.result()

    def test_altera(self) -> None:
        self.every_size("altera")

    def test_catapult(self) -> None:
        self.every_size("catapult")

    def test_smarthls(self) -> None:
        self.every_size("smarthls")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        CXX = sys.argv.pop(1)
    if not list(LIBRARY.glob("tops/*.cpp")):
        print(f"no library in {LIBRARY}")
        sys.exit(77)
    try:
        import clang.cindex  # noqa: F401
    except ImportError:
        print("clang's Python bindings are missing")
        sys.exit(77)
    unittest.main()
