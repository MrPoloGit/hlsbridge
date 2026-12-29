#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Convert HLS code between tools, in a copy of the tree (docs/pragmas.md, docs/converting.md).

The generic pragmas are the form in the middle: this file writes the vendors' dialects from it, and
hlsread.py reads Vitis code into it. Unknown pragmas are errors; what a tool cannot express goes to
HAND_WORK.txt beside the copy."""
from __future__ import annotations

import argparse
import itertools
import multiprocessing
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import NamedTuple

import hlsaltera
import hlsaxi
import hlscases
import hlskernel
import hlsobjects
import hlsprepare
import hlsread
import hlstasks
import hlsvendor

SUFFIXES = {".h", ".cpp"}
PRAGMA = re.compile(r"^(\s*)#\s*pragma\s+(\S+)\s*(.*?)\s*$")
LOOP = re.compile(r"^\s*(?:for|while) \(")
LABEL = re.compile(r"^\s*\w+:$")
ARGUMENTS = r"<[^<>]*>"
for _ in range(4):  # templates inside templates
    ARGUMENTS = rf"<(?:[^<>]|{ARGUMENTS})*>"
CHANNEL = "channel" + ARGUMENTS
CHANNEL_REF = re.compile(CHANNEL + r"&(?= \w+\s*[,)])")
LOCAL_CHANNEL = re.compile(r"^(\s+)(" + CHANNEL + r" \w+(?:\[[^\]]*\])*;)")
CALL = re.compile(r"^\s*(?:\w+(?:<[^;()]*>)?::)?(\w+)(?:<[^;()]*>)?\(")
DEFINITION = re.compile(r"^\s*(?:static |inline )*void (\w+)\(")
NOTES_FILE = "HAND_WORK.txt"
KERNELS_FILE = "design_altera.cpp"  # for Altera, from a vendor's code
SCRIPT_FILE = "directives.tcl"  # for Catapult, the same
AXI_HEADER = "hls_axi.h"
CHANNEL_ARRAY = re.compile(CHANNEL + r" (?:\(&\s*(\w+)\)|(\w+))\s*(?:\[[^\]]*\])+(?=\s*[,)])")
PRINT = re.compile(r"(^\s*|[{;)]\s*|\belse\s+)((?:std::)?(?:(?:cout|cerr)\s*<<|printf\s*\()"
                   r"(?:\"(?:[^\"\\\n]|\\.)*\"|[^;{}\"])*)(?=;)", re.MULTILINE)


class ConvertError(ValueError):
    """A pragma that cannot be converted."""


class NoDeclaration(ConvertError):
    """A variable whose declaration has to be changed, but is not found."""


class Scoped(NamedTuple):
    """A pragma for the loop or function that follows: pipeline, unroll, top or inline."""
    kind: str
    value: str  # the II or unroll factor; empty for a full unroll
    extra: str = ""  # arguments that only Vitis has
    auto: bool = False  # the II is only a wish


def parse_keys(text: str, required: tuple[str, ...], optional: tuple[str, ...] = ()) -> dict[str, str]:
    keys: dict[str, str] = {}
    for word in re.sub(r"\s*=\s*", "=", text).split():  # clang-format spaces out '='
        key, eq, value = word.partition("=")
        if not eq or not value or key in keys or key not in required + optional:
            raise ConvertError(f"bad argument '{word}' (expected {', '.join(required + optional)})")
        keys[key] = value
    missing = [k for k in required if k not in keys]
    if missing:
        raise ConvertError(f"missing {', '.join(missing)}")
    return keys


def parse_scoped(name: str, args: str) -> Scoped:
    if name == "hls_pipeline_init_interval":
        if not re.fullmatch(r"\w+", args):
            raise ConvertError(f"initiation interval '{args}' must be one number or constant")
        return Scoped("pipeline", args)
    if name == "hls_unroll":
        if args == "yes":
            return Scoped("unroll", "")
        factor = re.fullmatch(r"(?:factor\s*=\s*)?(\w+)", args)
        if factor and args != "no":
            return Scoped("unroll", factor.group(1))
        raise ConvertError(f"unsupported unroll argument '{args}'")
    if name == "hls_design":
        if args in ("top", "inline"):
            return Scoped(args, "")
        raise ConvertError(f"unsupported hls_design '{args}'")
    raise ConvertError(f"unknown pragma '{name}'")


PRAGMA_KEYS = {
    "dataflow": (),
    "noinline": (),
    "partition": ("var", "dim"),  # and type and factor; without them, complete
    "reshape": ("var", "dim"),  # the same
    "storage": ("var", "type"),  # and impl
    "aggregate": ("var",),
    "stream": ("var", "depth"),
    "tripcount": ("min", "max"),
    "no_inter_dep": ("var",),
    "interface m_axi": ("port", "bundle"),  # and depth, offset=off
    "interface control": ("port",),
    "interface stream": ("port",),
    "interface fifo": ("port",),
    "interface memory": ("port",),
    "interface wire": ("port", "protocol"),
    "interface none": ("port",),
}
OPTIONAL_KEYS = {
    "partition": ("type", "factor"),
    "reshape": ("type", "factor"),
    "storage": ("impl",),
    "interface m_axi": ("depth", "offset"),
}


def parse_own(args: str) -> tuple[str, dict[str, str]]:
    kind, _, rest = args.partition(" ")
    if kind == "interface":
        mode, _, rest = rest.partition(" ")
        kind = f"interface {mode}"
    if kind not in PRAGMA_KEYS:
        raise ConvertError(f"unknown hlsbridge pragma '{kind}'")
    keys = parse_keys(rest, PRAGMA_KEYS[kind], OPTIONAL_KEYS.get(kind, ()))
    if keys.get("offset", "off") != "off":
        raise ConvertError(f"offset can only be off, not '{keys['offset']}'")
    if kind in ("partition", "reshape"):
        shape = keys.setdefault("type", "complete")
        if shape not in ("complete", "block", "cyclic") or (shape != "complete") != ("factor" in keys):
            raise ConvertError("type is complete, or block or cyclic with a factor")
    if kind == "interface none" and keys["port"] != "return":
        raise ConvertError("interface none is for port = return")
    return kind, keys


def dataflow_calls(text: str) -> set[str]:
    """Functions called as statements after a dataflow pragma, up to the end of its function."""
    calls: set[str] = set()
    depth = -1
    for line in text.split("\n"):
        if re.match(r"\s*#\s*pragma\s+hlsbridge\s+dataflow", line):
            depth = 0
        elif depth >= 0 and not line.lstrip().startswith("#"):
            code = line.split("//")[0]
            call = CALL.match(code)
            if call:
                calls.add(call.group(1))
            depth += code.count("{") - code.count("}")
    return calls


class Dialect:
    """Scans one file. ``out`` holds the lines written so far; subclasses insert into it."""

    dirs: tuple[str, ...] = ("modules", "tops")
    keep_bursts = False
    blocks_marked = False  # the text has hls_design before blocks that hlsaxi.py made

    def __init__(self) -> None:
        self.notes: list[str] = []  # for a person to do
        self.hints: list[str] = []  # about speed or area, without a place in this tool
        self.connect: list[str] = []  # ports that work, but differ from the original's
        self.reader: hlsread.Reader | None = None  # of a vendor's code
        self.function = ""  # that the line is in, for a vendor's code
        self.blocks: set[str] = set()  # functions called from a dataflow region anywhere
        self.out: list[str] = []
        self.where = ""
        self.lines: list[str] = []  # of the file at hand
        self.number = 0
        self.ports: set[str] = set()  # memory ports of the current function
        self.foreign = False  # read from a vendor's code: what has no form here is a note
        self.loop: int | None = None  # the loop's line, while only pragmas have followed its brace

    def prepare(self, texts: list[str]) -> None:
        known = {m.group(1) for t in texts for line in t.split("\n") if (m := DEFINITION.match(line))}
        self.blocks = known & {name for t in texts for name in dataflow_calls(t)}

    def note(self, text: str) -> None:
        self.notes.append(f"{self.where}: {text}")

    def hint(self, text: str) -> None:
        self.hints.append(f"{self.where}: {text}")

    # Hooks

    def vitis_only(self, text: str, extra: bool, pending: list[Scoped], indent: str) -> None:
        """Called for a pragma that only Vitis has, or for more arguments of the one before."""
        self.hint(f"'{text}'")

    def scoped_line(self, line: str) -> None:
        """Called where a loop or function pragma was written."""

    def open_body(self, pending: list[Scoped], header: int, indent: str) -> None:
        """Called after the brace of a loop or function that had pragmas."""
        raise NotImplementedError

    def in_place(self, kind: str, keys: dict[str, str], indent: str) -> None:
        """Called for each ``#pragma hlsbridge`` line."""
        raise NotImplementedError

    def code(self, line: str) -> str:
        return line

    # Helpers

    def is_loop(self, header: int) -> bool:
        return LOOP.match(self.out[header]) is not None

    def before_loop(self, text: str) -> None:
        if self.loop is None:
            raise ConvertError("must be directly after the opening brace of a loop")
        self.out.insert(self.loop, re.match(r"\s*", self.out[self.loop]).group() + text)  # type: ignore[union-attr]
        self.loop += 1

    def declaration(self, var: str) -> int:
        """The line that declares a variable, or the struct a member belongs to."""
        name = re.escape(var.partition(".")[0])
        pattern = re.compile(rf"^\s*(?:\[\[.*\]\] )?(?:[A-Za-z_][\w:]*(?:<.*>)? )+[*&]*{name}\s*"
                             r"(?:\[[^\]]*\]\s*)*(?:=.*|\{.*)?(?:;|$)")
        for i in range(len(self.out) - 1, -1, -1):
            if pattern.match(self.out[i]):
                return i
            if self.out[i].startswith("}"):
                break
        raise NoDeclaration(f"no one-line declaration of '{var}' above")

    def convert(self, text: str, where: str = "source") -> str:
        self.out, self.loop, self.ports = [], None, set()
        text = re.sub(r"#pragma hlsbridge burst(?:[^\n]*\\\n)+", lambda m: re.sub(r"\s*\\\n\s*", " ", m.group()), text)
        pending: list[Scoped] = []  # waiting for the body that follows
        header: int | None = None  # first line of the loop or function being read
        parens = 0
        self.lines = text.split("\n")
        for number, line in enumerate(self.lines, start=1):
            self.number = number
            self.where = f"{where}:{number}"
            match = PRAGMA.match(line)
            try:
                if match and match.group(2) == "HLS":
                    raise ConvertError("vendor pragma in a generic source")
                if match and match.group(2) == "hlsbridge" and match.group(3).startswith("vitis"):
                    kind, _, rest = match.group(3).partition(" ")
                    if kind not in ("vitis", "vitis_extra") or not rest:
                        raise ConvertError(f"unknown hlsbridge pragma '{kind}'")
                    if pending and kind == "vitis_extra" and "auto_ii" in rest.split():
                        pending[-1] = pending[-1]._replace(auto=True)
                        rest = " ".join(w for w in rest.split() if w != "auto_ii")
                    if rest:
                        self.vitis_only(rest, kind == "vitis_extra", pending, match.group(1))
                    continue
                if match and match.group(2) == "hlsbridge":
                    if pending:
                        raise ConvertError("a loop pragma must be directly before its loop")
                    if match.group(3).startswith("burst "):  # for hlsaxi.py; others find bursts themselves
                        if not hlsaxi.HINT.fullmatch(line + "\n"):
                            raise ConvertError("expected burst port = <pointer> start = <index> count = <elements>")
                        if self.keep_bursts:
                            self.out.append(line)
                        continue
                    kind, keys = parse_own(match.group(3))
                    try:
                        self.in_place(kind, keys, match.group(1))
                    except NoDeclaration:
                        if not self.foreign:
                            raise
                        self.hint(f"'{kind}' of '{keys['var']}', an argument or not declared in this function")
                    continue
                if match and match.group(2) == "hls_design" and not match.group(3) and self.blocks_marked:
                    self.out.append(line)
                    continue
                if match and match.group(2).startswith("hls_"):
                    pending.append(parse_scoped(match.group(2), match.group(3)))
                    self.scoped_line(line)
                    continue
                if self.reader is not None and re.match(r"\w", line):
                    found = re.search(r"\b(\w+)\s*\(", line)
                    name = found.group(1).removesuffix(hlskernel.BODY) if found else ""
                    base = name.removesuffix(hlsaxi.AXI).removesuffix(hlsaxi.CORE)
                    name = base if base in self.reader.tops else name
                    self.function = name if name in self.reader.functions else self.function
                self.out.append(self.code(line))
                code = line.split("//")[0].rstrip()
                if not code or line.lstrip().startswith("#") or LABEL.match(code):
                    continue
                if header is None:
                    self.loop = None
                    if line.startswith("}"):
                        self.ports = set()
                    if not pending and not LOOP.match(code):
                        continue
                    header = len(self.out) - 1
                parens += code.count("(") - code.count(")")
                if parens == 0 and code.endswith("{"):
                    # The header line moves down by what open_body puts above it.
                    lines_after = len(self.out) - header
                    if pending:
                        indent = re.match(r"\s*", line).group() + "    "  # type: ignore[union-attr]
                        self.open_body(pending, header, indent)
                        lines_after += self.inside
                    self.loop = len(self.out) - lines_after
                    if not self.is_loop(self.loop):
                        self.loop = None
                    pending, header = [], None
                elif parens == 0 and code.endswith((";", "}")):
                    if pending:
                        raise ConvertError("a loop pragma must be followed by a loop or function body")
                    header = None
            except ConvertError as error:
                raise ConvertError(f"line {number}: {error}") from None
        if pending:
            raise ConvertError("loop pragma at end of file")
        return "\n".join(self.out)

    inside = 0  # lines the last open_body added after the brace

    def add_inside(self, lines: list[str]) -> None:
        self.out.extend(lines)
        self.inside = len(lines)


