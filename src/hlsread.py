#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Read Vitis or Vivado HLS code into the generic dialect of docs/pragmas.md, for hlsbridge.py.

Clang finds the loops, functions and variables that the pragmas are about, so the code's style does not
matter. Needs clang's Python bindings (python3-clang) and libclang."""
from __future__ import annotations

import ctypes
import functools
import json
import re
import shlex
import tempfile
import threading
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, NamedTuple

OWN = Path(__file__).resolve().parent / "include"  # the headers that go with converted code
TYPES_HEADER = "hls_types.h"
KERNEL_HEADER = "hls_kernel.h"
WITH_TASKS = ("hls_task.h", "hls_np_channel.h", "hls_streamofblocks.h", "hls_burst_maxi.h", "hls_top.h",
              "hls_directio.h")
# Headers that TYPES_HEADER replaces. Others of the vendor are not converted, except its IP cores.
HEADERS = ("ap_int.h", "ap_fixed.h", "ap_axi_sdata.h", "hls_stream.h", "hls_math.h",
           "hls_vector.h", *WITH_TASKS)
IP_HEADERS = {"hls_fir.h": "hls_ip_fir.h", "hls_fft.h": "hls_ip_fft.h", "hls_dsp_builtins.h": "hls_ip_dsp.h",
              "ap_float.h": "hls_ip_float.h"}
# Copied beside the output; never part of a design, also if it was converted before.
TASK_HEADERS = ("hls_tasks.h", "hls_tasks_amd.h")
OWN_HEADERS = {"hls_sycl.h", "hls_turns.h", "hls_ip.h", *TASK_HEADERS, *IP_HEADERS.values()}
# Calls of IP cores that read one stream and write another.
IP_CALLS = re.compile(r"\bhls\s*::\s*fft\s*(?:<[^;(){}]*>)?\s*\(|\b(\w+)\s*\.\s*run\s*\(")
SUFFIXES = {".h", ".hpp", ".hh", ".cpp", ".cc", ".cxx", ".c"}

HLS_PRAGMA = re.compile(rb"^[ \t]*#[ \t]*pragma[ \t]+HLS[ \t]+((?:[^\n\\]|\\\n|\\[^\n])*)\n?",
                        re.MULTILINE | re.IGNORECASE)
INCLUDE = re.compile(rb'^[ \t]*#[ \t]*include[ \t]*[<"]([^>"]+)[>"][^\n]*\n', re.MULTILINE)
LEXEME = re.compile(rb'//[^\n]*|/\*.*?\*/|"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'|[A-Za-z_]\w*|'
                    rb"\d[\w.]*|::|->|<<=?|>>=?|\s+|.", re.DOTALL)
WORD = re.compile(r"[A-Za-z_][\w.]*|\d[\w.]*|\S")

# What an argument is when it has no key.
FLAGS = {
    "array_partition": {"complete": "type", "block": "type", "cyclic": "type"},
    "array_reshape": {"complete": "type", "block": "type", "cyclic": "type"},
    "dependence": {"inter": "type", "intra": "type", "false": "dependent", "true": "dependent",
                   "raw": "direction", "war": "direction", "waw": "direction"},
    "interface": {m: "mode" for m in (
        "m_axi", "s_axilite", "axis", "ap_fifo", "ap_memory", "bram", "ap_none", "ap_vld", "ap_ovld",
        "ap_ack", "ap_hs", "ap_stable", "ap_ctrl_none", "ap_ctrl_hs", "ap_ctrl_chain")},
}
SWITCHES = {"off", "rewind", "register", "autorestart", "skip_exit_check", "recursive", "region",
            "enable_flush", "force", "disable_start_propagation"}
# Only the first key of a directive in a project file that may be given without its name.
MAIN_ARGUMENT = {"interface": "port", "array_partition": "variable", "array_reshape": "variable",
                 "dependence": "variable", "stream": "variable", "aggregate": "variable",
                 "bind_storage": "variable"}
WIRES = {"ap_none", "ap_vld", "ap_ovld", "ap_ack", "ap_hs", "ap_stable"}
OLD_NAMES = {"data_pack": "aggregate", "resource": "bind_storage"}
SOURCES = {".h", ".hpp", ".hh", ".c", ".cc", ".cpp", ".cxx"}
OWN_CHANNEL = re.compile(rb"template\s*<\s*(?:class|typename)\s+(\w+)\s*>\s*using\s+channel\s*=\s*hls::stream\s*<\s*\1\s*>\s*;")
SYNTHESIS = re.compile(r"-D(__SYNTHESIS__|__VITIS_HLS__|__VIVADO_HLS__|__AUTOPILOT__|AESL_SYN)\b")
ASKS_FOR_HEADER = re.compile(rb"__has_include\s*\(\s*<(?:%s)>\s*\)" % b"|".join(h.encode() for h in HEADERS))
# Hints about speed or area, kept as "#pragma hlsbridge vitis" for the way back to Vitis.
HINTS = {"latency", "loop_flatten", "loop_merge", "allocation", "bind_op", "expression_balance",
         "function_instantiate", "occurrence", "performance", "stable", "reset", "cache", "alias",
         "array_stencil", "array_map", "license", "disaggregate", "protocol", "shared", "if", "top"}


def call_arguments(code: str, at: int) -> list[str]:
    """The arguments of a call; at is behind its opening bracket."""
    depth, start, found = 1, at, []
    for i in range(at, len(code)):
        depth += (code[i] in "([{") - (code[i] in ")]}")
        if depth == 0 or (depth == 1 and code[i] == ","):
            found.append(code[start:i].strip())
            start = i + 1
        if depth == 0:
            break
    return found


class ReadError(ValueError):
    """Code or a pragma that cannot be read."""


class NotZero(ReadError):
    """A static variable whose first value the kernel itself has to set."""


class Pragma(NamedTuple):
    name: str
    keys: dict[str, str]
    text: str  # as written


class Directive(NamedTuple):
    """A pragma from a project file."""
    function: str
    label: str  # of a loop; empty for the function
    pragma: Pragma


class Scope(NamedTuple):
    """A function's or a loop's body."""
    kind: str  # function, loop or do
    name: str
    start: int  # of the statement, with its label
    body: tuple[int, int]
    braces: bool
    cursor: Any
    pragmas: int  # where its pragmas can start; before the body if that has no braces


class Port(NamedTuple):
    """An argument of a top function, or a stream inside it."""
    name: str
    kind: str  # stream, memory, reference, value or unknown
    type: str  # of a stream's or memory's element
    size: str  # elements in memory; capacity of a stream
    direction: str  # of a stream: in, out or unknown
    declared: str  # in the generic form
    many: int = 0  # streams, if it is an array of them
    peek: bool = False  # a stream that the code asks whether it is empty
    host: str = ""  # what the C test passes, if that is not the name


class View(NamedTuple):
    """An argument that is a struct with streams. The kernel has a struct with the same members."""
    name: str
    members: list[tuple[str, Port]]


class Setup(NamedTuple):
    """Constants that a dataflow function computes for its calls."""
    names: list[str]
    text: str


class Top(NamedTuple):
    """A top function, for the tools where ports and dataflow are part of the program."""
    name: str
    linkage: str
    returns: str
    ports: list[Port]
    streams: list[Port]  # its own
    calls: list[str]  # that run side by side; none if it is one process
    setup: list[Setup]
    local: list[Setup]  # memory that calls share
    checks: list[str]  # assertions about the arguments
    problem: str  # why it cannot be split; or empty
    arguments: list[tuple[str, str]]  # names, and as declared
    views: list[View]
    space: str = ""  # the namespace around it


def parse_pragma(text: str) -> Pragma:
    """``PIPELINE II = 2 rewind`` -> pipeline, {ii: 2, rewind: ''}. Values may be expressions."""
    text = re.sub(r"\\\n", " ", text)
    text = re.sub(r"//.*|/\*.*?\*/", "", text).strip()
    name, _, rest = text.partition(" ")
    name = OLD_NAMES.get(name.lower(), name.lower())
    if name in HINTS:
        return Pragma(name, {}, text)
    items: list[tuple[str, str]] = []
    depth = 0
    operand = False  # the last word ends an operand, so another operand starts a new argument
    words = WORD.findall(rest)
    i = 0
    while i < len(words):
        word = words[i]
        starts = re.match(r"\w", word) is not None or word == "("
        if depth == 0 and starts and (operand or not items) and not (
                word == "(" and items and operand):
            if i + 1 < len(words) and words[i + 1] == "=":
                items.append((word.lower(), ""))
                i, operand = i + 2, False
                continue
            items.append(("", ""))
        if not items:
            raise ReadError(f"cannot read '#pragma HLS {text}'")
        items[-1] = (items[-1][0], items[-1][1] + word)
        depth += (word in "([") - (word in ")]")
        operand = re.match(r"\w", word) is not None or word in ")]"
        i += 1
    keys: dict[str, str] = {}
    for key, value in items:
        if not key:
            known = FLAGS.get(name, {}).get(value.lower())
            if known:
                key, value = known, value.lower()
            elif value.lower() in SWITCHES:
                key, value = value.lower(), ""
            else:
                raise ReadError(f"unknown argument '{value}' in '#pragma HLS {text}'")
        key = {"class": "type", "factor": "factor"}.get(key, key) if name == "dependence" else key
        if key in keys:
            raise ReadError(f"'{key}' is given twice in '#pragma HLS {text}'")
        keys[key] = value
    return Pragma(name, keys, text)


def parse_directive(name: str, words: list[str], options: str) -> Directive:
    """Words of a project file: ``options`` is '-' for Tcl's ``-key value``, '=' for ``key=value``."""
    name = OLD_NAMES.get(name, name)
    keys: dict[str, str] = {}
    rest: list[str] = []
    i = 0
    while i < len(words):
        word = words[i]
        if options == "-" and word.startswith("-"):
            key = word[1:].lower()
            if key in SWITCHES or i + 1 == len(words) or words[i + 1].startswith("-"):
                keys[key] = ""
            else:
                i += 1
                keys[key] = words[i]
        elif options == "=" and "=" in word:
            key, _, value = word.partition("=")
            keys[key.lower()] = value
        elif rest and word.lower() in SWITCHES:
            keys[word.lower()] = ""
        elif rest and word.lower() in FLAGS.get(name, {}):
            keys[FLAGS[name][word.lower()]] = word.lower()
        else:
            rest.append(word)
        i += 1
    if not rest:
        raise ReadError(f"directive '{name}' names no function")
    if len(rest) == 2 and name in MAIN_ARGUMENT:
        keys[MAIN_ARGUMENT[name]] = rest[1]
    elif len(rest) > 1 and name not in HINTS:
        raise ReadError(f"unknown argument '{rest[1]}' of directive '{name}'")
    function, _, label = rest[0].partition("/")
    more = rest[1:] if name in HINTS else []
    text = " ".join([name, *more, *(f"{k}={v}" if v else k for k, v in keys.items())])  # as a pragma
    return Directive(function, label, Pragma(name, {} if name in HINTS else keys, text))


class Project(NamedTuple):
    sources: list[Path]
    benches: list[Path]
    data: list[Path]
    tops: list[str]
    flags: list[str]
    directives: list[Directive]
    boxes: tuple[str, ...] = ()  # notes on Verilog blocks
    kernel: bool = False  # for the Vitis flow, where every argument is in a register or in memory


