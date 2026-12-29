# SPDX-License-Identifier: MIT
"""Rewrites what only Vitis has: hls::task, split and merge channels, streams of blocks and burst_maxi.

For the other tools they become plain functions, streams and pointers, before Clang reads the code. A task f
becomes a call of a function f_task that runs f all the time; in a C test, hls_tasks.h does that."""
from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple

from hlsaxi import blank, pieces
from hlskernel import angles, closing
from hlsprepare import Files
from hlsprepare import Text as Prepared
from hlsread import OWN_HEADERS, SOURCES
from hlsvendor import Text

WORDS = re.compile(r"\bhls_thread_local\b|\bHLS_TASK\w*\b|\bhls\s*::\s*(?:task|split|merge|stream_of_blocks|write_lock|read_lock|"
                   r"burst_maxi|autorestart|m_axi_buf|ap_(?:hs|vld|ack|none)\s*<)|\bHLS_TOP_\w+|\bburst_maxi\s*<|\bstream_of_blocks\s*<")
KEPT = r"(?:\b(?:hls_thread_local|static|thread_local)\s+)?"
TASK = re.compile(KEPT + r"\b(?:hls\s*::\s*)?task\s+(\w+)\s*(\(|\[)")
JUNCTION = re.compile(KEPT + r"\b(?:hls\s*::\s*)?(split|merge)\s*::\s*(round_robin|load_balance)\s*<")
BLOCKS = re.compile(r"\b(?:hls\s*::\s*)?stream_of_blocks\s*<")
LOCK = re.compile(r"\b(?:hls\s*::\s*)?(read|write)_lock\s*<")
BURST = re.compile(r"\b(?:hls\s*::\s*)?burst_maxi\s*<")
MEMORY = re.compile(r"\b(?:hls\s*::\s*)?m_axi_buf\s*<")
TOP = re.compile(r"\bHLS_TOP_(TASK|AUTORESTART)\s*\(\s*(\w+)\s*,")
WIRES = re.compile(r"\bhls\s*::\s*ap_(hs|vld|ack|none)\s*<")
MACROS = {"HLS_TASK": "hls_thread_local hls::task", "HLS_TASK_STREAM": "hls_thread_local hls::stream",
          "HLS_TASK_STREAM_OF_BLOCKS": "hls_thread_local hls::stream_of_blocks",
          "HLS_TASK_MERGE": "hls_thread_local hls::merge", "HLS_TASK_SPLIT": "hls_thread_local hls::split"}


def used(text: str) -> bool:
    return WORDS.search(text) is not None