class Vitis(Dialect):
    """AMD Vitis HLS (UG1399). Loop pragmas go inside the body."""
    keep_bursts = True  # Vitis ignores them; they are there for the next conversion

    def __init__(self, single_bundle: bool = False) -> None:
        super().__init__()
        self.single_bundle = single_bundle

    def open_body(self, pending: list[Scoped], header: int, indent: str) -> None:
        lines = []
        for kind, value, extra, auto in pending:
            extra = " " + extra if extra else ""
            if kind == "pipeline":
                lines.append(f"{indent}#pragma HLS PIPELINE{'' if auto else ' II=' + value}{extra}")
            elif kind == "unroll":
                lines.append(f"{indent}#pragma HLS UNROLL{' factor=' + value if value else ''}{extra}")
            elif kind == "inline":
                lines.append(f"{indent}#pragma HLS INLINE{extra}")
            # top: Vitis names the top function in its config file
        self.add_inside(lines)

    def vitis_only(self, text: str, extra: bool, pending: list[Scoped], indent: str) -> None:
        if not extra:
            self.out.append(f"{indent}#pragma HLS {text}")
        elif pending:
            pending[-1] = pending[-1]._replace(extra=text)
        else:
            for word in text.split():
                key, eq, _ = word.partition("=")
                line = re.sub(rf" {re.escape(key)}=\S+", "", self.out[-1]) if eq else self.out[-1]
                self.out[-1] = f"{line} {word}"  # Vitis ignores a pragma that has a key twice

    def in_place(self, kind: str, keys: dict[str, str], indent: str) -> None:
        # A port without an offset register has the whole address space, so it keeps its master.
        offset = keys.get("offset", "slave")
        bundle = "gmem" if self.single_bundle and offset == "slave" else keys.get("bundle")
        text = {
            "dataflow": "DATAFLOW",
            "noinline": "INLINE off",
            "partition": "ARRAY_PARTITION variable={var} type={type}{factor} dim={dim}",
            "reshape": "ARRAY_RESHAPE variable={var} type={type}{factor} dim={dim}",
            "storage": "BIND_STORAGE variable={var} type={type}{impl}",
            "aggregate": "AGGREGATE variable={var}",
            "stream": "STREAM variable={var} depth={depth}",
            "tripcount": "LOOP_TRIPCOUNT min={min} max={max}",
            "no_inter_dep": "DEPENDENCE variable={var} type=inter dependent=false",
            "interface m_axi": "INTERFACE m_axi port={port} offset={offset} bundle={bundle}"
                               "{depth}",
            "interface control": "INTERFACE s_axilite port={port} bundle=control",
            "interface stream": "INTERFACE axis port={port}",
            "interface fifo": "INTERFACE ap_fifo port={port}",
            "interface memory": "INTERFACE ap_memory port={port}",
            "interface wire": "INTERFACE ap_{protocol} port={port}",
            "interface none": "INTERFACE ap_ctrl_none port={port}",
        }[kind]
        values = {**keys, "bundle": bundle, "offset": offset}
        for optional in OPTIONAL_KEYS.get(kind, ()):
            if optional in ("factor", "impl", "depth"):
                values[optional] = f" {optional}={keys[optional]}" if optional in keys else ""
        self.out.append(f"{indent}#pragma HLS {text.format(**values)}")