def read_config(path: Path) -> Project:
    """A Vitis HLS project: hls_config.cfg."""
    p = Project([], [], [], [], [], [])
    models = []  # of Verilog blocks
    for line in path.read_text().split("\n"):
        key, eq, value = (x.strip() for x in line.partition("="))
        if not eq or key.startswith("#"):
            continue
        if key == "syn.file":
            p.sources.append(path.parent / value)
        elif key == "tb.file":
            file = path.parent / value
            (p.benches if file.suffix in SUFFIXES else p.data).append(file)
        elif key == "syn.blackbox.file":
            models.append(path.parent / value)
        elif key == "flow_target":
            p = p._replace(kernel=value == "vitis")
        elif key == "syn.top":
            p.tops.append(value)
        elif key in ("syn.cflags", "tb.cflags"):
            p.flags.extend(f for f in shlex.split(value) if f not in p.flags)
        elif key.startswith("syn.directive."):
            p.directives.append(parse_directive(key[len("syn.directive."):], shlex.split(value), "="))
    boxes = []
    for file in models:
        box = json.loads(file.read_text())
        p.sources.extend(file.parent / c["c_file"] for c in box.get("c_files", []))
        verilog = box.get("rtl_files", [])
        p.data.extend(f for f in (file, *(file.parent / v for v in verilog)) if f.exists())
        boxes.append(f"'{box.get('c_function_name')}' is made from its C model; the original has {', '.join(verilog)}")
    return p._replace(boxes=tuple(boxes))


def read_tcl(path: Path) -> list[Directive]:
    """The set_directive_* commands of a Tcl script. Others, and variables, are not looked at."""
    found = []
    for line in re.sub(r"\\\n", " ", path.read_text()).split("\n"):
        words = shlex.split(line.replace("{", '"').replace("}", '"'), comments=True)
        if words and words[0].startswith("set_directive_"):
            if any("$" in w for w in words):
                raise ReadError(f"{path}: '{line.strip()}' uses a variable")
            found.append(parse_directive(words[0][len("set_directive_"):], words[1:], "-"))
    return found


class Source:
    """One file: collects edits by byte offset."""

    def __init__(self, path: Path, name: str, text: bytes, lines: list[int] | None = None) -> None:
        self.path, self.name, self.text = path, name, text
        self.lines = lines or []
        self.edits: list[tuple[int, int, bytes]] = []

    def line(self, at: int) -> int:
        line = self.text.count(b"\n", 0, at)
        return self.lines[line] if line < len(self.lines) else line + 1

    def line_start(self, at: int) -> int:
        return self.text.rfind(b"\n", 0, at) + 1

    def replace(self, start: int, end: int, new: str) -> None:
        self.edits.append((start, end, new.encode()))

    def insert(self, at: int, new: str) -> None:
        self.replace(at, at, new)

    def insert_line_before(self, at: int, line: str) -> None:
        """Puts a line above the code at this offset."""
        start = self.line_start(at)
        if self.text[start:at].strip():
            self.insert(at, "\n" + line + "\n")
        else:
            self.insert(start, line + "\n")

    def result(self) -> str:
        out, at = [], 0
        for start, end, new in sorted(self.edits, key=lambda e: e[:2]):
            if start < at:
                raise ReadError(f"{self.name}:{self.line(start)}: changes overlap")
            out += [self.text[at:start], new]
            at = end
        return b"".join([*out, self.text[at:]]).decode("utf-8", "surrogateescape")


def own_names(text: bytes) -> bytes:
    """Clears what would clash with TYPES_HEADER, without moving any other text: a design's own
    ``channel`` for hls::stream, and questions whether the vendor's headers are there."""
    def same_length(new: bytes, old: bytes) -> bytes:
        return new + b" " * (len(old) - len(new) - old.count(b"\n")) + b"\n" * old.count(b"\n")

    text = OWN_CHANNEL.sub(lambda m: same_length(b"using ::channel;", m.group()), text)
    return ASKS_FOR_HEADER.sub(lambda m: same_length(b"1", m.group()), text)


def channels(declared: str) -> str:
    """An argument's text with channel<T> for hls::stream<T, DEPTH>."""
    found = re.match(r"(?:hls::)?stream\s*<", declared)
    if not found:
        return declared
    depth, comma = 1, 0
    for at in range(found.end(), len(declared)):
        depth += (declared[at] in "<(") - (declared[at] in ">)")
        if declared[at] == "," and depth == 1:
            comma = comma or at
        if depth == 0:
            return "channel<" + declared[found.end():comma or at] + declared[at:]
    return declared


def one_line(text: str) -> str:
    """Code without comments and line breaks."""
    return " ".join(re.sub(r"/\*.*?\*/|//[^\n]*", " ", text, flags=re.DOTALL).split())


@functools.cache
def resolved(name: str) -> Path:
    return Path(name).resolve()


def load_clang() -> Any:
    try:
        from clang import cindex  # type: ignore[import-not-found,unused-ignore]
    except ImportError:
        raise ReadError("reading vendor code needs clang's Python bindings "
                        "(python3-clang)") from None
    # The newest libclang: an old one cannot read a newer compiler's standard library.
    libraries = {int(m.group(1)): str(f) for f in Path("/usr/lib").glob("llvm-*/lib/libclang*.so.1")
                 if (m := re.search(r"llvm-(\d+)/lib/libclang(-\d+)?\.so\.1$", str(f)))}
    if libraries and not cindex.Config.loaded:
        cindex.Config.set_library_file(libraries[max(libraries)])
    return cindex


