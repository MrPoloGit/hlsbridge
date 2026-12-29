#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Tests for reading Vitis code: test_convert.py CXX. Returns 77 without clang's Python bindings."""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import hlsbridge  # noqa: E402
import hlskernel  # noqa: E402
import hlsread  # noqa: E402

CXX = "c++"
DESIGN = ROOT / "tests/vitis_design"
AP = [f"-I{ROOT}/third_party/ap_types/include", "-D__AP_INT_SPECIAL_H__", "-D__AP_FIXED_SPECIAL_H__"]
AC = [f"-I{ROOT}/third_party/ac_types/include"]
FLAGS = {
    "generic": AP,
    "vitis": ["-DHLSBRIDGE_TARGET_VITIS", *AP],
    "smarthls": ["-DHLSBRIDGE_TARGET_SMARTHLS", f"-I{ROOT}/tests/smarthls", *AP],
    "catapult": ["-DHLSBRIDGE_TARGET_CATAPULT", *AC],
    "altera": ["-DHLSBRIDGE_TARGET_ALTERA", f"-I{ROOT}/tests/altera", "-pthread", *AC],
}
# The vendor's headers that the original design needs.
STREAM = """#pragma once
#include "hls_types.h"
namespace hls {
template <class T, int DEPTH = 0>
struct stream : stream<T, 0> {
    stream() {}
    explicit stream(const char*) {}
};
template <class T>
struct stream<T, 0> : channel<T> {
    stream() {}
    explicit stream(const char*) {}
};
}
"""


def run(files: list[Path], flags: list[str], where: Path) -> str:
    program = where / "program"
    subprocess.run([CXX, "-std=c++20", "-w", *flags, *map(str, files), "-o", str(program)], check=True)
    return subprocess.run([str(program)], check=True, capture_output=True, text=True, timeout=60).stdout


def convert(target: str, out: Path) -> str:
    """The design for a tool; returns HAND_WORK.txt."""
    subprocess.run([sys.executable, str(ROOT / "src/hlsbridge.py"), "--from", "vitis", "--config",
                    str(DESIGN / "hls_config.cfg"), "--target", target, "--out", str(out)],
                   check=True, stdout=subprocess.DEVNULL)
    notes = out / hlsbridge.NOTES_FILE
    return notes.read_text() if notes.exists() else ""


def normal(text: str) -> list[str]:
    """Lines without indentation, and pragmas without the spaces that clang-format puts in."""
    lines = [line.strip() for line in text.replace(hlsbridge.GENERATED, "").split("\n")]
    return [re.sub(r"\s*=\s*", "=", " ".join(x.split())) if x.startswith("#pragma") else x
            for x in lines]