class SmartHls(Dialect):
    """Microchip SmartHLS. Loop pragmas go before the loop, memory pragmas before the variable."""

    def __init__(self) -> None:
        super().__init__()
        self.settings: list[str] = []  # for config.tcl
        self.tasks: dict[str, list[bool]] = {}  # functions that never end, and which of their arguments are references

    def convert(self, text: str, where: str = "") -> str:
        return self.threads(super().convert(text, where), where)

    def threads(self, text: str, name: str) -> str:
        """A function that never ends gets a thread, which nothing waits for."""
        plain = hlsaxi.blank(text)
        edits = []
        for task, references in self.tasks.items():
            for m in re.finditer(rf"\b{task}\s*(?:<[^;(){{}}]*>\s*)?\(", plain):
                end = hlskernel.closing(plain, m.end() - 1)
                if not re.match(r"\s*;", plain[end:]):
                    continue
                given = [text[a:b] for a, b in hlsaxi.pieces(text, m.end() - 1)]
                thread = ", ".join([text[m.start():m.end() - 1].strip(), *(f"hls::ref({g})" if r else g for g, r in zip(given, references))])
                stop = plain.index(";", end) + 1
                edits.append((m.start(), stop, f"\n#ifdef HLS_C_TEST\n    {text[m.start():stop]}\n#else\n    hls::thread<void>({thread});\n#endif\n"))
                self.connect.append(f"{name}: '{task}' runs in a thread that never ends. Start the block around it only once")
        for start, stop, new in sorted(edits, reverse=True):
            text = text[:start] + new + text[stop:]
        return text

    def config(self) -> str:
        return "\n".join(["# GENERATED by hlsbridge; add it to the project's config.tcl",
                          *dict.fromkeys(self.settings), ""])

    def open_body(self, pending: list[Scoped], header: int, indent: str) -> None:
        above, inside = [], []
        for kind, value, *_ in pending:
            if self.is_loop(header):
                argument = {"pipeline": f" II({value})", "unroll": f" factor({value})"}.get(kind)
                if argument is None:
                    raise ConvertError(f"'{kind}' must be before a function")
                above.append(f"{indent[4:]}#pragma HLS loop {kind}{argument if value else ''}")
            elif kind == "pipeline":
                inside.append(f"{indent}#pragma HLS function pipeline II({value})")
            elif kind == "unroll":
                raise ConvertError("'unroll' must be before a loop")
            else:
                inside.append(f"{indent}#pragma HLS function {kind}")
        self.out[header:header] = above
        self.add_inside(inside)

    def in_place(self, kind: str, keys: dict[str, str], indent: str) -> None:
        if kind == "dataflow":
            self.out.append(f"{indent}#pragma HLS function dataflow")
        elif kind == "tripcount":
            self.before_loop(f"#pragma HLS loop bounds lower({keys['min']}) upper({keys['max']})")
        elif kind == "no_inter_dep":
            self.before_loop(f"#pragma HLS loop dependence variable({keys['var']}) type(inter) "
                             "dependent(false)")
        elif kind == "noinline":
            self.out.append(f"{indent}#pragma HLS function noinline")
        elif kind in ("reshape", "storage"):
            self.hint(f"{kind} of '{keys['var']}': {' '.join(f'{k}={v}' for k, v in keys.items())}")
        elif kind in ("partition", "aggregate"):
            var, _, member = keys["var"].partition(".")
            at = self.declaration(var)
            what = f"memory impl variable({var}) pack(bit)"
            if kind == "partition":  # complete partitioning of a struct reaches its members
                what = (f"memory partition variable({var}) type({keys['type']})"
                        + (f" factor({keys['factor']})" if "factor" in keys else "")
                        + ("" if member else f" dim({keys['dim']})"))
            pad = re.match(r"\s*", self.out[at]).group()  # type: ignore[union-attr]
            self.out.insert(at, f"{pad}#pragma HLS {what}")
        elif kind == "stream":
            at = self.declaration(keys["var"])
            _, sizes = self.reader.array(self.function, keys["var"]) if self.reader is not None else (0, [])
            if sizes:
                self.out.append(indent + " ".join(
                    f"{keys['var']}{''.join(f'[{i}]' for i in index)}.setDepth({keys['depth']});"
                    for index in itertools.product(*(range(n) for n in sizes))))
            elif array := re.search(rf"\b{re.escape(keys['var'])}\s*((?:\[[^\]]*\])+)", self.out[at]):
                bounds = re.findall(r"\[([^\]]*)\]", array.group(1))  # may be a template's parameters
                self.out.append(indent + "".join(f"for (int hls_{i} = 0; hls_{i} < {n}; hls_{i}++) "
                                                 for i, n in enumerate(bounds)) + keys["var"]
                                + "".join(f"[hls_{i}]" for i in range(len(bounds)))
                                + f".setDepth({keys['depth']});")
            else:
                self.out[at] = self.out[at].replace(f"{keys['var']};", f"{keys['var']}({keys['depth']});")
        elif kind == "interface m_axi":
            self.ports.add(keys["port"])
            if "offset" in keys:
                self.connect.append(f"{self.where}: tie the base address of '{keys['port']}' to 0")
            self.out.append(f"{indent}#pragma HLS interface argument({keys['port']}) type(axi_initiator) "
                            "ptr_addr_interface(axi_target)"
                            + (f" num_elements({keys['depth']})" if "depth" in keys else ""))
        elif kind == "interface control":
            if keys["port"] == "return":
                self.out.append(f"{indent}#pragma HLS interface control type(axi_target)")
            elif keys["port"] not in self.ports:  # a memory port's address is part of its own pragma
                self.out.append(f"{indent}#pragma HLS interface argument({keys['port']}) type(axi_target)")
        elif kind == "interface none":
            self.connect.append(f"{self.where}: it runs without a host: tie its start signal to 1, as config.tcl does for "
                                "the co-simulation")
            self.settings.append("set_parameter COSIM_FREE_RUNNING_DATAFLOW_TOP 1")
        elif kind == "interface memory":
            self.out.append(f"{indent}#pragma HLS interface argument({keys['port']}) type(memory)")
        elif kind == "interface wire" and keys["protocol"] not in ("none", "stable"):
            self.connect.append(f"{self.where}: '{keys['port']}' had the protocol {keys['protocol']}; it is a plain wire here")
        # interface stream, fifo: an hls::FIFO argument is a stream port without a pragma