class Tasks:
    """All files of a design. ``endless`` are the functions that never end."""

    def __init__(self, root: Path, sources: list[Path], files: Files, target: str, tops: Sequence[str] = ()) -> None:
        self.target = target
        self.top_functions = [t.removesuffix("::top") for t in tops]
        self.endless: dict[str, list[bool]] = {}  # and which arguments are references
        self.notes: list[str] = []
        self.threads = False  # the C test has threads of its own
        self.files: dict[Path, tuple[str, list[int]]] = {}
        for file in root.resolve().rglob("*"):
            if file.suffix in SOURCES and file.is_file() and file.name not in OWN_HEADERS:
                known = files.get(file)
                code = known.code if known else file.read_text(errors="surrogateescape")
                self.files[file] = code, known.lines if known else list(range(1, code.count("\n") + 2))
        named = {Path(n).name for code, _ in self.files.values() for n in re.findall(r"#[ \t]*include\s*[<\"]([^>\"\n]+)", code)}
        design = {s.resolve() for s in sources}
        self.files = {f: c for f, c in self.files.items() if f in design or f.name in named}
        self.found = any(used(code) for code, _ in self.files.values())
        self.made: dict[str, str] = {}  # the text of each function that runs another one all the time

    def has_tops(self) -> bool:
        return any(TOP.search(blank(code)) for code, _ in self.files.values())

    def simplify(self, files: Files) -> Files:
        """The files, with the changed ones."""
        out = dict(files)
        if not self.found:
            return out
        self.tops()
        self.memories()
        for step in (self.macros, self.wires, self.bursts, self.locks, self.junctions, self.tasks) if self.target != "vitis" else ():
            for file, (code, lines) in self.files.items():
                t = Text(file.name, code)
                step(t)
                if t.edits:
                    self.files[file] = t.result(), self.lines(t, lines)
        if self.target == "altera" and self.endless:
            for file, (code, lines) in self.files.items():
                for top in self.top_functions:
                    t = Text(file.name, self.files[file][0])
                    if Regions(t, self.endless, [c for c, _ in self.files.values()]).flatten(top):
                        self.files[file] = t.result(), self.lines(t, self.files[file][1])
        for file, (code, lines) in self.files.items():
            if file not in files or files[file].code != code:
                out[file] = Prepared(code, lines)
        return out

    @staticmethod
    def lines(t: Text, lines: list[int]) -> list[int]:
        """The original line of each new line."""
        out, at = [lines[0]], 0
        for start, end, new in sorted(t.edits, key=lambda e: e[0]):
            first = t.code.count("\n", 0, at)
            here = t.code.count("\n", 0, start)
            out += lines[first + 1:here + 1] + [lines[here]] * new.count("\n")
            at = end
        return out + lines[t.code.count("\n", 0, at) + 1:]

    def tops(self) -> None:
        """HLS_TOP_TASK(f, ...) and HLS_TOP_AUTORESTART(f, ...) -> functions. One that restarts without end gets a task."""
        kinds = {m.group(2): m.group(1) for code, _ in self.files.values() for m in TOP.finditer(blank(code))}
        plain = "".join(blank(code) for code, _ in self.files.values())
        self.threads = re.search(r"\bstd\s*::\s*thread\b", plain) is not None
        endless = {f for f, kind in kinds.items() if kind == "TASK" or any(
            re.search(rf"\b{o}\s*(?:\.\s*launch\s*)?\(\s*-\s*1\b", plain) for o in re.findall(rf"\b{f}\s+(\w+)\s*;", plain))}
        once = self.read_once(endless) if self.target == "altera" else set()  # there a kernel without end gets numbers when it starts

        def by_value(f: str, argument: str) -> str:
            name = re.search(r"&\s*(\w+)$", argument)
            return argument.replace("&", " ") if name and (f, name.group(1)) in once else argument
        for file, (code, lines) in self.files.items():
            t = Text(file.name, code)
            for m in re.finditer(r"\bhls\s*::\s*autorestart\b(?=[^;]*\(\s*-\s*1\b)", t.plain):
                raise t.error(m.start(), "hls::autorestart without end is supported only with HLS_TOP_AUTORESTART")
            for m in TOP.finditer(t.plain):
                close = closing(t.plain, t.plain.index("(", m.start()))
                t.replace(m.start(), close, f"void {m.group(2)}(" + ", ".join(
                    by_value(m.group(2), t.code[a:b]) for a, b in pieces(t.code, t.plain.index("(", m.start()))[1:]) + ")")
            for f, kind in kinds.items():
                for m in re.finditer(rf"\b{f}\s*::\s*top\s*\(", t.plain):
                    end = closing(t.plain, m.end() - 1)
                    brace = re.compile(r"\s*\{").match(t.plain, end)
                    if f not in endless or not brace:
                        t.replace(m.start(), m.end(), f"{f}(")
                        continue
                    stop = closing(t.plain, brace.end() - 1)
                    given = [t.code[a:b] for a, b in pieces(t.code, m.end() - 1)]
                    names = [n.group(1) for a in given if (n := re.search(r"(\w+)\s*(?:\[[^\]]*\]\s*)*$", a))]
                    given = [by_value(f, a) for a in given]
                    # What is about the ports stays with the top function.
                    moved = [p for p in re.finditer(r"^[ \t]*#[ \t]*pragma[ \t]+HLS[ \t]+(?:interface|stable)\b[^\n]*\n",
                                                    t.code[brace.end():stop], re.MULTILINE | re.IGNORECASE)]
                    for p in moved:
                        t.replace(brace.end() + p.start(), brace.end() + p.end(), "\n")
                    t.replace(m.start(), m.end(), f"{f}_run(")
                    t.replace(stop, stop, f"\nvoid {f}({', '.join(given)}) {{\n{''.join(p.group() for p in moved)}"
                              f"    hls_thread_local hls::task run({f}_run, {', '.join(names)});\n}}\n")
                for m in re.finditer(rf"\b{f}\s+(\w+)\s*;", t.plain):
                    beside = self.threads and f not in endless
                    t.replace(m.start(), m.end(), f"hls_tasks::runs {m.group(1)};" if beside else "")
                    self.launches(t, m.group(1), f, kind == "AUTORESTART", f in endless, beside)
            if t.edits:
                self.files[file] = t.result(), self.lines(t, lines)
        for f in sorted(set(kinds) - endless):
            self.notes.append(f"{f}: it starts itself again (HLS_TOP_AUTORESTART): connect that around the block")

    def read_once(self, functions: set[str]) -> set[tuple[str, str]]:
        """Functions and their arguments that are references to numbers which they do not change."""
        found = set()
        for code, _ in self.files.values():
            plain = blank(code)
            for m in re.finditer(r"\b(\w+)\s*::\s*top\s*\(", plain):
                end = closing(plain, m.end() - 1)
                if m.group(1) not in functions or not re.match(r"\s*\{", plain[end:]):
                    continue
                body = plain[end:closing(plain, plain.index("{", end))]
                for a, b in pieces(code, m.end() - 1):
                    name = re.fullmatch(r"[\w\s:]+&\s*(\w+)", code[a:b])
                    n = name.group(1) if name else ""
                    if n and not re.search(rf"\b{n}\s*(?:[-+*/%&|^]|<<|>>)?=(?!=)|(?:\+\+|--)\s*{n}\b|\b{n}\s*(?:\+\+|--)", body):
                        found.add((m.group(1), n))
                        self.notes.append(f"{m.group(1)}: it reads '{n}' only once, when it starts")
        return found

    @staticmethod
    def launches(t: Text, name: str, function: str, counted: bool, endless: bool, beside: bool) -> None:
        """What the C test does with a top function's object."""
        for m in re.finditer(rf"\b{name}\s*(?:\.\s*(\w+)\s*)?\(", t.plain):
            close = closing(t.plain, m.end() - 1)
            given = [t.code[a:b] for a, b in pieces(t.code, m.end() - 1)]
            if m.group(1) in (None, "launch"):
                count = given.pop(0) if counted else ""
                loop = "" if endless else f"for (int hls_run = 0; hls_run < ({count}); hls_run++) "
                text = f"{loop}{function}({', '.join(given)})"
                t.replace(m.start(), close, f"{name}.launch([&] {{ {text}; }})" if beside and m.group(1) else text)
            elif beside and m.group(1) == "wait_for_done":
                pass
            elif m.group(1) == "wait_for_done" and not endless:
                t.replace(m.start(), close, "")
            elif m.group(1) == "is_done":
                t.replace(m.start(), close, "false" if endless else "true")
            else:
                raise t.error(m.start(), f"cannot read '{m.group(1)}' of a top function that starts itself")

    def memories(self) -> None:
        """m_axi_buf<T, ...> buf, memory with a register for the place to use -> T* buf_base and a stream of places.

        In the C test it is an hls_test_memory<T>, whose base and offset go to the top function."""
        if not any(MEMORY.search(blank(code)) for code, _ in self.files.values()):
            return
        places: dict[str, dict[int, bool]] = {}  # functions, which of their arguments these are, and with a size
        for code, _ in self.files.values():
            t = Text("", code)
            for m in MEMORY.finditer(t.plain):
                kinds, end = self.template(t, m.end())
                name = re.compile(r"\s*&?\s*(\w+)\s*[,)]").match(t.plain, end)
                body = next(((f, a, b) for f, a, b in t.functions if self.head(t, a) <= m.start() < a), None)
                if name and body and re.search(rf"\b{name.group(1)}\s*\.\s*(?:read_offset|burst|read_size|base|offset)\b", t.plain[body[1]:body[2]]):
                    at = t.plain.rindex(body[0], 0, m.start())
                    index = next(i for i, (a, b) in enumerate(pieces(t.code, t.plain.index("(", at))) if a <= m.start() < b)
                    places.setdefault(body[0], {})[index] = len(kinds) > 2 and kinds[2] == "true"
        for file, (code, lines) in self.files.items():
            t = Text(file.name, code)
            expanded: dict[tuple[int, int], set[str]] = {}
            for m in MEMORY.finditer(t.plain):
                kinds, end = self.template(t, m.end())
                around = self.call_around(t.plain, m.start())
                index = next((i for i, (a, b) in enumerate(pieces(t.code, around[1])) if a <= m.start() < b), -1) if around else -1
                if not around or index not in places.get(around[0], {}):
                    t.replace(m.start(), end, f"hls_test_memory<{kinds[0]}, hls::stream<size_t>>")
                    continue
                name = re.compile(r"\s*&?\s*(\w+)").match(t.plain, end)
                n = name.group(1) if name else ""
                t.replace(m.start(), name.end() if name else end, f"{kinds[0]}* {n}_base, hls::stream<size_t>& {n}_offset" + (
                    f", size_t {n}_size" if places[around[0]][index] else ""))
                inside = next(((a, b) for _, a, b in t.functions if self.head(t, a) <= m.start() < a), None)
                if inside:
                    expanded.setdefault(inside, set()).add(n)
            for (start, stop), names in expanded.items():
                for n in names:
                    for u in re.finditer(rf"\b{n}\s*\.\s*(\w+)(\s*\(\s*\))?", t.plain[start:stop]):
                        new = {"read_offset": f"({n}_base + {n}_offset.read())", "read_size": f"{n}_size",
                               "base": f"{n}_base", "size": f"{n}_size"}.get(u.group(1))
                        if u.group(1) in ("base", "size") and u.group(2) or new is None:
                            raise t.error(start + u.start(), f"cannot read m_axi_buf::{u.group(1)}")
                        t.replace(start + u.start(), start + u.end(), new)
                    for p in re.finditer(rf"^[ \t]*#[ \t]*pragma\b[^\n]*\b{n}\s*\.\s*(\w+)[^\n]*", t.code[start:stop], re.MULTILINE):
                        line = "" if p.group(1) == "offset" else re.sub(rf"\b{n}\s*\.\s*", f"{n}_", p.group())
                        t.replace(start + p.start(), start + p.end(), line)
            for f, arguments in places.items():
                for m in re.finditer(rf"(?<![\w:.])(?<!void ){f}\s*\(", t.plain):
                    if any(a <= m.start() < b for a, b, _ in t.edits):
                        continue
                    for i, (a, b) in enumerate(pieces(t.code, m.end() - 1)):
                        given = t.code[a:b].strip()
                        if i in arguments:
                            own = next((s for s, names in expanded.items() if s[0] <= m.start() < s[1] and given in names), None)
                            join = "_" if own else "."
                            t.replace(a, b, f" {given}{join}base, {given}{join}offset" + (f", {given}{join}size" if arguments[i] else ""))
            for m in re.finditer(r"\bstd\s*::\s*(?:this_thread\s*::\s*(?=sleep_for\b)|(?=thread\b))", t.plain):
                t.replace(m.start(), m.end(), "hls_tasks::")
            if t.edits:
                self.files[file] = t.result(), self.lines(t, lines)
        for f in places:
            self.notes.append(f"{f}: its places in memory (hls::m_axi_buf) come from a stream now, one for each read_offset(). "
                              "The original reads a register, which may change at any time")

    @staticmethod
    def call_around(plain: str, at: int) -> tuple[str, int] | None:
        """The name and the bracket of the call or declaration whose arguments are at a place."""
        depth = 0
        for i in range(at - 1, -1, -1):
            depth += (plain[i] in ")]}") - (plain[i] in "([{")
            if depth < 0:
                name = re.search(r"(\w+)\s*$", plain[:i]) if plain[i] == "(" else None
                return (name.group(1), i) if name else None
            if depth == 0 and plain[i] == ";":
                return None
        return None

    def wires(self, t: Text) -> None:
        """Ports with some of a stream's wires become streams."""
        for m in WIRES.finditer(t.plain):
            t.replace(m.start(), m.end(), "hls::stream<")
            note = f"{t.name}: a port with ap_{m.group(1)} is a stream now, with wires in both directions" + (
                ". Give it a value for each read: the original reads what is there at that time" if m.group(1) == "none" else "")
            if m.group(1) != "hs" and note not in self.notes:
                self.notes.append(note)

    @staticmethod
    def macros(t: Text) -> None:
        for m in re.finditer(r"\bHLS_TASK(?:_\w+)?\b", t.plain):
            if m.group() in MACROS:
                t.replace(m.start(), m.end(), MACROS[m.group()])

    def body(self, t: Text, at: int) -> tuple[str, int, int]:
        """The function whose arguments or body are at a place."""
        for name, start, end in t.functions:
            if self.head(t, start) <= at < end:
                return name, start, end
        raise t.error(at, "expected this in a function")

    @staticmethod
    def head(t: Text, body: int) -> int:
        """Where the declaration of a function starts, with its template line."""
        at = next(m.start() for m in re.finditer(r"\b\w+\s*\(", t.plain[:body]) if re.fullmatch(
            r"\s*(?:const\s*)?\{", t.plain[closing(t.plain, m.end() - 1):body]))
        before = max(t.plain.rfind(c, 0, at) for c in ";{}") + 1
        return before + len(t.plain[before:]) - len(t.plain[before:].lstrip())

    @staticmethod
    def template(t: Text, at: int) -> tuple[list[str], int]:
        """The arguments of the '<' that ends before a place, and where they end."""
        end = angles(t.plain, at - 2)
        if not end:
            raise t.error(at, "cannot read these template arguments")
        found, depth, start = [], 0, at
        for i in range(at, end):
            depth += (t.plain[i] in "<([") - (t.plain[i] in ">)]")
            if (t.plain[i] == "," and depth == 0) or i == end - 1:
                found.append(t.code[start:i].strip())
                start = i + 1
        return found, end

    def bursts(self, t: Text) -> None:
        """burst_maxi<T> p -> T* p, with p[next place] for each read and write."""
        for m in BURST.finditer(t.plain):
            (kind, *_), end = self.template(t, m.end())
            name = re.compile(r"\s*&?\s*(\w+)?").match(t.plain, end)
            assert name
            if not re.compile(r"\s*[,)=]").match(t.plain, name.end()):
                raise t.error(m.start(), "cannot read this burst_maxi: expected an argument of a function")
            t.replace(m.start(), name.end(), f"{kind}* {name.group(1) or ''}".rstrip())
            place = next(((a, b) for _, a, b in t.functions if self.head(t, a) <= m.start() < a), None)
            if place is None or not name.group(1):
                continue
            p, (start, stop) = name.group(1), place
            uses: dict[str, set[str]] = {"read": set(), "write": set()}
            for c in re.finditer(rf"\b{p}\s*\.\s*(\w+)\s*\(", t.plain[start:stop]):
                at, method = start + c.start(), c.group(1)
                open_, close = start + c.end() - 1, closing(t.plain, start + c.end() - 1)
                given = [t.code[a:b] for a, b in pieces(t.code, open_)]
                kind_ = "read" if method.startswith("read") else "write"
                if method in ("read_request", "write_request") and len(given) == 2:
                    t.replace(at, open_, f"{p}_{kind_}s.request")
                    uses[kind_].add("request")
                elif method == "read" and not given:
                    t.replace(at, close, f"{p}[{p}_reads.next()]")
                    uses["read"].add("next")
                elif method == "write" and len(given) == 1:
                    t.replace(at, open_ + 1, f"{p}[{p}_writes.next()] = ")
                    t.replace(close - 1, close, "")
                    uses["write"].add("next")
                elif method == "write_response" and not given:
                    t.replace(at, close, "")
                else:
                    raise t.error(at, f"cannot read burst_maxi::{method} with these arguments")
            for way, found in uses.items():
                if len(found) == 1:
                    raise t.error(m.start(), f"burst_maxi '{p}': the requests and the data of its {way}s are in different functions")
                if found:
                    t.replace(start, start, f" hls_burst<> {p}_{way}s;")

    def locks(self, t: Text) -> None:
        """stream_of_blocks<B> -> stream<hls_block<B>>; a lock is one element, read at its start or written at its end."""
        for m in BLOCKS.finditer(t.plain):
            (kind, *depth), end = self.template(t, m.end())
            t.replace(m.start(), end, f"hls::stream<{', '.join([f'hls_block<{kind}>', *depth])}>")
        for m in LOCK.finditer(t.plain):
            (kind, *_), end = self.template(t, m.end())
            name = re.compile(r"\s*(\w+)\s*\(").match(t.plain, end)
            if not name:
                raise t.error(m.start(), "cannot read this lock")
            close = closing(t.plain, name.end() - 1)
            stream = t.code[name.end():close - 1].strip()
            if m.group(1) == "read":
                t.replace(m.start(), close, f"hls_block<{kind}> {name.group(1)} = {stream}.read()")
                continue
            t.replace(m.start(), close, f"hls_block<{kind}> {name.group(1)}")
            depth_, at = 0, close
            while depth_ >= 0:
                depth_ += (t.plain[at] in "{") - (t.plain[at] in "}")
                at += 1
            jump = re.search(r"\b(?:return|continue|break|goto)\b", t.plain[close:at])
            if jump:
                raise t.error(close + jump.start(), f"cannot read '{jump.group()}' while a write_lock is held")
            t.replace(at - 1, at - 1, f"{stream}.write({name.group(1)}); ")

    def junctions(self, t: Text) -> None:
        """split and merge -> streams, and a function between them."""
        for m in JUNCTION.finditer(t.plain):
            (kind, n, *depths), end = self.template(t, m.end())
            name = re.compile(r"\s*(\w+)\s*(?:\([^()]*\)\s*)?;").match(t.plain, end)
            if not name:
                raise t.error(m.start(), "cannot read this channel")
            s, split, way = name.group(1), m.group(1) == "split", m.group(2)
            depth = f", {depths[0]}" if depths and way == "round_robin" and depths[0] != "0" else (
                f", {depths[0]}" if depths else "")
            function, start, stop = self.body(t, m.start())
            many, one = ("out", "in") if split else ("in", "out")
            t.replace(m.start(), name.end(), f"static hls::stream<{kind}{depth}> {s}_{one}; static hls::stream<{kind}{depth}> "
                                             f"{s}_{many}[{n}]; hls_thread_local hls::task {s}_runs({function}_{s}, {s}_in, {s}_out);")
            step = "out[i].write(in.read());" if split else "out.write(in[i].read());"
            if way == "load_balance" and not split:
                step = (f"{kind} v; if (in[i].read_nb(v)) {{ out.write(v); }}" if self.target == "altera" else
                        "if (!in[i].empty()) { out.write(in[i].read()); }")
            if way == "load_balance" and split:
                self.notes.append(f"{t.name}: '{s}' gives each output an element in turn; the original gives it to one that has room")
            types = [f"hls::stream<{kind}>& in", f"hls::stream<{kind}>& out"]
            types[split] = f"hls::stream<{kind}> {many}[{n}]"
            t.replace(self.head(t, start), self.head(t, start), f"""void {function}_{s}({', '.join(types)}) {{
    for (int i = 0; i < {n}; i++) {{
#pragma HLS PIPELINE II = 1
        {step}
    }}
}}
""")
            for u in re.finditer(rf"\b{s}\s*\.\s*(in|out)\b", t.plain[start:stop]):
                t.replace(start + u.start(), start + u.end(), f"{s}_{u.group(1)}")

    def tasks(self, t: Text) -> None:
        arrays: dict[str, tuple[int, int]] = {}
        heads: dict[int, str] = {}
        regions: dict[int, int] = {}

        def call(at: int, open_: int) -> tuple[int, str]:
            close = closing(t.plain, open_)
            given = [t.code[a:b] for a, b in pieces(t.code, open_)]
            head = self.head(t, next(s for _, s, e in t.functions if s <= at < e))
            regions[next(s for _, s, e in t.functions if s <= at < e)] = head
            wrapper = self.wrapper(t, at, given[0])
            if wrapper not in self.made:
                self.made[wrapper] = t.name
                heads[head] = heads.get(head, "") + self.function(t, at, given[0], wrapper)
            elif self.made[wrapper] != t.name:
                raise t.error(at, f"two files start tasks with '{given[0]}'")
            arguments = re.search(r"<.*>$", given[0], re.DOTALL)
            return close, f"{wrapper}{arguments.group() if arguments else ''}({', '.join(given[1:])})"
        starts: list[tuple[int, int]] = []  # a task, and the bracket before its function
        for m in TASK.finditer(t.plain):
            if m.group(2) == "[":
                end = t.plain.index(";", m.end())
                name, start, stop = self.body(t, m.start())
                arrays[m.group(1)] = start, stop
                t.replace(m.start(), end + 1, "")
            else:
                starts.append((m.start(), m.end() - 1))
        for name, (start, stop) in arrays.items():
            for m in re.finditer(rf"\b{name}\s*\[", t.plain[start:stop]):
                bracket = closing(t.plain, start + m.end() - 1)
                if t.plain[bracket:bracket + 1] == "(":
                    starts.append((start + m.start(), bracket))
        for at, open_ in sorted(starts):
            close, text = call(at, open_)
            t.replace(at, close, text)
        for at, text in heads.items():
            t.replace(at, at, text)
        for start in regions:
            stop = next(e for _, s, e in t.functions if s == start)
            if not re.search(r"#[ \t]*pragma[ \t]+HLS[ \t]+dataflow\b", t.code[start:stop], re.IGNORECASE):
                t.replace(start, start, "\n#pragma HLS DATAFLOW\n")
        for m in re.finditer(r"\bhls_thread_local\b", t.plain):
            if not any(a <= m.start() < b for a, b, _ in t.edits):
                t.replace(m.start(), m.end(), "static")

    @staticmethod
    def wrapper(t: Text, at: int, function: str) -> str:
        name = re.fullmatch(r"&?\s*(?:\w+\s*::\s*)*(\w+)\s*(?:<.*>)?", function, re.DOTALL)
        if not name:
            raise t.error(at, f"cannot read a task that runs '{' '.join(function.split())[:40]}': expected a function's name")
        return f"{name.group(1)}_task"

    def function(self, t: Text, at: int, function: str, wrapper: str) -> str:
        """A function that runs another one all the time."""
        name = wrapper[:-len("_task")]
        for code in [t.code, *(c for c, _ in self.files.values())]:
            plain = blank(code)
            for m in re.finditer(rf"\bvoid\s+{name}\s*\(", plain):
                close = closing(plain, m.end() - 1)
                if not re.compile(r"\s*[;{]").match(plain, close):
                    continue
                template = re.search(r"\btemplate\s*<[^;{}()]*>\s*(?:inline\s+|static\s+)*$", plain[:m.start()])
                arguments = [code[a:b] for a, b in pieces(code, m.end() - 1)]
                names, kept, streams = [], [], []
                for a in arguments:
                    last = re.search(r"(\w+)\s*(?:\)\s*)?(?:\[[^\]]*\]\s*)*$", a.split("=")[0])
                    if not last:
                        break
                    names.append(last.group(1))
                    kept.append(("&" if "&" in a else "") + last.group(1))
                    streams += [("*" if "[" in a and "&" not in a else "") + last.group(1)] * ("stream" in a or "&" in a)
                if len(names) < len(arguments):
                    continue  # a declaration without names
                self.endless[wrapper] = [k.startswith("&") for k in kept]
                inner = f"{function.lstrip('& ')}({', '.join(names)});"
                forever = f"""    while (true) {{
        {inner}
    }}
"""
                if self.target != "altera":  # there it is a kernel in the C test too
                    forever = f"""#ifdef HLS_C_TEST
    hls_tasks::start_once([{', '.join(kept)}]() mutable {{ {inner} }}{''.join(', ' + s for s in streams)});
#else
{forever}#endif
"""
                return f"""{plain[template.start():m.start()].strip() + chr(10) if template else ''}void {wrapper}({', '.join(arguments)}) {{
{forever}}}
"""
        raise t.error(at, f"cannot find the function '{name}', which a task runs")


