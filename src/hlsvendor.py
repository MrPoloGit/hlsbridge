# SPDX-License-Identifier: MIT
"""Translate SmartHLS, Catapult and generic code to Vitis HLS, which hlsread.py reads.

This follows the text and not the grammar: each pragma moves to where Vitis wants it, and types get
their Vitis names. What has no counterpart is an error."""
from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

from hlsaxi import blank, pieces
from hlskernel import angles, closing
from hlsread import IP_HEADERS, OWN_HEADERS, SOURCES, TYPES_HEADER, ReadError

HEADERS = "".join(f"#include <{h}>\n" for h in ("ap_axi_sdata.h", "ap_fixed.h", "ap_int.h", "hls_math.h",
                                                "hls_stream.h", "hls_vector.h"))
OWN_HEADER = re.compile(rf'^[ \t]*#\s*include\s*"(?:[\w./]*/)?{re.escape(TYPES_HEADER)}"[^\n]*\n', re.MULTILINE)
PRAGMA = re.compile(r"^[ \t]*#[ \t]*pragma[ \t]+(\w+)((?:[^\n\\]|\\\n|\\)*)\n", re.MULTILINE)
SKIPPED = re.compile(r"(?:\s+|[A-Za-z_]\w*\s*:(?!:))*")  # up to a loop, with its label
STREAM = re.compile(r"\b(?:static\s+)?(?:hls\s*::\s*)?(?:FIFO|ac_channel|channel)(?=<)")
DEPTH = re.compile(r"^[ \t]*(?:for \([^;]*;[^;]*;[^)]*\) )*(\w+)(?:\s*\[[^\]]*\])*\s*\.\s*setDepth\s*\((.*)\)\s*;[^\n]*\n",
                   re.MULTILINE)
SMARTHLS_NAMES = ((r"#\s*include\s*<hls/ap_int\.hpp>", "#include <ap_int.h>"),
                  (r"#\s*include\s*<hls/ap_fixpt\.hpp>", "#include <ap_fixed.h>"),
                  (r"#\s*include\s*<hls/streaming\.hpp>", "#include <hls_stream.h>"),
                  (r"\b(?:hls\s*::\s*)?ap_fixpt\b", "ap_fixed"), (r"\b(?:hls\s*::\s*)?ap_ufixpt\b", "ap_ufixed"),
                  (r"\bhls\s*::\s*(ap_u?int)\b", r"\1"))
CATAPULT_NAMES = ((r"#\s*include\s*<ac_int\.h>", "#include <ap_int.h>"),
                  (r"#\s*include\s*<ac_fixed\.h>", "#include <ap_fixed.h>"),
                  (r"#\s*include\s*<ac_channel\.h>", "#include <hls_stream.h>"),
                  (r"[ \t]*#\s*include\s*<mc_scverify\.h>[^\n]*\n", ""),
                  (r"\bCCS_(?:BLOCK|DESIGN)\s*\(\s*(\w+)\s*\)", r"\1"), (r"\bCCS_MAIN\b", "int main"),
                  (r"\bCCS_RETURN\s*\((.*?)\)\s*;", r"return \1;"),
                  (r"\bAC_(TRN|RND|WRAP|SAT)(_ZERO|_MIN_INF|_INF|_CONV|_SYM)?\b", r"AP_\1\2"),
                  (r"\.\s*nb_read\s*\(", ".read_nb("))
NOT_READ = {
    "smarthls": (r"\bhls\s*::\s*(?:thread|barrier|mutex|DataSeries|vision|dsp)\w*",),
    "catapult": (r"\bhls_(?:reader|writer|memory|registers)\s*<", r"\.\s*available\s*\(", r"\bac_(?:complex|std_float|"
                 r"ieee_float|float|sync|shared|array)\b", r"\.\s*(?:slc|set_slc|to_ac_int)\b", r"\bac_window\w*"),
    "generic": (),
}