class Catapult(Dialect):
    """Siemens Catapult. The hls_* pragmas are its own; the rest is set in the project's Tcl."""

    def scoped_line(self, line: str) -> None:
        self.out.append(line)

    def open_body(self, pending: list[Scoped], header: int, indent: str) -> None:
        self.inside = 0

    def code(self, line: str) -> str:
        found = DEFINITION.match(line)
        if found and found.group(1) in self.blocks:
            at = len(self.out)
            while at > 0 and self.out[at - 1].lstrip().startswith("template <"):
                at -= 1
            self.out.insert(at, "#pragma hls_design")
        if self.region:
            depth = line.split("//")[0]
            self.region += depth.count("{") - depth.count("}")
            return LOCAL_CHANNEL.sub(r"\1static \2", line)  # Catapult keeps blocks' FIFOs static
        return line

    region = 0  # brace depth inside a dataflow function; 0 outside
    blocks_marked = True

    def __init__(self) -> None:
        super().__init__()
        self.script: list[str] = []

    def script_text(self) -> str:
        return """# GENERATED by hlsbridge - do not edit
# Source this after "go assembly" and before "go architect". Not tried in Catapult: a line that
# fails is printed, and the others still count.
proc hw_set {path args} {
    if {[catch {directive set $path {*}$args} why]} {
        puts "directives.tcl: $path $args: $why"
    }
}
""" + "\n".join(dict.fromkeys(self.script)) + "\n"

    masters: hlsaxi.Masters | None = None

    def lite(self, var: str) -> bool:
        """An argument in a register, or the port of the registers themselves."""
        if self.masters is None or self.function not in self.masters.registers:
            return False
        if var != "return":
            return var in self.masters.address_map(self.function)[0]
        for channel in hlsaxi.LITE:
            way = "out" if channel in ("r", "b") else "in"
            self.set(f"control_{channel}", ":rsc", f"-MAP_TO_MODULE ccs_ioport.ccs_{way}_wait", True)
        places, _ = self.masters.address_map(self.function)
        self.connect.append(f"{self.where}: AXI4-Lite registers as Vitis HLS places them, one stream of wires for each "
                            f"channel, control_aw to control_r: 0x00 control, "
                            + "".join(f"{a:#04x} {n}, " for n, a in places.items()) + "without an interrupt")
        return True

    def axi(self, var: str) -> bool:
        """The ports of a memory pointer that hlsaxi.py replaced."""
        if self.masters is None or var not in self.masters.tops.get(self.function, ()):
            return False
        if var in self.ports:
            return True
        self.ports.add(var)
        for name, channel in self.masters.channels(self.function, var):
            way = "in" if channel in ("r", "b") else "out"
            self.set(name, ":rsc", f"-MAP_TO_MODULE ccs_ioport.ccs_{way}_wait", True)
        held = var in self.masters.address_map(self.function)[0]
        if not held:
            self.set(f"{var}_at", ":rsc", "-MAP_TO_MODULE ccs_ioport.ccs_in", True)
        self.connect.append(
            f"{self.where}: '{var}' is an AXI4 master, as in the original: one stream of wires for each channel, "
            f"{', '.join(n for n, _ in self.masters.channels(self.function, var))}, and the address {'in its register' if held else f'in {var}_at'}. "
            "hls_axi.h lists the signals that never change")
        return True

    def set(self, var: str, what: str, option: str, port: bool = False) -> bool:
        """Adds a directive to the script. False if this is not a vendor's design, whose top is known."""
        if self.reader is None:
            return False
        tops = [t for t in self.reader.tops if self.function in self.reader.reached(t)]
        argument = any(p.spelling == var for p in self.reader.functions[self.function].get_arguments())
        for top in tops:
            changed = self.masters is not None and top in {*self.masters.registers, *(
                t for t, p in self.masters.tops.items() if p)}
            name = top + hlsaxi.AXI if changed else top
            inner = f"/{top}{hlsaxi.CORE}" if self.masters is not None and top in self.masters.registers else ""
            block = ("" if argument or port else inner) if self.function == top else "" if self.function not in self.blocks else f"/{self.function}"
            core = "" if port or argument or what == ":cns" else "/core"
            self.script.append(f"hw_set /{name}{block}{core}/{var}{what} {option}")
        return bool(tops)

    def vitis_only(self, text: str, extra: bool, pending: list[Scoped], indent: str) -> None:
        if not re.match(r"(?i)pipeline off|interface .*\bap_ctrl_(hs|chain)\b", text):  # as without them
            super().vitis_only(text, extra, pending, indent)

    def memory(self, kind: str, var: str, keys: dict[str, str]) -> bool:
        """Partition, reshape and aggregate."""
        if self.reader is None or "." in var:
            return False
        bits, sizes = self.reader.array(self.function, var)
        value = self.reader.value(keys["factor"]) if "factor" in keys else 0
        if not bits or not sizes or value is None:
            return False
        if kind == "aggregate":
            return self.set(var, "", f"-WORD_WIDTH {bits}")
        if kind == "partition" and keys["type"] == "cyclic":
            return len(sizes) == 1 and self.set(var, ":rsc", f"-INTERLEAVE {value}")
        if kind == "partition" and keys["type"] == "block":
            return len(sizes) == 1 and self.set(var, ":rsc", f"-BLOCK_SIZE {-(-sizes[0] // value)}")
        if keys["type"] != "complete":
            return False
        if kind == "partition" and (keys["dim"] == "0" or len(sizes) == 1):
            return self.set(var, ":rsc", "-MAP_TO_MODULE {[Register]}")
        if keys["dim"] == str(len(sizes)):  # a word holds a row of the last dimension
            return self.set(var, "", f"-WORD_WIDTH {bits * sizes[-1]}")
        return False

    def in_place(self, kind: str, keys: dict[str, str], indent: str) -> None:
        var = keys.get("var") or keys.get("port", "")
        foreign = self.reader is not None
        layout = self.hint if foreign else self.note
        if kind == "dataflow":
            self.region = 1
        elif kind == "noinline":
            self.block_of_its_own()
        elif kind in ("partition", "reshape", "aggregate") and self.memory(kind, var, keys):
            pass
        elif kind in ("reshape", "storage") or keys.get("type", "complete") != "complete":
            layout(f"{kind} of '{var}': {' '.join(f'{k}={v}' for k, v in keys.items())}")
        elif kind == "partition" and keys["dim"] == "0":
            layout(f"map '{var}' to registers: directive set <path>/{var}:rsc -MAP_TO_MODULE "
                   "{[Register]}")
        elif kind == "partition":
            layout(f"give '{var}' one word per row of dimension {keys['dim']}: directive set "
                   f"<path>/{var} -WORD_WIDTH <bits>")
        elif kind == "aggregate":
            layout(f"store each element of '{var}' as one word: directive set <path>/{var} "
                   "-WORD_WIDTH <bits>")
        elif kind == "stream":
            depth = self.reader.value(keys["depth"]) if self.reader is not None else None
            if depth is None or not self.set(var, ":cns", f"-FIFO_DEPTH {depth}"):
                self.note(f"directive set <path>/{var}:cns -FIFO_DEPTH {keys['depth']}")
        elif kind == "no_inter_dep":
            layout(f"if the loop misses its II, declare '{var}' free of loop-carried dependences")
        elif kind == "interface control" and self.lite(var):
            pass
        elif kind.startswith("interface") and self.axi(var):
            pass
        elif kind.startswith("interface") and foreign and self.port(kind, var, keys):
            pass
        elif kind == "interface m_axi":
            self.note(f"map pointer '{var}' to an AXI4 master ({keys['bundle']}"
                      f"{', base address 0' if 'offset' in keys else ''})")
        elif kind == "interface control" and var != "return":
            self.note(f"map '{var}' to an AXI4-Lite register")
        elif kind == "interface fifo":
            self.note(f"map '{var}' to a fifo interface")
        elif kind in ("interface memory", "interface wire"):
            self.note(f"map '{var}' to a {kind.partition(' ')[2]} interface")
        # tripcount only affects reports; ac_channel ports are streams already

    def port(self, kind: str, var: str, keys: dict[str, str]) -> bool:
        """An argument of a vendor's top function. False if a person has to finish it."""
        assert self.reader is not None
        if var == "return" or self.function not in self.reader.tops:
            return True  # Vitis ignores interfaces of other functions
        arguments = {p.spelling: p for p in self.reader.functions[self.function].get_arguments()}
        if var not in arguments:
            self.hint(f"{kind} of '{var}', which is not an argument")
            return True
        index = list(arguments).index(var)
        port = self.reader.port(self.function, arguments[var], "")
        if port.kind == "stream":
            if port.direction not in ("in", "out"):
                return False
            return self.set(var, ":rsc", f"-MAP_TO_MODULE ccs_ioport.ccs_{port.direction}_wait")
        if kind == "interface m_axi" and port.kind == "memory":
            size = self.reader.elements(arguments[var].type)  # as declared: what Catapult builds
            size = size or (self.reader.value(keys["depth"]) or 0 if "depth" in keys else 0)
            size = size or self.reader.size_in_test(self.function, index)
            if not size:
                return False
            bits = self.reader.bits(self.reader.stripped(arguments[var].type))
            width = f" DATA_WIDTH={bits} ADDR_WIDTH=32" if bits in (8, 16, 32, 64, 128, 256, 512, 1024) else ""
            for at in range(len(self.out) - 1, -1, -1):  # Catapult takes a pointer for one element
                new = re.sub(rf"\s*\*\s*(?:const\s+)?{re.escape(var)}(?=\s*[,)])", f" {var}[{size}]", self.out[at])
                if new != self.out[at] or re.match(r"[A-Za-z_].*\(", self.out[at]):
                    self.out[at] = new
                    break
            self.ports.add(var)
            why = self.masters.left.get((self.function, var), "") if self.masters else ""
            self.connect.append(f"{self.where}: '{var}' read and wrote memory outside as an AXI4 master. Here {size} "
                                "elements are inside the block, and others reach them over AXI4"
                                + (f" ({hlsread.one_line(why)}: hlsaxi.py cannot replace that)" if why else ""))
            return self.set(var, ":rsc", f'-MAP_TO_MODULE "amba.ccs_axi4_slave_mem{width}"')
        if var in self.ports:
            return True  # a memory port's address
        was = {"interface control": "an AXI4-Lite register", "interface m_axi": "an AXI4 master",
               "interface memory": "a memory port", "interface fifo": "a FIFO port"}.get(
                   kind, f"a wire with the protocol {keys.get('protocol')}")
        if port.kind == "value":
            self.connect.append(f"{self.where}: '{var}' was {was}; here it is an input of wires")
            return self.set(var, ":rsc", "-MAP_TO_MODULE ccs_ioport.ccs_in")
        if kind not in ("interface memory",):
            self.connect.append(f"{self.where}: '{var}' was {was}; here it is the port that Catapult picks")
        return True

    def block_of_its_own(self) -> None:
        """Before the function that the last lines opened, unless it is a block of a dataflow region."""
        at = len(self.out) - 1
        while at >= 0 and not re.match(r"[A-Za-z_].*\(", self.out[at]):
            at -= 1
        while at > 0 and re.match(r"template\s*<", self.out[at - 1]):
            at -= 1
        if at < 0:
            self.note("this function was a block of its own; put '#pragma hls_design ccore' before it")
        elif at == 0 or not self.out[at - 1].startswith("#pragma hls_design"):
            self.out.insert(at, "#pragma hls_design ccore")


