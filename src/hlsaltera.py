# SPDX-License-Identifier: MIT
"""Translate SYCL kernels for Altera's FPGAs to Vitis HLS, which hlsread.py reads.

A kernel becomes a top function: pipes turn into streams that it gets as arguments, captured values and
members into ports. The code around it stays as the C test and runs with hls_sycl.h."""
from __future__ import annotations

import ctypes
import re
import tempfile
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, NamedTuple

from hlsaxi import blank, pieces
from hlskernel import closing
from hlsread import OWN, SOURCES, ReadError, load_clang, resolved
from hlssycl import Simple, behind, constant_value, constants
from hlsvendor import CATAPULT_NAMES, HEADERS, Text, numbers, slices

HOST_HEADER = "hls_sycl.h"
KERNELS = "kernels.cpp"
SYCL_HEADERS = (
    "sycl/sycl.hpp", "CL/sycl.hpp", "sycl/ext/intel/fpga_extensions.hpp", "sycl/ext/altera/fpga_extensions.hpp",
    "sycl/ext/intel/prototype/pipes_ext.hpp", "sycl/ext/intel/prototype/interfaces.hpp",
    "sycl/ext/intel/experimental/pipes.hpp", "sycl/ext/intel/experimental/task_sequence.hpp",
    "sycl/ext/altera/experimental/pipes.hpp", "sycl/ext/altera/experimental/task_sequence.hpp",
    "sycl/ext/oneapi/device_global/device_global.hpp", "sycl/ext/intel/fpga_device_selector.hpp",
    "sycl/ext/oneapi/experimental/annotated_arg/annotated_arg.hpp",
    "sycl/ext/oneapi/experimental/annotated_ptr/annotated_ptr.hpp")
INCLUDE = re.compile(r'^[ \t]*#[ \t]*include[ \t]*[<"]([^>"]+)[>"][^\n]*\n', re.MULTILINE)
KEPT_HEADERS = {"algorithm", "array", "cmath", "math.h", "cstddef", "stddef.h", "cstdint", "stdint.h", "limits", "limits.h", "climits",
                "tuple", "type_traits", "utility"}
ATTRIBUTE = re.compile(r"\[\[((?:[^\[\]]|\[[^\[\]]*\])*)\]\]")
ITEM = re.compile(r"\s*(?:(?:intel|altera|sycl|hlsbridge)\s*::\s*)?(\w+)\s*")
VECTOR = r"\b(?:sycl::)?(float|double|u?(?:char|short|int|long))(2|3|4|8|16)\b"
PIPE = "sycl::ext::intel::pipe"
# Attributes about speed or area without a counterpart in Vitis; the tool decides.
ONLY_HINTS = {"kernel_args_restrict", "speculated_iterations", "max_interleaving", "max_reinvocation_delay", "nofusion",
              "max_concurrency", "singlepump", "doublepump", "max_replicates", "simple_dual_port", "private_copies", "merge",
              "force_pow2_depth", "bank_bits", "scheduler_target_fmax_mhz", "use_stall_enable_clusters", "bankwidth",
              "max_global_work_dim", "no_global_work_offset", "maybe_unused", "fallthrough", "likely", "unlikely", "nodiscard"}
STARTS = re.compile(r"[\w.\s]*?(?:\.|->)\s*(?:template\s+)?single_task\b")
FOREVER = re.compile(r"(?:while\s*\(\s*(?:1|true)\s*\)|for\s*\(\s*;\s*;\s*\))")


def names_outside(text: str) -> str:
    """'F<class Id>' in a function also declares Id, but only there. The kernels stand outside, so Id is declared there."""
    plain = blank(text)
    found: dict[str, int] = {}
    stack: list[tuple[str, int]] = []
    head = 0
    for m in re.finditer(r"[;{}]|^[ \t]*#[^\n]*\n|(?<=[<,])\s*class\s+(\w+)\s*(?=[,>])", plain, re.MULTILINE):
        if m.group(1):
            before = re.search(r"(\w+)\s*<[^;{}<>]*$", plain[:m.start()])
            around = next((q for q in stack if q[0] != "namespace"), None)
            if around and around[0] == "function" and before and before.group(1) not in ("single_task", "parallel_for", "template"):
                found.setdefault(m.group(1), around[1])
            continue
        if m.group() == "{":
            words = plain[head:m.start()]
            kind = "namespace" if re.search(r"\bnamespace\b|\bextern\s*\"", words) else "function" if "(" in words else "class"
            stack.append((kind, head))
        elif m.group() == "}":
            stack = stack[:-1]
        head = m.end()
    for name, at in sorted(found.items(), key=lambda q: -q[1]):
        if not re.search(rf"\b(?:class|struct)\s+{name}\s*[;{{]", plain):
            at += len(text[at:]) - len(text[at:].lstrip())
            text = f"{text[:at]}class {name}; {text[at:]}"
    return text


class Pipe(NamedTuple):
    name: str  # of the stream
    item: str
    host: str  # how the C test reaches it


class Param(NamedTuple):
    name: str
    declared: str
    pragmas: list[str]
    host: str


class Used(NamedTuple):
    """Pipes of a function: known ones by type, others by the template parameter that names them."""
    known: list[str]
    given: list[tuple[int, str]]


class Spot(NamedTuple):
    file: Path
    start: int
    end: int


def template_arguments(text: str) -> list[str]:
    """'a<b, c<d>>' -> ['b', 'c<d>']."""
    at = text.find("<")
    if at < 0:
        return []
    inside = "(" + text[at + 1:text.rfind(">")] + ")"
    return [inside[a:b].strip() for a, b in pieces(inside, 0)]


