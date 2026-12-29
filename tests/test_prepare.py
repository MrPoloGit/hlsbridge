#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""_Pragma, pragmas that depend on macros, and pragmas that depend on template arguments: test_prepare.py CXX."""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from test_convert import FLAGS, ROOT, STREAM

import hlscases
import hlsprepare
import hlsread

CXX = "c++"
DESIGN = ROOT / "tests/settings"
SETTINGS = ((), ("-DMODE=1",), ("-DMODE=7",), ("-DEXTRA",), ("-DMODE=1", "-DEXTRA"))
SYNTHESIS = ("-D__SYNTHESIS__", "-DMODE=7", "-DEXTRA")


def convert(target: str, out: Path, root: Path = DESIGN, options: tuple[str, ...] = ()) -> str:
    done = subprocess.run([sys.executable, str(ROOT / "src/hlsbridge.py"), "--from", "vitis", "--root", str(root), "--top", "work",
                           "--target", target, "--out", str(out), *options, *map(str, sorted(root.glob("*.cpp")))],
                          capture_output=True, text=True)
    return done.stderr


class Macros(unittest.TestCase):
    MACROS = {"STR": (["x"], "#x"), "DO": (["x"], "_Pragma(STR(x))"), "BY": (["n"], "DO(HLS UNROLL factor = n)"), "N": (None, "4"),
              "BOTH": (["a", "..."], "a DO(HLS __VA_ARGS__)"), "GLUE": (["a"], "a##_x DO(HLS INLINE)")}

    def test_expansion(self) -> None:
        for code, want in (("BY(N)", '_Pragma("HLS UNROLL factor = N")'), ("BOTH(f(1, 2);, PIPELINE off)", 'f(1, 2); _Pragma("HLS PIPELINE off")'),
                           ("GLUE(y)", 'y_x _Pragma("HLS INLINE")'), ('"BY(N)" + N', '"BY(N)" + N')):
            with self.subTest(code):
                self.assertEqual(hlsprepare.expand(code, self.MACROS, {"DO", "BY", "BOTH", "GLUE"}), want)  # type: ignore[arg-type]


class Merging(unittest.TestCase):
    def select(self, text: str, flags: tuple[str, ...]) -> str:
        done = subprocess.run([CXX, "-E", "-P", "-x", "c++", *flags, "-"], input=text, check=True, capture_output=True, text=True)
        return "".join(done.stdout.split())

    def test_every_setting_gives_its_text(self) -> None:
        yes = "a;\n#ifdef Q\nb;\n#else\nc;\n#endif\n/* 1\n2 */ d;\ne;\n"
        no = "a;\n#ifdef Q\nb2;\n#endif\n/* 1\n3 */ d;\nf;\ne;\n"
        text = hlsprepare.combine("defined(X)", yes, no)
        for flags in ((), ("-DQ",)):
            self.assertEqual(self.select(text, (*flags, "-DX")), self.select(yes, flags))
            self.assertEqual(self.select(text, flags), self.select(no, flags))

    def test_changes_at_the_same_place(self) -> None:
        self.assertEqual(hlsprepare.overlay("a\nb\nc\n", ["A\nb\nc\n", "a\nb\nC\n"]), "A\nb\nC\n")
        with self.assertRaises(hlsprepare.Conflict):
            hlsprepare.overlay("a\nb\nc\n", ["a\nx\nc\n", "a\ny\nc\n"])


class Cases(unittest.TestCase):
    def test_opposites(self) -> None:
        for a, b in (("N != 0", "N == 0"), ("N", "N == 0"), ("!N", "N"), ("N <= 4", "N > 4")):
            with self.subTest(a):
                (first, one), (second, two) = hlscases.normal(a), hlscases.normal(b)
                self.assertEqual(first, second)
                self.assertNotEqual(one, two)
        self.assertFalse(hlscases.possible({"N==1": True, "N==2": True}))