class Altera(Dialect):
    """Altera HLS IP Gen (SYCL). Attributes go on the loop or variable. Wrappers are not converted:
    ports are types there, and each stream function becomes a kernel of its own."""

    dirs = ("modules",)
    split: set[str] = set()  # functions whose calls became kernels, with pipes between them
    tasks: dict[str, list[bool]] = {}  # functions that never end

    def code(self, line: str) -> str:
        found = DEFINITION.match(line)
        if found:
            self.function = found.group(1).removesuffix(hlskernel.BODY)
        if self.foreign:  # kernels refuse static tables of ap_int, and need no "static" for a ROM
            line = re.sub(r"^(\s+)static const\b(?!(?: (?:unsigned|signed|char|short|int|long|bool|float|double|size_t|u?int\d+_t))+ \w+ *=)"
                          r"(?=.*=\s*[-\d{])", r"\1const", line)
            if not re.match(r"\s*(?:static )?channel<.*\]\s*;", line):  # an argument, not a variable
                line = CHANNEL_ARRAY.sub(lambda m: f"auto&& {m.group(1) or m.group(2)}", line)
        return CHANNEL_REF.sub("auto&&", line)

    def open_body(self, pending: list[Scoped], header: int, indent: str) -> None:
        above = []
        for kind, value, _, auto in pending:
            if kind == "inline":
                continue  # the compiler inlines everything a kernel calls
            if not self.is_loop(header):
                if not self.foreign:
                    raise ConvertError(f"'{kind}' on a function has no Altera form")
                if kind == "pipeline":
                    self.hint(f"this function had an II of {value}: call it in a pipelined loop")
                continue  # the top function gets a kernel (altera_kernels)
            if kind == "pipeline" and auto:
                pass  # it pipelines loops by itself, with the best II for the clock
            elif kind == "pipeline":
                pass  # the attribute is a demand: Altera's compiler stops if it cannot reach it
            else:
                above.append(f"{indent[4:]}#pragma unroll{' ' + value if value else ''}")
        # The attribute has to touch the loop.
        self.out[header:header] = sorted(above, key=lambda text: "#pragma" not in text)
        self.inside = 0

    def vitis_only(self, text: str, extra: bool, pending: list[Scoped], indent: str) -> None:
        if re.fullmatch(r"(?i)pipeline off", text) and self.loop is not None:
            self.before_loop("[[intel::disable_loop_pipelining]]")
        elif not re.match(r"(?i)interface .*\bap_ctrl_(hs|chain)\b", text):  # a kernel has its own
            super().vitis_only(text, extra, pending, indent)

    def kept(self, var: str) -> bool:
        """Whether a variable is an hls_static, which takes no attributes."""
        for line in reversed(self.out):
            if f"auto &{var} = hls_static" in line:
                return True
            if line.startswith("}"):
                break
        return False

    def region(self) -> None:
        """A dataflow region: nothing to do if it became tasks; to do by hand if streams connect its calls."""
        depth, code = 1, ""
        for line in self.lines[self.number:]:
            code += line.split("//")[0] + "\n"
            depth += line.count("{") - line.count("}")
            if depth <= 0:
                break
        if "hls_task<" in code or "hls_parallel" in code:
            return
        inside = [hlskernel.without_comments(re.sub(r"^\s*#[^\n]*", "", p, flags=re.MULTILINE)).strip() for p in hlskernel.chunks(code)]
        if sum(re.match(r"(?!if\b|assert\b)", p) is not None and hlskernel.CALLED.search(p) is not None and not re.match(r"[\w:<>]+\s+\w+\s*=", p)
               for p in inside) < 2:
            return  # nothing to run beside it
        names = self.reader.stream_names(self.function) if self.reader is not None else set()
        if names is None or names & set(re.findall(r"\w+", code)):
            self.note("the calls of this dataflow region run one after the other, and streams connect them. Start an hls_task for "
                      "each, or the streams must hold all their data")
        else:
            self.hint("dataflow: the calls run one after the other; hls_task can run them at the same time")

    def in_place(self, kind: str, keys: dict[str, str], indent: str) -> None:
        if kind in ("dataflow", "stream") and self.function in self.split:
            pass
        elif kind in ("no_inter_dep", "reshape", "storage", "partition", "aggregate") and self.kept(keys["var"]):
            # On-chip block memory is what a device_global gets anyway.
            if kind != "storage" or not keys.get("impl", "auto").startswith(("auto", "bram", "uram")):
                self.hint(f"{kind} of '{keys['var']}', which keeps its value between runs")
        elif kind == "dataflow":
            self.region()
        elif kind == "stream":
            self.note(f"give the pipe that replaces '{keys['var']}' a capacity of {keys['depth']}")
        elif kind == "tripcount":
            self.before_loop(f"[[intel::loop_count_min({keys['min']}), "
                             f"intel::loop_count_max({keys['max']})]]")
        elif kind == "no_inter_dep":
            try:
                at = self.declaration(keys["var"])
                array = "[" in self.out[at]
                # As registers, such an array is one value that each round changes.
                self.out[at] = self.out[at].replace("[[intel::fpga_register]]", "[[intel::fpga_memory]]")
            except NoDeclaration:
                array = True  # an argument
            if array:
                self.before_loop(f"[[intel::ivdep({keys['var']})]]")
            else:
                self.hint(f"no_inter_dep of '{keys['var']}': intel::ivdep takes only arrays")
        elif kind == "noinline":
            pass  # the compiler inlines everything a kernel calls
        elif kind == "reshape":
            self.hint(f"reshape of '{keys['var']}': {' '.join(f'{k}={v}' for k, v in keys.items())}")
        elif kind == "storage":
            at = self.declaration(keys["var"])
            impl = keys.get("impl", "auto").partition("_")[0]
            block = {"bram": '"BLOCK_RAM"', "uram": '"BLOCK_RAM"', "lutram": '"MLAB"'}.get(impl)
            if block is None or "[[" in self.out[at]:
                self.hint(f"memory of '{keys['var']}': type={keys['type']} impl={impl}")
            else:
                self.out[at] = re.sub(r"^(\s*)", rf"\1[[intel::fpga_memory({block})]] ", self.out[at])
        elif kind.startswith("interface") and self.foreign:
            pass  # in the kernel (altera_kernels)
        elif kind in ("partition", "aggregate"):
            at = self.declaration(keys["var"])
            if kind == "partition" and keys["type"] == "block":
                self.hint(f"split '{keys['var']}' into {keys['factor']} blocks along dimension "
                          f"{keys['dim']}; intel::numbanks interleaves instead")
                return
            if kind == "aggregate":  # bankwidth must be a power of two, which not every struct is
                attribute = "intel::fpga_memory, intel::numbanks(1)"
            elif keys["dim"] == "0":
                attribute = "intel::fpga_register"
            else:
                attribute = self.banks(self.out[at], keys)
            line = re.sub(r"^(\s*)\[\[.*?\]\] ", r"\1", self.out[at])  # one attribute list
            self.out[at] = re.sub(r"^(\s*)", rf"\1[[{attribute}]] ", line)
        else:
            raise ConvertError(f"'{kind}' has no Altera pragma: ports are types")

    def banks(self, line: str, keys: dict[str, str]) -> str:
        found = re.match(r"\s*(?:\[\[.*?\]\] )?(?:const )?([\w:]+(?:<.*>)?(?: \w+)*?) \w+((?:\[[^\]]*\])+)(?:\s*=[^;]*)?;", line)
        if not found:
            raise ConvertError(f"'{keys['var']}' is not an array")
        sizes = re.findall(r"\[([^\]]*)\]", found.group(2))
        if keys["dim"] != str(len(sizes)):
            self.hint(f"split '{keys['var']}' into banks along dimension {keys['dim']}; "
                      "intel::numbanks covers only the last one")
            return "intel::fpga_memory"
        return (f"intel::fpga_memory, intel::numbanks({keys.get('factor', sizes[-1])}), "
                f"intel::bankwidth(sizeof({found.group(1)}))")


DIALECTS: dict[str, type[Dialect]] = {
    "vitis": Vitis, "smarthls": SmartHls, "catapult": Catapult, "altera": Altera,
}


GENERATED = "// GENERATED by hlsbridge - do not edit\n"


def write_files(files: dict[Path, str]) -> None:
    for target, text in files.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists() or target.read_text() != text:
            target.write_text(text)


def registers_of(reader: hlsread.Reader, top: str, body: str, pointers: set[str], kernel: bool) -> dict[str, int] | None:
    """The arguments in AXI4-Lite registers, and their bits; None if the block has no such port to start it."""
    control = set(re.findall(r"#pragma hlsbridge interface control port\s*=\s*(\w+)", body))
    function, out = reader.functions[top], {}
    if kernel and not re.search(r"#pragma hlsbridge interface none", body):
        others = set(re.findall(r"#pragma hlsbridge interface (?!control|m_axi)\w+ port\s*=\s*(\w+)", body))
        control |= {"return", *(a.spelling for a in reader.arguments(function))} - others
    if "return" not in control:
        return None
    simple = reader.simple_bits(function.result_type)
    if function.result_type.spelling != "void":
        if not simple:
            return None
        out["return"] = simple
    for a in reader.arguments(function):
        bits = 64 if a.spelling in pointers else reader.simple_bits(a.type)
        if not bits and reader.port(top, a, "").kind == "memory" and re.search(
                rf"interface m_axi port\s*=\s*{a.spelling}\b", body):
            bits = -64  # not a master here, but it has a place
        if a.spelling in control and bits:
            out[a.spelling] = bits
    return out


def masters_of(reader: hlsread.Reader, texts: list[str], kernel: bool) -> hlsaxi.Masters:
    """The top functions' memory pointers whose elements fit an AXI4 bus."""
    tops: dict[str, set[str]] = {}
    elements = {}
    for top in reader.tops:
        if top not in reader.functions:
            continue
        tops[top] = set()
        named = {p for t in texts for p in re.findall(r"#pragma hlsbridge interface m_axi port\s*=\s*(\w+)", t)}
        for a in reader.arguments(reader.functions[top]):
            if kernel and not re.search(rf"#pragma hlsbridge interface \w+ port\s*=\s*{a.spelling}\b", "".join(texts)):
                named.add(a.spelling)
            kind = reader.stripped(a.type)
            whole = "ap_" not in " ".join(f.type.get_canonical().spelling for f in kind.get_canonical().get_fields()
                                          ) if kind.get_canonical().kind.name == "RECORD" else True
            bits = 8
            while bits < reader.bits(kind):
                bits *= 2
            fits = bits <= 1024 and (bits == reader.bits(kind) or "ap_" in kind.get_canonical().spelling)
            if a.spelling in named and reader.port(top, a, "").kind == "memory" and whole and fits:
                tops[top].add(a.spelling)
                elements[top, a.spelling] = re.sub(r"\b(?:const|volatile) ", "", kind.spelling)
    blocks = {name for t in texts for name in dataflow_calls(t)} & set(reader.functions)
    registers = {}
    code = hlsaxi.bodies(texts, list(reader.functions))
    for top in tops:
        found = registers_of(reader, top, code.get(top, ""), tops[top], kernel)
        if found is not None:
            registers[top] = found
    return hlsaxi.Masters({n: hlskernel.Function(code.get(n, ""), *f[1:]) for n, f in reader.memory().items()},
                          tops, blocks, elements, registers)


