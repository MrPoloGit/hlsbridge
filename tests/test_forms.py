#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Every form of HLS code into every other: test_forms.py CXX.

tests/forms/ has small designs, each written by hand in all forms that hlsbridge reads. Each form
is converted to each tool, and through chains of tools, and must print what the original prints."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from test_convert import FLAGS, ROOT, STREAM

CXX = "c++"
DESIGNS = sorted(p.name for p in (ROOT / "tests/forms").iterdir() if p.is_dir())
FORMS = ("vitis", "vivado", "generic", "smarthls", "catapult", "altera")
TARGETS = ("vitis", "generic", "smarthls", "catapult", "altera")
# Each tool's output is read again, by the next one.
CHAINS = (("vitis", "smarthls", "generic", "vitis"), ("smarthls", "vitis", "catapult", "smarthls"),
          ("catapult", "smarthls", "generic", "altera"), ("vivado", "generic", "smarthls", "altera"),
          ("generic", "catapult", "vitis", "catapult"))
SYCL_FLAGS = ["-DHLSBRIDGE_TARGET_ALTERA", "-DHLS_SYCL_NAMESPACE=sycl", f"-I{ROOT}/src/include",
              f"-I{ROOT}/third_party/ac_types/include"]
# What Catapult has no pragma for; its settings go to directives.tcl, which is not read.
NOT_IN_CATAPULT = r"ARRAY_PARTITION|LOOP_TRIPCOUNT|DEPENDENCE|INTERFACE|STREAM"
jobs = ThreadPoolExecutor(min(8, os.cpu_count() or 1))


def copy(design: str, form: str, out: Path) -> Path:
    shutil.copytree(ROOT / "tests/forms" / design / form, out)
    if form != "altera":  # there the kernels and the program that starts them are one
        shutil.copy(ROOT / "tests/forms" / design / "test.cpp", out)
    return out


def convert(source: Path, form: str, target: str, out: Path, design: str) -> Path:
    """One conversion. A design's top function has its name; only some forms say in the code which it is."""
    options = ["--from", {"vivado": "vitis"}.get(form, form), "--target", target, "--root", str(source), "--out", str(out)]
    if form in ("vitis", "vivado"):
        options += ["--top", design]
    if form == "vivado":
        options += ["--tcl", str(source / "directives.tcl")]
    done = subprocess.run([sys.executable, str(ROOT / "src/hlsbridge.py"), *options,
                           *(str(source / f) for f in ("design.cpp", "test.cpp") if (source / f).exists())], capture_output=True, text=True)
    if done.returncode:
        raise AssertionError(f"{design}, {form} to {target}: {done.stderr[-600:]}")
    return out


def output(where: Path, tool: str, written: bool = False) -> str:
    """What the C test prints. ``written`` is for a design as it stands in tests/forms/."""
    if written and tool in ("vitis", "vivado"):  # AMD's names come from its own headers
        for header in ("hls_stream.h", "ap_axi_sdata.h", "hls_math.h", "hls_vector.h"):
            (where / header).write_text(STREAM if header == "hls_stream.h" else '#include "hls_types.h"\n')
        tool = "generic"  # the same open simulation types
    if written and tool == "altera":
        return program(where, [*SYCL_FLAGS, f"-I{sycl_headers(where)}", str(where / "test.cpp")])
    source = where / ("design_altera.cpp" if tool == "altera" else "design.cpp")
    if (where / "kernels.cpp").exists():  # read from Altera's form
        return program(where, [f"-I{where}", f"-I{ROOT}/src/include", *FLAGS[tool], str(where / "test.cpp"),
                               str(source if tool == "altera" else where / "kernels.cpp")])
    return program(where, [f"-I{where}", f"-I{ROOT}/src/include", *FLAGS[tool], "-include", str(source), str(where / "test.cpp")])


def sycl_headers(where: Path) -> Path:
    """Altera's headers for a design as written: hls_sycl.h under the name of SYCL."""
    for name, text in (("sycl.hpp", '#include "hls_sycl.h"\n'), ("ext/intel/fpga_extensions.hpp", '#include "hls_sycl.h"\n'),
                       ("ext/intel/ac_types/ac_int.hpp", "#include <ac_int.h>\n"),
                       ("ext/intel/ac_types/ac_fixed.hpp", "#include <ac_fixed.h>\n")):
        file = where / "headers/sycl" / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
    return where / "headers"


def program(where: Path, arguments: list[str]) -> str:
    built = subprocess.run([CXX, "-std=c++20", "-w", *arguments, "-o", str(where / "program")], capture_output=True, text=True)
    if built.returncode:
        raise AssertionError(f"{where.name}: {built.stderr[:900]}")
    return subprocess.run([str(where / "program")], check=True, capture_output=True, text=True, timeout=30).stdout