class Reader:
    def __init__(self, root: Path, flags: list[str], includes: list[Path], tops: list[str],
                 directives: list[Directive], prepared: dict[Path, tuple[str, list[int]]] | None = None) -> None:
        self.clang = cindex = load_clang()
        self.root, self.tops, self.directives = root.resolve(), tops, directives
        self.includes = includes
        self.flags = flags
        self.notes: list[str] = []
        self.ports: list[str] = []  # what differs where the block is connected
        self.globals: dict[str, tuple[set[str], str, set[str]]] = {}  # declarations, use, functions
        self.hints: list[str] = []  # what Vitis does by itself; it only affects speed
        self.macros: dict[str, str] = {m.group(1): m.group(2) or "1" for f in flags
                                       if (m := re.fullmatch(r"-D(\w+)(?:=(.*))?", f))}
        self.files: dict[Path, str] = {}
        # The design's files that are not read as they are on disk, and the original line of each line.
        self.changed = {f: t.encode(errors="surrogateescape") for f, (t, _) in (prepared or {}).items()}
        self.lines = {f: lines for f, (_, lines) in (prepared or {}).items()}
        self.searched = False
        self.lock = threading.Lock()
        self.trees: dict[Path, Future[Any]] = {}
        self.used_directives: set[int] = set()
        self.found_tops: set[str] = set()
        self.source = Source(root, "", b"")
        self.capacities: set[tuple[str, int]] = set()  # template parameters that got a value
        self.using_hls = False  # "using namespace hls" in the files being read
        self.loop_functions: set[str] = set()  # functions with loops that no pragma unrolls
        self.functions: dict[str, Any] = {}  # by name
        self.classes: dict[str, list[Any]] = {}  # by name, with their special versions
        self.statics: dict[str, str] = {}  # declarations of static variables, and what a kernel has instead
        self.bodies: dict[str, str] = {}  # their text without comments
        self.statements: dict[str, list[tuple[Any, str]]] = {}  # of top functions
        self.parameters: dict[str, list[str]] = {}  # of top functions, as written
        self.dataflow: set[str] = set()
        self.endless: set[str] = set()  # functions that run other ones all the time (hlstasks.py)
        self.member_depths: list[tuple[str, str]] = []  # of streams in classes: place and depth
        self.sizes: dict[tuple[str, str], str] = {}  # of streams and memory ports, by function
        kinds = cindex.CursorKind
        self.LOOPS = {kinds.FOR_STMT: "loop", kinds.WHILE_STMT: "loop", kinds.DO_STMT: "do",
                      kinds.CXX_FOR_RANGE_STMT: "loop"}
        self.FUNCTIONS = {kinds.FUNCTION_DECL, kinds.CXX_METHOD, kinds.FUNCTION_TEMPLATE,
                          kinds.CONSTRUCTOR}

    def note(self, at: int, text: str) -> None:
        self.notes.append(f"{self.source.name}:{self.source.line(at)}: {text}")

    # Parsing

    def bytes_of(self, path: Path) -> bytes:
        path = path.resolve()
        return self.changed[path] if path in self.changed else path.read_bytes()

    def find_own_names(self) -> None:
        if not self.searched:
            self.searched = True
            for file in self.root.rglob("*"):
                if file.suffix in SOURCES and file.is_file() and (
                        new := own_names(old := self.bytes_of(file))) != old:
                    self.changed[file] = new

    def parse(self, path: Path, fixed: tuple[Path, ...] = ()) -> Any:
        """Clang's tree. The vendor's headers are replaced by TYPES_HEADER, so none are needed."""
        with tempfile.TemporaryDirectory() as stand_ins:
            for header in HEADERS:
                if header not in ("ap_int.h", "ap_fixed.h"):
                    Path(stand_ins, header).write_text(
                        f'#pragma once\n#include "{TYPES_HEADER}"\nnamespace hls {{\n'
                        "template <class T, int DEPTH = 0>\nstruct stream : stream<T, 0> {\n"
                        "    stream() {}\n    explicit stream(const char*) {}\n};\n"
                        "template <class T>\nstruct stream<T, 0> : channel<T> {\n"
                        "    stream() {}\n    explicit stream(const char*) {}\n};\n}\n"
                        if header == "hls_stream.h" else f'#include "{TYPES_HEADER}"\n' if header not in WITH_TASKS else
                        '#include <hls_stream.h>\n#define HLS_STREAM hls::stream\n#include "hls_tasks_amd.h"\n')
            for header, own in IP_HEADERS.items():
                Path(stand_ins, header).write_text(f'#include <hls_stream.h>\n#include "{own}"\n')
            # AMD's open number types refuse to be read with these, so they come first.
            flags = [f for f in self.flags if not SYNTHESIS.match(f)]
            if len(flags) < len(self.flags):
                first = Path(stand_ins, "hls_first.h")
                first.write_text("#include <ap_int.h>\n#include <ap_fixed.h>\n" + "".join(
                    f"#define {f[2:].replace('=', ' ', 1) if '=' in f else f[2:] + ' 1'}\n"
                    for f in self.flags if f not in flags))
                flags += ["-include", str(first)]
            args = ["-x", "c++", "-std=c++14", "-Wno-everything", f"-I{stand_ins}",
                    f"-I{OWN}", "-DHLS_TYPES_STAND_IN",
                    "-D__AP_INT_SPECIAL_H__", "-D__AP_FIXED_SPECIAL_H__",
                    *(f"-I{i}" for i in self.includes), *flags]
            self.find_own_names()
            tree = self.clang.Index.create().parse(
                str(path), args=args, unsaved_files=[(str(f), t.decode(errors="surrogateescape")) for f, t in self.changed.items()],
                options=self.clang.TranslationUnit.PARSE_DETAILED_PROCESSING_RECORD)
        errors = [d for d in tree.diagnostics if d.severity >= self.clang.Diagnostic.Error]
        if errors:
            e = errors[0]
            lost = Path(str(e.location.file)).resolve()
            if re.fullmatch(r"unknown type name 'u?int(?:8|16|32|64)_t'", e.spelling) and lost.is_relative_to(
                    self.root) and lost not in fixed:  # older compilers' headers bring it along
                with self.lock:  # another file's thread may have done it
                    if not self.bytes_of(lost).startswith(b"#include <cstdint>\n"):
                        text = self.bytes_of(lost)
                        self.lines[lost] = [1, *(self.lines.get(lost) or range(1, text.count(b"\n") + 2))]
                        self.changed[lost] = b"#include <cstdint>\n" + text
                return self.parse(path, (*fixed, lost))
            file, line = Path(str(e.location.file)), e.location.line
            lines = self.lines.get(file.resolve(), [])
            raise ReadError(f"{file}:{lines[line - 1] if 0 < line <= len(lines) else line}: {e.spelling}")
        return tree

    def parse_all(self, paths: list[Path]) -> None:
        """Reads ahead, four files at a time: most of the work is Clang's. Errors wait for read()."""
        if len(paths) > 1:
            self.find_own_names()
            with ThreadPoolExecutor(4) as pool:
                for path, tree in [(p.resolve(), pool.submit(self.parse, p.resolve())) for p in paths]:
                    self.trees[path] = tree

    def skipped(self, tree: Any, path: Path) -> list[tuple[int, int]]:
        """Bytes that the preprocessor leaves out."""
        class Ranges(ctypes.Structure):
            _fields_ = [("count", ctypes.c_uint),
                        ("ranges", ctypes.POINTER(self.clang.SourceRange))]
        library = self.clang.conf.lib
        library.clang_getSkippedRanges.restype = ctypes.POINTER(Ranges)
        library.clang_getSkippedRanges.argtypes = [self.clang.TranslationUnit, self.clang.File]
        found = library.clang_getSkippedRanges(tree, tree.get_file(str(path))).contents
        return [(r.start.offset, r.end.offset)
                for r in (found.ranges[i] for i in range(found.count))]

    def read(self, path: Path) -> None:
        """Converts a source file and those of the project's headers that it includes."""
        path = path.resolve()
        if path in self.files:
            return
        tree = self.trees.pop(path).result() if path in self.trees else self.parse(path)
        files = self.own_files(tree, path)
        self.using_hls = any(re.search(rb"using\s+namespace\s+hls\s*;", self.bytes_of(f))
                             for f in files)
        self.learn(tree, files)
        top_level: dict[str, list[Any]] = {}  # clang's top-level cursors by file
        for cursor in tree.cursor.get_children():
            if cursor.location.file is not None:
                top_level.setdefault(cursor.location.file.name, []).append(cursor)
        for file in files:
            if file not in self.files:
                self.read_file(tree, file, [c for name, found in top_level.items()
                                            if resolved(name) == file for c in found])

    def own_files(self, tree: Any, path: Path) -> list[Path]:
        """A source file and the design's headers that it includes."""
        included = {Path(str(i.include)).resolve() for i in tree.get_includes()}
        return [f for f in [path, *sorted(included)] if f.is_relative_to(self.root)
                and f.name not in OWN_HEADERS]

    def walk_own(self, tree: Any) -> Iterator[Any]:
        """Everything that the design's own files declare."""
        for c in tree.cursor.get_children():
            if c.location.file is not None and (f := resolved(c.location.file.name)).is_relative_to(
                    self.root) and f.name not in OWN_HEADERS:
                yield c
                yield from self.walk(c)

    def learn(self, tree: Any, files: list[Path]) -> None:
        """Macros and constants, for value()."""
        for c in tree.cursor.get_children():
            if c.kind == self.clang.CursorKind.MACRO_DEFINITION and c.location.file is not None and resolved(
                    c.location.file.name) in files:
                name, *value = [t.spelling for t in c.get_tokens()]
                self.macros[name] = " ".join(value)
            elif c.kind == self.clang.CursorKind.VAR_DECL and self.constant(c.type) and not self.elements(
                    c.type) and c.location.file is not None and resolved(c.location.file.name) in files:
                name, equals, first = self.text_of(c).partition("=")
                if equals:
                    self.macros.setdefault(c.spelling, first.strip())

    def value(self, text: str) -> int | None:
        """A constant expression of numbers and macros."""
        for _ in range(20):
            new = re.sub(r"\b[A-Za-z_]\w*\b",
                         lambda m: f"({self.macros[m.group()]})" if self.macros.get(m.group()) else m.group(),
                         text)
            if new == text:
                break
            text = new
        text = re.sub(r"\b(\d+)[uUlL]+\b", r"\1", text)
        if not re.fullmatch(r"[\d\s()+\-*/%<>=!&|]+", text) or "**" in text:
            return None
        text = re.sub(r"!(?!=)", " not ", text.replace("&&", " and ").replace("||", " or "))
        try:
            return int(eval(text.replace("/", "//").strip(), {"__builtins__": {}}))  # noqa: S307
        except (SyntaxError, ArithmeticError, TypeError, ValueError):
            return None

    def walk(self, cursor: Any) -> Iterator[Any]:
        for child in cursor.get_children():
            yield child
            yield from self.walk(child)

    def read_file(self, tree: Any, path: Path, top_level: list[Any]) -> None:
        name = str(path.relative_to(self.root))
        text = self.bytes_of(path)
        if b"\r" in text:
            raise ReadError(f"{name}: has Windows line ends; convert them first")
        self.source = Source(path, name, text, self.lines.get(path))
        skipped = self.skipped(tree, path)

        def active(at: int) -> bool:
            return not any(a <= at < b for a, b in skipped)

        names: dict[str, bool] = {}

        def here(cursor: Any) -> bool:
            file = cursor.location.file
            if file is None:
                return False
            if file.name not in names:
                names[file.name] = resolved(file.name) == path
            return names[file.name]

        cursors = [c for t in top_level for c in (t, *self.walk(t)) if here(c)]
        scopes = [s for c in cursors if (s := self.scope(c)) is not None]
        for c in cursors:
            if c.kind in (self.clang.CursorKind.CLASS_TEMPLATE, self.clang.CursorKind.CLASS_TEMPLATE_PARTIAL_SPECIALIZATION,
                          self.clang.CursorKind.STRUCT_DECL, self.clang.CursorKind.CLASS_DECL) and c.is_definition():
                self.classes.setdefault(c.spelling, []).append(c)
        self.remember(scopes, text)
        before: dict[int, list[str]] = {}  # pragmas for above each scope, by its index
        after: dict[int, list[str]] = {}  # for after its brace
        self.streams(active, scopes)
        self.headers(active)
        comments = [(m.start(), m.end()) for m in LEXEME.finditer(text)
                    if m.group().startswith((b"//", b"/*"))]
        for match in HLS_PRAGMA.finditer(text):
            at = match.start()
            if any(a <= at < b for a, b in comments):
                continue
            # Pragmas that need no look at the code are converted in variants that are left out too.
            if not active(at) and not re.match(rb"(?i)(interface|dataflow)\b", match.group(1)):
                raise ReadError(f"{name}:{self.source.line(at)}: this pragma is in code that is left "
                                "out; pass the -D that selects it, or remove it")
            inside = [i for i, s in enumerate(scopes) if s.pragmas <= at < s.body[1]]
            if not inside:
                raise ReadError(f"{name}:{self.source.line(at)}: pragma outside a function")
            index = max(inside, key=lambda i: scopes[i].body[0])
            try:
                pragma = parse_pragma(match.group(1).decode())
                line = self.apply(pragma, at, scopes, index, before, after, match.end())
            except ReadError as error:
                raise ReadError(f"{name}:{self.source.line(at)}: {error}") from None
            self.source.replace(at, match.end(), line + "\n" if line else "")
        for number, directive in enumerate(self.directives):
            for index, s in enumerate(scopes):
                if self.matches(directive, s, scopes):
                    self.used_directives.add(number)
                    port = directive.pragma.keys.get("port", "return")
                    if directive.pragma.name == "interface" and port != "return" and port not in {
                            c.spelling for c in self.functions[s.name].get_arguments()}:
                        # As a directive, Vitis ignores it; as a pragma, it is an error.
                        self.hints.append(f"project file: '{directive.pragma.text}' names no argument")
                        continue
                    pragma = directive.pragma
                    if pragma.name == "interface" and "register" in pragma.keys and "mode" not in pragma.keys:
                        # Without a mode, Vitis reads the pragma as another setting than the directive.
                        if port != "return" and self.only_read(self.functions[s.name], port, set()):
                            pragma = pragma._replace(text=f"interface ap_none register port={port}")
                        else:
                            self.ports.append(f"project file: '{pragma.text}' has no effect as a pragma")
                    line = self.apply(pragma, s.body[0], scopes, index, before, after, None)
                    if line:
                        after.setdefault(index, []).append(line)
        self.reads(cursors)
        self.returns(cursors)
        self.aliases(cursors)
        self.loop_functions |= {f.name for f in scopes if f.kind == "function" and any(
            s.kind != "function" and f.body[0] < s.start < f.body[1]
            and not any("hls_unroll" in x for x in before.get(i, [])) for i, s in enumerate(scopes))}
        self.unroll_inside(scopes, before)
        for index, s in enumerate(scopes):
            if s.kind == "function" and s.name in self.tops:
                self.found_tops.add(s.name)
                before.setdefault(index, []).insert(0, "#pragma hls_design top")
        for index, s in enumerate(scopes):
            if index in before or index in after:
                self.lay_out(s, before.get(index, []), after.get(index, []))
        result = self.source.result()
        if path.suffix.startswith(".h") and not re.search(r"^\s*#\s*(pragma once|ifndef)", result,
                                                          re.MULTILINE):
            result = "#pragma once\n" + result  # the kernels' file includes every source
        self.files[path] = result

    def scope(self, c: Any) -> Scope | None:
        compound = self.clang.CursorKind.COMPOUND_STMT
        if c.kind in self.FUNCTIONS and c.is_definition():
            bodies = [x for x in c.get_children() if x.kind == compound]
            if not bodies:
                return None
            body = bodies[-1].extent
            start = c.extent.start.offset
            linkage = re.search(rb'extern\s+"C"\s*$', self.source.text[:start])
            return Scope("function", c.spelling.partition("<")[0], linkage.start() if linkage else start,
                         (body.start.offset, body.end.offset), True, c, body.start.offset)
        if c.kind not in self.LOOPS:
            return None
        children = list(c.get_children())
        kind = self.LOOPS[c.kind]
        body = children[0 if kind == "do" else -1]
        start, end = body.extent.start.offset, body.extent.end.offset
        braces = body.kind == compound
        text = self.source.text
        if not braces and not text[start:end].rstrip().endswith((b";", b"}")):
            end = text.index(b";", end) + 1
        label = re.search(rb"([A-Za-z_]\w*)\s*:\s*$", text[:c.extent.start.offset])
        first = c.extent.start.offset
        name = ""
        if label and label.group(1) not in (b"default", b"public", b"private", b"protected") and (
                re.search(rb"[;{}\n]\s*$", text[:label.start()])):
            name, first = label.group(1).decode(), label.start()
        header = max([x.extent.end.offset for x in children if x is not body], default=0)
        close = text.find(b")", header, start) + 1 if kind == "loop" and not braces and header else 0
        return Scope(kind, name, first, (start, end), braces, c, close or start)

    def matches(self, d: Directive, s: Scope, scopes: list[Scope]) -> bool:
        if not d.label:
            return s.kind == "function" and s.name == d.function
        return s.kind != "function" and s.name == d.label and any(
            f.kind == "function" and f.name == d.function and f.body[0] < s.start < f.body[1]
            for f in scopes)

    # Layout: the writers want pragmas above a loop, its label on a line of its own, and braces

    def lay_out(self, s: Scope, before: list[str], after: list[str]) -> None:
        src = self.source
        for line in before:
            src.insert_line_before(s.start, line)
        if s.kind == "function":
            self.open(s, after)
            return
        first = s.cursor.extent.start.offset
        if s.kind == "do":
            self.do_to_for(s, first)
        if s.name:
            newline = b"\n" in src.text[s.start + len(s.name):first]
            if not newline or not src.text[:first][s.start + len(s.name):].startswith(b":"):
                src.replace(s.start + len(s.name), first, ":\n")
        keyword = re.compile(rb"(for|while)\s*").match(src.text, first)
        if keyword is not None and not keyword.group().endswith(b" "):
            src.replace(first, keyword.end(), keyword.group(1).decode() + " ")
        self.open(s, after)

    def do_to_for(self, s: Scope, first: int) -> None:
        """The writers know no do loops. ``continue`` still reaches the condition this way."""
        src = self.source
        condition = list(s.cursor.get_children())[1].extent
        a, b = condition.start.offset, condition.end.offset
        end = src.text.index(b";", src.text.index(b")", b)) + 1
        text = src.text[a:b].decode()
        for x, y, new in sorted((e for e in src.edits if a <= e[0] and e[1] <= b), reverse=True):
            text = text[:x - a] + new.decode() + text[y - a:]
        src.edits = [e for e in src.edits if not (a <= e[0] and e[1] <= b)]
        src.replace(first, first + 2, f"for (bool hls_first = true; hls_first || ({text}); hls_first = false)")
        src.replace(s.body[1], end, "")

    def open(self, s: Scope, after: list[str]) -> None:
        src = self.source
        lines = "".join("\n" + line for line in after)
        if not s.braces:
            src.insert(s.body[0], "{" + lines + "\n")
            src.insert(s.body[1], "\n}")
            return
        rest = src.text[s.body[0] + 1:src.text.find(b"\n", s.body[0])]
        if rest.strip() and not rest.strip().startswith(b"//"):
            lines += "\n"
        if lines:
            src.insert(s.body[0] + 1, lines)

    def unroll_inside(self, scopes: list[Scope], before: dict[int, list[str]]) -> None:
        """Vitis unrolls every loop inside a pipelined one; other tools have to be told."""
        pipelined = [i for i, lines in before.items()
                     if any("hls_pipeline_init_interval" in line for line in lines)]
        for outer in pipelined:
            a, b = scopes[outer].body
            for i, s in enumerate(scopes):
                if i != outer and s.kind != "function" and a <= s.start < b:
                    if not any("hls_unroll" in x for x in before.get(i, [])):
                        before.setdefault(i, []).append("#pragma hls_unroll yes")
            called = {c.spelling for c in self.walk(scopes[outer].cursor)
                      if c.kind == self.clang.CursorKind.CALL_EXPR
                      and a <= c.extent.start.offset < b}
            for name in sorted(called & self.loop_functions):
                self.hints.append(f"{self.source.name}:{self.source.line(scopes[outer].start)}: Vitis unrolls "
                                  f"the loops of '{name}', which this pipeline calls")

    # Types

    def headers(self, active: Any) -> None:
        src = self.source
        depth = len(Path(src.name).parts) - 1
        new = f'#include "{"../" * depth}{TYPES_HEADER}"\n'
        for match in INCLUDE.finditer(src.text):
            name = match.group(1).decode()
            if (name in HEADERS or name in IP_HEADERS) and active(match.start()):
                core = f'#include "{"../" * depth}{IP_HEADERS[name]}"\n' if name in IP_HEADERS else ""
                src.replace(match.start(), match.end(), new + core)
                new = ""

    def capacity_parameter(self, at: int, name: str) -> None:
        """template <int DEPTH> void f(hls::stream<T, DEPTH>&): without the depth in the type no call
        tells DEPTH, so it gets a value of its own."""
        text = self.source.text
        for m in re.finditer(rb"\btemplate\s*<([^;{}()]*)>[^;{}]*?\(", text[:at]):
            close = next((i for i, _ in self.closed(text, m.end() - 1)), -1)
            if not re.fullmatch(r"[A-Za-z_]\w*", name) or not m.end() <= at < close:
                continue
            found = re.search(rb"\b(?:int|unsigned|size_t)\s+" + name.encode() + rb"\b(?!\s*=)", m.group(1))
            place = m.start(1) + found.end() if found else 0
            if found and (self.source.name, place) not in self.capacities:
                self.capacities.add((self.source.name, place))
                self.source.insert(place, " = 0")
                body = re.compile(rb"[^;{]*\{").match(text, close)
                end = next((b for _, b in self.closed(text, body.end() - 1, rb"[{}]")), 0) if body else 0
                inside = re.sub(rb"stream\s*<[^;]*?>\s*\w+", b"", text[body.end():end]) if body else b""
                if re.search(rb"\b" + name.encode() + rb"\b", inside):
                    self.note(at, f"'{name}' was the depth of the stream that is passed; the function also "
                                  "computes with it: give it in the calls")

    @staticmethod
    def closed(text: bytes, at: int, pair: bytes = rb"[()]") -> Iterator[tuple[int, int]]:
        """The bracket that closes the one at a position."""
        depth = 0
        for m in re.compile(pair).finditer(text, at):
            depth += 1 if m.group() in b"({" else -1
            if depth == 0:
                yield m.start(), m.end()
                return

    def streams(self, active: Any, scopes: list[Scope]) -> None:
        """hls::stream<T, DEPTH> -> channel<T>; a depth becomes a pragma, a name is dropped."""
        src = self.source
        lexemes = [m for m in LEXEME.finditer(src.text)
                   if not m.group().isspace() and not m.group().startswith((b"//", b"/*"))]
        words = [m.group() for m in lexemes]
        for i, word in enumerate(words):
            if word != b"stream" or words[i + 1:i + 2] != [b"<"] or not active(lexemes[i].start()):
                continue
            qualified = words[i - 2:i] == [b"hls", b"::"]
            if not qualified and (not self.using_hls or words[i - 1] in (b"::", b".", b"->")):
                continue
            start = lexemes[i - 2 if qualified else i].start()
            depth, comma, end = 0, None, None
            for j in range(i + 1, len(words)):
                depth += {b"<": 1, b"(": 1, b">": -1, b")": -1, b">>": -2}.get(words[j], 0)
                if words[j] == b"," and depth == 1:
                    comma = comma or j
                if depth <= 0:
                    end = j
                    break
            if end is None or (comma and words[end] == b">>"):
                raise ReadError(f"{src.name}:{src.line(start)}: cannot read this stream's type")
            src.replace(start, lexemes[i].end(), "channel")
            if words[end + 1] == b"&" and re.fullmatch(rb"\w+", words[end + 2]):
                src.replace(lexemes[end].end(), lexemes[end + 2].start(), "& ")
            capacity = ""
            if comma:
                capacity = src.text[lexemes[comma].end():lexemes[end].start()].decode()
                capacity = "".join(capacity.split())
                self.capacity_parameter(start, capacity)
                src.replace(lexemes[comma].start(), lexemes[end].start(), "")
            # A variable: name, dimensions, maybe ("a name for reports"), and the semicolon.
            stop = next((j for j in range(end, len(words)) if words[j] in (b";", b"{", b")")), end)
            if words[stop] == b")" and words[stop - 1].startswith(b'"'):
                stop += 1
            if capacity and words[stop] == b";":
                names = [words[j].decode() for j in range(end + 1, stop)
                         if j == end + 1 or words[j - 1] == b","]
                around = [s for s in scopes if s.kind == "function" and s.body[0] < start < s.body[1]]
                local = bool(around)
                if around:
                    self.sizes.update({(around[-1].name, name): capacity for name in names})
                if local and all(re.fullmatch(r"\w+", name) for name in names):
                    at = lexemes[stop].end()
                    rest = re.compile(rb"[ \t]*(?://[^\n]*|/\*[^\n]*?\*/[ \t]*)?(?=\n|$)").match(src.text, at)
                    src.insert(rest.end() if rest else at, "".join(
                        f"\n#pragma hlsbridge stream var = {name} depth = {capacity}" for name in names) + ("" if rest else "\n"))
                else:
                    self.member_depths.append((f"{src.name}:{src.line(start)}", capacity))
                    self.note(start, f"this stream had a depth of {capacity}")

    def definition(self, call: Any) -> Any:
        """The project's function that a call runs, or its template; None if it is another's."""
        to = call.referenced
        if to is None:
            return None
        template = self.clang.conf.lib.clang_getSpecializedCursorTemplate(to)
        to = (template or to).get_definition()
        inside = to is not None and to.location.file is not None and (
            Path(to.location.file.name).resolve().is_relative_to(self.root))
        plain = (self.clang.CursorKind.FUNCTION_DECL, self.clang.CursorKind.FUNCTION_TEMPLATE)
        return to if inside and to.kind in plain else None

    def only_read(self, function: Any, name: str, seen: set[tuple[int, str]]) -> bool:
        """Whether an argument is surely an input: a value, or a reference that nothing changes."""
        kinds, types = self.clang.CursorKind, self.clang.TypeKind
        argument = next((a for a in self.arguments(function) if a.spelling == name), None)
        here = (function.hash, name)
        if argument is None or here in seen or self.has_pointer(argument.type):
            return False
        if argument.type.kind != types.LVALUEREFERENCE or argument.type.get_pointee().is_const_qualified():
            return True
        text = self.text_of(function)
        body = text[text.index("{"):]
        uses, passed = len(re.findall(rf"\b{re.escape(name)}\b", body)), 0
        for call in self.walk(function):
            callee = self.definition(call) if call.kind == kinds.CALL_EXPR else None
            if callee is not None:
                for to, value in zip(self.arguments(callee), call.get_arguments()):
                    if self.text_of(value).strip() == name:
                        if not self.only_read(callee, to.spelling, seen | {here}):
                            return False
                        passed += 1
        # Bits of it, or the operand of an operator that changes nothing.
        operator = r"(?:[;\]*/%]|<<?(?!<)|>>|[+\-](?![+\-])|[=!]=)"
        plain = len(re.findall(rf"(?<!&)(?<!\+\+)(?<!--)(?<!>>)(?<!>> )\b{re.escape(name)}\b"
                               rf"(?:\.range\([^()]*\)\s*(?:{operator}|[,)])|\s*(?:{operator}))(?!=)", body))
        return uses == passed + plain

    def returns(self, cursors: list[Any]) -> None:
        """int f() { return a * b; } with ap_ints: a sum or product of ac_int does not become a C integer
        by itself."""
        kinds, types = self.clang.CursorKind, self.clang.TypeKind
        functions = (kinds.FUNCTION_DECL, kinds.CXX_METHOD, kinds.FUNCTION_TEMPLATE)
        for f in cursors:
            to = f.result_type if f.kind in functions else None
            if to is None or not types.CHAR_U.value <= to.get_canonical().kind.value <= types.INT128.value:
                continue
            for c in self.walk(f):
                value = next(iter(c.get_children()), None) if c.kind == kinds.RETURN_STMT else None
                if value is None:
                    continue
                inside = [value, *self.walk(value)]
                operator = next((x for x in inside if x.kind not in (kinds.UNEXPOSED_EXPR, kinds.PAREN_EXPR)), value)
                works = operator.kind == kinds.BINARY_OPERATOR or operator.spelling.startswith("operator") or (
                    operator.kind == kinds.CALL_EXPR and any(  # in a template
                        x.kind == kinds.OVERLOADED_DECL_REF and x.spelling.startswith("operator") for x in inside))
                if works and any(re.match(r"(?:const )?ap_u?(?:int|fixed)\b", x.type.get_canonical().spelling)
                                 for x in inside if x.kind == kinds.DECL_REF_EXPR):
                    self.source.insert(value.extent.start.offset, f"hls_to<{to.spelling}>(")
                    self.source.insert(value.extent.end.offset, ")")

    def reads(self, cursors: list[Any]) -> None:
        """s.read(v) -> v = s.read(), which every tool has; and streams lose their names."""
        for c in cursors:
            if c.kind == self.clang.CursorKind.VAR_DECL and self.is_stream(c.type):
                name = re.compile(rb'\w+(\s*[({]\s*"[^"\n]*"\s*[)}])').match(self.source.text,
                                                                            c.location.offset)
                if name:
                    self.source.replace(name.start(1), name.end(1), "")
            if c.kind != self.clang.CursorKind.CALL_EXPR or c.spelling != "read":
                continue
            arguments = list(c.get_arguments())
            callee = next(iter(c.get_children()), None)
            stream = next(iter(callee.get_children()), None) if callee is not None else None
            if len(arguments) != 1 or stream is None or not self.is_stream(stream.type):
                continue
            text = self.source.text
            start, end = c.extent.start.offset, c.extent.end.offset
            a, b = arguments[0].extent.start.offset, arguments[0].extent.end.offset
            self.source.insert(start, text[a:b].decode() + " = ")
            self.source.replace(text.rindex(b"(", start, a) + 1, end - 1, "")

    def aliases(self, cursors: list[Any]) -> None:
        """Arguments whose type is another name for a stream get the stream's type, as the writers
        look for it."""
        for c in cursors:
            if c.kind != self.clang.CursorKind.PARM_DECL or not c.spelling:
                continue
            target = c.type.get_canonical()
            if target.kind != self.clang.TypeKind.LVALUEREFERENCE or not self.is_stream(
                    target.get_pointee()):
                continue
            start, end = c.extent.start.offset, c.location.offset
            item = self.item_as_written(c.type)
            if re.search(rb"\b(stream|channel)\s*<", self.source.text[start:end]):
                continue
            if "-parameter-" in item:
                self.note(start, f"'{c.spelling}': write its type as channel<T>&; it depends on a template")
                continue
            self.source.replace(start, end, f"channel<{item}>& ")

    def item_as_written(self, kind: Any) -> str:
        """The type of a stream's elements, by the name that the code gives it. The names behind that
        differ between tools."""
        full = self.item(self.stripped(kind))
        for _ in range(10):
            if kind.kind == self.clang.TypeKind.LVALUEREFERENCE:
                kind = kind.get_pointee()
            found = re.fullmatch(r"(?:const )?(?:hls::)?(?:stream|channel)<(.*?)(?:, \d+)?>", kind.spelling)
            if found:
                return found.group(1) if found.group(1).count("<") == found.group(1).count(">") else full
            declared = kind.get_declaration()
            if declared.kind not in (self.clang.CursorKind.TYPEDEF_DECL, self.clang.CursorKind.TYPE_ALIAS_DECL):
                break
            kind = declared.underlying_typedef_type
        return full

    @staticmethod
    def item(stream: Any) -> str:
        """The type of a stream's elements."""
        return str(stream.get_canonical().get_template_argument_type(0).spelling)

    @staticmethod
    def is_stream(kind: Any) -> bool:
        return re.fullmatch(r"(const )?(hls::stream|(ac_)?channel)<.*>",
                            kind.get_canonical().spelling) is not None

    # Top functions

    def remember(self, scopes: list[Scope], text: bytes) -> None:
        for s in scopes:
            if s.kind != "function":
                continue
            body = b"".join(b" " if m.group().startswith((b"//", b"/*", b"#")) else m.group()
                            for m in LEXEME.finditer(text[s.body[0]:s.body[1]]))
            self.functions[s.name] = s.cursor
            self.bodies[s.name] = body.decode("utf-8", "surrogateescape")

            def written(c: Any) -> str:
                return " ".join(text[c.extent.start.offset:c.extent.end.offset].decode().split())
            if s.name in self.tops:
                block = [c for c in s.cursor.get_children()
                         if c.kind == self.clang.CursorKind.COMPOUND_STMT][-1]
                self.statements[s.name] = [(c, written(c)) for c in block.get_children()]
                self.parameters[s.name] = [written(c) for c in s.cursor.get_arguments()]

    def direction(self, function: str, name: str, seen: frozenset[str] = frozenset()) -> str:
        """Whether a function reads or writes a stream, also through the functions it calls."""
        body, n = self.bodies.get(function, ""), re.escape(name)
        found = set()
        n += r"\s*(?:\[[^\]]*\]\s*)*"
        if re.search(rf"\b{n}\s*(\.\s*(read|read_nb|empty)\b|>>)|\bhls_try_read\s*\(\s*{n},", body):
            found.add("in")
        if re.search(rf"\b{n}\s*(\.\s*(write|write_nb|full)\b|<<)|\bhls_try_write\s*\(\s*{n},", body):
            found.add("out")
        for call in re.finditer(r"\b(\w+)\s*(?:<[^;(){}]*>)?\s*\(", body):
            callee = call.group(1)
            if callee not in self.functions or callee in seen or callee == function:
                continue
            arguments = call_arguments(body, call.end())
            parameters = [c.spelling for c in self.functions[callee].get_children()
                          if c.kind == self.clang.CursorKind.PARM_DECL]
            found |= {self.direction(callee, p, seen | {function})
                      for a, p in zip(arguments, parameters) if a.partition("[")[0].strip() == name}
        found |= self.object_direction(name, body)
        found |= self.core_direction(function, name, body)
        found.discard("unknown")
        return found.pop() if len(found) == 1 else "unknown"

    def object_direction(self, name: str, body: str) -> set[str]:
        """The same for functions of the design's classes, called as f(s) or f.run(s)."""
        found: set[str] = set()
        kinds = self.clang.CursorKind
        for call in re.finditer(r"\b(\w+)\s*(?:\.\s*(\w+)\s*)?\(", body):
            kind = re.search(rf"\b(\w+)\s*(?:<[^;{{}}]*>)?\s+{call.group(1)}\s*[;{{(=]", body)
            if not kind:
                continue
            given = [a.partition("[")[0].strip() for a in call_arguments(body, call.end())]
            for c in self.classes.get(kind.group(1), []) if name in given else ():
                for method in c.get_children():
                    if method.kind not in (kinds.CXX_METHOD, kinds.FUNCTION_TEMPLATE) or method.spelling != (call.group(2) or "operator()"):
                        continue
                    parameters = [p.spelling for p in method.get_children() if p.kind == kinds.PARM_DECL]
                    code = "".join(t.spelling + " " for t in method.get_tokens())
                    for own in [p for g, p in zip(given, parameters) if g == name]:
                        if re.search(rf"\b{own} (?:\[ [^\]]* \] )*(?:\. (?:read|read_nb|empty)\b|>>)", code):
                            found.add("in")
                        if re.search(rf"\b{own} (?:\[ [^\]]* \] )*(?:\. (?:write|write_nb|full)\b|<<)", code):
                            found.add("out")
        return found

    def core_direction(self, function: str, name: str, body: str) -> set[str]:
        """The same for AMD's IP cores: they read their first stream and write their second."""
        found: set[str] = set()
        calls = list(IP_CALLS.finditer(body))
        if not calls or function not in self.functions:
            return found
        kinds = self.clang.CursorKind
        variables = [c for c in self.walk(self.functions[function]) if c.kind in (kinds.PARM_DECL, kinds.VAR_DECL)]
        streams = {c.spelling for c in variables if self.is_stream(self.stripped(c.type))}
        filters = {c.spelling for c in variables if "FIR<" in c.type.get_canonical().spelling}
        for call in calls:
            if call.group(1) and call.group(1) not in filters:
                continue
            arguments = call_arguments(body, call.end())
            data = [a for a in (x.partition("[")[0].strip() for x in arguments) if a in streams]
            if name in data:  # what follows the data, such as the coefficients' choice, is read
                found.add("out" if data.index(name) == 1 else "in")
        return found

    def element(self, kind: Any) -> str:
        """A type as one word sequence that can stand before a name."""
        if kind.kind == self.clang.TypeKind.CONSTANTARRAY:
            return f"hls_row<{self.element(kind.element_type)}, {kind.element_count}>"
        return str(kind.spelling)

    def holds_stream(self, kind: Any) -> bool:
        """Whether a type is a stream, or an array or struct with one inside."""
        kind = kind.get_canonical()
        if "stream<" in kind.spelling or "channel<" in kind.spelling:
            return True
        if kind.kind == self.clang.TypeKind.CONSTANTARRAY:
            return self.holds_stream(kind.element_type)
        return kind.kind == self.clang.TypeKind.RECORD and any(
            self.holds_stream(f.type) for f in kind.get_fields())

    def stream_names(self, function: str) -> set[str] | None:
        """Variables and arguments that are streams or hold some. None for a function of a class: its types are not known."""
        if function not in self.functions:
            return None
        kinds = self.clang.CursorKind
        return {c.spelling for c in self.walk(self.functions[function]) if c.kind in (kinds.PARM_DECL, kinds.VAR_DECL)
                and self.holds_stream(self.stripped(c.type))}

    def classes_with_streams(self) -> list[str]:
        kinds, holders = self.clang.CursorKind, set()
        for name, found in self.classes.items():
            for c in found:
                if c.kind not in (kinds.CLASS_TEMPLATE, kinds.CLASS_TEMPLATE_PARTIAL_SPECIALIZATION):
                    continue  # as an argument of a kernel, a plain struct becomes one port for each member
                words = {f.spelling: " ".join(t.spelling for t in f.get_tokens()) for f in c.get_children()
                         if f.kind in (kinds.TYPE_ALIAS_DECL, kinds.TYPEDEF_DECL)}
                fields = [f.type.spelling.replace("<", " <") for f in c.get_children() if f.kind == kinds.FIELD_DECL]
                if any(re.search(r"\b(?:stream|channel) <", t + " " + " ".join(words.get(w, "") for w in re.findall(r"\w+", t)))
                       for t in fields):
                    holders.add(name)
        return sorted(holders)

    def port(self, function: str, c: Any, written: str) -> Port:
        kinds, t, name = self.clang.TypeKind, c.type, c.spelling
        size = self.sizes.get((function, name), "")
        target = t.get_canonical()
        if self.is_stream(self.stripped(t)) and self.elements(t):
            return Port(name, "stream", self.item(self.stripped(t)), size or "2",
                        self.direction(function, name), channels(written), self.elements(t))
        if target.kind == kinds.LVALUEREFERENCE:
            to = target.get_pointee()
            if self.is_stream(to):
                item = self.item(to)
                return Port(name, "stream", item, size or "2", self.direction(function, name),
                            f"channel<{item}>& {name}")
            kind = "unknown" if self.holds_stream(to) else "reference"
            return Port(name, kind, self.element(to), "1", "", written)
        if target.kind in (kinds.CONSTANTARRAY, kinds.INCOMPLETEARRAY, kinds.POINTER):
            array = target.kind != kinds.POINTER
            to = target.element_type if array else target.get_pointee()
            if target.kind == kinds.CONSTANTARRAY:
                size = str(target.element_count)
            kind = "unknown" if self.holds_stream(to) else "memory"
            item = self.element(to)
            if re.match(r"const\b", written) and "const" not in item:
                item = "const " + item
            return Port(name, kind, item, size, "", written)
        return Port(name, "unknown" if self.holds_stream(t) else "value", t.spelling, "", "", written)

    def top(self, name: str) -> Top:
        """What a kernel for this function needs. Call it after reading every file."""
        kinds = self.clang.CursorKind
        cursor = self.functions[name]
        ports = [self.port(name, c, text)
                 for c, text in zip(cursor.get_arguments(), self.parameters[name])]
        arguments = [(p.name, p.declared) for p in ports]
        for i, p in enumerate(ports):
            if p.kind == "memory" and not p.size:
                size = self.size_in_test(name, i)
                if not size:
                    self.notes.append(f"{name}: no depth is given for '{p.name}', so the C test copies one "
                                      "element")
                ports[i] = p._replace(size=str(size or 1))
        views, flat = [], []
        for p, c in zip(ports, cursor.get_arguments()):
            members = self.members(name, c) if p.kind == "unknown" else []
            if members:
                views.append(View(p.name, members))
            flat += [m for _, m in members] or [p]
        ports = flat
        asked = any(re.search(r"\.\s*empty\s*\(", self.bodies[f]) for f in self.reached(name))
        for i, p in enumerate(ports):
            if asked and p.kind == "stream" and p.direction == "in" and not p.many:
                depth = p.size if (name, p.name) in self.sizes else "1024"
                ports[i] = p._replace(peek=True, size=depth)
                self.ports.append(f"{name}: asks whether '{p.name}' is empty; on a chip that depends on when "
                                  "the data arrives")
        final = {p.name: p for p in ports}
        views = [View(v.name, [(field, final[m.name]) for field, m in v.members]) for v in views]
        inside = any(self.is_stream(self.stripped(v.type))
                     for v in self.walk(cursor) if v.kind == kinds.VAR_DECL)
        inside |= any(c.kind == kinds.CALL_EXPR and c.spelling in self.endless for c, _ in self.statements[name])
        reached = self.reached(name)
        # Streams further inside need tasks, and so does a constant that comes out of a stream.
        nested = any(self.is_stream(self.stripped(v.type)) for f in reached - {name}
                     for v in self.walk(self.functions[f]) if v.kind == kinds.VAR_DECL)
        nested |= inside and any(re.search(r"\.\s*read\s*\(", text) for statement, text in self.statements[name]
                                 if statement.kind == kinds.DECL_STMT)
        # Objects with streams: each call becomes a kernel, and each kernel has an object with the same pipes.
        holders = self.classes_with_streams()
        objects = [v.spelling for v in self.walk(cursor) if v.kind == kinds.VAR_DECL and not self.is_stream(self.stripped(v.type))
                   and any(re.search(rf"\b{n}\s*<", self.text_of(v)) for n in holders)]
        inside = (inside and not nested) or bool(objects)
        streams, calls, setup, checks, problem = [], [], [], [], ""
        local: list[Setup] = []
        for statement, text in self.statements[name] if inside else []:
            variables = [c for c in statement.get_children() if c.kind == kinds.VAR_DECL]
            names = [v.spelling for v in variables]
            if statement.kind == kinds.CALL_EXPR:
                calls.append(text)
            elif statement.kind in self.LOOPS:
                loop = self.process(statement)
                calls.append(loop)
                problem = problem or ("" if loop else f"'{text[:60]}' has pragmas inside it")
            elif statement.kind == kinds.DECL_STMT and all(
                    self.is_stream(self.stripped(v.type)) for v in variables):
                streams += [Port(v.spelling, "stream", self.item(self.stripped(v.type)),
                                 self.sizes.get((name, v.spelling), "2"), "", "",
                                 self.elements(v.type)) for v in variables]
            elif statement.kind == kinds.DECL_STMT and all(
                    v.type.is_const_qualified() or v.spelling in objects for v in variables):
                setup.append(Setup(names, text))
            elif statement.kind == kinds.DECL_STMT and all(
                    v.storage_class != self.clang.StorageClass.STATIC for v in variables) and not any(
                    # A first value that an earlier call may have set, or a function sets.
                    (c.kind == kinds.CALL_EXPR and c.spelling in self.functions)
                    or (c.kind == kinds.DECL_REF_EXPR and any(c.spelling in d.names for d in local))
                    for c in self.walk(statement)):
                local.append(Setup(names, text))
            elif text.startswith("assert"):
                checks.append(text)
            elif statement.kind != kinds.NULL_STMT and not (
                    text.rstrip("; ") == "return" and statement == self.statements[name][-1][0]):
                problem = f"'{text[:60]}' is neither a call nor a stream or constant"
        calls = self.join(calls, local)
        for function in sorted(reached):
            for missing in sorted(self.without_body(function)):
                self.notes.append(f"{function}: calls '{missing}', which has no body in these files; a kernel "
                                  "needs one")
            self.find_statics(function, any(p.kind in ("memory", "reference") for p in ports))
            if (self.static_variables(function) and self.functions[function].kind == kinds.FUNCTION_DECL
                    and sum(function in self.reached_by(c) for c in calls) > 1):
                self.notes.append(f"{function}: several kernels call it and share its static variables")
        self.find_globals(reached, calls)
        if inside and name not in self.dataflow:
            problem = "it has streams of its own, but is no dataflow region"
        linkage = 'extern "C" ' if cursor.mangled_name == cursor.spelling else ""
        spaces, parent = [], cursor.semantic_parent
        while parent is not None and parent.kind == kinds.NAMESPACE:
            spaces.append(parent.spelling)
            parent = parent.semantic_parent
        return Top(name, linkage, cursor.result_type.spelling, ports, streams, calls, setup, local, checks,
                   problem, arguments, views, "::".join(reversed(spaces)))

    def shares_pipes(self) -> set[str]:
        """Functions whose calls would use the same pipes: the type of a stream argument tells calls apart."""
        kinds, found = self.clang.CursorKind, set()
        for name, cursor in self.functions.items():
            if (name not in self.tops
                    and any(self.is_stream(self.stripped(v.type)) for v in self.walk(cursor) if v.kind == kinds.VAR_DECL)
                    and not any(self.is_stream(self.stripped(a.type)) for a in self.arguments(cursor))):
                calls = sum(len(re.findall(rf"\b{re.escape(name)}\b", body)) for body in self.bodies.values())
                if calls > 1 or sum(name in self.reached(t) for t in self.tops) > 1:
                    found.add(name)
        return found

    def starts_tasks(self) -> set[str]:
        """Dataflow functions with streams of their own, and all that call them."""
        kinds = self.clang.CursorKind
        regions = {name for name in self.dataflow if name in self.functions and any(
            v.kind == kinds.VAR_DECL and self.is_stream(self.stripped(v.type)) for v in self.walk(self.functions[name]))}
        return {name for name in self.functions if self.reached(name) & regions}

    def incoming(self) -> dict[str, set[str]]:
        """By function: the streams among its arguments that it reads."""
        return {name: {a.spelling for a in self.arguments(cursor) if self.holds_stream(self.stripped(a.type))
                       and self.direction(name, a.spelling) == "in"} for name, cursor in self.functions.items()}

    def arguments(self, cursor: Any) -> list[Any]:
        return [c for c in cursor.get_children() if c.kind == self.clang.CursorKind.PARM_DECL]

    def memory(self) -> dict[str, tuple[str, list[tuple[str, str, bool]], set[str]]]:
        """By function: its code; its arguments, as array (or pointer), reference or neither, and whether
        it can change them; its own arrays."""
        kinds, types = self.clang.CursorKind, self.clang.TypeKind
        arrays = (types.CONSTANTARRAY, types.DEPENDENTSIZEDARRAY, types.INCOMPLETEARRAY, types.VARIABLEARRAY)
        out = {}
        for name, cursor in self.functions.items():
            arguments = []
            for a in self.arguments(cursor):
                kind, what, to = a.type, "", a.type
                while kind.kind in (*arrays, types.POINTER, types.LVALUEREFERENCE):
                    what = "array" if kind.kind != types.LVALUEREFERENCE or what else "reference"
                    kind = to = kind.element_type if kind.kind in arrays else kind.get_pointee()
                if self.holds_stream(self.stripped(a.type)):
                    what = ""
                arguments.append((a.spelling, what, not to.is_const_qualified()))
            own = {v.spelling for v in self.walk(cursor) if v.kind == kinds.VAR_DECL and v.type.kind in arrays}
            text = self.text_of(cursor)
            out[name] = (text[text.index("{"):] if "{" in text else "", arguments, own)
        return out

    def members(self, function: str, argument: Any) -> list[tuple[str, Port]]:
        """The ports of a struct with streams that is passed by reference; none if it has other parts."""
        kind = argument.type.get_canonical()
        if kind.kind != self.clang.TypeKind.LVALUEREFERENCE:
            return []
        found, struct = [], argument.spelling
        for f in kind.get_pointee().get_canonical().get_fields():
            name, host = f"{struct}_{f.spelling}", f"{struct}.{f.spelling}"
            if self.is_stream(self.stripped(f.type)):
                many = self.elements(f.type)
                port = Port(name, "stream", self.item(self.stripped(f.type)), "2",
                            self.direction(function, host), "", many, host=host)
            elif self.holds_stream(f.type) or self.has_pointer(f.type):
                return []
            else:
                port = Port(name, "reference", self.element(f.type), "1", "", "", host=host)
            found.append((f.spelling, port))
        return found

    def stripped(self, kind: Any) -> Any:
        """The type of an array's elements, also behind a reference."""
        kind = kind.get_canonical()
        types = self.clang.TypeKind
        if kind.kind in (types.LVALUEREFERENCE, types.POINTER):
            kind = kind.get_pointee().get_canonical()
        while kind.kind in (types.CONSTANTARRAY, types.INCOMPLETEARRAY):
            kind = kind.element_type.get_canonical()
        return kind

    def elements(self, kind: Any) -> int:
        """Of an array; 0 if it is none."""
        kind = kind.get_canonical()
        if kind.kind == self.clang.TypeKind.LVALUEREFERENCE:
            kind = kind.get_pointee().get_canonical()
        total = 0
        while kind.kind == self.clang.TypeKind.CONSTANTARRAY:
            total = (total or 1) * int(kind.element_count)
            kind = kind.element_type.get_canonical()
        return total

    def size_in_test(self, function: str, argument: int) -> int:
        """The elements in the array that some code passes as an argument."""
        kinds, sizes = self.clang.CursorKind, [0]
        for caller in self.functions.values():
            for call in self.walk(caller):
                arguments = list(call.get_arguments()) if (
                    call.kind == kinds.CALL_EXPR and call.spelling == function) else []
                if argument >= len(arguments):
                    continue
                passed = arguments[argument]
                while passed.kind == kinds.UNEXPOSED_EXPR and len(list(passed.get_children())) == 1:
                    passed = next(iter(passed.get_children()))
                to = passed.referenced
                if passed.kind == kinds.UNARY_OPERATOR and self.text_of(passed).startswith("&"):
                    value = next(iter(passed.get_children()))
                    if value.kind == kinds.DECL_REF_EXPR and not self.elements(value.type):
                        sizes.append(1)
                if passed.kind == kinds.DECL_REF_EXPR and to is not None:
                    parameter = list(self.functions[function].get_arguments())[argument].type.get_canonical()
                    row = parameter.get_pointee() if parameter.kind == self.clang.TypeKind.POINTER else (
                        parameter.element_type)
                    sizes.append(self.elements(to.type) // (self.elements(row) or 1))
        return max(sizes)

    def process(self, loop: Any) -> str:
        """A loop between a dataflow function's calls, for a kernel. Empty if it has pragmas that would
        be lost."""
        text = self.bytes_of(Path(loop.extent.start.file.name))[loop.extent.start.offset:loop.extent.end.offset]
        pragmas = [parse_pragma(m.group(1).decode()) for m in HLS_PRAGMA.finditer(text)]
        code = one_line(HLS_PRAGMA.sub(b"", text).decode("utf-8", "surrogateescape"))
        code += "" if code.endswith(("}", ";")) else ";"
        if not pragmas:
            return code
        rounds = re.match(r"\s*for\s*\(\s*(?:int|unsigned|size_t)\s+(\w+)\s*=\s*0\s*;\s*\1\s*<\s*([^;]+);\s*"
                          r"(?:\1\+\+|\+\+\1)\s*\)\s*\{(.*)\}$", code, re.DOTALL)
        if len(pragmas) == 1 and pragmas[0].name == "unroll" and not pragmas[0].keys and rounds and all(
                re.fullmatch(r"\s*(\w+)\s*(?:<[^;()]*>)?\([^;]*\)\s*", c) for c in rounds.group(3).split(";")[:-1]):
            # Each call of each round runs beside the others.
            index, count, inside = rounds.groups()
            code = "[] {}"
            for call in reversed(inside.split(";")[:-1]):
                run = f"hls_parallel<{count.strip()}>([=](auto {index}) mutable {{ {call.strip()}; }}, {code})"
                code = f"[&] {{ {run}; }}"
            return run + ";"
        first = re.match(rb"[^{;]*;[^{;]*;[^{;]*\{\s*#", text)  # directly in the loop
        if len(pragmas) == 1 and pragmas[0].name == "pipeline" and first and not set(pragmas[0].keys) - {"ii"}:
            interval = pragmas[0].keys.get("ii")
            return f"[[intel::initiation_interval({interval})]] {code}" if interval else code
        return ""

    @staticmethod
    def join(calls: list[str], local: list[Setup]) -> list[str]:
        """Calls that share memory run one after the other in one kernel."""
        groups = [[c] for c in calls]
        for memory in local:
            using = [g for g in groups if any(
                re.search(rf"\b{re.escape(n)}\b", c) for n in memory.names for c in g)]
            if len(using) > 1:
                together = {id(g) for g in using}
                merged = [c for c in calls if any(c in g for g in using)]
                at = next(i for i, g in enumerate(groups) if id(g) in together)
                groups = [g for g in groups if id(g) not in together]
                groups.insert(at, merged)
        return [" ".join(c if c.endswith((";", "}")) else c + ";" for c in g) if len(g) > 1 else g[0]
                for g in groups]

    def reached_by(self, call: str) -> set[str]:
        return {f for w in re.findall(r"\w+", call) if w in self.functions for f in self.reached(w)}

    def static_variables(self, function: str) -> list[tuple[Any, list[Any]]]:
        """The statements that declare static variables which can change, with the variables."""
        kinds, found = self.clang.CursorKind, []
        for statement in self.walk(self.functions[function]):
            if statement.kind == kinds.DECL_STMT:
                variables = [v for v in statement.get_children() if v.kind == kinds.VAR_DECL
                             and v.storage_class == self.clang.StorageClass.STATIC
                             and not self.is_stream(v.type) and not self.constant(v.type)]
                if variables:
                    found.append((statement, variables))
        return found

    def constant(self, kind: Any) -> bool:
        kind = kind.get_canonical()
        while kind.kind == self.clang.TypeKind.CONSTANTARRAY and not kind.is_const_qualified():
            kind = kind.element_type
        return bool(kind.is_const_qualified())  # Clang moves an element's const to the array

    def find_statics(self, function: str, memory: bool) -> None:
        """SYCL kernels have no static variables; hls_static in hls_types.h keeps the value instead."""
        for statement, variables in self.static_variables(function):
            text = self.text_of(statement)
            try:
                try:
                    self.statics[text] = " ".join(self.static_variable(v) for v in variables)
                except NotZero:
                    self.statics[text] = self.first_value(text, variables, memory)
                    self.hints.append(f"{function}: the first run of the kernel sets '{variables[0].spelling}'")
            except ReadError as error:
                self.notes.append(f"{function}: SYCL kernels have no static variables, and '{text[:60]}' is "
                                  f"not converted: {error}")

    def used_globals(self, function: str) -> dict[str, Any]:
        """The project's global variables that can change."""
        kinds, found = self.clang.CursorKind, {}
        for c in self.walk(self.functions[function]):
            v = c.referenced if c.kind == kinds.DECL_REF_EXPR else None
            if (v is not None and v.kind == kinds.VAR_DECL and not self.constant(v.type)
                    and v.semantic_parent.kind in (kinds.TRANSLATION_UNIT, kinds.NAMESPACE)
                    and v.location.file is not None
                    and Path(v.location.file.name).resolve().is_relative_to(self.root)):
                found[v.spelling] = v
        return found

    def find_globals(self, reached: set[str], calls: list[str]) -> None:
        """Global variables become memory on the chip too, if only the kernel uses them."""
        users: dict[str, set[str]] = {}
        cursors: dict[str, Any] = {}
        texts: dict[str, set[str]] = {}
        for function in self.functions:
            for name, v in self.used_globals(function).items():
                users.setdefault(name, set()).add(function)
                definition = v.get_definition()
                if definition is not None or name not in cursors:
                    cursors[name] = definition or v
                texts.setdefault(name, set()).update(self.text_of(x) + ";" for x in (v, v.canonical, cursors[name]))
        for name in sorted(n for n, functions in users.items() if functions & reached):
            v, inside = cursors[name], sorted(users[name] & reached)
            text = self.text_of(v) + ";"
            try:
                if users[name] - reached:
                    raise ReadError(f"'{min(users[name] - reached)}' uses it too, outside the kernel")
                if text.startswith("extern"):
                    raise ReadError("no file defines it")
                try:
                    new = self.static_variable(v)
                except NotZero:
                    new = self.first_value(text, [v], True)
                struct, _, use = new.partition("; ")
                self.globals[name] = (texts[name], f"{struct};\n{use}", set(inside))
            except ReadError as error:
                self.notes.append(f"{inside[0]}: uses the global variable '{name}', which SYCL kernels cannot; "
                                  f"make it an argument, as {error}")
            if sum(bool(self.reached_by(c) & users[name]) for c in calls) > 1:
                self.notes.append(f"{inside[0]}: several kernels share the global variable '{name}'")

    def text_of(self, c: Any) -> str:
        text = self.bytes_of(Path(c.extent.start.file.name))[c.extent.start.offset:c.extent.end.offset]
        return one_line(text.decode("utf-8", "surrogateescape"))

    def static_variable(self, v: Any) -> str:
        kinds, types = self.clang.CursorKind, self.clang.TypeKind
        element, dimensions = v.type.get_canonical(), 0
        while element.kind == types.CONSTANTARRAY:
            element, dimensions = element.element_type, dimensions + 1
        plain = types.BOOL.value <= element.kind.value <= types.LONGDOUBLE.value
        if element.is_volatile_qualified():
            raise ReadError("it is volatile")
        if not plain and not self.zero_when_new(element):
            raise NotZero
        inits = [c for c in v.get_children() if c.kind.is_expression()]
        inits = inits[-1:] if "=" in self.text_of(v) or (inits and inits[-1].kind == kinds.INIT_LIST_EXPR) else []
        if inits and inits[0].kind == kinds.INIT_LIST_EXPR:
            inits = list(inits[0].get_children())
        values = [self.text_of(c) for c in inits]
        if all(re.fullmatch(r"\{?\s*(0[uUlL]*|0?\.0*[fF]?|0\.0*[fF]?|false)?\s*\}?", x) for x in values):
            values = []
        elif not plain:
            raise NotZero
        elif dimensions > 1:
            raise NotZero
        for c in [d for i in inits for d in (i, *self.walk(i))] if values else []:
            to = c.referenced
            if c.kind == kinds.CALL_EXPR or (
                    c.kind == kinds.DECL_REF_EXPR and to is not None and to.kind in (
                        kinds.VAR_DECL, kinds.PARM_DECL) and not (
                        to.kind == kinds.VAR_DECL and self.constant(to.type))):
                raise NotZero
        name = v.spelling
        store = "hls_static" if plain else "hls_static_object"
        arguments = ", ".join([self.template_id(v)[1], self.element(v.type), *(f"({x})" for x in values)])
        return f"{self.template_id(v)[0]} auto &{name} = {store}<{arguments}>::get();"

    def template_id(self, v: Any) -> tuple[str, str]:
        """The type that names a static variable: its declaration and its use. The variables of a
        template have one for each set of the template's arguments."""
        kinds, given = self.clang.CursorKind, []
        parent = v.semantic_parent
        for c in parent.get_children() if parent is not None and parent.kind == kinds.FUNCTION_TEMPLATE else []:
            if c.kind == kinds.TEMPLATE_TYPE_PARAMETER:
                given.append(c.spelling)
            elif c.kind == kinds.TEMPLATE_NON_TYPE_PARAMETER:
                given.append(f"hls_value<{c.spelling}>")
            elif c.kind == kinds.TEMPLATE_TEMPLATE_PARAMETER:
                raise ReadError("its function takes a template as argument")
        if not given:
            return f"struct {v.spelling}_id;", f"{v.spelling}_id"
        return f"template <class...> struct {v.spelling}_id;", f"{v.spelling}_id<{', '.join(given)}>"

    def first_value(self, text: str, variables: list[Any], memory: bool) -> str:
        v = variables[0]
        if len(variables) > 1:
            raise ReadError("declare each variable by itself")
        if memory and self.has_pointer(v.type):
            raise ReadError("it holds a pointer, and the arguments' memory moves between runs")
        name = v.spelling
        struct, use = self.template_id(v)
        return (f"{struct} auto &{name} = hls_static_object<{use}, {self.element(v.type)}>::first("
                f"[&](auto &hls_to) {{ {text.replace('static ', '', 1)} hls_copy(hls_to, {name}); }});")

    def has_pointer(self, kind: Any) -> bool:
        kind = self.stripped(kind) if kind.get_canonical().kind != self.clang.TypeKind.POINTER else kind
        return kind.get_canonical().kind == self.clang.TypeKind.POINTER or any(
            self.has_pointer(f.type) for f in kind.get_canonical().get_fields())

    def zero_when_new(self, kind: Any) -> bool:
        """Whether a new static variable of this class is all zero bits."""
        kind = kind.get_canonical()
        while kind.kind == self.clang.TypeKind.CONSTANTARRAY:
            kind = kind.element_type
        if kind.kind != self.clang.TypeKind.RECORD:
            return kind.kind != self.clang.TypeKind.POINTER and bool(kind.is_pod())
        kinds, name = self.clang.CursorKind, kind.get_declaration().spelling
        if name in ("ap_int", "ap_uint", "ap_fixed", "ap_ufixed"):
            return True
        parts = list(kind.get_declaration().get_children())
        return not any(p.kind in (kinds.CONSTRUCTOR, kinds.CXX_BASE_SPECIFIER) for p in parts) and all(
            self.zero_when_new(f.type) and "=" not in self.text_of(f) and "{" not in self.text_of(f)
            for f in kind.get_fields())

    def without_body(self, name: str) -> set[str]:
        """The project's own functions that this one calls and no file defines."""
        calls = [c.referenced for c in self.walk(self.functions[name])
                 if c.kind == self.clang.CursorKind.CALL_EXPR and c.referenced is not None]
        return {f.spelling for f in calls
                if f.kind == self.clang.CursorKind.FUNCTION_DECL and f.spelling not in self.functions
                and f.location.file is not None
                and Path(f.location.file.name).resolve().is_relative_to(self.root)}

    def bits(self, kind: Any) -> int:
        """Of a type, as an HLS tool stores it; 0 if that is not known."""
        kind = kind.get_canonical()
        found = re.match(r"(?:const )?ap_u?(?:int|fixed)<(\d+)", kind.spelling)
        if found:
            return int(found.group(1))
        if kind.kind == self.clang.TypeKind.CONSTANTARRAY:
            return int(kind.element_count) * self.bits(kind.element_type)
        if kind.kind == self.clang.TypeKind.RECORD:
            parts = [self.bits(f.type) for f in kind.get_fields()]
            return sum(parts) if all(parts) else 0
        return max(int(kind.get_size()), 0) * 8

    def simple_bits(self, kind: Any) -> int:
        """Of a number that fits two registers; 0 for anything else."""
        kinds, kind = self.clang.TypeKind, kind.get_canonical()
        number = kind.kind in (kinds.FLOAT, kinds.DOUBLE, kinds.ENUM, kinds.BOOL) or (
            kinds.BOOL.value <= kind.kind.value <= kinds.LONGDOUBLE.value)
        if not number and not re.match(r"(?:const )?ap_u?(?:int|fixed)<", kind.spelling):
            return 0
        bits = self.bits(kind)
        return bits if bits <= 64 else 0

    def array(self, function: str, name: str) -> tuple[int, list[int]]:
        """The bits of an element, and the dimensions; 0 bits if there is no such array."""
        kinds = self.clang.CursorKind
        for v in self.walk(self.functions[function]) if function in self.functions else ():
            if v.kind in (kinds.VAR_DECL, kinds.PARM_DECL) and v.spelling == name:
                kind, sizes = v.type.get_canonical(), []
                while kind.kind == self.clang.TypeKind.CONSTANTARRAY:
                    sizes.append(int(kind.element_count))
                    kind = kind.element_type.get_canonical()
                return self.bits(kind), sizes
        return 0, []

    def reached(self, name: str) -> set[str]:
        found, new = {name}, {name}
        while new:
            new = {w for f in new for w in re.findall(r"\b\w+\b", self.bodies[f])
                   if w in self.functions} - found
            found |= new
        return found

    # Pragmas

    def apply(self, p: Pragma, at: int, scopes: list[Scope], index: int,
              before: dict[int, list[str]], after: dict[int, list[str]], end: int | None) -> str:
        """The generic line for this place; or none, after adding one to another place."""
        s = scopes[index]
        k = dict(p.keys)

        def dropped() -> str:
            line = f"#pragma hlsbridge vitis {' '.join(p.text.split())}"
            if end is None or s.braces:
                return line
            after.setdefault(index, []).append(line)
            return ""

        def take(key: str, default: str | None = None) -> str:
            value = k.pop(key, default)
            if value is None:
                raise ReadError(f"'{p.text}' has no {key}")
            return value

        def finish(line: str) -> str:
            left = " ".join(f"{a}={b}" if b else a for a, b in k.items())
            if left:  # for each port
                return "\n".join(f"{x}\n#pragma hlsbridge vitis_extra {left}" for x in line.split("\n"))
            return line

        def for_scope(line: str) -> str:
            before.setdefault(index, []).append(finish(line))
            return ""

        def in_loop(line: str) -> str:
            if s.kind == "function":
                return dropped()
            text = self.source.text[s.body[0] + 1:at]
            text = re.sub(rb"//[^\n]*|/\*.*?\*/", b"", HLS_PRAGMA.sub(b"", text), flags=re.DOTALL)
            if end is not None and s.braces and not text.strip():
                return finish(line)
            after.setdefault(index, []).append(finish(line))
            return ""

        choice = re.match(r"(?i)if\s*(\(.*)", p.text)
        if choice:
            text, depth = choice.group(1), 0
            for close, letter in enumerate(text):
                depth += (letter == "(") - (letter == ")")
                if depth == 0:
                    break
            holds = self.value(text[:close + 1])
            if holds is not None:
                return self.apply(parse_pragma(text[close + 1:]), at, scopes, index, before, after,
                                  end) if holds else ""
        if p.name in HINTS:
            return dropped()
        if p.name == "pipeline":
            if "off" in k:
                return dropped()
            if "ii" not in k:  # the tool picks the best one that keeps the clock
                k["auto_ii"] = ""
            return for_scope(f"#pragma hls_pipeline_init_interval {take('ii', '1')}")
        if p.name == "unroll":
            if "off" in k:
                return dropped()
            if s.kind == "function":
                raise ReadError("unroll outside a loop")
            return for_scope(f"#pragma hls_unroll {take('factor', 'yes')}")
        if p.name == "inline":
            if s.kind != "function":
                raise ReadError("inline must be directly in a function")
            if "off" in k:
                k.pop("off")
                return finish("#pragma hlsbridge noinline")
            return for_scope("#pragma hls_design inline")
        if p.name == "dataflow":
            if s.kind == "function":
                self.dataflow.add(s.name)
            return finish("#pragma hlsbridge dataflow")
        if p.name == "loop_tripcount":
            top = take("max")
            return in_loop(f"#pragma hlsbridge tripcount min = {take('min', '0')} max = {top}")
        if p.name == "dependence":
            false = take("dependent", "true").lower() == "false"
            if not false or k.pop("type", "inter") != "inter" or "variable" not in k:
                return dropped()
            if "direction" in k:  # the generic form means every direction
                return dropped()
            return in_loop(f"#pragma hlsbridge no_inter_dep var = {take('variable')}")
        if p.name == "interface":
            if "depth" in k:
                for port in k.get("port", "").split(","):
                    self.sizes[s.name, port] = k["depth"]
            return self.interface(k, take, finish, dropped)
        if p.name in ("array_partition", "array_reshape", "aggregate", "stream", "bind_storage"):
            return self.variable(p.name, k, take, finish, dropped, at, scopes, end is not None)
        raise ReadError(f"unknown pragma '{p.text}'")

    def interface(self, k: dict[str, str], take: Any, finish: Any, dropped: Any) -> str:
        if "mode" not in k:
            return str(dropped())
        mode, ports = take("mode").lower(), take("port").split(",")
        if mode in ("ap_ctrl_hs", "ap_ctrl_chain"):
            return str(dropped())
        rest = ""
        if mode == "m_axi":
            kind = "m_axi"
            rest = f" bundle = {take('bundle', 'gmem')}"
            if "depth" in k:
                rest += f" depth = {take('depth')}"
            offset = take("offset", "slave").lower()
            rest += " offset = off" if offset == "off" else ""
            if offset == "direct":
                k["offset"] = "direct"
        elif mode == "s_axilite":
            kind = "control"
            if k.get("bundle", "control") == "control":
                k.pop("bundle", None)
        elif mode == "ap_ctrl_none":
            kind = "none"
        elif mode in ("ap_fifo", "ap_memory", "bram", "axis"):
            kind = {"ap_fifo": "fifo", "axis": "stream"}.get(mode, "memory")
            k.pop("depth", None)  # for co-simulation
        elif mode in WIRES:
            kind = "wire"
            rest = f" protocol = {mode[3:]}"
            k.pop("depth", None)
        else:
            raise ReadError(f"unknown interface '{mode}'")
        return str(finish("\n".join(f"#pragma hlsbridge interface {kind} port = {port}{rest}"
                                    for port in ports)))

    def variable(self, kind: str, k: dict[str, str], take: Any, finish: Any, dropped: Any, at: int,
                 scopes: list[Scope], in_place: bool) -> str:
        var = take("variable")
        function = max((s for s in scopes if s.kind == "function" and s.body[0] <= at < s.body[1]),
                       key=lambda s: s.body[0])
        kinds = self.clang.CursorKind
        name = re.split(r"[.\[]", var)[0]
        found = [c for c in self.walk(function.cursor)
                 if c.kind in (kinds.VAR_DECL, kinds.PARM_DECL) and c.spelling == name]
        if kind == "stream":
            if not found or not re.search(r"(stream|channel)<", found[0].type.get_canonical().spelling):
                return str(dropped())
            if "depth" not in k:
                return str(finish(""))
            k.pop("type", None)
            self.sizes[function.name, var] = k["depth"]
            line = f"stream var = {var} depth = {take('depth')}"
        elif kind == "aggregate":
            line = f"aggregate var = {var}"
        elif kind == "bind_storage":
            core = re.fullmatch(r"(R[AO]M_\w+?)(?:_(BRAM|LUTRAM|URAM))?", k.pop("core", ""), re.IGNORECASE)
            if core:  # the older RESOURCE pragma
                k["type"] = core.group(1)
                k.update({"impl": core.group(2)} if core.group(2) else {})
            if "type" not in k:
                return str(dropped())
            line = f"storage var = {var} type = {take('type').lower()}"
            line += f" impl = {take('impl').lower()}" if "impl" in k else ""
        else:
            line = "partition" if kind == "array_partition" else "reshape"
            line += f" var = {var} dim = {take('dim', '1')}"
            shape = take("type", "complete").lower()
            if shape != "complete":
                line += f" type = {shape} factor = {take('factor')}"
        line = finish("#pragma hlsbridge " + line)
        if not found or found[0].kind == kinds.PARM_DECL:
            return str(line)
        declared = self.declaration(function, found[0])
        if in_place and declared <= at:
            return str(line)
        self.source.insert(declared, "\n" + line)
        return ""

    def declaration(self, function: Scope, variable: Any) -> int:
        """The end of a variable's declaration. Splits ``int a[4], b[4];``."""
        for statement in self.walk(function.cursor):
            if statement.kind != self.clang.CursorKind.DECL_STMT:
                continue
            variables = list(statement.get_children())
            if variable not in variables:
                continue
            start, end = int(statement.extent.start.offset), int(statement.extent.end.offset)
            if len(variables) > 1:
                text = self.source.text
                base = text[start:variables[0].location.offset].decode().rstrip()
                kept = base.rstrip("*& \t\n")
                # Each comma between two declarators becomes the end of one statement.
                for a, b in zip(variables, variables[1:]):
                    comma = text.index(b",", a.extent.end.offset, b.location.offset)
                    edit = (comma, comma + 1, f";\n{kept}".encode())
                    if edit not in self.source.edits:
                        self.source.edits.append(edit)
            return end
        raise ReadError(f"cannot find the declaration of '{variable.spelling}'")

    def check_all_used(self) -> None:
        for number, directive in enumerate(self.directives):
            if number not in self.used_directives and directive.pragma.name not in HINTS:
                raise ReadError(f"directive '{directive.pragma.text}': no such function or loop")
            if number not in self.used_directives:
                self.notes.append(f"project file: '{directive.pragma.text}' is not converted")
        missing = [t for t in self.tops if t not in self.found_tops]
        if missing:
            raise ReadError(f"no definition of the top function '{missing[0]}'")