def convert_own(root: Path, out: Path, dialect: Dialect, includes: list[Path]) -> tuple[int, int, int, int]:
    """A generic tree (modules/ and tops/) with its ports, through the Vitis form that hlsread.py reads."""
    with tempfile.TemporaryDirectory() as d:
        middle = Path(d).resolve()
        vitis = Vitis()
        convert_tree(root, middle, vitis)
        sources = sorted((middle / "tops").glob("*.cpp"))
        tops = [t for s in sources for t in re.findall(r'^extern "C".*?(\w+)\(', s.read_text(), re.MULTILINE)]
        return convert_vitis(hlsread.Project(sources, [], [], tops, [], []), middle, out, dialect, includes, own=True)


class Result(NamedTuple):
    files: dict[Path, str]
    read: int
    notes: list[str]
    connect: list[str]
    hints: list[str]


def vendor_files(vendor: str, project: hlsread.Project, root: Path, out: Path, dialect: Dialect | None,
                 includes: list[Path], prepared: hlsprepare.Files) -> Result:
    """SmartHLS, Catapult or generic code, by way of Vitis code in a folder of its own."""
    root = root.resolve()
    with tempfile.TemporaryDirectory() as d:
        middle = Path(d).resolve()
        texts = {f: t.code for f, t in prepared.items()}
        hints: list[str] = []
        notes: list[str] = []
        connect: list[str] = []
        if vendor == "altera":
            found, benches, hints, connect = hlsaltera.translate_tree(root, middle, texts, [*project.sources, *project.benches],
                                                             includes, project.flags)
            sources = [middle / hlsaltera.KERNELS]
            project = project._replace(flags=["-std=c++20", *project.flags])  # as SYCL needs
        else:
            found, notes = hlsvendor.translate_tree(root, middle, vendor, lambda code, name: Vitis().convert(code, name), texts)
            sources, benches = ([middle / f.resolve().relative_to(root) for f in files]
                                for files in (project.sources, project.benches))
        project = project._replace(
            sources=sources, benches=benches,
            tops=[*project.tops, *(t for t in dict.fromkeys(found) if t not in project.tops)])
        try:
            r = vitis_files(project, middle, out, dialect, [
                middle / i.resolve().relative_to(root) if i.resolve().is_relative_to(root) else i for i in includes], {})
            if vendor == "altera":  # its pointers have no size, and the test's memory is shared already
                r = r._replace(notes=[n for n in r.notes if "no depth is given for" not in n], files={
                    f: "#define HLS_RUN_IN_PLACE  // the C test's own memory\n" + t if f.name == KERNELS_FILE else t
                    for f, t in r.files.items()})
            return r._replace(notes=[*r.notes, *notes], connect=[*r.connect, *connect], hints=[*r.hints, *hints])
        except hlsread.ReadError as error:
            raise hlsread.ReadError(str(error).replace(f"{middle}/", "")) from None


def convert_vitis(project: hlsread.Project, root: Path, out: Path, dialect: Dialect | None,
                  includes: list[Path], own: bool = False) -> tuple[int, int, int, int]:
    return convert_design("vitis", project, root, out, dialect, includes, own)


def convert_once(vendor: str, project: hlsread.Project, root: Path, out: Path, dialect: Dialect | None,
                 includes: list[Path], prepared: hlsprepare.Files, own: bool) -> Result:
    """The design with one setting of its macros."""
    tasks = hlstasks.Tasks(root, [*project.sources, *project.benches], prepared, next((n for n, d in DIALECTS.items() if type(dialect) is d), "generic"),
                           project.tops) if vendor == "vitis" else None
    if tasks is not None and tasks.found:
        project = project._replace(flags=[*project.flags, "-DHLS_TASKS"])
        project = project._replace(tops=[t.removesuffix("::top") for t in project.tops])
        if not isinstance(dialect, Vitis) or tasks.has_tops():
            prepared = tasks.simplify(prepared)
            if isinstance(dialect, (SmartHls, Altera)):
                dialect.tasks = tasks.endless
    r = (vitis_files(project, root, out, dialect, includes, prepared, own) if vendor == "vitis" else
         vendor_files(vendor, project, root, out, dialect, includes, prepared))
    if tasks is not None and tasks.found:
        types = out / hlsread.TYPES_HEADER
        r.files[types] = r.files[types].replace("#pragma once\n", "#pragma once\n#define HLS_TASKS 1\n", 1)
        for header in hlsread.TASK_HEADERS:
            r.files[out / header] = (hlsread.OWN / header).read_text()
        r = r._replace(connect=[*r.connect, *tasks.notes])
    if isinstance(dialect, (Vitis, SmartHls)):  # with ap_int
        r = r._replace(files={f: t if f.name in hlsread.OWN_HEADERS else without_casts(t) for f, t in r.files.items()})
    return r._replace(files={f: re.sub(rf"^[^\n]*{hlsprepare.MARK}\n", "", t, flags=re.MULTILINE)
                             for f, t in r.files.items()})


def without_casts(text: str) -> str:
    """hls_to<int>(a * b) -> a * b: only ac_int needs it."""
    while m := re.search(r"\bhls_to<[^()]*?>\(", text):
        end = hlskernel.closing(hlsaxi.blank(text), m.end() - 1)
        text = text[:m.start()] + text[m.end():end - 1] + text[end:]
    return text


def together(groups: list[list[tuple[hlsprepare.Variant, Result]]], base: tuple[hlsprepare.Variant, Result],
             everything: tuple[hlsprepare.Variant, Result], written: Callable[[str], str]) -> dict[Path, str]:
    """The files of all variants, with #if where they differ."""
    files = {}
    for name in dict.fromkeys(f for _, r in [base, *(x for g in groups for x in g)] for f in r.files):
        own = base[1].files.get(name)
        merged, last = [], []
        for group in groups:
            texts = [(r.files[name], v.holds) for v, r in [base, *group] if name in r.files]
            merged.append(hlsprepare.merge(texts, written) if name.suffix != ".tcl" else texts[0][0])
            last.append(group[-1][1].files.get(name, own or ""))
        if own is None:
            files[name] = next(m for m in merged if m)
            continue
        files[name] = hlsprepare.overlay(own, merged)
        if len(groups) > 1 and name.suffix != ".tcl" and hlsprepare.overlay(own, last) != everything[1].files.get(name):
            raise hlsprepare.Conflict(0, 1)
    return files


def convert_design(vendor: str, project: hlsread.Project, root: Path, out: Path, dialect: Dialect | None,
                   includes: list[Path], own: bool = False, data_root: Path | None = None) -> tuple[int, int, int, int]:
    """One vendor's code to another tool's, or to the generic form without a dialect. Returns the numbers
    of files, points for a person, ports that differ and lost settings."""
    target = next((n for n, d in DIALECTS.items() if type(dialect) is d), "generic")
    defines = [] if dialect is None else [f"-DHLSBRIDGE_TARGET_{target.upper()}"]
    project = project._replace(flags=[*project.flags, *defines])
    prepare = hlsprepare.Preparer(root, includes, project.flags, [*project.sources, *project.benches])
    done: dict[str, tuple[hlsprepare.Variant, Result]] = {}

    def run(settings: list[hlsprepare.Setting]) -> None:
        """Converts the design with each of these settings."""
        new = {str(sorted(s.items())): s for s in settings if str(sorted(s.items())) not in done}
        variants = [prepare.variant(s) for s in new.values()]
        work = [(vendor, project._replace(flags=v.flags), root, out, dialect, includes, v.files, own) for v in variants]
        if len(work) == 1:
            results = [convert_once(*work[0])]
        else:
            with ProcessPoolExecutor(4, mp_context=multiprocessing.get_context("fork")) as pool:
                results = list(pool.map(convert_once, *zip(*work)))
        done.update(zip(new, zip(variants, results)))

    def of(setting: hlsprepare.Setting) -> tuple[hlsprepare.Variant, Result]:
        return done[str(sorted(setting.items()))]
    groups: list[list[hlsprepare.Setting]] = []
    if prepare.is_needed():
        groups = prepare.groups()
    else:
        done["[]"] = (hlsprepare.Variant({}, project.flags, {}),
                      convert_once(vendor, project, root, out, dialect, includes, {}, own))
    written = hlsprepare.as_written(target)
    files: dict[Path, str] = {}
    while True:
        if 1 + sum(map(len, groups)) > hlsprepare.MOST_VARIANTS:
            raise ConvertError(f"pragmas depend on macros in {1 + sum(map(len, groups))} ways "
                               f"({', '.join(sorted({n for g in groups for s in g for n in s}))}); set some with -D")
        # Groups that do not touch the same lines are converted one by one. A last run with a change in
        # each of them shows whether that is right.
        everything = {n: v for g in groups for n, v in g[-1].items()}
        run([{}, *(s for g in groups for s in g), *([everything] if len(groups) > 1 else [])])
        try:
            files = together([[of(s) for s in g] for g in groups], of({}), of(everything), written)
            break
        except hlsprepare.Conflict as conflict:
            a, b = sorted(conflict.args)
            both = [{**x, **y} for x in [{}, *groups[a]] for y in [{}, *groups[b]]][1:]
            groups = [g for i, g in enumerate(groups) if i not in (a, b)] + [both]
    used = [of(s) for s in [{}, *(s for g in groups for s in g)]]
    variants, results = [v for v, _ in used], [r for _, r in used]

    def joined(lists: list[list[str]]) -> list[str]:
        """What all variants say, and what only some say with their settings."""
        found = []
        for line in dict.fromkeys(x for one in lists for x in one):
            holds = [v.holds for v, one in zip(variants, lists) if line in one]
            only = [written(c if value else f"!({c})") for c, value in holds[0].items() if all(h[c] == value for h in holds)
                    and any(v.holds[c] != value for v in variants)] if len(holds) < len(variants) else []
            found.append(line + (f" (with {' and '.join(only)})" if only else ""))
        return found
    notes, connect = joined([r.notes for r in results]), joined([r.connect for r in results])
    hints = [*prepare.hints, *joined([r.hints for r in results])]
    for name in [f for f in files if f.suffix == ".tcl"]:
        texts = dict.fromkeys(r.files[name] for r in results if name in r.files)
        if len(texts) > 1:
            for number, text in enumerate(texts):
                holds = next(v.holds for v, r in used if r.files.get(name) == text)
                settings = ", ".join(written(c) if value else f"!({written(c)})" for c, value in holds.items())
                files[name if number == 0 else name.with_suffix(f".{number}.tcl")] = f"# For {settings}\n{text}"
            notes.append(f"{name.name}: other settings of the macros need another file; the first line says which")
    if notes or connect or hints:
        files[out / NOTES_FILE] = notes_text(notes, hints, connect)
    write_files(files)
    for data in project.data:
        place = out / data.resolve().relative_to((data_root or root).resolve())
        place.parent.mkdir(parents=True, exist_ok=True)
        if data.is_dir():
            shutil.copytree(data, place, dirs_exist_ok=True)
        else:
            shutil.copyfile(data, place)
    return max(r.read for r in results), len(notes), len(connect), len(hints)