class Text:
    """A file with edits that are made at the end, so that places in it stay valid."""

    def __init__(self, name: str, code: str) -> None:
        self.name, self.code, self.plain = name, code, blank(code)
        self.edits: list[tuple[int, int, str]] = []
        self.functions: list[tuple[str, int, int]] = []  # names and bodies
        for m in re.finditer(r"\b(\w+)\s*\(", self.plain):
            if m.group(1) in ("if", "for", "while", "switch", "catch", "return", "sizeof"):
                continue
            end = re.compile(r"\s*(?:const\s*)?\{").match(self.plain, closing(self.plain, m.end() - 1))
            if end and re.search(r"[\w*&>]\s*$", self.plain[:m.start()]):
                self.functions.append((m.group(1), end.end(), closing(self.plain, end.end() - 1)))

    def error(self, at: int, text: str) -> ReadError:
        return ReadError(f"{self.name}:{self.code.count(chr(10), 0, at) + 1}: {text}")

    def replace(self, start: int, end: int, new: str) -> None:
        self.edits.append((start, end, new))

    def insert(self, at: int, pragma: str) -> None:
        self.edits.append((at, at, f"\n#pragma HLS {pragma}"))

    def loop(self, at: int, pragma: str) -> None:
        """Into the body of the loop that follows."""
        found = SKIPPED.match(self.plain, at)
        head = re.compile(r"(for|while)\s*\(|do\b").match(self.plain, found.end() if found else at)
        if not head:
            raise self.error(at, "expected a loop after this pragma")
        end = closing(self.plain, head.end() - 1) if head.group(1) else head.end()
        brace = re.compile(r"\s*\{").match(self.plain, end)
        self.insert(brace.end() if brace else end, pragma + ("" if brace else "\n"))

    def next_function(self, at: int) -> tuple[str, int]:
        found = next(((name, body) for name, body, _ in self.functions if body > at), None)
        if not found or ";" in self.plain[at:found[1]].replace("for (", ""):
            raise self.error(at, "expected a function after this pragma")
        return found

    def function_around(self, at: int) -> str:
        found = [name for name, start, end in self.functions if start <= at < end]
        if not found:
            raise self.error(at, "expected this pragma in a function")
        return found[-1]

    def after_variable(self, at: int, name: str, pragma: str) -> None:
        """After the declaration that follows, or here for an argument."""
        end = self.plain.find(";", at) + 1
        if re.search(rf"\b{re.escape(name)}\b", self.plain[at:end]) and "{" not in self.plain[at:end].split("=")[0]:
            self.insert(end, pragma)
        else:
            self.insert(at - 1, pragma)

    def result(self) -> str:
        code, done = "", 0
        for start, end, new in sorted(self.edits, key=lambda e: e[0]):
            if start < done:
                raise self.error(start, "cannot translate this line")
            code += self.code[done:start] + new
            done = end
        return code + self.code[done:]


def arguments(text: str) -> tuple[list[str], dict[str, str]]:
    """'loop unroll factor(N)': the words, and the values by name."""
    words, values, at = [], {}, 0
    text = re.sub(r"\\\n", " ", text)
    for m in re.finditer(r"\s*(\w+)\s*(\()?", text):
        if m.start() < at:
            continue
        if m.group(2):
            at = closing(text, m.end() - 1)
            values[m.group(1)] = text[m.end():at - 1].strip()
        else:
            words.append(m.group(1))
            at = m.end()
    return words, values