class Design(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.d = Path(folder.name)

    def output(self, where: Path, flags: list[str], source: str, setting: tuple[str, ...]) -> str:
        program = self.d / f"program{abs(hash((where, setting)))}"
        built = subprocess.run([CXX, "-std=c++20", "-w", f"-I{where}", *flags, *setting, "-include", str(where / source),
                                str(where / "test.cpp"), "-o", str(program)], capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, f"{setting}: {built.stderr[:900]}")
        return subprocess.run([str(program)], check=True, capture_output=True, text=True, timeout=30).stdout

    def check(self, target: str) -> Path:
        headers = self.d / "amd"
        headers.mkdir()
        (headers / "hls_stream.h").write_text(STREAM)
        out = self.d / "out"
        self.assertEqual(convert(target, out), "")
        source = "design_altera.cpp" if target == "altera" else "design.cpp"
        with ThreadPoolExecutor(4) as pool:
            want = pool.map(lambda s: self.output(DESIGN, [f"-I{headers}", f"-I{ROOT}/src/include", *FLAGS["generic"]], "design.cpp", s), SETTINGS)
            got = pool.map(lambda s: self.output(out, FLAGS[target], source, s), SETTINGS)
            for setting, a, b in zip(SETTINGS, want, got):
                with self.subTest(setting):
                    self.assertEqual(a, b)
        text = "".join((out / f).read_text() for f in ("design.h", "design.cpp"))
        self.assertNotIn("_Pragma", text)
        self.assertNotIn(hlsprepare.MARK, text)
        if target != "vitis":
            self.assertNotRegex(text, r"(?i)#\s*pragma HLS (if|pipeline|unroll|inline|array_)")
        return out

    def pragmas(self, out: Path, setting: tuple[str, ...]) -> list[str]:
        """What a compiler sees of the pragmas with this setting."""
        code = re.sub(r"^\s*#\s*include[^\n]*", "", (out / "design.h").read_text() + (out / "design.cpp").read_text(), flags=re.MULTILINE)
        done = subprocess.run([CXX, "-E", "-P", "-x", "c++", *setting, "-"], input=code, check=True, capture_output=True, text=True)
        return [re.sub(r"\s*=\s*", "=", " ".join(x.split())) for x in done.stdout.split("\n") if x.strip().startswith("#pragma")]

    def test_vitis(self) -> None:
        out = self.check("vitis")
        last = {(): "UNROLL factor=2", ("-DMODE=1",): "PIPELINE II=1", ("-DMODE=7",): "UNROLL factor=LANES"}
        for setting, want in last.items():
            with self.subTest(setting):
                found = self.pragmas(out, setting)
                self.assertEqual([p for p in found if re.search(r"UNROLL|PIPELINE II=1", p)].count(f"#pragma HLS {want}"),
                                 2 if "PIPELINE" in want else 1, found)
                self.assertFalse(any("INLINE off" in p or "TRIPCOUNT" in p for p in found if " if " not in p), found)
        found = self.pragmas(out, SYNTHESIS)
        self.assertTrue(any("INLINE off" in p and " if " not in p for p in found), found)
        self.assertTrue(any("TRIPCOUNT" in p for p in found), found)

    def test_smarthls(self) -> None:
        out = self.check("smarthls")
        self.assertIn("#pragma HLS loop pipeline II(PIPE)", self.pragmas(out, ()))
        self.assertIn("#pragma HLS loop unroll factor(4)", [p.replace("LANES", "4") for p in self.pragmas(out, ("-DMODE=7",))])

    def test_catapult(self) -> None:
        self.check("catapult")

    def test_altera(self) -> None:
        self.check("altera")

    def test_given_macros_leave_one_setting(self) -> None:
        self.assertEqual(convert("vitis", self.d / "out", options=("-D", "MODE=1", "-D", "EXTRA")), "")
        text = (self.d / "out/design.cpp").read_text()
        self.assertNotIn("#if MODE", text)
        self.assertIn("LOOP_TRIPCOUNT", text)

    def test_code_that_asks_for_its_tool(self) -> None:
        """A pragma in an #if on HLSBRIDGE_TARGET_X or a macro that also switches AMD's headers off."""
        root, out = self.d / "asks", self.d / "generic"
        root.mkdir()
        (root / "x.cpp").write_text("""#ifndef PLAIN
#include <ap_int.h>
#endif
#if !defined(PLAIN) && !defined(HLSBRIDGE_TARGET_ALTERA)
static ap_uint<8> next(ap_uint<8> x) {
#pragma HLS INLINE
    return x + 1;
}
#else
static int next(int x) {
#pragma HLS INLINE
    return (x + 1) % 256;
}
#endif
void work(int* a) { *a = next(*a); }
""")
        self.assertEqual(convert("generic", out, root), "")
        text = (out / "x.cpp").read_text()
        self.assertNotIn("ap_int.h", text)
        self.assertIn("HLSBRIDGE_TARGET_ALTERA", text)

    def test_errors_name_the_original_line(self) -> None:
        root = self.d / "bad"
        root.mkdir()
        (root / "x.cpp").write_text("#ifdef A\n#define P _Pragma(\"HLS INLINE\")\n#else\n#define P\n#endif\nvoid work(int* a) {\n    P\n"
                                    "#pragma HLS NONSENSE\n    a[0]++;\n}\n")
        self.assertIn("x.cpp:8: unknown pragma", convert("vitis", self.d / "out", root))


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        CXX = sys.argv.pop(1)
    try:
        hlsread.load_clang()
    except hlsread.ReadError as error:
        print(error)
        sys.exit(77)
    unittest.main()