def convert_tree(root: Path, out: Path, dialect: Dialect) -> int:
    sources = [s for d in dialect.dirs for s in sorted((root / d).rglob("*")) if s.suffix in SUFFIXES]
    dialect.prepare([s.read_text() for s in sources])
    files: dict[Path, str] = {}
    for source in sources:
        name = source.relative_to(root)
        try:
            text = dialect.convert(source.read_text(), str(name))
        except ConvertError as error:
            raise ConvertError(f"{source}: {error}") from None
        files[out / name] = GENERATED + text
    if dialect.notes or dialect.connect or dialect.hints:
        files[out / NOTES_FILE] = notes_text(dialect.notes, dialect.hints, dialect.connect)
    if isinstance(dialect, SmartHls) and dialect.settings:
        files[out / "config.tcl"] = dialect.config()
    write_files(files)
    return len(sources)


def notes_text(notes: list[str], hints: list[str], connect: list[str] | None = None) -> str:
    parts = []
    if notes:
        parts.append("\n".join(["To do by hand:", *notes]))
    behaviour = [h for h in hints if re.search(r": '(?:reset|protocol|stable|alias)\b", h, re.IGNORECASE)]
    if behaviour:
        hints = [h for h in hints if h not in behaviour]
        parts.append("\n".join(["To check. These settings have no place in this tool, and can change what the hardware does. A C test "
                                "does not show that:", *behaviour]))
    if connect:
        parts.append("\n".join(["For the design around it. The code is complete, but these differ from the original:",
                                *connect]))
    if hints:
        parts.append("\n".join([
            "Nothing to do. Settings for speed or area that have no place in this tool; the results do not depend "
            "on them:", *hints]))
    return "\n\n".join(parts) + "\n"


def vitis_files(project: hlsread.Project, root: Path, out: Path, dialect: Dialect | None,
                includes: list[Path], prepared: hlsprepare.Files, own: bool = False) -> Result:
    """Vitis code, for one setting of its macros."""
    reader = hlsread.Reader(root, project.flags, includes, project.tops, project.directives,
                            {f: (t.code, t.lines) for f, t in prepared.items()})
    paths = [*project.sources, *project.benches]
    if dialect is not None and not isinstance(dialect, Vitis):
        hlscases.split(reader, paths)
    reader.parse_all(paths)
    for source in paths:
        reader.read(source)
    reader.check_all_used()
    files: dict[Path, str] = {}
    renamed: list[hlsread.Top] = []
    replaced: set[str] = set()
    changed: set[str] = set()
    benches = {b.resolve() for b in project.benches}
    if isinstance(dialect, Altera):
        names = [str(s.resolve().relative_to(reader.root)) for s in project.sources]
        reader.endless = set(dialect.tasks)
        objects = hlsobjects.Objects([t for f, t in reader.files.items() if f not in benches], reader.classes_with_streams())
        for function in project.tops:
            top = reader.top(function)
            endless = set(dialect.tasks)
            problem = hlskernel.problem(top) or next(
                ("a function that never ends runs inside a function that ends" for c in top.calls or [function + "()"]
                 if reader.reached_by(c) & endless and not any(hlskernel.word_in(e, c) for e in endless)), "") or next(
                (f"'{p.name}' is memory for a function that never ends" for c in top.calls for p in top.ports
                 if any(hlskernel.word_in(e, c) for e in endless) and p.kind in ("memory", "reference") and hlskernel.word_in(p.name, c)), "")
            if problem:
                reader.notes.append(f"{function}: write its kernel by hand: {problem}")
                continue
            if objects.names:
                top = top._replace(setup=[d._replace(text=objects.variable(d.text, top.name)[0]) for d in top.setup])
            renamed.append(top)
        if renamed:
            files[out / KERNELS_FILE] = GENERATED + hlskernel.write_kernels(
                renamed, names, hlsread.KERNEL_HEADER if own else hlsread.TYPES_HEADER,
                [t for f, t in sorted(reader.files.items()) if f not in benches], dialect.tasks)
        dialect.split = {t.name for t in renamed if t.calls}
        memory = hlskernel.Memory({n: hlskernel.Function(*f) for n, f in reader.memory().items()})
        tasks = hlskernel.Tasks(reader.dataflow, dialect.split, memory, reader.shares_pipes(),
                                reader.starts_tasks(), reader.incoming())
        converted = {p: tasks.convert(t, list(reader.functions)) if p not in benches else t
                     for p, t in reader.files.items()}  # all files first: they tell which sizes are needed
        converted = {p: objects.convert(t, [d for f, d in reader.member_depths if f.startswith(f"{p.relative_to(reader.root)}:")]) if p not in benches and objects.used_in(t) else t
                     for p, t in converted.items()}
        converted = {p: t if p in benches else hlsobjects.overloads(t) for p, t in converted.items()}
        if objects.names:  # their pipes have these depths
            reader.notes = [n for n in reader.notes if not any(n == f"{f}: this stream had a depth of {d}" for f, d in reader.member_depths)]
    notes = list(reader.notes)
    if isinstance(dialect, Catapult):
        dialect.masters = masters_of(reader, [t for p, t in reader.files.items() if p not in benches],
                                     project.kernel)
        for path, text in reader.files.items():
            if path not in benches and (any(dialect.masters.tops.values()) or dialect.masters.registers):
                text = dialect.masters.rewrite(text)
                if re.search(r"\bhls_(?:reader|writer|memory|pointer|axi_\w+|lite_\w+)\b", text):
                    up = "../" * (len(path.relative_to(reader.root).parts) - 1)
                    text = f'#include "{up}{hlsread.TYPES_HEADER if not own else AXI_HEADER}"\n' + (
                        "" if own else f'#include "{up}{AXI_HEADER}"\n') + text
                reader.files[path] = text
    if dialect is not None:
        dialect.foreign = True
        dialect.reader = reader
        dialect.prepare(list(reader.files.values()))
    for path, text in sorted(reader.files.items()):
        name = path.relative_to(reader.root)
        if renamed and path not in benches:
            text = memory.rewrite(converted[path])
        for top in renamed:
            text = hlskernel.rename_body(text, top)
        if renamed and path not in benches:
            text = hlskernel.replace_globals(text, reader.globals, changed)
            text = hlskernel.replace_statics(text, reader.statics, replaced, str(name))
            text = PRINT.sub(r"\1HLS_HOST(\2)", text) if isinstance(dialect, Altera) else text
            header = hlsread.KERNEL_HEADER if own else hlsread.TYPES_HEADER
            if re.search(r"\bhls_(static|port|ports|task|parallel)\b|\bHLS_HOST\(", text) and f'{header}"' not in text:
                text = f'#include "{"../" * (len(name.parts) - 1)}{header}"\n' + text
        if dialect is not None:
            try:
                text = dialect.convert(text, f"{name} (generic)")
            except ConvertError as error:
                raise ConvertError(f"{name} (generic form): {error}") from None
        files[out / name] = GENERATED + text
    notes += [f"'{s[:60]}': SYCL kernels have no static variables; convert it by hand"
              for s in reader.statics if renamed and s not in replaced]
    notes += [f"global variable '{g}': SYCL kernels have none; convert it by hand"
              for g in reader.globals if renamed and g not in changed]
    connect = [*project.boxes, *reader.ports, *(dialect.connect if dialect is not None else [])]
    hints = [] if dialect is None or isinstance(dialect, Vitis) else list(reader.hints)
    if isinstance(dialect, Altera):
        notes += [f"class '{n}' holds a stream. A pipe is a type for Altera, so an object cannot hold one: pass the streams "
                  "as arguments" for n in reader.classes_with_streams() if n not in objects.names]
    if dialect is not None:
        notes += dialect.notes
        hints += dialect.hints
    if isinstance(dialect, SmartHls) and dialect.settings:
        files[out / "config.tcl"] = dialect.config()
    if isinstance(dialect, Catapult) and dialect.script:
        files[out / SCRIPT_FILE] = dialect.script_text()
    included = {Path(name).name for t in reader.files.values() for name in re.findall(r'^[ \t]*#[ \t]*include[ \t]*"([^"]+)"', t, re.M)}
    cores = {h for h in hlsread.IP_HEADERS.values() if h in included}
    if cores - {"hls_ip_dsp.h"}:
        cores.add("hls_ip.h")
    if "hls_ip_fft.h" in cores and dialect is not None and not isinstance(dialect, Vitis):
        connect.append("hls::fft: hls_ip_fft.h replaces AMD's core. It takes one block at a time")
    for header, needed in (*((h, True) for h in sorted(cores)), (hlsread.TYPES_HEADER, not own),
                           (hlsaltera.HOST_HEADER, hlsaltera.HOST_HEADER in included), (hlsread.KERNEL_HEADER, isinstance(dialect, Altera)),
                           (AXI_HEADER, isinstance(dialect, Catapult) and dialect.masters is not None and bool(
                               any(dialect.masters.tops.values()) or dialect.masters.registers))):
        if needed:
            files[out / header] = (hlsread.OWN / header).read_text()
    if hlsaltera.HOST_HEADER in included and not own:
        types = out / hlsread.TYPES_HEADER
        files[types] = files[types].replace("#pragma once\n", "#pragma once\n#define HLS_KERNELS 1\n", 1)
        files[out / "hls_turns.h"] = (hlsread.OWN / "hls_turns.h").read_text()
    if renamed:
        notes += tasks.notes + memory.problems()
    return Result(files, len(reader.files), notes, connect, hints)