def smarthls_pragma(t: Text, start: int, end: int, text: str) -> list[str]:
    """Translates one pragma; returns the top function that it names."""
    words, v = arguments(text)
    kind, what = " ".join(words[:2]), " ".join(words[1:2])
    ii = f" II={v['II']}" if "II" in v else ""
    if kind == "function top":
        return [t.function_around(start)]
    if kind in ("function inline", "function noinline", "function dataflow", "function pipeline"):
        t.insert(end - 1, {"inline": "INLINE", "noinline": "INLINE off", "dataflow": "DATAFLOW",
                           "pipeline": "PIPELINE" + ii}[what])
    elif kind == "loop pipeline":
        t.loop(end, "PIPELINE" + ii)
    elif kind == "loop unroll":
        t.loop(end, "UNROLL" + (f" factor={v['factor']}" if "factor" in v else ""))
    elif kind == "loop bounds":
        t.loop(end, "LOOP_TRIPCOUNT" + "".join(f" {n}={v[k]}" for k, n in (
            ("lower", "min"), ("upper", "max")) if k in v))
    elif kind == "loop dependence":
        name = v.get("variable") or v.get("argument", "")
        t.loop(end, f"DEPENDENCE variable={name} type={v.get('type', 'inter')} dependent={v.get('dependent', 'false')}")
    elif kind in ("memory partition", "memory impl") and ("variable" in v or "argument" in v):
        name = v.get("variable") or v["argument"]
        if kind == "memory impl":
            if "pack" not in v:
                raise t.error(start, "cannot translate this memory pragma")
            pragma = f"AGGREGATE variable={name}"
        else:
            pragma = f"ARRAY_PARTITION variable={name} type={v.get('type', 'complete')}" + "".join(
                f" {k}={v[k]}" for k in ("factor", "dim") if k in v)
        t.after_variable(end, name, pragma)
    elif words[:1] == ["interface"]:
        port, form = v.get("argument", "return"), v.get("type", "")
        if form == "axi_initiator":
            t.insert(end - 1, f"INTERFACE m_axi port={port} bundle={port} offset="
                     f"{'slave' if v.get('ptr_addr_interface') == 'axi_target' else 'off'}"
                     + (f" depth={v['num_elements']}" if "num_elements" in v else ""))
        elif form not in ("axi_target", "memory", "simple"):
            raise t.error(start, f"unknown interface type '{form}'")
        if "axi_target" in (form, v.get("ptr_addr_interface")):
            t.insert(end - 1, f"INTERFACE s_axilite port={port}")
        elif form == "memory":
            t.insert(end - 1, f"INTERFACE ap_memory port={port}")
    else:
        raise t.error(start, f"unknown pragma '#pragma HLS {text.strip()}'")
    return []


def catapult_pragma(t: Text, start: int, end: int, name: str, text: str) -> list[str]:
    value = text.strip()
    if name in ("hls_design", "design"):
        words = value.split()
        if not words or words[0] in ("block", "interface"):
            return []
        function, body = t.next_function(end)
        if words[0] == "top":
            return [function]
        if words[0] not in ("inline", "ccore"):
            raise t.error(start, f"unknown pragma '#pragma {name} {value}'")
        t.insert(body, "INLINE" if words[0] == "inline" else "INLINE off")
    elif name in ("hls_pipeline_init_interval", "pipeline_init_interval") and value:
        found = SKIPPED.match(t.plain, end)
        if re.compile(r"(?:for|while|do)\b").match(t.plain, found.end() if found else end):
            t.loop(end, f"PIPELINE II={value}")
        else:
            t.insert(t.next_function(end)[1], f"PIPELINE II={value}")
    elif name in ("hls_unroll", "unroll"):
        if value != "no":
            t.loop(end, "UNROLL" + (f" factor={value}" if value != "yes" else ""))
    else:
        raise t.error(start, f"unknown pragma '#pragma {name} {value}'")
    return []


def stream_names(code: str) -> set[str]:
    """Other names that a file gives to stream types."""
    plain, names = blank(code), set()
    for m in STREAM.finditer(plain):
        end = angles(plain, m.end() - 1)
        after = re.compile(r"\s+(\w+)\s*;").match(plain, end) if end else None
        before = re.search(r"\b(?:(typedef)|using\s+(\w+)\s*=)\s*$", plain[:m.start()])
        if before and (before.group(2) or after):
            names.add(before.group(2) or (after.group(1) if after else ""))
    return names


def streams(t: Text, vendor: str, names: set[str]) -> None:
    """A vendor's stream type to hls::stream; a depth in the constructor becomes a pragma."""
    named = re.compile(rf"\b(?:static\s+)?({'|'.join(sorted(names)) or '(?!)'})\b(?=\s+\w+\s*[\[(;])")
    for m in [*STREAM.finditer(t.plain), *named.finditer(t.plain)]:
        end = m.end()
        if m.re is named:
            t.replace(m.start(), m.end(), m.group(1))
        else:
            end = angles(t.plain, m.end() - 1)
            if not end:
                continue
            t.replace(m.start(), m.end(), "hls::stream")
            item = pieces(f"({t.code[m.end() + 1:end - 1]})", 0)
            if len(item) > 1:  # SmartHLS's second argument, about packing
                t.replace(m.end() + item[0][1], end - 1, "")
        made = re.compile(r"\s+(\w+)\s*(?:\[[^\]]*\]\s*)*(\((?!\s*\)))?").match(t.plain, end)
        if made and made.group(2):
            close = closing(t.plain, made.end() - 1)
            if t.plain[close:close + 1] == ";":
                depth = t.code[made.end():close - 1].strip()
                t.replace(made.end() - 1, close, "")
                if not depth.startswith('"'):
                    t.insert(close + 1, f"STREAM variable={made.group(1)} depth={depth}")
        if vendor == "catapult" and m.group().startswith("static"):  # between the blocks of a dataflow function
            around = [body for _, body, stop in t.functions if body <= m.start() < stop]
            if around and not any(e[0] == around[-1] and "DATAFLOW" in e[2] for e in t.edits):
                t.insert(around[-1], "DATAFLOW")