class Call(NamedTuple):
    name: str
    template: str  # with its < and >
    given: list[str]


class Regions:
    """For Altera: endless tasks in a function below the top function.

    A kernel that ends cannot hold a function that never ends. So the top function gets the streams of such functions
    and starts their tasks, and each other call in them becomes a function without end too: it waits for a start, runs once
    and says so. What is left of the top function gives the starts and waits for the ends."""

    def __init__(self, t: Text, endless: dict[str, list[bool]], texts: list[str]) -> None:
        self.t, self.endless = t, endless
        self.aliases: dict[str, str] = {}  # other names of stream types
        for text in map(blank, texts):
            for m in re.finditer(r"\btypedef\s+(hls\s*::\s*stream\s*<[^;{}]*>)\s*(\w+)\s*;|\busing\s+(\w+)\s*=\s*(hls\s*::\s*stream\s*<[^;{}]*>)\s*;", text):
                self.aliases[m.group(2) or m.group(3)] = m.group(1) or m.group(4)
        self.bodies = {name: (start, end) for name, start, end in t.functions}
        self.streams: list[str] = []  # declarations for the top function
        self.starts: list[str] = []  # calls of functions without end
        self.functions: list[str] = []
        self.known: dict[tuple[str, tuple[str, ...]], tuple[list[str], list[str]]] = {}

    def reaches(self, name: str, seen: frozenset[str] = frozenset()) -> bool:
        """Whether a function starts endless ones, itself or in others."""
        if name in self.endless:
            return True
        if name not in self.bodies or name in seen:
            return False
        start, end = self.bodies[name]
        return any(self.reaches(n, seen | {name}) for n in re.findall(r"\b(\w+)\s*(?:<[^;{}()]*>\s*)?\(", self.t.plain[start:end]))

    def spelled(self, code: str) -> str:
        return re.sub(r"\b\w+\b", lambda m: self.aliases.get(m.group(), m.group()), code)

    def arguments(self, name: str) -> list[str]:
        """The names of a function's arguments; [] if one of them is no stream."""
        start, _ = self.bodies[name]
        at = max(m.end() - 1 for m in re.finditer(rf"\b{name}\s*\(", self.t.plain[:start]))
        found = [re.fullmatch(r"\s*hls\s*::\s*stream\s*<.*>\s*&\s*(\w+)\s*", self.spelled(self.t.code[a:b]), re.DOTALL) for a, b in pieces(self.t.code, at)]
        return [m.group(1) for m in found if m] if all(found) else []

    def calls(self, name: str) -> tuple[list[Call], dict[str, tuple[str, str]]] | None:
        """The calls in a function that has nothing else but streams, which come with their types and depths."""
        start, end = self.bodies[name]
        code = self.t.code[start:end - 1]
        depths = dict(re.findall(r"#[ \t]*pragma[ \t]+HLS[ \t]+stream\b[^\n]*?\bvariable\s*=\s*(\w+)[^\n]*?\bdepth\s*=\s*(\w+)", code, re.IGNORECASE))
        text = re.sub(r"^[ \t]*#[^\n]*", "", re.sub(r"//[^\n]*|/\*.*?\*/", "", code, flags=re.DOTALL), flags=re.MULTILINE)
        calls: list[Call] = []
        streams: dict[str, tuple[str, str]] = {}
        for part in text.split(";"):
            part = self.spelled(" ".join(part.split()))
            declared = re.fullmatch(r"(?:static )?hls ?:: ?stream ?<(.*)> ?(\w+(?: ?, ?\w+)*)", part)
            call = re.fullmatch(r"(\w+) ?(<.*>)? ?\((.*)\)", part)
            if declared:
                streams |= {n.strip(): (declared.group(1), depths.get(n.strip(), "2")) for n in declared.group(2).split(",")}
            elif call and re.fullmatch(r"[\w, ]*", call.group(3)):
                calls.append(Call(call.group(1), call.group(2) or "", [g.strip() for g in call.group(3).split(",")]))
            elif part:
                return None
        return calls, streams

    def region(self, call: Call, names: dict[str, str]) -> tuple[list[str], list[str]] | None:
        """Moves a function's tasks to the top function. The signals that start its other calls and tell their ends."""
        key = call.name + call.template, tuple(names.get(g, g) for g in call.given)
        if key in self.known:
            return self.known[key]
        found, arguments = self.calls(call.name), self.arguments(call.name)
        start, _ = self.bodies[call.name]
        head = self.t.plain[max(self.t.plain.rfind(c, 0, start - 1) for c in ";}") + 1:start]
        types = re.findall(r"(?:typename|class|\w+)\s+(\w+)\s*(?=[,>=])", re.search(r"\btemplate\s*<(.*?>)", head, re.DOTALL).group(1)  # type: ignore
                           ) if "template" in head else []
        if not found or not arguments or len(arguments) != len(call.given) or any(
                re.search(rf"\b{x}\b", self.t.plain[start:self.bodies[call.name][1]]) for x in types):
            return None
        calls, streams = found
        prefix = f"{call.name}_{len(self.known)}"
        self.known[key] = [], []
        inner = {**dict(zip(arguments, key[1])), **{s: f"{prefix}_{s}" for s in streams}}
        for s, (kind, depth) in streams.items():
            self.streams.append(f"    static hls::stream<{kind}> {prefix}_{s};\n#pragma HLS STREAM variable={prefix}_{s} depth={depth}\n")
        for i, c in enumerate(calls):
            if any(g not in inner for g in c.given):
                return None
            given = [inner[g] for g in c.given]
            if c.name in self.endless:
                self.starts.append(f"    {c.name}{c.template}({', '.join(given)});\n")
            elif self.reaches(c.name):
                below = self.region(c, inner)
                if below is None:
                    return None
                for mine, its in zip(self.known[key], below):
                    mine += its
            else:
                run, of = f"{prefix}_{c.name}_{i}", self.arguments(c.name) if c.name in self.bodies else []
                if not of:
                    return None
                at = max(m.end() - 1 for m in re.finditer(rf"\b{c.name}\s*\(", self.t.plain[:self.bodies[c.name][0]]))
                declared = ", ".join(self.t.code[a:b].strip() for a, b in pieces(self.t.code, at))
                self.functions.append(f"""void {run}({declared}, hls::stream<bool>& hls_go, hls::stream<bool>& hls_done) {{
    while (true) {{
        const bool go = hls_go.read();
        {c.name}{c.template}({', '.join(of)});
        hls_done.write(go);
    }}
}}
""")
                self.endless[run] = [True] * (len(of) + 2)
                self.streams.append(f"    static hls::stream<bool> {run}_go, {run}_done;\n")
                self.starts.append(f"    {run}({', '.join([*given, f'{run}_go', f'{run}_done'])});\n")
                self.known[key][0].append(f"{run}_go")
                self.known[key][1].append(f"{run}_done")
        return self.known[key]

    def flatten(self, top: str) -> bool:
        if top not in self.bodies or not self.reaches(top):
            return False
        start, end = self.bodies[top]
        code = self.t.code[start:end - 1]
        if any(re.search(rf"\b{e}\s*[<(]", code) for e in self.endless) or re.search(
                r"#[ \t]*pragma[ \t]+HLS[ \t]+dataflow\b", code, re.IGNORECASE):
            return False  # its own tasks are kernels already
        ports = self.arguments(top)
        body, at = "", 0
        plain = self.t.plain[start:end - 1]
        for m in re.finditer(r"\b(\w+)\s*(<[^;{}()]*>)?\s*\(([^;{}()]*)\)\s*;", plain):
            if not self.reaches(m.group(1)):
                continue
            signals = self.region(Call(m.group(1), " ".join((m.group(2) or "").split()), [g.strip() for g in m.group(3).split(",")]), {p: p for p in ports})
            if signals is None:
                return False
            body += code[at:m.start()] + "{\n" + "".join(f"        {s}.write(true);\n" for s in signals[0]) + "".join(
                f"        {s}.read();\n" for s in signals[1]) + "    }"
            at = m.end()
        body += code[at:]
        # Only one kernel can use a pipe.
        plain = blank(body)
        taken = " ".join(self.starts)
        if not self.starts or any(re.search(rf"\b{p}\b", re.sub(r"^[ \t]*#[^\n]*", "", plain, flags=re.MULTILINE)) and re.search(rf"\b{p}\b", taken)
                                  for p in ports) or not ports:
            return False
        signals_ = [n for s in self.streams if "<bool>" in s for n in re.findall(r"(\w+_(?:go|done))\b", s)]
        pragmas = "".join(re.findall(r"^[ \t]*#[ \t]*pragma[ \t]+HLS[ \t]+interface\b[^\n]*\n", body, re.MULTILINE | re.IGNORECASE))
        rest = body.replace(pragmas, "") if pragmas else body
        before = Tasks.head(self.t, start)
        self.t.replace(before, before, "".join(self.functions) + f"void {top}_control({', '.join(f'hls::stream<bool>& {s}' for s in signals_)}) {{{rest}}}\n")
        self.t.replace(start, end - 1, f"\n{pragmas}#pragma HLS DATAFLOW\n{''.join(self.streams)}{''.join(self.starts)}    {top}_control({', '.join(signals_)});\n")
        # Nothing calls these any more.
        gone = {name.split("<")[0] for name, _ in self.known}
        for name in gone:
            others = [r for f, r in self.bodies.items() if f not in gone and f != top]
            if not any(re.search(rf"\b{name}\b", self.t.plain[a:b]) for a, b in others):
                self.t.replace(Tasks.head(self.t, self.bodies[name][0]), self.bodies[name][1], "")
        return True