class Altera:
    def __init__(self, root: Path, files: dict[Path, str], includes: list[Path], flags: list[str]) -> None:
        self.clang = load_clang()
        self.kinds = self.clang.CursorKind
        self.root, self.includes, self.flags = root.resolve(), includes, flags
        # Clang counts bytes; one byte for each letter makes that the same.
        self.simple = Simple()
        self.simple.names_of(list(files.values()))
        self.files = {f: names_outside(self.simple.text(re.sub(r"[^\x00-\x7f]", "?", t))) for f, t in files.items()}
        self.plain = {f: blank(t) for f, t in self.files.items()}
        self.edits: dict[Path, list[tuple[int, int, str]]] = {f: [] for f in files}  # in kernels
        self.host_edits: dict[Path, list[tuple[int, int, str]]] = {f: [] for f in files}
        self.pipes: dict[str, Pipe] = {}
        self.used: dict[str, Used] = {}  # by function
        self.tops: list[str] = []
        self.kernels: list[tuple[tuple[str, ...], str]] = []  # namespace and text
        self.needed: dict[Spot, Any] = {}
        self.order: list[Any] = []
        self.hints: list[str] = self.simple.hints
        self.chosen: set[Path] = set()
        self.functors: set[Spot] = set()
        self.here: dict[str, str] = {}  # pipes by type, with the names that the kernel at hand uses
        self.with_streams: set[Spot] = set()
        self.done: dict[tuple[Spot, str], str] = {}  # kernel classes with their calls
        self.macros: dict[str, tuple[Spot, str]] = {}
        self.sources: list[Path] = []
        self.connect: list[str] = []
        self.known_names: set[str] = set()  # types around the kernel at hand that Clang resolved
        self.answers: dict[tuple[Spot, tuple[str, ...]], list[list[str]]] = {}
        self.directions: dict[tuple[Spot, str], set[str]] = {}  # of pipes that member functions use
        self.members_done: list[tuple[str, str]] = []

    # Places

    def error(self, c: Any, text: str) -> ReadError:
        file = resolved(c.location.file.name)
        return ReadError(f"{file.relative_to(self.root) if file.is_relative_to(self.root) else file.name}:{c.location.line}: {text}")

    def spot(self, c: Any) -> Spot:
        return Spot(resolved(c.extent.start.file.name), c.extent.start.offset, c.extent.end.offset)

    def text(self, c: Any) -> str:
        s = self.spot(c)
        return self.files[s.file][s.start:s.end]

    def is_own(self, c: Any) -> bool:
        return c.location.file is not None and resolved(c.location.file.name) in self.files

    def walk(self, c: Any) -> Iterator[Any]:
        for x in c.get_children():
            yield x
            yield from self.walk(x)

    def pattern(self, c: Any) -> Any:
        """The template that an instance comes from, or the declaration itself."""
        found = self.clang.conf.lib.clang_getSpecializedCursorTemplate(c)
        return found if found is not None and found.kind != self.kinds.NO_DECL_FOUND and found.location.file is not None else c

    def referred(self, c: Any) -> list[Any]:
        if c.kind == self.kinds.OVERLOADED_DECL_REF:
            lib = self.clang.conf.lib
            return [x for i in range(lib.clang_getNumOverloadedDecls(c)) if (x := lib.clang_getOverloadedDecl(c, i)) is not None]
        return [self.pattern(c.referenced)] if c.referenced is not None and c.kind != self.kinds.NAMESPACE_REF else []

    def outermost(self, c: Any) -> Any:
        """The declaration in a namespace that holds this one."""
        ends = (self.kinds.TRANSLATION_UNIT, self.kinds.NAMESPACE, self.kinds.LINKAGE_SPEC)
        while c.semantic_parent is not None and c.semantic_parent.kind not in ends:
            c = c.semantic_parent
        return c

    def namespace(self, c: Any) -> tuple[str, ...]:
        names: list[str] = []
        c = c.semantic_parent
        while c is not None and c.kind != self.kinds.TRANSLATION_UNIT:
            if c.kind == self.kinds.NAMESPACE:
                names.insert(0, c.spelling)
            c = c.semantic_parent
        return tuple(names)

    def ask(self, block: Any, questions: list[str]) -> list[list[str]]:
        """What names in a template stand for, once for each time that the program uses it. Clang knows: a
        static_assert at the start of the block fails in every copy, and the message has the types."""
        s = self.spot(block)
        whole = (s, tuple(questions))
        if whole in self.answers:
            return self.answers[whole]
        found: list[list[str]] = []
        texts = dict(self.files)
        texts[s.file] = (texts[s.file][:s.start + 1] + f"static_assert(hls_ask<{', '.join(questions)}>::ok);" + texts[s.file][s.start + 1:])
        for path in self.sources:
            for d in self.parse(path, texts).diagnostics:
                m = re.search(r"'hls_ask<(.*)>::ok'", d.spelling, re.DOTALL)
                row = [re.sub(r"^hls_answer<(.*)>$", r"\1", re.sub(r"\b(\d+)U?L*\b", r"\1", a.strip()))
                       for a in template_arguments(f"x<{m.group(1)}>")] if m else []
                if len(row) == len(questions) and row not in found and not any("type-parameter" in a for a in row):
                    found.append(row)
        self.answers[whole] = found
        return found

    def concrete(self, call: Any, code: Any, functor: Any, host: Any) -> list[tuple[dict[str, str], dict[str, str]]]:
        """For each use of the template around a kernel: its arguments, and what the names in the kernel stand for."""
        body = self.operator(functor) if functor is not None else code
        block = next(x for x in body.get_children() if x.kind == self.kinds.COMPOUND_STMT)
        s = self.spot(block)
        owners = [host]
        for c in self.walk(host):
            if c.kind == self.kinds.FUNCTION_TEMPLATE and self.spot(c).start <= s.start < self.spot(c).end:
                owners.append(c)
        types = [p.spelling for o in owners for p in o.get_children() if p.kind == self.kinds.TEMPLATE_TYPE_PARAMETER]
        values = [p.spelling for o in owners for p in o.get_children() if p.kind == self.kinds.TEMPLATE_NON_TYPE_PARAMETER]
        names, questions = self.names_in(block, host)
        variables = list(dict.fromkeys(
            c.referenced.spelling for c in self.walk(block) if c.kind == self.kinds.DECL_REF_EXPR and c.referenced is not None
            and c.referenced.kind in (self.kinds.VAR_DECL, self.kinds.PARM_DECL) and self.is_own(c.referenced)
            and self.outermost(c.referenced) == host and not s.start <= self.spot(c.referenced).start < s.end))
        asked = [*types, *(f"hls_answer<{v}>" for v in values), *questions, *(f"decltype({v})" for v in variables)]
        found = []
        for row in self.ask(block, asked):
            given = dict(zip([*types, *values], row))
            rest = dict(zip([*names, *(f"decltype({v})" for v in variables)], row[len(given):]))
            found.append((given, {**given, **{k: v for k, v in rest.items() if k not in given}}))
        return found

    def names_in(self, block: Any, host: Any) -> tuple[list[str], list[str]]:
        """Names of types from around some code in a template, and how to ask for them."""
        s = self.spot(block)
        text = self.plain[s.file][s.start:s.end]
        names = [re.sub(r"\s+", "", m.group(1)) for m in re.finditer(r"(?<![\w:])(\w+(?:\s*::\s*\w+)*?)\s*::\s*\w+\s*\(", text)
                 if not re.match(r"(?:std|sycl|hls|ext|fpga_tools)\b", m.group(1))]
        inside = {c.spelling for c in self.walk(block) if c.kind in (self.kinds.TYPE_ALIAS_DECL, self.kinds.TYPEDEF_DECL)}
        for c in self.walk(host):
            if c.kind in (self.kinds.TYPE_ALIAS_DECL, self.kinds.TYPEDEF_DECL) and c.spelling not in inside and re.search(
                    rf"(?<![\w:]){re.escape(c.spelling)}\b(?!\s*::)", text):
                names.append(c.spelling)
        names = [n for n in dict.fromkeys(names) if n.split("::")[0] not in inside]
        return names, [("typename " if "::" in n else "") + n for n in names]

    def member_calls(self, block: Any, env: dict[str, str], add: Any) -> None:
        """X::f(...), where X is a class template whose function f uses pipes: f becomes a function that gets the streams."""
        s = self.spot(block)
        for name, value in env.items():
            m = re.match(r"((?:\w+::)*)(\w+)<", value)
            if "pipe<" in value.split("<")[0] + "<" or not m or name.startswith("decltype"):
                continue
            pattern = next((c for t in self.order for c in ([t] if t.kind != self.kinds.NAMESPACE else self.walk(t))
                            if c.kind == self.kinds.CLASS_TEMPLATE and c.spelling == m.group(2) and c.is_definition()), None)
            if pattern is None:
                continue
            for use in re.finditer(rf"(?<![\w:]){re.escape(name)}\s*::\s*(\w+)\s*\(", self.plain[s.file][s.start:s.end]):
                at, end = s.start + use.start(), closing(self.plain[s.file], s.start + use.end() - 1)
                n = len(pieces(self.files[s.file], s.start + use.end() - 1)) if self.files[s.file][s.start + use.end():end - 1].strip() else 0
                function = next((c for c in pattern.get_children() if c.kind == self.kinds.CXX_METHOD and c.spelling == use.group(1)
                                 and len(list(c.get_arguments())) == n), None)
                body = next((x for x in function.get_children() if x.kind == self.kinds.COMPOUND_STMT), None) if function else None
                if body is None:
                    continue
                types = [p.spelling for p in pattern.get_children() if p.kind == self.kinds.TEMPLATE_TYPE_PARAMETER]
                values = [p.spelling for p in pattern.get_children() if p.kind == self.kinds.TEMPLATE_NON_TYPE_PARAMETER]
                order = [p.spelling for p in pattern.get_children() if p.spelling in types + values]
                names, questions = self.names_in(body, pattern)
                mine = dict(zip(order, template_arguments(value)))
                row = next((r for r in self.ask(body, [*types, *(f"hls_answer<{v}>" for v in values), *questions])
                            if r[:len(order)] == [mine.get(x) for x in types + values]), None)
                if row is None:
                    raise ReadError(f"{s.file.name}: cannot tell what '{name}::{use.group(1)}' stands for")
                inner = dict(zip([*types, *values, *names], row))
                b = self.spot(body)
                before = len(self.edits[b.file])
                kept, self.here = self.here, {v: k for k, v in inner.items() if "pipe<" in v}
                used = self.pipes_in(body, inner)
                self.here = kept
                if not used:
                    continue
                back = {v: k for k, v in inner.items() if "pipe<" in v}
                for key in used:
                    self.directions.setdefault((s, key), set()).update({self.direction(body, key, inner)})
                    if key not in self.here and key in back:  # the C test needs a public name for it
                        public = "hls_" + re.sub(r"\W+", "_", back[key])
                        c = self.spot(pattern)
                        edit = (c.end - 1, c.end - 1, f"public:\nusing {public} = {'typename ' if '::' in back[key] else ''}{back[key]};\n")
                        if edit not in self.host_edits[c.file]:
                            self.host_edits[c.file].append(edit)
                        self.here[key] = f"{name}::{public}"
                    add(key)
                text = self.emit(b.start, b.end, b.file)
                del self.edits[b.file][before:]
                label = f"{name.replace('::', '_')}_{use.group(1)}_{n}"
                streams = [f"hls::stream<{self.item(k)}>& {self.pipes[k].name}" for k in used]
                head = self.files[b.file][self.spot(function).start:b.start]
                head = re.sub(rf"\b{use.group(1)}\s*\(", lambda _: label + "(" + ", ".join(streams) + (", " if n else ""),
                              re.sub(r"\bstatic\s+", "", head), count=1)
                written = self.plain_type(head + text, {k: v for k, v in inner.items() if "pipe<" not in v and "::" not in k})
                if (label, written) not in self.members_done:
                    if any(x == label for x, _ in self.members_done):
                        raise ReadError(f"{s.file.name}: two kernels use different classes with the name '{name}'")
                    self.members_done.append((label, written))
                    self.kernels.append(((), "static " + written.strip() + "\n"))
                self.edits[s.file].append((at, s.start + use.end(), label + "(" + ", ".join(self.pipes[k].name for k in used) + (", " if n else "")))

    def parse(self, path: Path, texts: dict[Path, str] | None = None) -> Any:
        with tempfile.TemporaryDirectory() as d:
            for header in SYCL_HEADERS:
                Path(d, header).parent.mkdir(parents=True, exist_ok=True)
                Path(d, header).write_text(f'#include "{HOST_HEADER}"\n')
            for vendor in ("intel", "altera"):
                folder = Path(d, f"sycl/ext/{vendor}/ac_types")
                folder.mkdir(parents=True)
                for kind in ("ac_int", "ac_fixed", "ac_fixed_math"):
                    (folder / f"{kind}.hpp").write_text(f"#include <{kind.removesuffix('_math')}.h>\n")
            Path(d, "hls_stream.h").write_text(
                '#pragma once\n#include "hls_types.h"\nnamespace hls {\ntemplate <class T, int D = 0>\nstruct stream : channel<T> {};\n}\n')
            tree = self.clang.Index.create().parse(
                str(path), args=["-x", "c++", "-std=c++20", "-Wno-everything", f"-I{d}", f"-I{OWN}",
                                 *(f"-I{i}" for i in self.includes), "-DHLS_SYCL_NAMESPACE=sycl", "-DHLS_TYPES_STAND_IN",
                                 "-D__AP_INT_SPECIAL_H__", "-D__AP_FIXED_SPECIAL_H__", *self.flags,
                                 *(["-ferror-limit=0", "-fno-access-control"] if texts else [])],
                unsaved_files=[(str(f), t) for f, t in (texts or self.files).items()],
                options=self.clang.TranslationUnit.PARSE_DETAILED_PROCESSING_RECORD)
        for d_ in tree.diagnostics if texts is None else ():
            if d_.severity >= self.clang.Diagnostic.Error:
                where = Path(str(d_.location.file)).name
                raise ReadError(f"{where}:{d_.location.line}: {d_.spelling}")
        return tree

    # Kernels

    def read(self, path: Path) -> None:
        tree = self.parse(path)
        own = [c for c in tree.cursor.get_children() if self.is_own(c)]
        self.choose(tree)
        for c in own:
            if c.kind == self.kinds.MACRO_DEFINITION:
                self.macros[c.spelling] = self.spot(c), self.text(c)
        self.order += [c for c in own if c.kind != self.kinds.MACRO_DEFINITION]
        for c in own:
            for call in self.walk(c):
                if call.kind == self.kinds.CALL_EXPR and self.is_own(call) and self.starts_kernel(call):
                    self.kernel(call)

    def starts_kernel(self, call: Any) -> bool:
        """Whether this is the call itself, not one that goes on with .wait()."""
        text = blank(self.text(call))
        m = STARTS.match(text)
        if not m:
            return False
        at, depth = m.end(), 0
        while at < len(text) and (depth or text[at] != "("):
            depth += (text[at] == "<") - (text[at] == ">")
            at += 1
        return at < len(text) and closing(text, at) == len(text)

    def choose(self, tree: Any) -> None:
        """Kernels keep only the code of the #if branches that the given macros select."""
        class Ranges(ctypes.Structure):
            _fields_ = [("count", ctypes.c_uint), ("ranges", ctypes.POINTER(self.clang.SourceRange))]
        library = self.clang.conf.lib
        library.clang_getSkippedRanges.restype = ctypes.POINTER(Ranges)
        library.clang_getSkippedRanges.argtypes = [self.clang.TranslationUnit, self.clang.File]
        included = {resolved(i.include.name) for i in tree.get_includes()} | {resolved(tree.spelling)}
        for file in [f for f in self.files if f in included and f not in self.chosen]:
            self.chosen.add(file)
            skipped = library.clang_getSkippedRanges(tree, tree.get_file(str(file))).contents
            spans = [(r.start.offset, r.end.offset) for r in (skipped.ranges[i] for i in range(skipped.count))]
            spans += [m.span() for m in re.finditer(r"^[ \t]*#[ \t]*(?:if|ifdef|ifndef|elif|else|endif)\b[^\n]*", self.files[file], re.MULTILINE)]
            at = -1
            for start, end in sorted(spans):
                if start <= at:
                    if end > at:
                        self.edits[file][-1] = (self.edits[file][-1][0], end, "")
                else:
                    self.edits[file].append((start, end, ""))
                at = max(at, end)

    def envs(self, host: Any) -> list[dict[str, str]]:
        """The template arguments that a host function is called with."""
        if host.kind != self.kinds.FUNCTION_TEMPLATE:
            return [{}]
        names = [p.spelling for p in host.get_children() if p.kind in (
            self.kinds.TEMPLATE_TYPE_PARAMETER, self.kinds.TEMPLATE_NON_TYPE_PARAMETER)]
        place = self.spot(host)
        head = template_arguments(self.files[place.file][place.start:self.template_end(place)])
        defaults = [h.partition("=")[2].strip() for h in head]
        found: list[dict[str, str]] = []
        for file, plain in self.plain.items():
            for m in re.finditer(rf"\b{re.escape(host.spelling)}\s*<", plain):
                end = m.end()
                depth = 1
                while depth and end < len(plain):
                    depth += (plain[end] == "<") - (plain[end] == ">")
                    end += 1
                if not re.match(r"\s*\(", plain[end:]):
                    continue
                given = template_arguments(self.files[file][m.start():end])
                if len(given) < len(names) == len(defaults) and all(defaults[len(given):]):
                    given += defaults[len(given):]
                caller = next((self.outermost(c) for c in self.order if c.kind == self.kinds.FUNCTION_TEMPLATE and self.spot(c).file == file
                               and self.spot(c).start <= m.start() < self.spot(c).end), None)
                for outer in self.envs(caller) if caller is not None and caller != host else [{}]:
                    values = [self.simple_type(self.plain_type(self.local_pipe(g, caller), outer)) for g in given]
                    if caller is not None and any(c.kind in (self.kinds.TYPE_ALIAS_DECL, self.kinds.TYPEDEF_DECL) and c.spelling in values
                                                  and "PipeAt" not in self.text(c) for c in self.walk(caller)):
                        raise self.error(caller, "cannot tell the types that this function gives to a template")
                    for numbers_ in self.unrolled(values, file, m.start()):
                        env = dict(zip(names, numbers_))
                        if len(env) == len(names) and env not in found:
                            found.append(env)
        for env in self.deduced(host, names):
            if env not in found:
                found.append(env)
        if not found:
            raise self.error(host, f"cannot tell the template arguments of '{host.spelling}', which starts a kernel")
        return found

    def local_pipe(self, name: str, caller: Any) -> str:
        """The type of a pipe that a function template declares."""
        for c in self.walk(caller) if caller is not None and re.fullmatch(r"\w+", name) else ():
            if c.kind == self.kinds.TYPE_ALIAS_DECL and c.spelling == name:
                m = re.search(r"\bpipe\s*<.*>", self.text(c), re.DOTALL)
                return "sycl::" + " ".join(m.group().split()) if m else name
        return next((key for c in self.order if c.kind in (self.kinds.TYPE_ALIAS_DECL, self.kinds.TYPEDEF_DECL) and c.spelling == name
                     and (key := self.pipe_key(c.underlying_typedef_type))), name)

    def deduced(self, host: Any, names: list[str]) -> Iterator[dict[str, str]]:
        """The template arguments of calls that do not name them."""
        definition = [p for p in host.get_children() if p.kind == self.kinds.PARM_DECL]
        for top in self.order:
            if top == host or host.spelling not in self.text(top):
                continue
            for call in self.walk(top):
                if call.kind != self.kinds.CALL_EXPR or not re.match(
                        rf"(?:\w+\s*::\s*)*{re.escape(host.spelling)}\s*\(", self.text(call)):
                    continue
                instance = call.referenced
                if instance is not None and instance.kind == self.kinds.FUNCTION_DECL and instance.get_num_template_arguments() == len(names):
                    kinds = [instance.get_template_argument_type(i).get_canonical().spelling for i in range(len(names))]
                    if all(kinds):
                        yield {n: self.plain_type(k, {}) for n, k in zip(names, kinds)}
                    continue
                # Inside a template: compare the declarations of parameters and variables.
                text = self.text(call)
                given = [text[a:b].strip() for a, b in pieces(text, text.index("("))]
                variables = {x.spelling: re.sub(r"\s+", "", self.text(x).partition(x.spelling)[0])
                             for x in self.walk(top) if x.kind in (self.kinds.PARM_DECL, self.kinds.VAR_DECL)}
                env: dict[str, str] = {}
                for p, g in zip(definition, given):
                    form = re.escape(re.sub(r"\s+", "", self.text(p).partition(p.spelling)[0]))
                    for n in names:
                        form = re.sub(rf"\b{n}\b", r"([\\w:<>,]+)", form, count=1)
                        m = re.fullmatch(form, variables.get(g.partition("[")[0], "")) if "(" in form else None
                        if m:
                            env[n] = m.group(1)
                            break
                if len(env) == len(names):
                    for outer in self.envs(top):
                        yield {n: self.simple_type(self.plain_type(k, outer)) for n, k in env.items()}

    def simple_type(self, name: str) -> str:
        """The C type of a name for a number, which the file with the kernel may not know."""
        if not re.fullmatch(r"\w+", name):
            return name
        kinds = {c.underlying_typedef_type.get_canonical().spelling for top in self.order for c in [top, *(
            self.walk(top) if re.search(rf"\b{name}\s*=|\b{name}\s*;", self.text(top)) else ())]
            if c.kind in (self.kinds.TYPE_ALIAS_DECL, self.kinds.TYPEDEF_DECL) and c.spelling == name}
        only = next(iter(kinds)) if len(kinds) == 1 else ""
        return only if re.fullmatch(r"(?:(?:unsigned|signed|char|short|int|long|float|double)\s*)+|hls_vec<[\w ]+, \d+>", only) else name

    def unrolled(self, values: list[str], file: Path, at: int) -> list[list[str]]:
        """One list for each round, if a value is the counter of an UnrolledLoop around the call."""
        for i, value in enumerate(values):
            loops = [m for m in re.finditer(rf"\bUnrolledLoop\s*<([^;{{}}]*?)>\s*\(\s*\[[^\]]*\]\s*\(\s*auto\s+{re.escape(value)}\s*\)",
                                            self.plain[file][:at]) if closing(self.plain[file], self.plain[file].index("(", m.end(1))) > at]
            if loops:
                bounds = [self.number(b) for b in template_arguments(f"x<{loops[-1].group(1)}>")]
                return [x for n in range(*bounds) for x in self.unrolled([*values[:i], str(n), *values[i + 1:]], file, at)]
        return [values]

    def number(self, text: str) -> int:
        """The value of a constant expression."""
        for _ in range(20):
            names = re.findall(r"\b[A-Za-z_]\w*\b", text)
            if not names:
                break
            given = next((f.partition("=")[2] or "1" for f in self.flags if re.match(rf"-D\s*{names[0]}(?:=|$)", f)), None)
            for c in self.order if given is None else ():
                if c.kind == self.kinds.VAR_DECL and c.spelling == names[0]:
                    m = re.search(r"(?:=\s*|\{)([^{}]+?)\}?$", self.text(c), re.DOTALL)
                    given = m.group(1) if m else None
            if given is None and names[0] in self.macros:
                given = self.macros[names[0]][1].partition(names[0])[2].strip()
            if given is None:
                break
            text = re.sub(rf"\b{names[0]}\b", f"({given})", text)
        if not re.fullmatch(r"[\d\s()+*%-]+", text):
            raise ReadError(f"cannot tell the value of '{text}'")
        return int(eval(text, {"__builtins__": {}}))  # only digits and signs

    def template_end(self, place: Spot) -> int:
        """Behind the 'template <...>' that starts at a place."""
        plain = self.plain[place.file]
        end = plain.find("<", place.start) + 1
        depth = 1
        while depth and end < place.end:
            depth += (plain[end] == "<") - (plain[end] == ">")
            end += 1
        return end

    def kernel(self, call: Any) -> None:
        code = list(call.get_children())[-1]
        if self.outermost(self.around(call)).spelling in ("Autorun_impl", "SubmitOneComputeUnit"):  # hlssycl.py replaces its uses
            return
        functor = None
        while code.kind != self.kinds.LAMBDA_EXPR:
            inner = [x for x in code.get_children() if x.kind.is_expression()]
            record = code.type.get_canonical().get_declaration()
            if record is not None and record.kind in (self.kinds.STRUCT_DECL, self.kinds.CLASS_DECL) and self.is_own(record) and (
                    record.spelling or "").find("lambda") < 0:
                functor = record
                break
            if code.kind == self.kinds.DECL_REF_EXPR and code.referenced is not None:
                inner = [x for x in code.referenced.get_children() if x.kind.is_expression()]
            if not inner:
                raise self.error(call, "cannot find the code of this kernel")
            code = inner[-1]
        host = self.outermost(self.around(call))
        if functor is not None:
            self.functors.add(self.spot(self.outermost(self.pattern(functor))))
        named = re.match(r"[^(]*?single_task\s*(?=<)", self.plain[self.spot(call).file][self.spot(call).start:])
        label = ""
        if named:
            plain = self.plain[self.spot(call).file][self.spot(call).start + named.end():]
            depth = end = 0
            while depth or not end:
                depth += (plain[end] == "<") - (plain[end] == ">")
                end += 1
            label = plain[1:end - 1].split(",")[-1].strip() if "sycl" in plain[:end] else plain[1:end - 1].strip()
        calls = []
        for given, env in self.uses(call, code, functor, host):
            name = label or (functor.spelling if functor is not None else "")
            for k, v in given.items():
                name = re.sub(rf"\b{re.escape(k)}\b", v, name)
            name = re.sub(r"^class\s+", "", name)
            name = re.sub(r"\W+", "_", name.split("::")[-1] if "<" not in name else name).strip("_") or "kernel"
            if functor is not None and (self.spot(self.pattern(functor)), str(env)) in self.done:
                return  # the same class again: the C test calls the same function
            while name + "_top" in self.tops:
                name += "_again"
            calls.append((given, self.function(name + "_top", call, code, functor, env, host)))
        body = self.operator(functor) if functor is not None else code
        block = next(x for x in body.get_children() if x.kind == self.kinds.COMPOUND_STMT)
        spot = self.spot(block)
        if functor is not None and any(e[0] == spot.start for e in self.host_edits[spot.file]):
            raise self.error(call, "two kernels run the same class; give each its own")
        if functor is not None:
            self.done |= {(self.spot(self.pattern(functor)), str(env)): "" for env, _ in calls}
        lines = calls[0][1]
        if len(calls) > 1 or calls[0][0]:
            lines = ""
            for env, one in calls:
                test = " && ".join(self.is_pipe(k, v) if "pipe<" in v else f"{k} == {v}" if re.fullmatch(r"-?[\w:]+|'.'", v) and self.is_value(host, k)
                                   else f'sycl::is_called<{k}>("{v}")' if self.is_later(v, host) else f"std::is_same_v<{k}, {self.outside(v)}>"
                                   for k, v in env.items())
                lines += ("else " if lines else "") + f"if constexpr ({test}) {{\n{one}\n}}\n"
            lines += f'else {{\nsycl::not_converted("{label}");\n}}\n'
        self.host_edits[spot.file].append((spot.start, spot.end, "{\n" + lines + "\n}"))

    def uses(self, call: Any, code: Any, functor: Any, host: Any) -> list[tuple[dict[str, str], dict[str, str]]]:
        """The template arguments for each use of the code around a kernel, without and with other names."""
        try:
            if host.kind != self.kinds.CLASS_TEMPLATE:
                return [(env, env) for env in self.envs(host)]
        except ReadError:
            if not (found := self.concrete(call, code, functor, host)):
                raise
            return found
        if not (found := self.concrete(call, code, functor, host)):
            raise self.error(call, f"the program never uses '{host.spelling}' with this kernel")
        return found

    def is_pipe(self, name: str, key: str) -> str:
        """The test for a pipe; its type may have a name that the file with the kernel does not know."""
        return f'sycl::is_named<{name}>("{re.split(r"::|class |struct ", template_arguments(key)[0])[-1]}")'

    def outside(self, name: str) -> str:
        """A type with the '::' that it needs where a template argument has the same name."""
        first = re.split(r"\W", name)[0]
        return "::" + name if any(c.spelling == first for c in self.order) else name

    def is_later(self, name: str, host: Any) -> bool:
        """Whether a type is declared behind a kernel, so that the kernel's file does not know its name."""
        if not re.fullmatch(r"(?:\w+::)*\w+", name):
            return False
        places = [i for i, c in enumerate(self.order) if c.spelling == name.split("::")[-1]]
        return bool(places) and min(places) > next((i for i, c in enumerate(self.order) if self.spot(c).start <= self.spot(host).start
                                                    < self.spot(c).end and self.spot(c).file == self.spot(host).file), 0)

    def is_value(self, host: Any, name: str) -> bool:
        return any(p.spelling == name and p.kind == self.kinds.TEMPLATE_NON_TYPE_PARAMETER for o in [host, *(
            c for c in self.walk(host) if c.kind == self.kinds.FUNCTION_TEMPLATE)] for p in o.get_children())

    def around(self, call: Any) -> Any:
        """The declaration that a statement is in."""
        s = self.spot(call)
        inside = [c for t in self.order for c in ([t] if t.kind != self.kinds.NAMESPACE else self.walk(t))
                  if c.kind.is_declaration() and c.extent.start.file is not None and self.spot(c).file == s.file
                  and self.spot(c).start <= s.start < self.spot(c).end and c.kind != self.kinds.NAMESPACE]
        return inside[0]

    def operator(self, functor: Any) -> Any:
        for c in self.pattern(functor).get_children():
            if c.kind == self.kinds.CXX_METHOD and c.spelling == "operator()":
                return c
        raise self.error(functor, "a kernel class needs its operator() in the class")

    def function(self, name: str, call: Any, code: Any, functor: Any, env: dict[str, str], host: Any) -> str:
        """Writes the top function; returns the statement that calls it in the C test."""
        self.tops.append(name)
        whole = self.operator(functor) if functor is not None else code
        block = next(x for x in whole.get_children() if x.kind == self.kinds.COMPOUND_STMT)
        env = dict(env)
        if env:  # pipes that depend on the template arguments
            for c in self.walk(host):
                if c.kind in (self.kinds.TYPE_ALIAS_DECL, self.kinds.TYPEDEF_DECL) and c.spelling not in env:
                    m = re.search(r"\bpipe\s*<.*>", self.text(c), re.DOTALL)
                    if m and any(re.search(rf"\b{re.escape(k)}\b", m.group()) for k in env):
                        env[c.spelling] = self.plain_type(" ".join(m.group().split()), env)
        for key, value in self.pipe_templates(block, env).items():
            env[key] = value
        if functor is not None and functor.type.get_canonical().get_num_template_arguments() > 0:
            params = [p.spelling for p in self.pattern(functor).get_children() if p.kind in (
                self.kinds.TEMPLATE_TYPE_PARAMETER, self.kinds.TEMPLATE_NON_TYPE_PARAMETER)]
            env = dict(zip(params, template_arguments(functor.type.get_canonical().spelling)))
        for k, v in env.items():  # names of pipes and constants that the program gives
            for top in self.order:
                if re.fullmatch(r"\w+", v) and top.spelling == v:
                    if top.kind in (self.kinds.TYPE_ALIAS_DECL, self.kinds.TYPEDEF_DECL) and (
                            key := self.pipe_key(top.underlying_typedef_type)):
                        env[k] = key
                    elif top.kind != self.kinds.FUNCTION_DECL:
                        self.need(top)
                        self.needed[self.spot(top)] = top
        before = {f: len(e) for f, e in self.edits.items()}
        prelude: dict[Spot, str] = {}
        self.known_names = {re.split(r"\W", k)[0] for k in env} if any("::" in k or "decltype(" in k for k in env) else set()
        ports = (self.members(functor, block, prelude, env) if functor is not None else
                 self.captures(code, block, prelude, env))
        self.here = {v: k for k, v in env.items() if "pipe<" in v and "PipeAt<" not in k}
        given = self.pipe_objects(block, env)
        used = self.pipes_in(block, env)
        used += [k for k in given if k not in used]
        for k in used:
            if self.pipes[k].item.endswith("*"):  # the pipe carries addresses in a memory that starts at 0
                memory = self.pipes[k].name + "_memory"
                ports.append(Param(memory, f"{self.pipes[k].item} {memory}", [f"INTERFACE m_axi port={memory} bundle={memory} offset=off"],
                                   f"static_cast<{self.pipes[k].item}>(nullptr)"))
                self.around_it(call, f"'{memory}': the pipe gives addresses in bytes, counted from the start of this port's memory")
        streaming = "streaming_interface" in (self.text(self.pattern(functor)) if functor is not None else self.text(call))
        within = [k for k in used if "hlsbridge::tasks" in self.text(block) and self.direction(block, k, env) == "both"]
        used = [k for k in used if k not in within]
        self.need(block)
        spot = self.spot(block)
        body = self.emit(spot.start + 1, spot.end - 1, spot.file)
        never_ends = self.never_ends(block)
        rounds = functor is not None and functor.spelling in self.simple.endless
        values = functor is None and any("decltype(" in k for k in env) or host.kind == self.kinds.CLASS_TEMPLATE
        aliases = "".join(f"{'typedef ' + v + ' ' + k if (not self.is_value(host, k) if values else self.is_type(functor if functor is not None else host, k)) else f'const auto {k} = {v}'};\n"
                          for k, v in env.items() if "pipe<" not in v and re.fullmatch(r"\w+", k) and re.search(rf"\b{k}\b", body))
        first = "".join(t + "\n" for t in prelude.values())
        first += "".join(f"hls::stream<{self.item(k)}> {self.pipes[k].name};\n" for k in within)
        if never_ends is not None:
            body = self.one_round(block, never_ends)
        pragmas = []
        for key in used:
            pragmas.append(f"INTERFACE axis port={self.pipes[key].name}")
        for p in ports:
            pragmas += [x for x in p.pragmas if not (streaming and "s_axilite" in x)]
            if streaming and p.pragmas == [f"INTERFACE s_axilite port={p.name}"]:
                pragmas.append(f"INTERFACE ap_none port={p.name}")
        rounds = rounds or never_ends is not None
        pragmas += ["INTERFACE ap_ctrl_none port=return"] if rounds else (
            [] if streaming else ["INTERFACE s_axilite port=return"])
        declared = ", ".join([*(f"hls::stream<{self.item(k)}>& {self.pipes[k].name}" for k in used), *(p.declared for p in ports)])
        head = f"void {name}({declared})"
        code_text = f"{head} {{\n" + "".join(f"#pragma HLS {p}\n" for p in pragmas) + aliases + first + body.strip("\n") + "\n}\n"
        self.kernels.append((self.namespace(host if functor is None else self.pattern(functor)), code_text))
        # Each kernel has its own copy of the code, so the next one starts without these changes.
        if functor is not None or len(self.edits[spot.file]) > before[spot.file]:
            self.edits[spot.file] = [e for i, e in enumerate(self.edits[spot.file]) if i < before[spot.file]
                                     or not spot.start <= e[0] < spot.end]
        s = self.spot(host if functor is None else self.outermost(self.pattern(functor)))
        self.host_edits[s.file].append((s.start, s.start, head + ";\n"))
        reads = [k for k in used if self.direction(block, k, env) != "out"]
        writes = [k for k in used if self.direction(block, k, env) != "in"]
        values = ", ".join(f"{p.name} = {p.host}" for p in ports)
        hosts = {k: self.pipes[k].host if "PipeAt<" in self.pipes[k].host else self.here.get(k, self.pipes[k].host) for k in used}
        listed = ["{" + ", ".join(f"&{hosts[k]}::own()" for k in ks) + "}" for ks in (reads, writes)]
        # A round that always reads one value from each pipe gets no more than that.
        plain = blank(body)
        single = {k for k in reads if rounds and len(re.findall(rf"\b{self.pipes[k].name}\b", plain)) == 1
                  and not re.search(r"\b(?:for|while|if|switch)\b|\?|&&|\|\|", plain)}
        passed = ", ".join([*(f"sycl::one_of({hosts[k]}::stream())" if k in single else f"{hosts[k]}::stream()" for k in used), *(p.name for p in ports)])
        return (f"sycl::run({listed[0]}, {listed[1]}, [{values}]() mutable {{ {name}({passed}); }}"
                f"{', true' if rounds else ''});")

    def pipe_templates(self, block: Any, env: dict[str, str]) -> dict[str, str]:
        """P<T> of 'template <class T> using P = pipe<...>' with the pipe that it stands for."""
        found: dict[str, str] = {}
        s = self.spot(block)
        inside = {**{c.spelling: self.text(c).partition("=")[2].strip() for c in self.order if c.kind == self.kinds.VAR_DECL
                     and "constexpr" in self.text(c)}, **constants(self.files[s.file][s.start:s.end]), **env}
        for use in re.finditer(r"\b((?:\w+::)*)(\w+)::PipeAt<([^<>]*)>", self.files[s.file][s.start:s.end]):
            array = next((c for c in self.order if c.kind == self.kinds.TYPE_ALIAS_DECL and c.spelling == use.group(2)), None)
            if array is None or re.fullmatch(r"[\d, ]+", use.group(3)):
                continue
            place = ", ".join(str(constant_value(x, inside)) for x in use.group(3).split(","))
            kind = array.underlying_typedef_type.get_canonical().spelling
            _, item, depth, *_ = template_arguments(kind)
            key = f"{PIPE}<{kind}::StructId<{place}>, {item}, {depth}>"
            found[use.group()] = key
            self.known(key, f"{use.group(1)}{use.group(2)}::PipeAt<{place}>")
        for c in self.order:
            m = re.search(r"\bpipe\s*<.*>", self.text(c), re.DOTALL) if c.kind == self.kinds.TYPE_ALIAS_TEMPLATE_DECL else None
            if not m:
                continue
            names = [p.spelling for p in c.get_children() if p.kind in (
                self.kinds.TEMPLATE_TYPE_PARAMETER, self.kinds.TEMPLATE_NON_TYPE_PARAMETER)]
            for use in re.finditer(rf"\b{re.escape(c.spelling)}\s*<", self.plain[s.file][s.start:s.end]):
                start = s.start + use.start()
                end = behind(self.plain[s.file], s.start + use.end() - 1)
                written = self.files[s.file][start:end]
                given = [self.plain_type(g, env) for g in template_arguments(written)]
                found[written] = self.plain_type(" ".join(m.group().split()), dict(zip(names, given)))
        return found

    def is_type(self, owner: Any, name: str) -> bool:
        return any(p.spelling == name and p.kind == self.kinds.TEMPLATE_TYPE_PARAMETER for p in self.pattern(owner).get_children())

    def never_ends(self, block: Any) -> Any:
        statements = list(block.get_children())
        if statements and statements[-1].kind in (self.kinds.WHILE_STMT, self.kinds.FOR_STMT) and FOREVER.match(
                self.text(statements[-1])) and not re.search(r"\bbreak\b", self.plain[self.spot(block).file][
                    self.spot(statements[-1]).start:self.spot(statements[-1]).end]):
            return statements[-1]
        return None

    def one_round(self, block: Any, loop: Any) -> str:
        """A kernel without an end is a block that starts again by itself; its variables keep their values."""
        inner = list(loop.get_children())[-1]
        s = self.spot(inner)
        if inner.kind != self.kinds.COMPOUND_STMT or re.search(r"\bcontinue\b", self.plain[s.file][s.start:s.end]):
            raise self.error(loop, "cannot make one round of this endless loop")
        out = ""
        for c in list(block.get_children())[:-1]:
            if c.kind != self.kinds.DECL_STMT:
                raise self.error(c, "expected only declarations before an endless loop")
            text = self.emit(self.spot(c).start, self.spot(c).end, s.file)
            out += (text if re.match(r"\s*(?:static|constexpr|using|typedef)\b", text) else "static " + text) + "\n"
        return out + self.emit(s.start + 1, s.end - 1, s.file)

    # What a kernel gets

    def port(self, c: Any, name: str, kind: Any, about: str, env: dict[str, str]) -> Param:
        """An argument for a captured variable or a member."""
        full = kind.get_canonical()
        declaration = full.get_declaration()
        arguments = template_arguments(full.spelling)
        what = (declaration.spelling if declaration is not None else "") or full.spelling.split("<")[0].split("::")[-1]
        host = name
        pointer = ""
        if what == "accessor":
            pointer = arguments[0] if arguments else self.dependent_item(c, about)
            host = f"sycl::raw({name})"
        elif what in ("annotated_arg", "annotated_ptr"):
            host = f"sycl::raw({name})"
            if not arguments:  # the type depends on a template argument
                arguments = [m.group(1).strip() for m in re.finditer(r"\bannotated_(?:arg|ptr)\s*<\s*([^<>,]+)", about)]
            first = re.search(rf"\bannotated_(?:arg|ptr)\s+{re.escape(name)}\s*[=({{]\s*(\w+)", about)
            for x in self.walk(self.outermost(self.around(c))) if not arguments and first else ():
                if x.kind in (self.kinds.PARM_DECL, self.kinds.VAR_DECL) and x.spelling == first.group(1):  # type: ignore[union-attr]
                    arguments = [re.sub(rf"\b{re.escape(x.spelling)}\s*(?:=.*)?$", "", self.text(x), flags=re.DOTALL).strip()]
            if not arguments:
                raise self.error(c, f"cannot tell the type of '{name}'")
            item = arguments[0] + (" *" if what == "annotated_ptr" else "")
            if not item.endswith("*"):
                return Param(name, f"{self.plain_type(item, env)} {name}", [
                    f"INTERFACE {'ap_none' if re.search(r'conduit|stable', about) else 's_axilite'} port={name}"], host)
            pointer = item[:-1].strip()
        elif full.kind == self.clang.TypeKind.POINTER:
            pointer = full.get_pointee().spelling
            if "type-parameter" in pointer:
                pointer = kind.get_pointee().spelling or pointer
        elif full.kind == self.clang.TypeKind.LVALUEREFERENCE:  # captured by value all the same
            return self.port(c, name, full.get_pointee(), about, env)
        elif full.kind == self.clang.TypeKind.CONSTANTARRAY or "sycl::" in full.spelling:
            raise self.error(c, f"cannot make a port of '{name}' with the type {full.spelling[:150]}")
        if not pointer:
            text = kind.spelling if "type-parameter" in full.spelling else full.spelling
            return Param(name, f"{self.plain_type(re.sub(r'^const ', '', text), env)} {name}",
                         [f"INTERFACE s_axilite port={name}"], host)
        place = re.search(r"buffer_location\s*<\s*([^<>]+?)\s*>", about)
        bundle = "gmem" + (re.sub(r"\W+", "_", place.group(1)) if place else "")
        fixed = " offset=direct" if "conduit" in about else " offset=slave"
        return Param(name, f"{self.plain_type(pointer, env)}* {name}", [
            f"INTERFACE m_axi port={name} bundle={bundle}{fixed}",
            *([] if "conduit" in about else [f"INTERFACE s_axilite port={name}"])], host)

    def known_port(self, r: Any, kind: str) -> Param:
        """An argument for a captured variable whose type Clang named."""
        kind = self.plain_type(re.sub(r"\s*\bconst$|&$", "", re.sub(r"^const (?!.*\*)", "", kind)), {})
        if "sycl::" in kind:
            raise self.error(r, f"cannot make a port of '{r.spelling}' with the type {kind[:150]}")
        if not kind.endswith("*"):
            return Param(r.spelling, f"{kind} {r.spelling}", [f"INTERFACE s_axilite port={r.spelling}"], r.spelling)
        return Param(r.spelling, f"{kind} {r.spelling}", [f"INTERFACE m_axi port={r.spelling} bundle=gmem offset=slave",
                                                          f"INTERFACE s_axilite port={r.spelling}"], r.spelling)

    def dependent_item(self, c: Any, about: str) -> str:
        """The elements of an accessor whose type depends on a template argument: those of its buffer."""
        variables = {x.spelling: x for x in self.walk(self.outermost(self.around(c)))
                     if x.kind in (self.kinds.VAR_DECL, self.kinds.PARM_DECL)}
        first = re.search(r"\baccessor\s+\w+\s*[({]\s*(\w+)", about)
        buffer = self.text(variables[first.group(1)]) if first and first.group(1) in variables else ""
        given = re.search(r"\bbuffer\s*<\s*([^<>,]+)", buffer)
        source = re.search(r"\bbuffer\s+\w+\s*[({]\s*(\w+)\s*[)}]", buffer)
        item = given.group(1).strip() if given else ""
        if not item and source and source.group(1) in variables:
            container = re.search(r"\b(?:vector|array)\s*<\s*([^<>,]+)", self.text(variables[source.group(1)]))
            item = container.group(1).strip() if container else ""
        if not item:
            raise self.error(c, "cannot tell the type of this accessor's elements")
        return ("const " if re.search(r"\bread_only\b", about) else "") + item

    def plain_type(self, text: str, env: dict[str, str]) -> str:
        for k, v in env.items():
            text = re.sub(rf"\b{re.escape(k)}\b", v, text)
        if re.search(r"type-parameter|lambda", text):
            raise ReadError(f"cannot write the type '{text}'")
        text = re.sub(r"\b(?:sycl::)?(?:\w+::)*hls_beat\b", "hls_beat", text)
        return re.sub(r"\b_Bool\b", "bool", re.sub(r"^(?:class|struct)\s+", "", text))

    def about(self, c: Any) -> str:
        """The text of a declaration with that of the aliases that it uses."""
        text = self.text(c)
        for x in self.walk(c):
            for r in self.referred(x):
                if self.is_own(r) and r.kind in (self.kinds.TYPE_ALIAS_DECL, self.kinds.TYPEDEF_DECL):
                    text += " " + self.text(r)
        return text

    def members(self, functor: Any, block: Any, prelude: dict[Spot, str], env: dict[str, str]) -> list[Param]:
        own = self.pattern(functor)
        found: list[Param] = []
        fields = [c for c in own.get_children() if c.kind == self.kinds.FIELD_DECL]
        types = {f.spelling: f.type for f in functor.type.get_canonical().get_fields()} if functor != own else {}
        for c in fields:
            found.append(self.port(c, c.spelling, types.get(c.spelling, c.type), self.about(c), env))
        inside = self.spot(own)
        for c in self.walk(block):
            if c.kind == self.kinds.CXX_THIS_EXPR:
                s = self.spot(c)
                arrow = re.compile(r"this\s*->\s*").match(self.files[s.file], s.start)
                if arrow:
                    self.edits[s.file].append((s.start, arrow.end(), ""))
                elif self.files[s.file].startswith("this", s.start):
                    raise self.error(c, "cannot use 'this' in a kernel")
            for r in self.referred(c):
                if not self.is_own(r) or not (inside.start <= self.spot(r).start < inside.end and self.spot(r).file == inside.file):
                    continue
                if r.kind in (self.kinds.CXX_METHOD, self.kinds.CONSTRUCTOR) and r.semantic_parent == own:
                    raise self.error(c, f"cannot call the kernel's own function '{r.spelling}'")
                self.local(r, block, prelude)
        return found

    def local(self, r: Any, block: Any, prelude: dict[Spot, str]) -> bool:
        """Copies a constant or type from around the kernel. False for a variable."""
        s, b = self.spot(r), self.spot(block)
        if s in prelude or (b.file == s.file and b.start <= s.start < b.end):
            return True
        text = self.text(r)
        if r.spelling in self.known_names and r.kind in (self.kinds.TYPE_ALIAS_DECL, self.kinds.TYPEDEF_DECL):
            return True
        if r.kind in (self.kinds.TYPE_ALIAS_DECL, self.kinds.TYPEDEF_DECL, self.kinds.ENUM_DECL, self.kinds.STRUCT_DECL) or (
                r.kind == self.kinds.VAR_DECL and re.search(r"\bconstexpr\b", text)):
            for x in self.walk(r):
                for deeper in self.referred(x):
                    if self.is_own(deeper) and self.outermost(deeper) == self.outermost(r) and deeper != r and deeper != self.outermost(r):
                        self.local(deeper, block, prelude)
            if not re.search(r"\bproperties\b|\bpipe\s*<", text):
                prelude[s] = re.sub(r"^static\s+", "", text) + ";"
            self.need(r)
            return True
        return False

    def captures(self, code: Any, block: Any, prelude: dict[Spot, str], env: dict[str, str]) -> list[Param]:
        found: dict[str, Param] = {}
        outside = self.spot(code)
        for c in self.walk(block):
            for r in self.referred(c):
                if not self.is_own(r) or r.kind in (self.kinds.TEMPLATE_NON_TYPE_PARAMETER, self.kinds.TEMPLATE_TYPE_PARAMETER):
                    continue
                s = self.spot(r)
                if s.file == outside.file and outside.start <= s.start < outside.end:
                    continue
                if r.kind == self.kinds.VAR_DECL and "device_global<" in r.type.get_canonical().spelling:
                    if r.spelling not in found:
                        found[r.spelling] = self.device_global(r, c)
                    continue
                if self.outermost(r) == r or self.outermost(r).kind not in (
                        self.kinds.FUNCTION_DECL, self.kinds.FUNCTION_TEMPLATE, self.kinds.CLASS_DECL, self.kinds.STRUCT_DECL,
                        self.kinds.CLASS_TEMPLATE) or self.outermost(r) != self.outermost(self.around(code)):
                    continue
                if r.spelling in found or self.local(r, block, prelude):
                    continue
                if r.kind not in (self.kinds.VAR_DECL, self.kinds.PARM_DECL):
                    raise self.error(c, f"cannot use '{r.spelling}' in a kernel")
                known = env.get(f"decltype({r.spelling})")
                found[r.spelling] = (self.port(c, r.spelling, r.type, self.about(r), env) if known is None or "type-parameter" not in
                                     r.type.get_canonical().spelling and "auto" not in r.type.spelling and "sycl::" in known
                                     else self.known_port(r, known))
        return list(found.values())

    def device_global(self, r: Any, use: Any) -> Param:
        """Memory in the device that the program can also reach: an array behind the control interface."""
        m = re.match(r"([^\[\]]*?)\s*((?:\[\d+\])+)$", template_arguments(r.type.get_canonical().spelling)[0])
        if not m:
            raise self.error(use, f"'{r.spelling}': only arrays can be a device_global")
        return Param(r.spelling, f"{self.plain_type(m.group(1), {})} {r.spelling}{m.group(2)}",
                     [f"INTERFACE s_axilite port={r.spelling}"], f"{r.spelling}.get()")

    # Pipes

    def pipe_key(self, kind: Any) -> str:
        """The type of a pipe, or nothing."""
        full = kind.get_canonical().spelling
        return full if re.match(r"(?:\w+::)*pipe<", full) else ""

    def item(self, key: str) -> str:
        """What the stream of a pipe carries: for pointers, their addresses."""
        return "uint64_t" if self.pipes[key].item.endswith("*") else self.pipes[key].item

    def around_it(self, c: Any, text: str) -> None:
        self.connect.append(f"{resolved(c.location.file.name).name}:{c.location.line}: {text}")

    def known(self, key: str, written: str) -> str:
        self.here.setdefault(key, written)
        if key not in self.pipes:
            item = self.plain_type(template_arguments(key)[1], {})
            array = re.search(r"(\w+)::PipeAt<([\d, ]+)>$", written)
            if array:
                written_name = f"{array.group(1)}_{'_'.join(array.group(2).split(', '))}"
            else:
                written_name = written
            base = re.sub(r"\W+", "_", written_name.split("<")[0].split("::")[-1]).strip("_")
            if base == "pipe":
                base = re.sub(r"\W+", "_", template_arguments(key)[0].split("::")[-1])
            name = base + "_s"
            while name in [p.name for p in self.pipes.values()]:
                name = "n" + name
            self.pipes[key] = Pipe(name, item, written)
        return self.pipes[key].name

    def pipes_in(self, block: Any, env: dict[str, str], owner: Any = None) -> list[str]:
        """The pipes that some code uses. Changes its calls to streams."""
        s = self.spot(block)
        found: list[str] = []
        seen: set[int] = set()

        def add(key: str) -> None:
            if key not in found:
                found.append(key)
        for c in self.walk(block):
            if c.kind == self.kinds.TYPE_ALIAS_DECL and re.search(r"\b(?:lsu|pipe)\s*<", self.text(c)):
                self.edits[s.file].append((self.spot(c).start, self.files[s.file].index(";", self.spot(c).start) + 1, ""))
            if c.kind != self.kinds.CALL_EXPR:
                continue
            here = self.spot(c)
            if here.file != s.file or not s.start <= here.start < s.end:
                continue
            method = c.referenced
            parent = method.semantic_parent if method is not None else None
            if parent is not None and parent.spelling == "pipe" and method.spelling in ("read", "write"):
                key = self.pipe_key(parent.type)
                m = re.compile(r"([\w:<>,\s]*?)\s*::\s*(?:template\s+)?(read|write)\s*\(").match(self.files[s.file], here.start)
                if not m or not key:
                    raise self.error(c, "cannot read this use of a pipe")
                add(key)
                name = self.known(key, m.group(1).strip())
                item = self.pipes[key].item
                if item.endswith("*"):
                    if method.spelling != "read" or self.plain[s.file][m.end():here.end - 1].strip():
                        raise self.error(c, "in a kernel, a pointer can only come from a pipe, and with a read that waits")
                    self.edits[s.file].append((here.start, here.end, f"({name}_memory + {name}.read() / sizeof({item[:-1].strip()}))"))
                else:
                    self.call_stream(s.file, m, name, here.end)
                seen.add(here.start)
            elif parent is not None and parent.spelling == "lsu" and method.spelling in ("load", "store"):
                self.load_store(c, method.spelling, here)
            elif method is not None and method.spelling in ("get_pointer", "get_multi_ptr") and not self.is_own(method):
                m = re.compile(r"\s*\.\s*(?:template\s+)?get_(?:pointer|multi_ptr)\s*(?:<[^<>()]*>)?\s*\(\s*\)").search(self.files[s.file], here.start, here.end)
                if m:
                    self.edits[s.file].append((m.start(), m.end(), ""))
            elif parent is not None and parent.spelling == "accessor" and (
                    method.kind == self.kinds.CXX_METHOD and method.spelling != "operator[]"):
                raise self.error(c, f"cannot use '{method.spelling}' of an accessor in a kernel")
        # In templates Clang does not know the types yet.
        for name, value in env.items():
            if "pipe<" in value:
                for m in re.finditer(rf"\b({re.escape(name)})\s*::\s*(read|write)\s*\(", self.files[s.file][s.start:s.end]):
                    if s.start + m.start() not in seen:
                        add(value)
                        real = re.compile(rf"({re.escape(name)})\s*::\s*(read|write)\s*\(").match(self.files[s.file], s.start + m.start())
                        assert real is not None
                        self.call_stream(s.file, real, self.known(value, name), closing(self.plain[s.file], real.end() - 1))
        self.member_calls(block, env, add)
        self.calls(block, env, add, owner)
        return found

    def pipe_objects(self, block: Any, env: dict[str, str]) -> list[str]:
        """Handles 'F<Pipe> f; f(x);' where F::operator() uses the pipe: it gets the streams as arguments."""
        keys: list[str] = []
        s = self.spot(block)
        part = self.plain[s.file][s.start:s.end]
        for m in re.finditer(r"\b(\w+)\s*<", part):
            patterns = [c for c in self.order for c in ([c] if c.kind != self.kinds.NAMESPACE else self.walk(c)) if c.spelling == m.group(1)
                        and c.kind in (self.kinds.CLASS_TEMPLATE, self.kinds.CLASS_TEMPLATE_PARTIAL_SPECIALIZATION)]
            texts = [self.text(c) for c in patterns]
            names = {n for t in texts for n in re.findall(r"\b(\w+)\s*::\s*(?:read|write)\s*\(", t)}
            if not names or not any(re.search(r"\boperator\s*\(\s*\)", t) for t in texts):
                continue
            at, end = s.start + m.end() - 1, behind(self.plain[s.file], s.start + m.end() - 1)
            variable = re.compile(r"\s*(\w+)\s*(?:\{\s*\})?;").match(self.plain[s.file], end)
            arguments = template_arguments(self.files[s.file][at:end])
            pipes = [(i, env.get(a) or next((self.pipe_key(c.underlying_typedef_type) for c in self.order if c.kind in (
                self.kinds.TYPE_ALIAS_DECL, self.kinds.TYPEDEF_DECL) and c.spelling == a), "")) for i, a in enumerate(arguments)]
            pipes = [(i, k) for i, k in pipes if "pipe<" in k]
            if not variable or not pipes:
                continue
            streams = [self.known(k, arguments[i]) for i, k in pipes]
            keys += [k for _, k in pipes if k not in keys]
            for (i, k), _ in zip(pipes, streams):
                arguments[i] = f"std::remove_reference_t<decltype({self.pipes[k].name})>"
            self.edits[s.file].append((at, end, f"<{', '.join(arguments)}>"))
            for use in re.finditer(rf"\b{variable.group(1)}\s*\(", part):
                self.edits[s.file].append((s.start + use.end(), s.start + use.end(), ", ".join(streams) + (
                    "" if part[use.end():].lstrip().startswith(")") else ", ")))
            for c in patterns:
                self.object_streams(c, names)
                self.needed[self.spot(c)] = c
                self.need(c)
        return keys

    def object_streams(self, c: Any, names: set[str]) -> None:
        s = self.spot(c)
        if s in self.with_streams:
            return
        self.with_streams.add(s)
        text = self.files[s.file]
        head = self.files[s.file][s.start:self.template_end(s)]
        own = [t.split()[-1] for t in template_arguments(head) if t.split()[-1] in names]
        for m in re.compile(rf"\b({'|'.join(own)})\s*::\s*(read|write)\s*\(").finditer(self.plain[s.file], s.start, s.end) if own else ():
            self.call_stream(s.file, m, m.group(1) + "_s", closing(self.plain[s.file], m.end() - 1))
        # The general template may name its parameters differently, or not at all.
        call = re.compile(r"\boperator\s*\(\s*\)\s*\(").search(self.plain[s.file], s.start, s.end)
        if call and own:
            empty = text[call.end():].lstrip().startswith(")")
            self.edits[s.file].append((call.end(), call.end(), ", ".join(f"{n}& {n}_s" for n in own) + ("" if empty else ", ")))
        self.host_edits[s.file].append((s.start, s.end + 1 if text[s.end] == ";" else s.end, ""))

    def call_stream(self, file: Path, m: re.Match[str], stream: str, end: int) -> None:
        """P::read() and P::write(v), also with an argument that tells whether it worked."""
        # Commas between < and > separate no arguments.
        flat = re.sub(r"<[\w\s,:]*>", lambda x: "_" * len(x.group()), self.files[file][m.end() - 1:end])
        n = len(pieces(flat, 0)) if self.files[file][m.end():end - 1].strip() else 0
        if n == (0 if m.group(2) == "read" else 1):
            self.edits[file].append((m.start(), m.end(), f"{stream}.{m.group(2)}("))
        else:
            self.edits[file].append((m.start(), m.end(), f"hls_try_{m.group(2)}({stream}, "))

    def load_store(self, c: Any, what: str, here: Spot) -> None:
        text = self.files[here.file]
        m = re.compile(r"[\w:<>,\s]*?::\s*(?:template\s+)?(?:load|store)\s*\(").match(text, here.start)
        if not m:
            raise self.error(c, "cannot read this load or store")
        parts = pieces(text, m.end() - 1)
        address = text[slice(*parts[0])].strip()
        self.edits[here.file].append((here.start, m.end(), "(*("))
        if what == "load":
            self.edits[here.file].append((parts[0][1], here.end, "))"))
            parts = [*parts[:1], (0, 0), *parts[1:]]
        else:
            self.edits[here.file].append((parts[0][1], parts[1][0], ") = "))
            if len(parts) > 2:
                self.edits[here.file].append((parts[1][1], here.end - 1, ""))
        if len(parts) > 2:
            self.hints.append("the latency control of a load or store has no counterpart")
        if not address:
            raise self.error(c, "cannot read this load or store")

    def calls(self, block: Any, env: dict[str, str], add: Any, owner: Any) -> None:
        """Hands streams on to the functions that use them."""
        s = self.spot(block)
        for c in self.walk(block):
            if c.kind != self.kinds.CALL_EXPR:
                continue
            targets = [r for x in [c, *c.get_children()] for r in self.referred(x)]
            target = next((r for r in targets if self.is_own(r) and r.kind in (self.kinds.FUNCTION_DECL, self.kinds.FUNCTION_TEMPLATE)), None)
            if target is None:
                target = next((r for x in self.walk(c) if x.kind == self.kinds.OVERLOADED_DECL_REF for r in self.referred(x)
                               if self.is_own(r) and r.kind in (self.kinds.FUNCTION_DECL, self.kinds.FUNCTION_TEMPLATE)), None)
            if target is None:
                continue
            used = self.function_pipes(target)
            if not used.known and not used.given:
                continue
            here = self.spot(c)
            m = re.compile(r"(?:\w+\s*::\s*)*" + re.escape(target.spelling) + r"\s*").match(self.files[s.file], here.start)
            if not m:
                raise self.error(c, "cannot read this call")
            at = m.end()
            names = []
            if self.files[s.file][at] == "<":
                depth, end = 0, at
                while depth or end == at:
                    depth += (self.plain[s.file][end] == "<") - (self.plain[s.file][end] == ">")
                    end += 1
                given = template_arguments(self.files[s.file][at:end])
                for index, _ in used.given:
                    key = self.named_pipe(given[index], c, env)
                    if key.startswith("="):  # the caller's own parameter
                        names.append(key[1:] + "_s")
                        continue
                    add(key)
                    names.append(self.known(key, given[index]))
                # The arguments tell the streams' types, which differ between the tools.
                rest = [g for i, g in enumerate(given) if i not in [n for n, _ in used.given]]
                self.edits[s.file].append((at, end, f"<{', '.join(rest)}>" if rest else ""))
                at = self.files[s.file].index("(", end)
            elif used.given:
                raise self.error(c, "expected the pipes between < and >")
            for key in used.known:
                add(key)
                names.append(self.pipes[key].name)
            empty = not self.files[s.file][at + 1:closing(self.plain[s.file], at) - 1].strip()
            self.edits[s.file].append((at + 1, at + 1, ", ".join(names) + ("" if empty else ", ")))

    def named_pipe(self, text: str, c: Any, env: dict[str, str]) -> str:
        """The type of the pipe with this name at a call; '=NAME' for a template parameter."""
        if "pipe<" in env.get(text, ""):
            return env[text]
        for x in self.walk(c):
            if x.kind in (self.kinds.TYPE_REF, self.kinds.TEMPLATE_REF) and x.referenced is not None:
                if x.referenced.kind == self.kinds.TEMPLATE_TYPE_PARAMETER and x.referenced.spelling == text:
                    return "=" + text
                if x.referenced.spelling == text.split("::")[-1] and self.pipe_key(x.type):
                    return self.pipe_key(x.type)
        raise self.error(c, f"cannot tell which pipe '{text}' is")

    def function_pipes(self, target: Any) -> Used:
        """Pipes of a function outside the kernel, which gets them as arguments."""
        definition = target.get_definition()
        target = self.pattern(definition) if definition is not None else target
        usr = target.get_usr()
        if usr in self.used:
            return self.used[usr]
        self.used[usr] = Used([], [])
        block = next((x for x in target.get_children() if x.kind == self.kinds.COMPOUND_STMT), None)
        if block is None:
            return self.used[usr]
        s = self.spot(block)
        types = [p for p in target.get_children() if p.kind in (self.kinds.TEMPLATE_TYPE_PARAMETER, self.kinds.TEMPLATE_NON_TYPE_PARAMETER)]
        given = []
        for index, p in enumerate(types):
            uses = list(re.finditer(rf"\b({re.escape(p.spelling)})\s*::\s*(read|write)\s*\(", self.files[s.file][s.start:s.end]))
            passed = p.kind == self.kinds.TEMPLATE_TYPE_PARAMETER and any(
                x.kind == self.kinds.TYPE_REF and x.referenced == p and self.hands_on(x, block) for x in self.walk(block))
            if uses or passed:
                given.append((index, p.spelling))
            for m in uses:
                real = re.compile(m.re.pattern).match(self.files[s.file], s.start + m.start())
                assert real is not None
                self.call_stream(s.file, real, p.spelling + "_s", closing(self.plain[s.file], real.end() - 1))
        known = self.pipes_in(block, {}, target)
        self.used[usr] = Used(known, given)
        if given:
            head = re.compile(r"template\s*(?=<)").match(self.files[s.file], self.spot(target).start)
            if not head:
                raise self.error(target, "cannot read this template")
            depth, end = 0, head.end()
            while depth or end == head.end():
                depth += (self.plain[s.file][end] == "<") - (self.plain[s.file][end] == ">")
                end += 1
            texts = template_arguments(self.files[s.file][head.end():end])
            if any("..." in t for t in texts):
                raise self.error(target, "cannot read a function with pipes and any number of template arguments")
            streams = [i for i, _ in given]
            order = [t for i, t in enumerate(texts) if i not in streams] + [texts[i] for i in streams]
            self.edits[s.file].append((head.end(), end, f"<{', '.join(order)}>"))
        if known or given:  # only kernels can call it, so the C test does not need it
            whole = self.spot(target)
            self.host_edits[s.file].append((whole.start, whole.end, ""))
            at = self.files[s.file].index("(", target.location.offset)
            added = [*(f"{n}& {n}_s" for _, n in given), *(f"hls::stream<{self.item(k)}>& {self.pipes[k].name}" for k in known)]
            empty = not self.files[s.file][at + 1:closing(self.plain[s.file], at) - 1].strip()
            self.edits[s.file].append((at + 1, at + 1, ", ".join(added) + ("" if empty else ", ")))
        return self.used[usr]

    def hands_on(self, x: Any, block: Any) -> bool:
        """Whether a type parameter is an argument of a function that reads or writes it."""
        for c in self.walk(block):
            if c.kind == self.kinds.CALL_EXPR and self.spot(c).start <= self.spot(x).start < self.spot(c).end:
                for y in self.walk(c):
                    for r in self.referred(y):
                        if self.is_own(r) and r.kind == self.kinds.FUNCTION_TEMPLATE and self.function_pipes(r).given:
                            return True
        return False

    def direction(self, block: Any, key: str, env: dict[str, str]) -> str:
        """in, out or both, from all code that the kernel reaches."""
        found = set()
        todo, done = [block], set()
        while todo:
            b = todo.pop()
            for c in self.walk(b):
                r = c.referenced if c.kind == self.kinds.CALL_EXPR else None
                if r is None:
                    continue
                parent = r.semantic_parent
                if parent is not None and parent.spelling == "pipe" and self.pipe_key(parent.type) == key:
                    found.add(r.spelling)
                elif self.is_own(r) and r.get_usr() not in done and r.get_definition() is not None:
                    done.add(r.get_usr())
                    if parent is not None and r.kind in (self.kinds.FUNCTION_DECL, self.kinds.FUNCTION_TEMPLATE):
                        # An instance: Clang gives its pattern's body, so the text of the parameter decides.
                        p = self.pattern(r.get_definition())
                        todo += [x for x in p.get_children() if x.kind == self.kinds.COMPOUND_STMT]
                        names = [q.spelling for q in p.get_children() if q.kind in (
                            self.kinds.TEMPLATE_TYPE_PARAMETER, self.kinds.TEMPLATE_NON_TYPE_PARAMETER)]
                        for i, name in enumerate(names):
                            if i < r.get_num_template_arguments() and self.pipe_key(r.get_template_argument_type(i)) == key:
                                found |= set(re.findall(rf"\b{re.escape(name)}\s*::\s*(read|write)\b", self.text(p)))
        s = self.spot(block)
        found |= {x for way in self.directions.get((s, key), ()) for x in {"in": ["read"], "out": ["write"]}.get(way, ["read", "write"])}
        for name, value in env.items():
            if value == key:
                found |= set(re.findall(rf"\b{re.escape(name)}\s*::\s*(read|write)\b", self.files[s.file][s.start:s.end]))
        return {frozenset({"read"}): "in", frozenset({"write"}): "out"}.get(frozenset(found), "both")

    # What the kernels' file needs from around them

    def need(self, start: Any) -> None:
        todo = [start]
        while todo:
            c = todo.pop()
            for x in [c, *self.walk(c)]:
                for r in self.referred(x):
                    if not self.is_own(r):
                        continue
                    definition = r.get_definition()
                    top = self.outermost(definition if definition is not None and self.is_own(definition) else r)
                    if top.kind in (self.kinds.NAMESPACE, self.kinds.TRANSLATION_UNIT) or not self.is_own(top):
                        continue
                    if top.spelling == "PipeArray" or self.spot(top) in self.needed or self.spot(top) in self.functors or (
                            "single_task" in self.text(top)) or (top.kind in (self.kinds.STRUCT_DECL, self.kinds.CLASS_DECL)
                                                                 and not top.is_definition()):
                        continue
                    if re.search(r"\b(?:pipe|lsu|accessor|PipeArray)\s*<", self.text(top)) and top.kind in (
                            self.kinds.TYPE_ALIAS_DECL, self.kinds.TYPEDEF_DECL, self.kinds.TYPE_ALIAS_TEMPLATE_DECL):
                        continue
                    if top.kind == self.kinds.VAR_DECL and re.search(r"\bdevice_global\b", self.text(top)):
                        if self.outermost(self.around(x)).kind in (self.kinds.FUNCTION_DECL, self.kinds.FUNCTION_TEMPLATE) and (
                                "single_task" in self.text(self.outermost(self.around(x)))):
                            continue
                        raise self.error(x, "only the kernel itself can use a device_global")
                    self.needed[self.spot(top)] = top
                    if top.kind in (self.kinds.FUNCTION_DECL, self.kinds.FUNCTION_TEMPLATE):
                        self.function_pipes(top)
                        self.accessor_parameters(top)
                    todo.append(top)

    def accessor_parameters(self, function: Any) -> None:
        """Accessors that a function gets become pointers, as in the kernel."""
        changed = False
        for p in function.get_children():
            kind = p.type.get_pointee() if p.type.kind == self.clang.TypeKind.LVALUEREFERENCE else p.type
            full = kind.get_canonical().spelling
            if p.kind == self.kinds.PARM_DECL and re.match(r"(?:const\s+)?(?:\w+::)*accessor<", full):
                arguments = template_arguments(full)
                constant = "const " if re.search(r"mode::read(?:,|$)|\bread(?:,|$)|mode\)0", ",".join(arguments[2:3])) else ""
                s = self.spot(p)
                item = re.sub(r"^const\s+", "", self.plain_type(arguments[0], {}))
                self.edits[s.file].append((s.start, s.end, f"{constant}{item}* {p.spelling}"))
                changed = True
        if changed:  # only kernels can call it
            s = self.spot(function)
            self.host_edits[s.file].append((s.start, s.end, ""))

    def emit(self, start: int, end: int, file: Path) -> str:
        out, at = "", start
        for a, b, new in sorted({e for e in self.edits[file] if start <= e[0] and e[1] <= end}, key=lambda e: e[:2]):
            if a < at:
                continue
            out += self.files[file][at:a] + new
            at = b
        return out + self.files[file][at:end]

    def kernels_text(self) -> str:
        """The file with all top functions."""
        parts: list[tuple[tuple[str, ...], str]] = []
        written: set[Spot] = set()

        def visit(c: Any) -> None:
            if c.kind in (self.kinds.NAMESPACE, self.kinds.LINKAGE_SPEC):
                for x in c.get_children():
                    visit(x)
                return
            if not c.kind.is_declaration() and c.kind != self.kinds.UNEXPOSED_DECL:
                return
            s = self.spot(c)
            if s not in self.needed or s in written:
                return
            written.add(s)
            text = self.emit(s.start, s.end, s.file)
            if c.kind == self.kinds.FUNCTION_DECL and not re.search(r"\b(?:static|inline|constexpr)\b", text.split("(")[0]):
                text = "static " + re.sub(r"\bSYCL_EXTERNAL\s*|\bextern\s*\"C\"\s*", "", text)
            comment = re.search(r"((?:^[ \t]*//[^\n]*\n)+)[ \t]*\Z", self.files[s.file][:s.start], re.MULTILINE)
            parts.append((self.namespace(c), (comment.group(1) if comment and "SPDX" not in comment.group(1) else "")
                          + text + (";" if self.files[s.file][s.end:].lstrip().startswith(";") else "")))
        # A function of a library in Verilog, whose C model is in another file.
        models = {c.get_usr(): c for t in self.order for c in ([t] if t.kind == self.kinds.FUNCTION_DECL else t.get_children())
                  if c.kind == self.kinds.FUNCTION_DECL and c.is_definition()}
        for c in [c for c in self.needed.values() if c.kind == self.kinds.FUNCTION_DECL and c.get_definition() is None]:
            if c.get_usr() in models:
                self.need(models[c.get_usr()])
                self.needed[self.spot(models[c.get_usr()])] = models[c.get_usr()]
                self.around_it(c, f"'{c.spelling}' is made from its C model, not from the library that the original uses")
        for c in self.order:
            visit(c)
        body = ""
        for names, text in [*parts, *self.kernels]:
            text = self.attributes(text)
            body += "".join(f"namespace {n} {{\n" for n in names) + text + "\n" + "}\n" * len(names) + "\n"
        body = re.sub(r"\b(?:\w+\s*::\s*)*fpga_reg\s*(?=\()", "", body)
        body = re.sub(r"\b(?:::)?sycl::(ext::intel::(?:experimental::)?)?StreamingBeat\b", "StreamingBeat", body)
        body = re.sub(r"\b(?:(?:\w+)::)*StreamingBeat\b", "hls_beat", body)
        body = re.sub(r"\b(?:::)?sycl::(sqrt|fabs|floor|ceil|log2|log10|log|exp|pow|sin|cos|tan|tanh|atan|fmin|fmax|min|max|abs|round|trunc)\b",
                      r"std::\1", body)
        body = pointers(body)
        left = next((m for m in re.finditer(r"\b(sycl|fpga_tools|oneapi|intel)\s*::\s*\w+(?:::\w+)*", blank(body))
                     if not re.search(rf"\bnamespace {m.group(1)} \{{", body)), None)
        if left:
            raise ReadError(f"cannot read '{left.group()}' in a kernel")
        macros: dict[str, str] = {}
        while more := {n: t for n, (_, t) in self.macros.items() if n not in macros and re.search(
                rf"\b{re.escape(n)}\b", body + "".join(macros.values()))}:
            macros.update(more)
        printf = r"\b(?:::\s*)?(?:sycl\s*::\s*)?ext::(?:oneapi|intel|altera)::experimental::printf\b"
        body = re.sub(printf, "std::printf", body)
        body = re.sub(VECTOR, r"hls_vec<\1, \2>", body)
        headers = dict.fromkeys(m.group(1) for t in self.files.values() for m in INCLUDE.finditer(t) if m.group(1) in KEPT_HEADERS)
        defines = "".join(f"#define {re.sub(printf, 'std::printf', self.macros[n][1])}\n" for n in self.macros if n in macros)
        return vitis_numbers(HEADERS + "".join(f"#include <{h}>\n" for h in dict.fromkeys([*headers, "array", "cmath", "cstdint", "cstdio"]))
                             + "\n" + defines + "\n" + body, KERNELS)

    def attributes(self, code: str) -> str:
        """[[intel::...]] and #pragma unroll as Vitis pragmas."""
        t = Text(KERNELS, code)
        found = list(ATTRIBUTE.finditer(t.plain))
        t.plain = ATTRIBUTE.sub(lambda m: " " * len(m.group()), t.plain)
        for m in re.finditer(r"^[ \t]*#[ \t]*pragma[ \t]+unroll\b([^\n]*)\n", code, re.MULTILINE):
            factor = re.sub(r"//.*|/\*.*", "", m.group(1)).strip().strip("()")
            t.replace(m.start(), m.end() - 1, "")
            t.loop(m.end(), "UNROLL" + (f" factor={factor}" if factor else ""))
        for m in found:
            t.replace(m.start(), m.end(), "")
            inside = f"({code[m.start(1):m.end(1)]})"
            banks: dict[str, str] = {}
            for a, b in pieces(inside, 0):
                item = ITEM.match(inside[a:b])
                if not item:
                    raise t.error(m.start(), f"cannot read '{m.group()}'")
                rest = inside[a:b][item.end():].strip()
                self.attribute(t, m, item.group(1), rest[1:-1].strip() if rest.startswith("(") else "", banks)
        return t.result()

    def attribute(self, t: Text, m: re.Match[str], name: str, value: str, banks: dict[str, str]) -> None:
        end = m.end()
        if name == "initiation_interval":
            t.loop(end, f"PIPELINE II={value}")
        elif name == "disable_loop_pipelining":
            t.loop(end, "PIPELINE off")
        elif name in ("merge", "merge_force"):
            t.insert(t.plain.index(";", end) + 1, "LOOP_MERGE" + (" force" if name == "merge_force" else ""))
        elif name == "tasks":
            t.insert(t.plain.index(";", end) + 1, "DATAFLOW")
        elif name == "loop_coalesce":
            t.loop(end, "LOOP_FLATTEN")
        elif name == "unroll":
            t.loop(end, "UNROLL" + (f" factor={value}" if value else ""))
        elif name == "ivdep":
            parts = [x.strip() for x in value.split(",") if x.strip()]
            array = [x for x in parts if not re.fullmatch(r"safelen\s*\(.*\)|\d+|safelen\s*=.*|array\s*\((.*)\)", x)]
            array += [x[5:].strip("( )") for x in parts if x.startswith("array")]
            # A distance is not a promise for every round, also if a constant names it.
            if all(re.search(rf"\b{re.escape(x)}\s*\[", t.plain) for x in array) and len(array) == len(parts):
                for x in array or [""]:
                    t.loop(end, "DEPENDENCE" + (f" variable={x}" if x else "") + " type=inter dependent=false")
        elif name in ("fpga_register", "fpga_memory", "numbanks", "register", "memory"):
            variable = re.compile(r"\s*(?:(?:static|const|constexpr)\s+)*[\w:]+(?:\s*<[^;=]*?>)?[\s*&]+(\w+)\s*([\[;={(])").match(t.plain, end)
            if not variable:
                raise t.error(m.start(), f"cannot find the variable of '{m.group()}'")
            kind = ""
            if name in ("fpga_register", "register"):
                kind = f"ARRAY_PARTITION variable={variable.group(1)} complete dim=0" if variable.group(2) == "[" else ""
            elif name == "numbanks":
                dims = len(re.match(r"(?:\s*\[[^\]]*\])*", t.plain[variable.start(2):]).group().split("[")) - 1  # type: ignore[union-attr]
                kind = f"ARRAY_PARTITION variable={variable.group(1)} cyclic factor={value} dim={max(dims, 1)}"
            elif value:
                kind = f"BIND_STORAGE variable={variable.group(1)} type=ram_2p impl={'lutram' if 'MLAB' in value else 'bram'}"
            if kind:
                t.after_variable(end, variable.group(1), kind)
        elif name not in ONLY_HINTS:
            raise t.error(m.start(), f"cannot read the attribute '{name}'")
        elif name != "kernel_args_restrict":
            self.hints.append(f"'[[intel::{name}]]' has no counterpart")

    def host_text(self, file: Path) -> str:
        out, at = "", 0
        text = self.files[file]
        merged: dict[tuple[int, int], str] = {}
        for a, b, new in self.host_edits[file]:
            merged[a, b] = merged.get((a, b), "") + (new if a == b else new)
        for (a, b), new in sorted(merged.items()):
            if a < at:
                raise ReadError(f"{file.name}: cannot read a kernel inside a kernel")
            out += text[at:a] + new
            at = b
        text = out + text[at:]
        found = False
        for m in reversed(list(INCLUDE.finditer(text))):
            if m.group(1) in SYCL_HEADERS or "ac_types/ac_" in m.group(1):
                text = text[:m.start()] + text[m.end():]
                found = True
        if found:
            first = re.compile(r"\A(?:\s*//[^\n]*\n|\s*/\*.*?\*/|\s*#\s*(?:pragma\s+once|ifndef\s+(\w+)\s*\n\s*#\s*define\s+\1)[^\n]*\n)*",
                               re.DOTALL).match(text)
            at = first.end() if first else 0
            text = text[:at] + f'#include "{HOST_HEADER}"\n' + text[at:]
        text = re.sub(r"\bstd\s*::\s*this_thread\s*::\s*sleep_for(?=\s*\()", "sycl::sleep_for", text)
        text = re.sub(r"(?<![\w:])pipe(?=\s*<)", "sycl::pipe", text)
        text = re.sub(r"\bsycl(?=\s*(?:::|;))", "hls_sycl", text)
        return vitis_numbers(text, file.name) if re.search(r"\bac_(?:int|fixed)\b", text) else text