def with_libraries(project: hlsread.Project, root: Path, includes: list[Path], libraries: list[Path],
                   folder: Path) -> tuple[hlsread.Project, list[Path]]:
    """Copies the design to a folder with the headers that it uses from libraries, each in a folder of its own."""
    root, folder = root.resolve(), folder.resolve()
    for file in root.rglob("*"):
        if file.suffix in hlsread.SOURCES and file.is_file():
            place = folder / file.relative_to(root)
            place.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, place)
    where: dict[Path, str] = {}
    for library in libraries:
        name = library.resolve().name
        while (folder / name).exists() or name in where.values():
            name = "library_" + name
        where[library.resolve()] = name
    done: set[Path] = set()
    todo = [f.resolve() for f in [*project.sources, *project.benches]]
    while todo:
        file = todo.pop()
        if file in done:
            continue
        done.add(file)
        for m in re.finditer(r'^[ \t]*#[ \t]*include[ \t]*[<"]([^>"]+)[>"]', file.read_text(errors="replace"), re.MULTILINE):
            for place in [file.parent, *includes, *where]:
                header = (place / m.group(1)).resolve()
                base = next((b for b in where if header.is_relative_to(b)), None)
                if not header.is_file() or (base is None and not header.is_relative_to(root)):
                    continue
                todo.append(header)
                if base is not None:
                    copy = folder / where[base] / header.relative_to(base)
                    copy.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(header, copy)
                break

    def moved(file: Path) -> Path:
        return folder / file.resolve().relative_to(root) if file.resolve().is_relative_to(root) else file
    return project._replace(sources=[moved(f) for f in project.sources], benches=[moved(f) for f in project.benches]), [
        *(moved(i) for i in includes), *(folder / n for n in where.values())]


def absolute(flags: list[str], folder: Path) -> list[str]:
    """Compiler options with the include folders that a project file names from its own place."""
    found: list[str] = []
    for flag in flags:
        path = flag if found and found[-1] == "-I" else flag[2:] if flag.startswith("-I") else ""
        found.append(flag[:-len(path)] + str((folder / path).resolve()) if path else flag)
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description="Convert HLS code to a vendor's dialect.")
    parser.add_argument("--target", choices=[*DIALECTS, "generic"], default="vitis")
    parser.add_argument("--flow", choices=["vitis_kernel", "vivado_ip"], default="vitis_kernel",
                        help="for vitis: vivado_ip shares one AXI master between all ports")
    parser.add_argument("--root", type=Path, help="the tree to convert; needed for generic code (default for "
                                                  "Vitis code: the directory of --config)")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--simple", action="store_true", help="for generic code and catapult or altera: "
                        "without Clang; ports, and Altera's kernels and pipes, are left to you")
    parser.add_argument("-I", dest="include", type=Path, action="append", default=[], help="the directory of "
                        "headers that the code includes")
    parser.add_argument("--library", type=Path, action="append", default=[], help="like -I, but the headers that "
                        "the design uses from there are converted too, into a folder beside the design")
    vitis = parser.add_argument_group("reading a design. Without --from, --root is a tree in the generic form")
    vitis.add_argument("--from", dest="source", choices=["generic", "vitis", "smarthls", "catapult", "altera"],
                       help="the form that the design is written in")
    vitis.add_argument("--config", type=Path, help="hls_config.cfg: files, top function, directives")
    vitis.add_argument("--tcl", type=Path, action="append", default=[],
                       help="a script with set_directive_* commands")
    vitis.add_argument("--top", action="append", default=[], help="top function")
    vitis.add_argument("-D", dest="define", action="append", default=[])
    vitis.add_argument("files", type=Path, nargs="*", help="sources, if there is no --config")
    args = parser.parse_args()
    if args.target != "vitis" and args.flow != "vitis_kernel":
        parser.error("--flow is for --target vitis")
    if args.source is None and (args.target == "generic" or args.config or args.tcl or args.top
                                or args.define or args.files):
        parser.error("--target generic, --config, --tcl, --top, -D and files need --from")
    if args.source is None and not args.root:
        parser.error("expected --from, or --root for a tree in the generic form")
    if args.source == "vitis" and not args.config and not args.files:
        parser.error("--from vitis needs --config or files")
    if args.source not in (None, "vitis") and (args.config or args.tcl or not args.files):
        parser.error(f"--from {args.source} needs files; --config and --tcl are for vitis")
    dialect = (None if args.target == "generic" else
               Vitis(args.flow == "vivado_ip") if args.target == "vitis" else DIALECTS[args.target]())
    try:
        if args.source is None:
            assert dialect is not None
            root = args.root
            if args.simple or not isinstance(dialect, (Altera, Catapult)):
                count = convert_tree(root, args.out, dialect)
                notes, ports, hints = len(dialect.notes), len(dialect.connect), len(dialect.hints)
            else:
                includes = [*args.include, Path(__file__).resolve().parent.parent / "third_party/ac_types/include"]
                count, notes, ports, hints = convert_own(root, args.out, dialect, includes)
        else:
            empty = hlsread.Project([], [], [], [], [], [])
            project = hlsread.read_config(args.config) if args.config else empty
            for file in args.files:  # a file with main() is the C test
                test = re.search(r"\bmain\s*\([^;{]*\)\s*\{|\bCCS_MAIN\b", hlsaxi.blank(file.read_text()))
                (project.benches if test else project.sources).append(file)
            project.tops.extend(args.top)
            project.flags.extend(f"-D{d}" for d in args.define)
            for script in args.tcl:
                project.directives.extend(hlsread.read_tcl(script))
            root = args.root or (args.config.parent if args.config else args.files[0].parent)
            files = [f.resolve() for f in [*project.sources, *project.benches]]
            if args.config:
                project = project._replace(flags=absolute(project.flags, args.config.parent))
                if not args.root and not all(f.is_relative_to(root.resolve()) for f in files):  # syn.file=../design.cpp
                    root = Path(os.path.commonpath([f.parent for f in files]))
            types = Path(__file__).resolve().parent.parent / "third_party"
            includes = [*args.include, types / "ap_types/include", types / "ac_types/include"]
            with tempfile.TemporaryDirectory() as folder:
                start = root
                if args.library:
                    project, includes = with_libraries(project, root, includes, args.library, Path(folder))
                    start = Path(folder)
                try:
                    count, notes, ports, hints = convert_design(args.source, project, start, args.out, dialect, includes, data_root=root)
                except (ConvertError, hlsread.ReadError) as error:
                    raise type(error)(str(error).replace(f"{Path(folder).resolve()}/", "")) from None
    except (ConvertError, hlsread.ReadError) as error:
        print(f"hlsbridge: {error}", file=sys.stderr)
        return 1
    print(f"hlsbridge: {count} files -> {args.out}")
    if notes:
        print(f"hlsbridge: {notes} points to finish by hand in {args.out / NOTES_FILE}")
    if ports:
        print(f"hlsbridge: {ports} differences for the design around it, listed in {args.out / NOTES_FILE}")
    if hints:
        print(f"hlsbridge: {hints} settings for speed or area left out, listed in {args.out / NOTES_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