def numbers(t: Text) -> None:
    """ac_int and ac_fixed to the ap_* types, and x.slc<N>(low) to x.range(high, low)."""
    for m in re.finditer(r"\bac_(int|fixed)(?=<)", t.plain):
        end, depth = m.end() + 1, 1  # always a type, so each < and > outside of brackets counts
        while depth and end < len(t.plain):
            if t.plain[end] == "(":
                end = closing(t.plain, end)
                continue
            depth += (t.plain[end] == "<") - (t.plain[end] == ">")
            end += 1
        if depth:
            raise t.error(m.start(), "cannot read this type")
        inside = f"({t.code[m.end() + 1:end - 1]})"
        parts = [inside[a:b] for a, b in pieces(inside, 0)]
        at = 1 if m.group(1) == "int" else 2
        signed = parts.pop(at) if len(parts) > at else "true"
        if signed not in ("true", "false"):
            raise t.error(m.start(), f"cannot tell whether this type is signed: '{signed}'")
        t.replace(m.start(), m.end(), f"ap_{'u' if signed == 'false' else ''}{m.group(1)}")
        # The arguments may hold such types too, but only their numbers are kept as they are.
        t.replace(m.end(), end, f"<{', '.join(parts)}>")


def slices(code: str) -> str:
    code = re.sub(r"\.\s*slc\s*<\s*([^<>]+?)\s*>\s*\(([^()]*)\)",
                  lambda m: f".range(({m.group(2)}) + ({m.group(1)}) - 1, {m.group(2)})", code)
    return re.sub(r"\.\s*set_slc\s*\(\s*([^(),]+),\s*(ap_u?int\s*<\s*([^<>]+?)\s*>\s*\(.*\))\s*\)\s*;",
                  lambda m: f".range(({m.group(1)}) + ({m.group(3)}) - 1, {m.group(1)}) = {m.group(2)};", code)


def signed_shifts(name: str, code: str) -> tuple[str, list[str]]:
    """SmartHLS shifts zeros into a signed ap_int, also into a negative one. Returns notes on shifts that stay as they are."""
    widths: dict[str, set[str]] = {}
    for m in re.finditer(r"\bap_int\s*<([^<>;]*)>\s*&?\s*(\w+(?:\s*(?:\[[^\]]*\]|=[^,;()]*|\([^;()]*\)))*"
                         r"(?:\s*,\s*\w+(?:\s*(?:\[[^\]]*\]|=[^,;()]*))*)*)\s*[;,)={(]", blank(code)):
        for part in m.group(2).split(","):
            widths.setdefault(re.findall(r"\w+", part)[0], set()).add(m.group(1).strip())
    # Two variables with one name and different widths: only a compiler can tell them apart.
    for variable, found in widths.items():
        if len(found) == 1:
            w = next(iter(found))
            value = rf"(?<![\w.])({variable}\b(?:\s*\[[^\[\]]*\])*)"
            code = re.sub(value + r"\s*>>=\s*([^;]+);", rf"\1 = ap_int<{w}>(ap_uint<{w}>(ap_uint<{w}>(\1) >> (\2)));", code)
            code = re.sub(value + r"\s*>>\s*(\w+|\([^()]*\))(?!\s*[(\[.<])", rf"ap_int<{w}>(ap_uint<{w}>(ap_uint<{w}>(\1) >> \2))", code)
    plain = blank(code)
    notes = []
    for m in re.finditer(r"(?<=[\w)\]])\s*>>=?(?!>)", plain):
        end = m.start()
        start = end
        while start and plain[start - 1] in ")]":  # back over (...) and [...]
            depth = 0
            for start in range(start - 1, -1, -1):
                depth += (plain[start] in ")]") - (plain[start] in "([")
                if not depth:
                    break
            else:
                break
        cast = re.search(r"(?:\bap_u?int\s*<[^<>]*>|\w+)\s*$", plain[:start])
        start = cast.start() if cast else start
        value = plain[start:end]
        if not value.startswith("ap_uint") and ("ap_int" in value or widths.keys() & set(re.findall(r"\w+", value))):
            line = code[code.rfind("\n", 0, m.end()) + 1:].partition("\n")[0].strip()
            notes.append(f"{name}: '{line}': if the shifted value is a signed ap_int below zero, SmartHLS fills up with "
                         "zeros, this code with ones")
    return code, notes