def pointers(code: str) -> str:
    """Pointers of SYCL as plain ones: host_ptr<T>, device_ptr<T> and annotated_ptr<T, ...>."""
    name = re.compile(r"(?<![\w:])(?:typename\s+)?(?:::)?(?:\w+::)*(?:host_ptr|device_ptr|annotated_ptr)\s*(?=<)")
    at = 0
    while m := name.search(blank(code), at):
        end = behind(blank(code), m.end())
        code = code[:m.start()] + template_arguments(code[m.end():end])[0] + "*" + code[end:]
        at = m.start()
    return code


def vitis_numbers(code: str, name: str) -> str:
    code = re.sub(r"\bac_u?int(\d+)\b", lambda m: m.group(), code)
    for old, new in CATAPULT_NAMES[-2:-1]:
        code = re.sub(old, new, code)
    t = Text(name, code)
    numbers(t)
    return re.sub(r"\b(\w+(?:\[[^\[\]]*\])*)\s*\.\s*set_slc\s*\(", r"hls_set_bits(\1, ", slices(t.result()))


def translate_tree(root: Path, out: Path, prepared: dict[Path, str], sources: Iterable[Path], includes: list[Path],
                   flags: list[str]) -> tuple[list[str], list[Path], list[str], list[str]]:
    """Writes the kernels and the C test. Returns the top functions, the files of the test, hints, and notes for the design around it."""
    root = root.resolve()
    files = {f: prepared.get(f) or f.read_text(errors="replace") for f in sorted(root.rglob("*"))
             if f.suffix in SOURCES and f.is_file()}
    reader = Altera(root, files, includes, flags)
    mains = [s.resolve() for s in sources]
    reader.sources = mains
    for source in mains:
        reader.read(source)
    if not reader.tops:
        raise ReadError("found no single_task: no kernel to convert")
    if (root / KERNELS).exists():
        raise ReadError(f"rename {KERNELS}: hlsbridge writes a file with this name")
    (out / KERNELS).write_text(reader.kernels_text())
    for file in files:
        place = out / file.relative_to(root)
        place.parent.mkdir(parents=True, exist_ok=True)
        place.write_text(reader.host_text(file))
    return reader.tops, [out / m.relative_to(root) for m in mains], list(dict.fromkeys(reader.hints)), list(dict.fromkeys(reader.connect))