class Parsing(unittest.TestCase):
    def test_arguments(self) -> None:
        for text, name, keys in (
                ("PIPELINE II = 2 rewind // fast", "pipeline", {"ii": "2", "rewind": ""}),
                ("array_partition variable=a.b[0] complete dim=1", "array_partition",
                 {"variable": "a.b[0]", "type": "complete", "dim": "1"}),
                ("LOOP_TRIPCOUNT min = n* n max = (n + 1) * 2", "loop_tripcount",
                 {"min": "n*n", "max": "(n+1)*2"}),
                ("INTERFACE ap_fifo depth=4 port=x,y", "interface",
                 {"mode": "ap_fifo", "depth": "4", "port": "x,y"}),
                ("interface m_axi port=o depth=N*sizeof(t)/(512/8)", "interface",
                 {"mode": "m_axi", "port": "o", "depth": "N*sizeof(t)/(512/8)"}),
                ("DEPENDENCE variable=b inter WAR false", "dependence",
                 {"variable": "b", "type": "inter", "direction": "war", "dependent": "false"}),
                ("DATA_PACK variable=x", "aggregate", {"variable": "x"})):
            with self.subTest(text):
                pragma = hlsread.parse_pragma(text)
                self.assertEqual((pragma.name, pragma.keys), (name, keys))
        for bad in ("PIPELINE quickly", "UNROLL factor=2 factor=4"):
            with self.subTest(bad), self.assertRaises(hlsread.ReadError):
                hlsread.parse_pragma(bad)

    def test_tcl(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            script = Path(d, "run_hls.tcl")
            script.write_text('open_project x\nset_directive_unroll -factor 2 f/LOOP\n'
                              'set_directive_interface -mode m_axi -depth 8 "f" data\n')
            unroll, port = hlsread.read_tcl(script)
        self.assertEqual((unroll.function, unroll.label, unroll.pragma.keys), ("f", "LOOP", {"factor": "2"}))
        self.assertEqual(port.pragma.keys, {"mode": "m_axi", "depth": "8", "port": "data"})


class Notes(unittest.TestCase):
    def test_lists(self) -> None:
        """Settings that change what the hardware does are not among those without an effect."""
        text = hlsbridge.notes_text([], ["a.cpp:1: 'RESET variable=x'", "a.cpp:2: 'LATENCY max=3'", "a.cpp:3: 'protocol fixed'"])
        check, nothing = text.split("Nothing to do.")
        self.assertIn("RESET", check)
        self.assertIn("protocol fixed", check)
        self.assertNotIn("LATENCY", check)
        self.assertIn("LATENCY", nothing)


class Reading(unittest.TestCase):
    def read(self, code: str, tops: list[str] | None = None) -> tuple[str, list[str]]:
        with tempfile.TemporaryDirectory() as d:
            file = Path(d, "x.cpp")
            file.write_text(code)
            reader = hlsread.Reader(Path(d), [], [], tops or [], [])
            reader.read(file)
            reader.check_all_used()
            return reader.files[file.resolve()], reader.notes

    def test_loops_in_a_pipeline_are_unrolled(self) -> None:
        text, _ = self.read("void f(int a[4]) {\n  for (int i = 0; i < 9; i++) {\n#pragma HLS PIPELINE\n"
                            "    for (int k = 0; k < 4; k++) a[k]++;\n  }\n}\n")
        self.assertIn("#pragma hls_pipeline_init_interval 1\n#pragma hlsbridge vitis_extra auto_ii\n  for (int i", text)
        self.assertIn("#pragma hls_unroll yes\n    for (int k = 0; k < 4; k++) {", text)

    def test_pragma_before_a_body_without_braces(self) -> None:
        text, _ = self.read("void f(int* a) {\n  for (int i = 0; i < 4; i++)\n#pragma HLS PIPELINE II=2\n"
                            "    a[i]++;\n}\n")
        self.assertIn("#pragma hls_pipeline_init_interval 2\n  for (int i", text)

    def test_do_loops(self) -> None:
        text, _ = self.read("void f(int* a) {\n  int i = 0;\n  do {\n#pragma HLS PIPELINE II=2\n    a[i]++;\n"
                            "  } while (++i < 4);\n}\n")
        self.assertIn("#pragma hls_pipeline_init_interval 2\n  for (bool hls_first = true; hls_first || (++i < 4); "
                      "hls_first = false) {", text)
        self.assertNotIn("while", text)

    def test_conditional_pragmas(self) -> None:
        code = ("#define OPT 2\ntemplate <int K> void f(int* a) {\n  for (int i = 0; i < 4; i++) {\n"
                "#pragma HLS if (%s) PIPELINE II=3\n    a[i]++;\n  }\n}\n")
        for condition, result in (("OPT == 2 && !0", "#pragma hls_pipeline_init_interval 3\n"), ("OPT == 1", ""),
                                  ("K == 1", "#pragma hlsbridge vitis if (K == 1) PIPELINE II=3\n")):
            with self.subTest(condition):
                text, _ = self.read(code % condition)
                self.assertEqual("".join(x + "\n" for x in text.split("\n") if "#pragma" in x), result)

    def test_sizes_from_the_test_bench(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            file = Path(d, "x.cpp")
            file.write_text("const int N = 3;\nvoid f(int* a, int* b, int c[][2], int* d) {}\n"
                            "int main() {\n  int a[2 * N], b, c[5][2];\n  f(a, &b, c, a + 1);\n}\n")
            reader = hlsread.Reader(Path(d), [], [], ["f"], [])
            reader.read(file)
            self.assertEqual([p.size for p in reader.top("f").ports], ["6", "1", "5", "1"])
            self.assertEqual(len(reader.notes), 1)
            self.assertIn("no depth is given for 'd'", reader.notes[0])
            self.assertEqual(reader.value("N * 2"), 6)

    def test_what_only_vitis_has_comes_back(self) -> None:
        for pragma in ("LATENCY max=3", "PIPELINE off", "STABLE variable=x", "INTERFACE ap_ctrl_hs port=return",
                       "PIPELINE II=1 rewind", "PIPELINE rewind", "INTERFACE m_axi port=x depth=1 latency=9",
                       "INTERFACE s_axilite port=x bundle=A offset=0x20"):
            with self.subTest(pragma):
                text, notes = self.read(f"void f(int* x) {{\n#pragma HLS {pragma}\n  *x = 1;\n}}\n")
                self.assertEqual(notes, [])
                words = set(re.split(r"[ =]", pragma))
                back = [x for x in hlsbridge.Vitis().convert(text).split("\n") if "#pragma" in x]
                self.assertEqual(len(back), 1)
                self.assertLessEqual(words, set(re.split(r"[ =]", back[0])))
                self.assertEqual("II=" in pragma, "II=" in back[0])
                self.assertLessEqual(back[0].count("bundle="), 1)
                catapult = hlsbridge.Catapult()
                catapult.convert(text)
                self.assertEqual(len(catapult.hints), pragma not in (
                    "PIPELINE off", "INTERFACE ap_ctrl_hs port=return"))

    def test_what_a_sycl_compiler_refuses(self) -> None:
        for code, problem, note in (
                ("namespace hls { template <class T> struct stream { T read(); }; }\n"
                 "struct A { hls::stream<int> s; int* p; };\nvoid f(A& a) { a.s.read(); }\n", "without a generated port", ""),
                ("int g(int);\nvoid f(int* x) { *x = g(1); }\n", "", "calls 'g', which has no body"),
                ("int n;\nvoid f(int* x) { *x = n++; }\nint main() { return n; }\n", "", "'main' uses it too"),
                ("extern int n;\nvoid f(int* x) { *x = n++; }\n", "", "no file defines it"),
                ("void f(int* x) { static int* n = x; *x = *n++; }\n", "", "it holds a pointer")):
            with self.subTest(code), tempfile.TemporaryDirectory() as d:
                file = Path(d, "x.cpp")
                file.write_text(code)
                reader = hlsread.Reader(Path(d), [], [], ["f"], [])
                reader.read(file)
                self.assertIn(problem, hlskernel.problem(reader.top("f")))
                self.assertIn(note, "\n".join(reader.notes))

    def test_altera_lines(self) -> None:
        dialect = hlsbridge.Altera()
        dialect.foreign = True
        text = dialect.convert("int f(int i) {\n    static const int A[2] = {1, 2};\n    int n = 0;\n"
                               "#pragma hlsbridge no_inter_dep var = n\nLOOP:\n    for (int k = 0; k < i; k++) {\n"
                               "        n += A[k];\n    }\n    return n;\n}\n", "x.cpp")
        self.assertIn("\n    const int A[2]", text)
        self.assertNotIn("ivdep", text)
        self.assertIn("takes only arrays", "\n".join(dialect.hints))

    def test_streams_behind_another_name(self) -> None:
        text, _ = self.read("namespace hls { template <class T, int D = 0> struct stream { T read(); }; }\n"
                            "template <class T> struct word { T x; };\ntypedef word<short> data;\n"
                            "typedef hls::stream<data> line;\nusing wide = hls::stream<word<int>, 4>;\n"
                            "void f(line& a, wide& b) {}\n")
        self.assertIn("void f(channel<data>& a, channel<word<int>>& b)", text)

    def test_errors(self) -> None:
        for code in ("void f() {\n#pragma HLS NONSENSE\n}\n", "void f() {\n#pragma HLS UNROLL\n}\n",
                     "#pragma HLS INLINE\nvoid f() {}\n", "void f() { g(); }\n",
                     "void f() {\n#if 0\n#pragma HLS PIPELINE\n#endif\n}\n"):
            with self.subTest(code), self.assertRaises(hlsread.ReadError):
                self.read(code)
        with self.assertRaises(hlsread.ReadError):
            self.read("void f() {}\n", ["g"])


class Designs(unittest.TestCase):
    def test_every_tool_gives_the_same_results(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            headers = Path(d, "headers")
            headers.mkdir()
            for name in ("ap_axi_sdata.h", "hls_stream.h"):
                (headers / name).write_text(STREAM if name == "hls_stream.h" else
                                            '#include "hls_types.h"\n')

            def results(target: str) -> tuple[str, str]:
                out = Path(d, target)
                notes = convert(target, out)
                sources = ([out / "blend.cpp"] if target != "altera" else
                           [out / "design_altera.cpp"])
                return run([*sources, out / "blend_test.cpp"], FLAGS[target], out), notes

            with ThreadPoolExecutor(3) as pool:
                converted = dict(zip(FLAGS, pool.map(results, FLAGS)))
            want = run([DESIGN / "blend.cpp", DESIGN / "blend_test.cpp"],
                       [f"-I{headers}", f"-I{ROOT}/src/include", *AP], headers)
            self.assertEqual(len(want.split("\n")), 7)
            for target, (got, _) in converted.items():
                with self.subTest(target):
                    self.assertEqual(got, want)
            kernels = Path(d, "altera/design_altera.cpp").read_text()
            self.assertEqual(len(re.findall(r"^struct \w+_kernel", kernels, re.MULTILINE)), 4)
            vitis = Path(d, "vitis/blend.cpp").read_text()
            for pragma in ("ARRAY_PARTITION variable=copy type=cyclic factor=2 dim=1", "INLINE off",
                           "BIND_STORAGE variable=copy type=ram_2p impl=bram", "PIPELINE II=2",
                           "INTERFACE m_axi port=weights offset=slave bundle=mem depth=N latency=20",
                           "PIPELINE II=2 rewind",
                           "STREAM variable=data depth=3", "STREAM variable=result depth=4"):
                self.assertIn("#pragma HLS " + pragma, vitis)

    def test_static_variables_keep_their_value(self) -> None:
        header = """#pragma once
template <int K> int count(int by) {
    static int total = K;  // one for each K
    total += by;
    return total;
}
void state(int x, int out[8]);
"""
        code = """#include "state.h"
#include <ap_int.h>
struct pair { int a; ap_uint<9> b; };
struct counter { counter() : n(7) {} int n; };
void state(int x, int out[8]) {
#pragma HLS INTERFACE m_axi port=out depth=8
    static short table[4] = {3, -2, /* two; more */
                             7};
    static ap_int<12> last[2];
#pragma HLS ARRAY_PARTITION variable=last complete
    static pair p;
    static bool odd = true;
    static const ap_int<8> rom[3] = {5, -6, 7};
    static counter made;
    static int start = x + 3;
    static ap_int<12> grid[2][2] = {{1, -2}, {3, 4}};
    grid[x & 1][1] += made.n++ + start++;
    out[0] = table[x & 3]++;
    out[1] = last[0];
    last[0] = last[1];
    last[1] = x * 100;
    p.a += x;
    p.b = p.b + 300;
    out[2] = p.a;
    out[3] = p.b;
    out[4] = odd;
    odd = !odd;
    out[5] = count<1>(x);
    out[6] = count<20>(x);
    out[7] = rom[x % 3] + grid[0][1] * grid[1][1];
}
"""
        bench = """#include "state.h"
#include <cstdio>
int main() {
    static int runs = 0;
    for (; runs < 7; runs++) {
        int out[8];
        state(runs * 5, out);
        for (int v : out) std::printf("%d ", v);
    }
}
"""
        with tempfile.TemporaryDirectory() as d:
            source, test, out = Path(d, "state.cpp"), Path(d, "state_test.cpp"), Path(d, "out")
            source.write_text(code)
            test.write_text(bench)
            Path(d, "state.h").write_text(header)
            project = hlsread.Project([source], [test], [], ["state"], [], [])
            hlsbridge.convert_vitis(project, Path(d), out, hlsbridge.Altera(), [Path(AP[0][2:])])
            text = (out / "state.h").read_text() + (out / "state.cpp").read_text()
            self.assertEqual(len(re.findall(r"= hls_static(?:_object)?<", text)), 8)
            self.assertNotIn("static ", text)
            self.assertIn("static int runs", (out / "state_test.cpp").read_text())
            notes = (out / "HAND_WORK.txt").read_text()
            self.assertIn("partition of 'last'", notes)
            self.assertNotIn("no static variables", notes)
            want = run([source, test], AP, Path(d))
            got = run([out / "design_altera.cpp", out / "state_test.cpp"], FLAGS["altera"], out)
            self.assertEqual(got, want)
            self.assertEqual(len(want.split()), 56)

    def test_dataflow_for_altera(self) -> None:
        code = """#include <cassert>
#include <iostream>
#include <hls_stream.h>
const int N = 16;
static void split(hls::stream<int>& in, hls::stream<int, 4> (&out)[3]) {
    for (int i = 0; i < 3 * N; i++) out[i % 3].write(in.read());
}
static void add(hls::stream<int, 4>& in, int by, hls::stream<int, 4>& out) {
    for (int i = 0; i < N; i++) {
        int v;
        in.read(v);
        out << v + by;
    }
}
static void sum(hls::stream<int, 4> in[3], int memory[N], hls::stream<int> last[2]) {
    for (int i = 0; i < N; i++) {
        int all = memory[i];
        for (int k = 0; k < 3; k++) all += in[k].read();
        if (all == 0) std::cout << "zero; nothing";
        last[i & 1].write(all);
    }
}
void flow(hls::stream<int>& in, int by, int extra[], hls::stream<int> last[2]) {
#pragma HLS DATAFLOW
    assert(by > 0);
    int memory[N];
    hls::stream<int, 4> parts[3], more[3];
    for (int i = 0; i < N; i++) {
#pragma HLS PIPELINE II=1
        memory[i] = extra[i] * 2;  // before the streams
    }
    split(in, parts);
    add(parts[0], by, more[0]);
    add(parts[1], 2 * by, more[1]);
    add(parts[2], 3, more[2]);
    sum(more, memory, last);
}
"""
        bench = """#include <cstdio>
#include <hls_stream.h>
void flow(hls::stream<int>& in, int by, int extra[], hls::stream<int> last[2]);
int main() {
    int extra[16];
    hls::stream<int> in, last[2];
    for (int i = 0; i < 48; i++) in.write(i * i);
    for (int i = 0; i < 16; i++) extra[i] = 100 - i;
    flow(in, 5, extra, last);
    for (int i = 0; i < 16; i++) std::printf("%d ", last[i & 1].read());
}
"""
        with tempfile.TemporaryDirectory() as d:
            source, test, out = Path(d, "flow.cpp"), Path(d, "flow_test.cpp"), Path(d, "out")
            source.write_text(code)
            test.write_text(bench)
            (Path(d) / "headers").mkdir()
            Path(d, "headers/hls_stream.h").write_text(STREAM)
            project = hlsread.Project([source], [test], [], ["flow"], [], [])
            hlsbridge.convert_vitis(project, Path(d), out, hlsbridge.Altera(), [Path(AP[0][2:])])
            left = out / "HAND_WORK.txt"
            self.assertEqual(left.read_text() if left.exists() else "", "")
            kernels = (out / "design_altera.cpp").read_text()
            self.assertEqual(len(re.findall(r"^struct \w+_kernel", kernels, re.MULTILINE)), 5)
            self.assertIn("assert(by > 0);\n    hls_run hls_started;", kernels)
            self.assertIn("hls_started.memory(extra, 16)", kernels)
            self.assertIn('HLS_HOST(std::cout << "zero; nothing");', (out / "flow.cpp").read_text())
            want = run([source, test], [f"-I{d}/headers", f"-I{ROOT}/src/include", *AP], Path(d))
            self.assertEqual(run([out / "design_altera.cpp", out / "flow_test.cpp"], FLAGS["altera"], out), want)
            self.assertEqual(len(want.split()), 16)

            catapult = Path(d, "catapult")
            hlsbridge.convert_vitis(project, Path(d), catapult, hlsbridge.Catapult(), [Path(AP[0][2:])])
            self.assertIn("hw_set /flow/parts:cns -FIFO_DEPTH 4\n", (catapult / "directives.tcl").read_text())

    def test_structs_and_globals_for_altera(self) -> None:
        code = """#include "bus.h"
#include <hls_stream.h>
int seen = 3;  // runs so far
static short last[4];
static void note(int v) {
    last[v & 3] += v;
    seen++;
}
int total(bus& b, int more) {
    static int steps[2][2] = {{1, 2}, {3, 4}};
    static int* step = steps[1];
    int sum = seen + *step;
    step = step == steps[1] ? steps[0] : steps[1];
    while (!b.in.empty()) {
        int v = b.in.read();
        note(v);
        sum += v * more;
        b.out[v & 1].write(v + last[1]);
    }
    for (int i = 0; i < 4; i++) b.table[i] += last[i];
    b.count = seen;
    return sum;
}
"""
        header = """#pragma once
#include <hls_stream.h>
struct bus {
    hls::stream<int> in, out[2];
    int table[4];
    int count;
};
int total(bus& b, int more);
extern int seen;
"""
        bench = """#include "bus.h"
#include <cstdio>
int main() {
    bus b;
    for (int& t : b.table) t = 1;
    for (int run = 0; run < 3; run++) {
        for (int i = 0; i < 9 * run; i++) b.in.write(i * i);
        const int sum = total(b, run);
        std::printf("%d %d ", sum, b.count);
        for (int t : b.table) std::printf("%d ", t);
        for (auto& s : b.out) while (!s.empty()) std::printf("%d ", s.read());
    }
}
"""
        with tempfile.TemporaryDirectory() as d:
            source, test, out = Path(d, "bus.cpp"), Path(d, "bus_test.cpp"), Path(d, "out")
            source.write_text(code)
            test.write_text(bench)
            Path(d, "bus.h").write_text(header)
            (Path(d) / "headers").mkdir()
            Path(d, "headers/hls_stream.h").write_text(STREAM)
            project = hlsread.Project([source], [test], [], ["total"], [], [])
            hlsbridge.convert_vitis(project, Path(d), out, hlsbridge.Altera(), [Path(AP[0][2:])])
            notes = (out / "HAND_WORK.txt").read_text()
            self.assertIn("asks whether 'b_in' is empty", notes)
            self.assertIn("it holds a pointer, and the arguments' memory moves", notes)
            source.write_text(code.replace("static int* step = steps[1]", "static int at = 1").replace(
                "*step", "steps[at][0]").replace("step = step == steps[1] ? steps[0] : steps[1]", "at = !at"))
            hlsbridge.convert_vitis(project, Path(d), out, hlsbridge.Altera(), [Path(AP[0][2:])])
            self.assertNotIn("To do by hand", (out / "HAND_WORK.txt").read_text())
            want = run([source, test], [f"-I{d}/headers", f"-I{ROOT}/src/include", *AP], Path(d))
            self.assertEqual(run([out / "design_altera.cpp", out / "bus_test.cpp"], FLAGS["altera"], out), want)
            self.assertEqual(len(want.split()), 3 * 6 + 27)

    def test_directive_for_a_local_array(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            Path(d, "f.cpp").write_text("int g(int& n) { return n + 1; }\nvoid f(int a[4], int& n) {\n    int b[4];\n    b[0] = a[g(n)];\n    a[1] = b[0];\n}\n")
            Path(d, "hls_config.cfg").write_text("syn.file=f.cpp\nsyn.top=f\nsyn.directive.interface=f mode=ap_fifo b\n"
                                                 "syn.directive.interface=f mode=ap_memory a\n"
                                                 "syn.directive.interface=f n register\n")
            project = hlsread.read_config(Path(d, "hls_config.cfg"))
            hlsbridge.convert_vitis(project, Path(d), Path(d, "out"), hlsbridge.Vitis(), [])
            self.assertEqual(re.findall("#pragma.*", Path(d, "out/f.cpp").read_text()),
                             ["#pragma HLS INTERFACE ap_memory port=a", "#pragma HLS interface ap_none register port=n"])
            hlsbridge.convert_vitis(project, Path(d), Path(d, "out"), hlsbridge.Catapult(), [])
            self.assertIn("mode=ap_fifo port=b' names no argument", Path(d, "out/HAND_WORK.txt").read_text())

    def test_references_that_are_only_read(self) -> None:
        for use, only in (("return n + 1;", True), ("return n.range(3, 0) << 2;", True), ("return n == 2;", True),
                          ("n = 2; return 1;", False), ("n += 2; return 1;", False), ("n <<= 2; return 1;", False),
                          ("n.range(3, 0) = 2; return 1;", False), ("n++; return 1;", False), ("--n; return 1;", False),
                          ("other >> n; return 1;", False), ("other.read(n); return 1;", False)):
            with self.subTest(use), tempfile.TemporaryDirectory() as d:
                source = Path(d, "g.cpp")  # f comes from a header, which is read later
                source.write_text('#include "f.h"\nint g(num& m) { return f<1>(m); }\n')
                Path(d, "f.h").write_text("struct num { num(int); num& range(int, int); num& operator=(int); num& operator+=(int);\n"
                                  "num& operator<<=(int); num operator<<(int); void operator++(int); void operator--();\n"
                                  "bool operator==(int); operator int(); void read(num&); void operator>>(num&); };\n"
                                  f"extern num other;\ntemplate <int N> int f(num& n) {{ {use} }}\n")
                reader = hlsread.Reader(Path(d), [], [], ["g"], [])
                reader.read(source)
                self.assertEqual(reader.only_read(reader.functions["g"], "m", set()), only)

    def test_verilog_block_with_a_model(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            for name, text in (
                    ("top.cpp", "int box(int);\nvoid top(int a, int* b) { *b = box(a); }\n"),
                    ("box.cpp", "int box(int a) { return a + 1; }\n"), ("box.v", "module box; endmodule\n"),
                    ("box.json", '{"c_function_name": "box", "c_files": [{"c_file": "box.cpp"}], '
                                 '"rtl_files": ["box.v"]}'),
                    ("hls_config.cfg", "syn.file=top.cpp\nsyn.top=top\nsyn.blackbox.file=box.json\n")):
                Path(d, name).write_text(text)
            project = hlsread.read_config(Path(d, "hls_config.cfg"))
            hlsbridge.convert_vitis(project, Path(d), Path(d, "out"), hlsbridge.Altera(), [])
            self.assertIn('#include "box.cpp"', Path(d, "out/design_altera.cpp").read_text())
            self.assertTrue(Path(d, "out/box.v").exists())
            self.assertIn("'box' is made from its C model", Path(d, "out/HAND_WORK.txt").read_text())

    def test_shifts_from_smarthls(self) -> None:
        """SmartHLS fills up with zeros when it shifts a negative number."""
        with tempfile.TemporaryDirectory() as d:
            Path(d, "in").mkdir()
            Path(d, "in/f.cpp").write_text("""#include <hls/ap_int.hpp>
void f(hls::ap_int<8> a, hls::ap_int<8> *out, hls::ap_uint<8> b) {
#pragma HLS function top
    hls::ap_int<8> c = a, d[2];
    d[1] = a;
    c >>= 2;
    out[0] = a >> 3;
    out[1] = c;
    out[2] = d[1] >> (1 + 1);
    out[3] = b >> 1;
    out[4] = (a + c) >> 1;
    out[5] = (b + 1) >> 1;
}
""")
            Path(d, "in/t.cpp").write_text("""#include <cstdio>
#include "hls_types.h"
void f(ap_int<8> a, ap_int<8> *out, ap_uint<8> b);
int main() {
    ap_int<8> o[6];
    f(-16, o, 200);
    for (auto& x : o) std::printf("%d ", x.to_int());
}
""")
            for target in ("vitis", "smarthls", "catapult"):
                with self.subTest(target):
                    out = Path(d, target)
                    subprocess.run([sys.executable, str(ROOT / "src/hlsbridge.py"), "--from", "smarthls", "--target", target, "--root", f"{d}/in",
                                    "--out", str(out), f"{d}/in/f.cpp", f"{d}/in/t.cpp"], check=True, capture_output=True)
                    self.assertEqual(run([out / "f.cpp", out / "t.cpp"], FLAGS[target], out), "30 60 60 100 22 100 ")
                    notes = Path(out, "HAND_WORK.txt").read_text()
                    self.assertIn("(a + c) >> 1", notes)
                    self.assertEqual(notes.count("SmartHLS fills up"), 1, notes)

    def test_ports_for_catapult_and_smarthls(self) -> None:
        code = ("#include <hls_stream.h>\nvoid f(const int *a, const char c[16][2], short n, hls::stream<int>& s) {\n"
                "#pragma HLS INTERFACE m_axi port=c\n"
                "#pragma HLS INTERFACE m_axi port=a depth=64\n#pragma HLS INTERFACE s_axilite port=a\n"
                "#pragma HLS INTERFACE s_axilite port=n\n#pragma HLS INTERFACE axis port=s\n"
                "#pragma HLS INTERFACE ap_ctrl_none port=return\n#pragma HLS DATAFLOW\n"
                "    hls::stream<int, 5> t[2];\n    int m[4][2];\n#pragma HLS ARRAY_PARTITION variable=m dim=2 complete\n    m[1][0] = n;\n    t[0].write(a[n] + c[n][1]);\n    s.write(t[0].read());\n}\n")
        with tempfile.TemporaryDirectory() as d:
            source = Path(d, "f.cpp")
            source.write_text(code)
            project = hlsread.Project([source], [], [], ["f"], [], [])
            for target in ("catapult", "smarthls"):
                hlsbridge.convert_vitis(project, Path(d), Path(d, target), hlsbridge.DIALECTS[target](),
                                      [Path(AP[0][2:])])
                self.assertNotIn("To do by hand", Path(d, target, "HAND_WORK.txt").read_text())
            text = Path(d, "catapult/f.cpp").read_text()
            self.assertIn("void f_axi(channel<hls_axi_address>& a_ar, channel<int>& a_r, uint64_t a_at, "
                          "const char c[16][2], short n, channel<int>& s) {", text)
            self.assertIn("f_axi(a_ar, a_r, reinterpret_cast<uint64_t>(a), c, n, s);", text)
            script = Path(d, "catapult/directives.tcl").read_text().split("}\n")[-1]
            self.assertEqual(script.split("\n"), [
                'hw_set /f_axi/c:rsc -MAP_TO_MODULE "amba.ccs_axi4_slave_mem DATA_WIDTH=8 ADDR_WIDTH=32"',
                "hw_set /f_axi/a_ar:rsc -MAP_TO_MODULE ccs_ioport.ccs_out_wait",
                "hw_set /f_axi/a_r:rsc -MAP_TO_MODULE ccs_ioport.ccs_in_wait",
                "hw_set /f_axi/a_at:rsc -MAP_TO_MODULE ccs_ioport.ccs_in",
                "hw_set /f_axi/n:rsc -MAP_TO_MODULE ccs_ioport.ccs_in", "hw_set /f_axi/s:rsc -MAP_TO_MODULE "
                "ccs_ioport.ccs_out_wait", "hw_set /f_axi/t:cns -FIFO_DEPTH 5",
                "hw_set /f_axi/core/m -WORD_WIDTH 64", ""])
            self.assertIn("Here 32 elements", Path(d, "catapult/HAND_WORK.txt").read_text())
            self.assertIn("t[0].setDepth(5); t[1].setDepth(5);", Path(d, "smarthls/f.cpp").read_text())
            self.assertIn("COSIM_FREE_RUNNING_DATAFLOW_TOP 1", Path(d, "smarthls/config.tcl").read_text())

    def test_memory_and_registers_for_catapult(self) -> None:
        code = """#include <hls_stream.h>
#include <string.h>
typedef ap_uint<64> word;
void load(const word* from, int n, hls::stream<word>& s);
void load(const word* from, int n, hls::stream<word>& s) {
    for (int i = 0; i < n; i++) {
#pragma HLS PIPELINE II=1
        s.write(from[3 + i]);
    }
}
void store(word* to, int n, hls::stream<word>& s) {
    for (int left = n; left > 0; left -= 2) {
        for (int i = 0; i < 2; i++) {
            to[i] = s.read() + (i == 1 ? to[1 - i] : word(0));
        }
        to += 2;
    }
}
extern "C" int f(const word* a, word* b, int* c, float x, ap_uint<40> y, int n) {
#pragma HLS INTERFACE m_axi port=a depth=700
#pragma HLS INTERFACE m_axi port=b depth=700
#pragma HLS INTERFACE m_axi port=c depth=64
#pragma HLS INTERFACE s_axilite port=return
#pragma HLS INTERFACE s_axilite port=a
#pragma HLS INTERFACE s_axilite port=b
#pragma HLS INTERFACE s_axilite port=c
#pragma HLS INTERFACE s_axilite port=x
#pragma HLS INTERFACE s_axilite port=y
#pragma HLS INTERFACE s_axilite port=n
    hls::stream<word> s;
    int t[40];
    load(a, n, s);
    store(b, n, s);
    memcpy(t, c + 2, sizeof(t));
    c[0] += t[39];
    *(c + 1) = c[0] + (int)(x * 2) + (int)(y >> 32);
    return t[0];
}
"""
        bench = """#include <stdio.h>
#include "f.h"
alignas(4096) static word a[700], b[700];
int main() {
    static int c[64];
    for (int i = 0; i < 700; i++) a[i] = i * 5 + 1;
    for (int i = 0; i < 64; i++) c[i] = i * i;
    unsigned long long sum = 0;
    for (int n : {2, 64, 602}) {
        const int back = f(a, b, c, 1.5f, ap_uint<40>((ap_uint<40>(7) << 32) + 1), n);
        for (int i = 0; i < 700; i++) sum = sum * 31 + b[i].to_uint64();
        printf("%d %d %d %llu\\n", back, c[0], c[1], sum);
    }
}
"""
        with tempfile.TemporaryDirectory() as d, ThreadPoolExecutor(2) as pool:
            Path(d, "f.cpp").write_text(code)
            Path(d, "tb.cpp").write_text(bench)
            Path(d, "f.h").write_text('#include <hls_stream.h>\n#include <ap_int.h>\ntypedef ap_uint<64> word;\n'
                                      'extern "C" int f(const word*, word*, int*, float, ap_uint<40>, int);\n')
            project = hlsread.Project([Path(d, "f.cpp")], [Path(d, "tb.cpp")], [], ["f"], [], [])

            def results(target: str) -> str:
                out = Path(d, target)
                hlsbridge.convert_vitis(project, Path(d), out, hlsbridge.Catapult() if target == "catapult" else None,
                                      [Path(AP[0][2:])])
                return run([out / "f.cpp", out / "tb.cpp"], [f"-I{out}", *FLAGS[target]], out)
            amd, ac = pool.map(results, ("generic", "catapult"))
            self.assertEqual(amd, ac)
            text = Path(d, "catapult/f.cpp").read_text()
            self.assertIn("from_burst_1.read(from + (3 + i))", text)  # a burst, found in the loop
            self.assertNotIn("to_burst", text)
            notes = Path(d, "catapult/HAND_WORK.txt").read_text()
            self.assertNotIn("To do by hand", notes)  # the places are those of Vitis HLS
            self.assertIn("0x10 return, 0x18 a, 0x24 b, 0x30 c, 0x3c x, 0x44 y, 0x50 n", notes)
            script = Path(d, "catapult/directives.tcl").read_text()
            self.assertIn("hw_set /f_axi/control_aw:rsc -MAP_TO_MODULE ccs_ioport.ccs_in_wait", script)

    def test_bursts(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            self.assertIn("0 wrong", run([ROOT / "tests/test_hls_axi.cpp"], [f"-I{ROOT}/src/include", *FLAGS["catapult"]], Path(d)))

    def test_one_reader_for_each_pipe(self) -> None:
        # Intel's compiler refuses a pipe that both a kernel and its task read.
        parts = {"tee": "    out_s.write(in_s.read());", "sink": "    y = in_s.read();"}
        functions = {
            "tee": hlskernel.Function("{" + parts["tee"] + "}", [("in_s", "", True), ("out_s", "", True)], set()),
            "sink": hlskernel.Function("{" + parts["sink"] + "}", [("in_s", "", True), ("y", "reference", True)], set()),
            "f": hlskernel.Function("{ tee(x_s, m_s); }", [("x_s", "", True)], set())}
        text = ("void f(channel<int>& x_s, channel<int>& y_s) {\n#pragma hlsbridge dataflow\n    channel<int> m_s;\n"
                "    tee(x_s, m_s);\n    copy(m_s, y_s);\n}\n")
        tasks = hlskernel.Tasks({"f"}, set(), hlskernel.Memory(functions), set(), set(), {"f": {"x_s"}})
        body = tasks.convert(text, ["f"])
        self.assertEqual(body.count(".async("), 1)
        self.assertGreater(body.index("tee(x_s, m_s)"), body.index(".async("))

    def test_code_for_one_target(self) -> None:
        """An #if about the target holds while the code is read, too."""
        with tempfile.TemporaryDirectory() as d:
            Path(d, "f.cpp").write_text("#include <ap_int.h>\n#ifdef HLSBRIDGE_TARGET_ALTERA\nstruct line { unsigned w[4]; };\n"
                                        "#else\ntypedef ap_uint<128> line;\n#endif\nvoid f(const line* p, line* q) {\n"
                                        "#pragma HLS INTERFACE m_axi port=p depth=4\n#pragma HLS INTERFACE m_axi port=q depth=4\n"
                                        "    q[1] = p[0];\n}\n")
            project = hlsread.Project([Path(d, "f.cpp")], [], [], ["f"], [], [])
            hlsbridge.convert_vitis(project, Path(d), Path(d, "out"), hlsbridge.Altera(), [Path(AP[0][2:])])
            kernel = Path(d, "out/design_altera.cpp").read_text()
            self.assertIn("line* q", kernel)
            self.assertNotIn("ap_uint", kernel)

    def test_number_types(self) -> None:
        with tempfile.TemporaryDirectory() as d, ThreadPoolExecutor(2) as pool:
            def results(target: str) -> str:
                where = Path(d, target)
                where.mkdir()
                return run([ROOT / "tests/test_hls_types.cpp"], [f"-I{ROOT}/src/include", *FLAGS[target]], where)
            amd, ac = pool.map(results, ("generic", "catapult"))
            self.assertEqual(amd.split("\n"), ac.split("\n"))


if __name__ == "__main__":
    if len(sys.argv) > 1:
        CXX = sys.argv.pop(1)
    try:
        import clang.cindex  # noqa: F401
    except ImportError:
        print("clang's Python bindings are missing")
        sys.exit(77)
    unittest.main()