def translate(name: str, code: str, vendor: str, generic: Callable[[str, str], str],
              names: set[str]) -> tuple[str, list[str], list[str]]:
    """A file as Vitis code, the top functions that it names, and notes. ``generic`` writes Vitis pragmas."""
    code = re.sub(r"\A// GENERATED by [^\n]*\n", "", code)
    tops: list[str] = []
    notes: list[str] = []
    if vendor == "generic":
        t = Text(name, code)
        tops = [t.next_function(m.end())[0] for m in re.finditer(r"^[ \t]*#pragma hls_design top\b", code, re.MULTILINE)]
        code = generic(code, name)
    code = DEPTH.sub(r"#pragma HLS STREAM variable=\1 depth=\2\n", code)
    for old, new in {"smarthls": SMARTHLS_NAMES, "catapult": CATAPULT_NAMES, "generic": ()}[vendor]:
        code = re.sub(old, new, code)
    t = Text(name, code)
    if vendor != "generic":
        for m in PRAGMA.finditer(code):
            word = m.group(1)
            if vendor == "smarthls" and word == "HLS" and not m.group(2).startswith(" STREAM "):
                tops += smarthls_pragma(t, m.start(), m.end(), m.group(2))
            elif vendor == "catapult" and re.match(r"(?:hls_)?(?:design|pipeline_init_interval|unroll)$|hls_", word):
                tops += catapult_pragma(t, m.start(), m.end(), word, m.group(2))
            else:
                continue
            t.replace(m.start(), m.end() - 1, "")
    streams(t, vendor, names)
    code = t.result()
    if vendor == "catapult":
        t = Text(name, code)
        numbers(t)
        code = slices(t.result())
    if vendor == "smarthls":
        code, notes = signed_shifts(name, code)
        code = re.sub(r"^([ \t]*)(using\s+namespace\s+hls\s*;)", r"\1namespace hls {} \2", code, flags=re.MULTILINE)
    code = OWN_HEADER.sub(HEADERS, code)
    for theirs, own in IP_HEADERS.items():
        code = re.sub(rf'^[ \t]*#\s*include\s*"(?:[\w./]*/)?{re.escape(own)}"', f"#include <{theirs}>", code, flags=re.MULTILINE)
    plain = blank(code)
    for pattern in NOT_READ[vendor]:
        found = re.search(pattern, plain)
        if found:
            raise Text(name, code).error(found.start(), f"cannot read '{found.group().strip()}' of {vendor} code")
    return code, tops, notes


def translate_tree(root: Path, out: Path, vendor: str, generic: Callable[[str, str], str],
                   prepared: dict[Path, str]) -> tuple[list[str], list[str]]:
    """Copies the sources under a folder as Vitis code; returns the top functions and notes."""
    tops: list[str] = []
    notes: list[str] = []
    files = [f for f in sorted(root.rglob("*")) if f.suffix in SOURCES and f.is_file()
             and f.name not in {TYPES_HEADER, "hls_axi.h", *OWN_HEADERS}]
    names = {n for f in files for n in stream_names(prepared.get(f) or f.read_text())}
    for file in files:
        name = file.relative_to(root)
        code, found, more = translate(str(name), prepared.get(file) or file.read_text(), vendor, generic, names)
        tops += found
        notes += more
        (out / name).parent.mkdir(parents=True, exist_ok=True)
        (out / name).write_text(code)
    return tops, notes