def pragmas(where: Path) -> list[str]:
    """The Vitis pragmas of a design, in any order; without those whose absence means the same."""
    text = (where / "design.cpp").read_text()
    text = re.sub(r"\bhls::stream<\w+, (\d+)> (\w+);", r"\n#pragma HLS STREAM variable=\2 depth=\1", text)
    found = re.findall(r"^[ \t]*#pragma HLS (.*)", text, re.MULTILINE)
    lines = [re.sub(r" *= *", "=", " ".join(line.split())) for line in found]
    lines = [re.sub(r" bundle=\w+", "", line) if "s_axilite" in line else line for line in lines]
    return sorted(line for line in lines if not re.search(r"INTERFACE axis", line))


class Forms(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.d = Path(self.folder.name)

    def check(self, work: dict[str, object]) -> None:
        """Runs functions side by side, and reports each that fails."""
        for name, result in [(n, jobs.submit(f)) for n, f in work.items()]:  # type: ignore[arg-type]
            with self.subTest(name):
                result.result()

    def expected(self) -> dict[str, str]:
        return dict(zip(DESIGNS, jobs.map(lambda d: output(copy(d, "vitis", self.d / f"want-{d}"), "vitis", True), DESIGNS)))

    def test_originals_agree(self) -> None:
        """The forms of a design, as written, do the same."""
        want = self.expected()

        def one(design: str, form: str) -> None:
            got = output(copy(design, form, self.d / f"{design}-{form}"), form, True)
            self.assertEqual(got, want[design])
            self.assertGreater(len(got), 50)
        self.check({f"{d} {f}": lambda d=d, f=f: one(d, f) for d in DESIGNS for f in FORMS[1:]})  # type: ignore[misc]

    def every_tool(self, form: str) -> None:
        want = self.expected()

        def one(design: str, form: str, target: str) -> None:
            source = copy(design, form, self.d / f"{design}-{form}-{target}-from")
            out = convert(source, form, target, self.d / f"{design}-{form}-{target}", design)
            self.assertEqual(output(out, target), want[design])
        self.check({f"{d}: {form} to {t}": lambda d=d, t=t: one(d, form, t)  # type: ignore[misc]
                    for d in DESIGNS for t in TARGETS})

    def test_vitis_to_every_tool(self) -> None:
        self.every_tool("vitis")

    def test_vivado_to_every_tool(self) -> None:
        self.every_tool("vivado")

    def test_generic_to_every_tool(self) -> None:
        self.every_tool("generic")

    def test_smarthls_to_every_tool(self) -> None:
        self.every_tool("smarthls")

    def test_catapult_to_every_tool(self) -> None:
        self.every_tool("catapult")

    def test_altera_to_every_tool(self) -> None:
        self.every_tool("altera")

    def test_chains(self) -> None:
        want = self.expected()

        def one(design: str, chain: tuple[str, ...]) -> None:
            name = f"{design}-{'-'.join(chain)}"
            at = copy(design, chain[0], self.d / name)
            for n, (form, target) in enumerate(zip(chain, chain[1:])):
                if form == "catapult" and "hls_axi.h" in "".join(f.name for f in at.iterdir()):
                    with self.assertRaisesRegex(AssertionError, "cannot read 'hls_"):
                        convert(at, form, target, self.d / f"{name}-{n}", design)
                    return
                at = convert(at, form, target, self.d / f"{name}-{n}", design)
                self.assertEqual(output(at, target), want[design], f"after {target}")
        self.check({f"{d}: {' to '.join(c)}": lambda d=d, c=c: one(d, c) for d in DESIGNS for c in CHAINS})  # type: ignore[misc]

    def test_pragmas_arrive(self) -> None:
        """Results do not show a lost pragma, so the Vitis code of all forms must have the same ones."""
        def one(design: str, form: str) -> None:
            want = pragmas(copy(design, "vitis", self.d / f"p-{design}-{form}-want"))
            source = copy(design, form, self.d / f"p-{design}-{form}-from")
            got = pragmas(convert(source, form, "vitis", self.d / f"p-{design}-{form}", design))
            if form == "catapult":
                want = [p for p in want if not re.match(NOT_IN_CATAPULT, p)]
                got = [p for p in got if not re.match(NOT_IN_CATAPULT, p)]
            if form == "smarthls":  # has no way to say it
                want = [p for p in want if "ap_ctrl_none" not in p]
            self.assertEqual(got, want)
        self.check({f"{d}: {f}": lambda d=d, f=f: one(d, f) for d in DESIGNS for f in FORMS if f != "altera"})  # type: ignore[misc]


if __name__ == "__main__":
    if len(sys.argv) > 1:
        CXX = sys.argv.pop(1)
    try:
        import clang.cindex  # noqa: F401
    except ImportError:
        print("clang's Python bindings are missing")
        sys.exit(77)
    unittest.main()
