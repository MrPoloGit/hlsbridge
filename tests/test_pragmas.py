#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Tests for the pragma converter."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import hlsbridge  # noqa: E402


class Converter(unittest.TestCase):
    def test_loop_pragmas_move_into_the_body(self) -> None:
        source = ("#pragma hls_pipeline_init_interval 1\nlabel:\n    for (int i = 0;\n"
                  "         i < f(n); i++) {\n        #pragma hlsbridge tripcount min = 1 max = 8\n"
                  "        x();\n    }")
        want = ("label:\n    for (int i = 0;\n         i < f(n); i++) {\n"
                "        #pragma HLS PIPELINE II=1\n        #pragma HLS LOOP_TRIPCOUNT min=1 max=8\n"
                "        x();\n    }")
        self.assertEqual([s.strip() for s in hlsbridge.Vitis().convert(source).split("\n")],
                         [s.strip() for s in want.split("\n")])

    def test_unroll_and_design(self) -> None:
        text = hlsbridge.Vitis().convert("#pragma hls_design top\n#pragma hls_design inline\n"
                                       "void f() {\n#pragma hls_unroll factor = 4\nfor (;;) {\n}\n}")
        self.assertIn("#pragma HLS INLINE", text)
        self.assertIn("#pragma HLS UNROLL factor=4", text)
        self.assertNotIn("hls_design", text)

    def test_single_bundle(self) -> None:
        line = "#pragma hlsbridge interface m_axi port=x bundle=gmem3 depth=8"
        self.assertIn("bundle=gmem3 ", hlsbridge.Vitis().convert(line))
        self.assertIn("bundle=gmem ", hlsbridge.Vitis(single_bundle=True).convert(line))

    def test_errors(self) -> None:
        for bad in ("#pragma hls_unknown 1\nfor (;;) {\n}", "#pragma hls_unroll no\nfor (;;) {\n}",
                    "#pragma hlsbridge partition var=x", "#pragma hlsbridge nonsense",
                    "#pragma hls_unroll yes\nint x;", "#pragma hls_unroll yes",
                    "#pragma HLS PIPELINE II=1", "#pragma hls_pipeline_init_interval\nfor (;;) {\n}"):
            for name, dialect in hlsbridge.DIALECTS.items():
                with self.subTest(bad, tool=name), self.assertRaises(hlsbridge.ConvertError):
                    dialect().convert(bad)

    LOOP = ("void f() {\n    float b[4];\n#pragma hlsbridge partition var = b dim = 0\n"
            "#pragma hls_pipeline_init_interval 2\nlabel:\n    for (int i = 0; i < n; i++) {\n"
            "#pragma hlsbridge tripcount min = 1 max = 8\n#pragma hlsbridge no_inter_dep var = b\n"
            "        b[i % 4] += x;\n    }\n}")

    def lines(self, dialect: hlsbridge.Dialect, source: str) -> list[str]:
        return [line.strip() for line in dialect.convert(source).split("\n")]

    def test_smarthls_pragmas_go_before_loops_and_variables(self) -> None:
        self.assertEqual(self.lines(hlsbridge.SmartHls(), self.LOOP), [
            "void f() {", "#pragma HLS memory partition variable(b) type(complete) dim(0)",
            "float b[4];", "label:", "#pragma HLS loop pipeline II(2)",
            "#pragma HLS loop bounds lower(1) upper(8)",
            "#pragma HLS loop dependence variable(b) type(inter) dependent(false)",
            "for (int i = 0; i < n; i++) {", "b[i % 4] += x;", "}", "}"])

    def test_altera_attributes_go_on_loops_and_variables(self) -> None:
        self.assertEqual(self.lines(hlsbridge.Altera(), self.LOOP), [
            "void f() {", "[[intel::fpga_memory]] float b[4];", "label:",
            "[[intel::loop_count_min(1), intel::loop_count_max(8)]]", "[[intel::ivdep(b)]]",
            "for (int i = 0; i < n; i++) {", "b[i % 4] += x;", "}", "}"])
        source = ("void f(int n, channel<fvec<V>>& x_s, channel<float> y_s[CH]) {\n"
                  "    word<N> q[A][B];\n#pragma hlsbridge partition var = q dim = 2\n}")
        self.assertEqual(self.lines(hlsbridge.Altera(), source)[:2], [
            "void f(int n, auto&& x_s, channel<float> y_s[CH]) {",
            "[[intel::fpga_memory, intel::numbanks(B), intel::bankwidth(sizeof(word<N>))]] "
            "word<N> q[A][B];"])
        # Attributes bank only the last dimension; the rest is left to the user.
        dialect = hlsbridge.Altera()
        source = ("void f() {\n    word<N> q[A][B];\n#pragma hlsbridge aggregate var = q\n"
                  "#pragma hlsbridge partition var = q dim = 1\n}")
        self.assertEqual(self.lines(dialect, source)[1], "[[intel::fpga_memory]] word<N> q[A][B];")
        self.assertEqual(len(dialect.hints), 1)

    def test_smarthls_ports_and_fifos(self) -> None:
        dialect = hlsbridge.SmartHls()
        text = dialect.convert(
            "#pragma hls_design top\nvoid f(line_t* p, int n) {\n"
            "#pragma hlsbridge interface m_axi port = p bundle = gmem0 depth = 8\n"
            "#pragma hlsbridge interface control port = p\n#pragma hlsbridge interface control port = n\n"
            "#pragma hlsbridge interface control port = return\n    channel<int> a_s;\n"
            "    channel<int> b_s[2];\n#pragma hlsbridge stream var = a_s depth = 9\n"
            "#pragma hlsbridge stream var = b_s depth = 9\n}")
        self.assertIn("argument(p) type(axi_initiator) ptr_addr_interface(axi_target) num_elements(8)",
                      text)
        self.assertEqual(text.count("argument(p)"), 1)
        self.assertIn("#pragma HLS interface argument(n) type(axi_target)", text)
        self.assertIn("#pragma HLS interface control type(axi_target)", text)
        self.assertIn("channel<int> a_s(9);", text)
        self.assertIn("for (int hls_0 = 0; hls_0 < 2; hls_0++) b_s[hls_0].setDepth(9);", text)
        self.assertEqual(dialect.notes, [])

    def test_ports_without_a_host(self) -> None:
        source = ("void f(int* p, int* q) {\n"
                  "#pragma hlsbridge interface m_axi port = p bundle = gmem1 depth = 8 offset = off\n"
                  "#pragma hlsbridge interface m_axi port = q bundle = gmem2 depth = 8\n"
                  "#pragma hlsbridge interface none port = return\n}")
        lines = self.lines(hlsbridge.Vitis(single_bundle=True), source)
        self.assertIn("#pragma HLS INTERFACE m_axi port=p offset=off bundle=gmem1 depth=8", lines)
        self.assertIn("#pragma HLS INTERFACE m_axi port=q offset=slave bundle=gmem depth=8", lines)
        self.assertIn("#pragma HLS INTERFACE ap_ctrl_none port=return", lines)
        dialect = hlsbridge.SmartHls()
        dialect.convert(source)
        self.assertEqual((len(dialect.connect), len(dialect.notes)), (2, 0))
        self.assertIn("FREE_RUNNING", dialect.config())
        for bad in (source.replace("offset = off", "offset = on"),
                    source.replace("none port = return", "none port = p")):
            with self.assertRaises(hlsbridge.ConvertError):
                hlsbridge.Vitis().convert(bad)

    def test_catapult_marks_dataflow_blocks(self) -> None:
        source = ("template <int V>\nvoid stage(channel<int>& x_s) {\n}\nvoid other() {\n}\n"
                  "void f() {\n#pragma hlsbridge dataflow\n    channel<int> x_s;\n"
                  "    stage<4>(x_s);\n}\nvoid g() {\n    channel<int> y_s;\n    other();\n}")
        dialect = hlsbridge.Catapult()
        dialect.prepare([source])
        text = dialect.convert(source)
        self.assertEqual(text.count("#pragma hls_design"), 1)
        self.assertTrue(text.startswith("#pragma hls_design\ntemplate <int V>\nvoid stage"))
        self.assertIn("    static channel<int> x_s;", text)
        self.assertIn("    channel<int> y_s;", text)

    def test_altera_refuses_ports(self) -> None:
        with self.assertRaises(hlsbridge.ConvertError):
            hlsbridge.Altera().convert("#pragma hlsbridge interface control port=n")


if __name__ == "__main__":
    unittest.main()
