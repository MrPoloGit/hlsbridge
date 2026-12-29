#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Write the SYCL kernels for a top function that hlsread.py found, for Altera's HLS IP Gen.

Streams become pipes. A dataflow function that has streams of its own becomes a kernel for each call
in it; any other becomes one kernel. Inside a kernel, the calls of a dataflow function become tasks,
except those that change the kernel's arrays: on-chip memory belongs to one kernel or task. A function
with the name and arguments of the original starts them, so that the original's C test runs the kernels."""
from __future__ import annotations

import re
from collections.abc import Collection
from typing import NamedTuple

from hlsread import Port, Top, one_line

BODY = "_body"  # added to the converted function's name


def problem(top: Top) -> str:
    """Why there can be no kernel; empty if there can."""
    for port in top.ports:
        if port.kind == "unknown":
            return f"argument '{port.name}' has a type without a generated port: {port.type}"
        if port.kind == "stream" and port.direction not in ("in", "out"):
            return f"it is not clear whether stream '{port.name}' is read or written"
    return top.problem


def word_in(name: str, text: str) -> bool:
    return re.search(rf"\b{re.escape(name)}\b", text) is not None


def write_kernels(tops: list[Top], sources: list[str], header: str, texts: list[str],
                  endless: Collection[str] = ()) -> str:
    """The kernels' file. ``texts`` are the generic sources: their pragmas say which pointers share an interface."""
    bundles: dict[tuple[str, str], str] = {}
    for text in texts:
        for top in tops:
            at = re.search(rf"\b{re.escape(top.name)}\s*\([^;{{}}]*\)\s*\{{", text)
            if at:
                body = text[at.end():closing(text, at.end() - 1)]
                bundles |= {(top.name, port): bundle for port, bundle in re.findall(
                    r"#pragma hlsbridge interface m_axi port\s*=\s*(\w+) bundle\s*=\s*(\w+)", body)}
    interfaces: dict[tuple[str, ...], int] = {}
    return "\n".join([
        "// Kernels, and functions that run them under the original's names. Compile this file instead of",
        "// the ones it includes, with the C test.",
        f'#include "{header}"', *(f'#include "{s}"' for s in sources), "",
        *(f"namespace {top.space} {{\n{code}\n}}\n" if top.space else code
          for top in tops for code in [write_top(top, bundles, interfaces, endless)])])


def port_type(s: Port, pipe: dict[str, str]) -> str:
    if s.many:
        return f"hls_ports<{pipe[s.name]}, {s.many}>"
    return f"hls_port{'_peek' if s.peek else ''}<{pipe[s.name]}>"


def write_top(top: Top, bundles: dict[tuple[str, str], str], interfaces: dict[tuple[str, ...], int],
              endless: Collection[str] = ()) -> str:
    streams = [p for p in top.ports if p.kind == "stream"] + top.streams
    ports = {p.name: p for p in top.ports}
    pipe = {s.name: f"{top.name}_{s.name}_pipe" for s in streams}
    fields = {v.name: [m.name for _, m in v.members] for v in top.views}
    out = []
    for s in streams:
        of = f"<class {top.name}_{s.name}_id, {s.type}, {s.size}>"
        out.append(f"using {pipe[s.name]} = hls_host_pipes{of};" if s.many else
                   f"struct {pipe[s.name]} : hls_named_pipe<hls_host_pipe{of}> {{}};")
    for view in top.views:
        out += ["", f"struct {top.name}_{view.name}_view {{",
                *(f"    {port_type(m, pipe) if m.kind == 'stream' else m.type + '&'} {field};"
                  for field, m in view.members), "};"]

    for d in top.setup:
        out += [f"class {i};" for i in re.findall(r"\b\w+_object_id\b", d.text)]
    calls = top.calls or [f"{top.name}{BODY}(" + ", ".join(name for name, _ in top.arguments) + ")"]
    if top.returns != "void":
        calls = [f"*hls_result = {calls[0]}"]
    names = []
    forever = [any(word_in(e, call) for e in endless) for call in calls]
    for n, call in enumerate(calls):
        name = f"{top.name}_kernel" + (f"_{n}" if len(calls) > 1 else "")
        used, setup, local = call, [], []
        for _ in range(len(top.setup) + 1):  # constants that need other constants
            setup = [d for d in top.setup if any(word_in(v, used) for v in d.names)]
            local = [d for d in top.local if any(word_in(v, call) for v in d.names)]
            used = " ".join([call, *(d.text for d in setup + local)])
        views = [v for v in top.views if word_in(v.name, used)]
        used = " ".join([used, *(n for v in views for n in fields[v.name])])
        members = [p for p in top.ports if p.kind != "stream" and word_in(p.name, used)]
        out += ["", f"struct {name} {{"]
        for p in members:
            pointer = "*" if p.kind in ("memory", "reference") else ""
            hidden = "_ptr" if p.kind == "reference" else ""
            if p.kind == "memory":
                plain = re.sub(r"\bconst\b", "", p.type).strip()  # one width for each interface
                key = (top.name, bundles.get((top.name, p.name), f"{p.name} alone"), plain)
                out.append(f"    hls_outside<{p.type}, {interfaces.setdefault(key, len(interfaces))}> {p.name};")
                continue
            out.append(f"    {p.type}{pointer} {p.name}{hidden};")
        if top.returns != "void":
            out.append(f"    {top.returns}* hls_result;")
        out.append("    void operator()() const {")
        out += [f"        auto& {p.name} = *{p.name}_ptr;" for p in members if p.kind == "reference"]
        out += [f"        {p.type}* {p.name} = this->{p.name};" for p in members if p.kind == "memory"]
        # Arguments that the function changes for itself.
        out += [f"        auto {p.name} = this->{p.name};" for p in members if p.kind == "value"]
        out += [f"        {port_type(s, pipe)} {s.name};" for s in streams if word_in(s.name, used)]
        out += [f"        {top.name}_{v.name}_view {v.name}{{{', '.join(fields[v.name])}}};" for v in views]
        out += [f"        {d.text}" for d in setup + local]
        out += [f"        {call}{'' if call.endswith(('}', ';')) else ';'}", "    }", "};"]
        names.append((name, members))

    arguments = ", ".join(declared for _, declared in top.arguments)
    out += ["", f"{top.linkage}{top.returns} {top.name}({arguments}) {{",
            *(f"    {c}{'' if c.endswith(';') else ';'}" for c in top.checks),
            *(["    static hls_run& hls_kernels = *new hls_run;  // some of them never end",
               "    hls_run& hls_started = hls_kernels.again();"] if any(forever) else ["    hls_run hls_started;"])]
    for p in top.ports:
        if p.kind in ("memory", "reference"):
            address = "&" if p.kind == "reference" else ""
            out.append(f"    auto* {p.name}_mem = hls_started.memory({address}{p.host or p.name}, {p.size});")
    if top.returns != "void":
        out += [f"    {top.returns} hls_result{{}};",
                "    auto* hls_result_mem = hls_started.memory(&hls_result, 1);"]
    for (name, members), stays in zip(names, forever):
        values = [f"{p.name}_mem" if p.kind != "value" else p.name for p in members]
        values += ["hls_result_mem"] if top.returns != "void" else []
        out.append(f"    hls_started.{"forever" if stays else "start"}({name}{{{', '.join(values)}}});")
    for p in ports.values():
        if p.kind == "stream":
            move = "feed" if p.direction == "in" else "drain"
            out += [f"    hls_started.{move}<{pipe[p.name]}::at<{i}>>({p.host or p.name}[{i}]);" for i in range(p.many)] or [
                f"    hls_started.{move}<{pipe[p.name]}>({p.host or p.name});"]
    out.append("    hls_started.wait();")
    if any(forever):
        out.append("    hls_started.keep_moving();")
    if top.returns != "void":
        out.append("    return hls_result;")
    return "\n".join([*out, "}", ""])


def replace_statics(text: str, statics: dict[str, str], done: set[str], file: str) -> str:
    """Static variables that keep their value become hls_static (hls_kernel.h). The types that name them
    stand before all functions, because SYCL's compiler uses the names outside too."""
    ids: list[str] = []

    def named(match: re.Match[str]) -> str:
        ids.append(match.group(1) + re.sub(r"\W", "_", f"{match.group(2)}_{len(ids)}_{file}") + "_id;")
        return ""

    def new(match: re.Match[str]) -> str:
        declaration = one_line(match.group())
        done.add(declaration)
        if declaration not in statics:
            return match.group()
        code = statics[declaration]
        for name in re.findall(r"struct (\w+)_id;", code):
            code = re.sub(rf"((?:template <class...> )?struct )({name})_id; ", named, code, count=1)
            code = re.sub(rf"(hls_static(?:_object)?<){name}_id\b", rf"\1{ids[-1].split()[-1][:-1]}", code)
        return code
    text = re.sub(r"\bstatic\b(?:/\*.*?\*/|//[^\n]*|[^;])*?;", new, text, flags=re.DOTALL)
    once = re.search(r"^\s*#\s*pragma\s+once[^\n]*\n", text, re.MULTILINE)
    at = once.end() if once else 0
    return text[:at] + "".join(f"{i}\n" for i in ids) + text[at:]


def replace_globals(text: str, variables: dict[str, tuple[set[str], str, set[str]]], done: set[str]) -> str:
    """Global variables become references in each function that uses them."""
    for name, (declarations, new, functions) in variables.items():
        struct, use = new.split("\n", 1)
        for declaration in declarations:
            spaces = r"\s*".join(re.escape(w) for w in re.findall(r"\w+|[^\w\s]", declaration))
            text, count = re.subn(rf"^{spaces}", struct, text, flags=re.MULTILINE)
            if count:
                done.add(name)
        for function in sorted(functions):
            text = first_line(text, function, use)
    return text


def first_line(text: str, function: str, line: str) -> str:
    """Puts a line at the start of a function's body."""
    for match in re.finditer(rf"\b{re.escape(function)}(?:{BODY})?\s*\(", text):
        depth, end = 0, match.end() - 1
        while end < len(text):
            depth += (text[end] == "(") - (text[end] == ")")
            end += 1
            if depth == 0:
                break
        brace = re.match(r"(?:\s|//[^\n]*\n)*\{", text[end:])
        if brace and re.search(r"[\w*&>]\s+$", text[:match.start()]):
            at = end + brace.end()
            return f"{text[:at]}\n    {line}{text[at:]}"
    return text


def rename_body(text: str, top: Top) -> str:
    """The converted function gets another name; its declarations keep the streams of the C test."""
    out, at = [], 0
    for match in re.finditer(rf"\b{re.escape(top.name)}\s*\(", text):
        depth, end = 0, match.end() - 1
        while end < len(text):
            depth += (text[end] == "(") - (text[end] == ")")
            end += 1
            if depth == 0:
                break
        rest = re.sub(r"\s+|//[^\n]*", "", text[end:end + 200])
        if rest.startswith("{") and re.search(r"[\w*&>]\s+$", text[:match.start()]):
            arguments = text[match.start() + len(top.name):end]
            for view in top.views:
                arguments = re.sub(rf"(?<=[(,])\s*[^(,]*&\s*{re.escape(view.name)}\b", f"auto& {view.name}", arguments)
            # Its streams make it a template, which C has not.
            before = re.sub(r'extern\s+"C"(\s+[\w:<>*& ]+)$', r'extern "C++" inline\1', text[at:match.start()])
            out += [before, top.name + BODY, arguments]
        else:
            out += [text[at:match.start()], text[match.start():end].replace("channel<", "channel <")]
        at = end
    return "".join([*out, text[at:]])


def chunks(body: str) -> list[str]:
    """The statements of a function body, with preprocessor lines, labels and comments on their own.
    Joined, they are the body again."""
    found, start, at = [], 0, 0
    while at < len(body):
        head = re.compile(r"\s*(?:#(?:[^\n]*\\\n)*[^\n]*|//[^\n]*|/\*.*?\*/|\w+\s*:(?!:))", re.DOTALL).match(body, at)
        if at == start and head and not body[at:head.end()].strip().startswith(("default", "public")):
            at = start = head.end()
            found.append(head.group())
            continue
        if body[at] in "([{":
            brace = body[at] == "{"
            at = closing(body, at)
            first = re.match(r"\s*(\w*|\{)", body[start:])
            if not (brace and first and first.group(1) in ("for", "while", "if", "do", "else", "switch", "{")):
                continue
            if re.match(r"\s*(else\b|while\b)" if first.group(1) in ("if", "else", "do") else r"(?!)", body[at:]):
                continue
        elif body[at] in "\"'":
            quoted = re.compile(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'").match(body, at)
            at = quoted.end() if quoted else at + 1
            continue
        elif body.startswith(("//", "/*"), at):
            comment = re.compile(r"//[^\n]*|/\*.*?\*/", re.DOTALL).match(body, at)
            at = comment.end() if comment else at + 1
            continue
        else:
            at += 1
            if body[at - 1] != ";":
                continue
        found.append(body[start:at])
        start = at
    return [*found, body[start:]]


def closing(text: str, at: int) -> int:
    """The end of the brackets that open at a position."""
    depth = 0
    for match in re.compile(r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|[()\[\]{}]",
                            re.DOTALL).finditer(text, at):
        depth += (match.group() in "([{") - (match.group() in ")]}")
        if depth == 0:
            return match.end()
    return len(text)


CALLED = re.compile(r"\b(\w+)\s*(?:<[^;{}()=]*(?:\([^;{}()]*\)[^;{}()=]*)*>\s*)?\(")  # anywhere in some code
CALL = re.compile(r"\w+(?:::\w+|<[^;]*?>(?=\s*(?:\(|::)))*\s*\(")
STREAMS = re.compile(r"\s*(?:static\s+)?channel<(.*)>\s*(\w+(?:\[[^\]]*\])?(?:\s*,\s*\w+(?:\[[^\]]*\])?)*)\s*;", re.DOTALL)
UNROLL = re.compile(r"\s*#pragma hls_unroll yes\s*")
COUNTED = re.compile(r"\s*for\s*\(\s*(?:int|unsigned|size_t)\s+(\w+)\s*=\s*0\s*;\s*\1\s*<\s*([^;]+);\s*"
                     r"(?:\1\+\+|\+\+\1)\s*\)\s*")


def angles(text: str, at: int) -> int:
    """The end of the template arguments that open after a position's word, or 0 if it is a comparison."""
    if not re.compile(r"\w<(?!<)").match(text, at):
        return 0
    depth, i = 0, at + 1
    while i < len(text) and (text[i].isspace() or text[i] in ",:*&<>+-(_" or text[i].isalnum()):
        if text[i] == "(":
            i = closing(text, i)
            continue
        depth += (text[i] == "<") - (text[i] == ">")
        i += 1
        if depth == 0:
            return i if re.compile(r"\s*[({&*,)]|\s+\w").match(text, i) else 0
    return 0


def arguments_of(text: str, at: int) -> list[str]:
    """What stands between the commas of the brackets that open at a position."""
    end = closing(text, at) - 1
    out, start, i = [], at + 1, at + 1
    while i < end:
        if text[i] in "([{":
            i = closing(text, i)
            continue
        if angles(text, i):
            i = angles(text, i)
            continue
        if text[i] == ",":
            out.append(text[start:i])
            start = i + 1
        i += 1
    last = text[start:end]
    return [*out, last] if out or last.strip() else []


class Function(NamedTuple):
    """What decides where a function's arrays live."""

    body: str
    arguments: list[tuple[str, str, bool]]  # name; "array" (or pointer), "reference" or ""; can change it
    arrays: set[str]  # its own


class Memory:
    """Which arguments are arrays or variables of a caller inside the kernel, not memory outside it."""

    def __init__(self, functions: dict[str, Function]) -> None:
        self.functions = functions
        self.inside: dict[str, set[str]] = {
            name: {a for a, kind, change in f.arguments if kind == "reference" and change}
            for name, f in functions.items()}
        self.sized: dict[str, set[str]] = {name: set() for name in functions}  # arguments that need their size
        more = True
        while more:
            more = False
            for name, f in functions.items():
                for callee, argument, base, _, _ in self.passed(f.body):
                    if (base in f.arrays or base in self.inside[name]) and argument not in self.inside[callee]:
                        self.inside[callee].add(argument)
                        more = True

    def passed(self, code: str) -> list[tuple[str, str, str, str, bool]]:
        """Of the calls in some code: function, argument, the variable given for it, how, can change."""
        found = []
        for match in CALLED.finditer(code):
            if match.group(1) not in self.functions:
                continue
            given = arguments_of(code, match.end() - 1)
            for (argument, kind, change), value in zip(self.functions[match.group(1)].arguments, given):
                base = re.match(r"[\s&*(]*(\w+)", value)
                if kind and base:
                    found.append((match.group(1), argument, base.group(1), value.strip(), change))
        return found

    def used(self, function: str, code: str) -> dict[str, bool]:
        """The arguments of a function on its caller's side that some code uses, and whether it can change them."""
        out = {v: False for v in self.inside.get(function, set()) if word_in(v, code)}
        for _, _, base, _, change in self.passed(code):
            if base in out:
                out[base] |= change
        for v in out:  # not only in calls
            out[v] |= re.search(rf"\b{v}\b(?:\[[^\]]*\])*\s*(?:[-+*/%&|^]|<<|>>)?=(?!=)", code) is not None
        return out

    def need_size(self, function: str, argument: str) -> None:
        """An argument becomes a reference to an array, and so does what callers pass on for it."""
        if argument in self.sized[function]:
            return
        self.sized[function].add(argument)
        for name, f in self.functions.items():
            for callee, to, base, _, _ in self.passed(f.body):
                if callee == function and to == argument and base in self.inside[name]:
                    self.need_size(name, base)

    def problems(self) -> list[str]:
        """Calls that give only a part of an array where its size is needed."""
        return [f"{name}: '{value}' for '{to}' of {callee}: pass the whole array, whose size a task needs"
                for name, f in self.functions.items() for callee, to, _, value, _ in self.passed(f.body)
                if to in self.sized[callee] and not re.fullmatch(r"\w+(?:\[.*\])*", value, re.DOTALL)]

    def rewrite(self, text: str) -> str:
        """The arguments that need their size, in the definitions of a file."""
        for name, arguments in self.sized.items():
            kinds = {a: kind for a, kind, _ in self.functions[name].arguments}
            for match in re.finditer(rf"\b{re.escape(name)}\s*\(", text):
                end = closing(text, match.end() - 1)
                if not re.match(r"\s*\{", text[end:]) or not re.search(r"[\w*&>]\s+$", text[:match.start()]):
                    continue
                given = text[match.end():end]
                for a in sorted(arguments):
                    if kinds[a] == "array":
                        given = re.sub(rf"(^|,)(\s*)(const\s+)?[^,()]*?[\w>*\s]\b{a}\b(?:\[[^\]]*\])*(?=\s*[,)])",
                                       rf"\1\2\3auto& {a}", given, count=1)
                text = text[:match.end()] + given + text[end:]
                break
        return text


def without_comments(text: str) -> str:
    return re.sub(r"//[^\n]*|/\*.*?\*/", "", text, flags=re.DOTALL)


class Tasks:
    """Pipes and tasks for the functions that a kernel calls."""

    def __init__(self, dataflow: set[str], skipped: set[str], memory: Memory,
                 shared: set[str], starts: set[str], incoming: dict[str, set[str]]) -> None:
        self.dataflow, self.skipped = dataflow, skipped
        self.memory = memory
        self.starts = starts  # functions that start tasks, themselves or in others that they call
        self.incoming = incoming  # by function: the streams among its arguments that it reads
        self.shared = shared  # called in several places, with streams inside but none as argument
        self.function, self.count = "", 0
        self.text = ""  # of the file at hand
        self.notes: list[str] = []

    def convert(self, text: str, functions: list[str]) -> str:
        """All functions of a file."""
        self.text = text
        for name in functions:
            if name in self.skipped:
                continue
            at = 0
            for match in iter(lambda: re.compile(rf"\b{re.escape(name)}\s*\(").search(text, at), None):
                end = closing(text, match.end() - 1)
                brace = re.compile(r"(?:\s|//[^\n]*\n|const\b)*\{").match(text, end)
                at = end
                if brace and re.search(r"[\w*&>]\s+$|::$", text[:match.start()]):
                    last = closing(text, brace.end() - 1)
                    self.function, self.count = name, 0
                    body = self.body(text[brace.end():last - 1])
                    before = text[:match.start()]
                    if "hls_task<" in body:  # only inline functions give their lambdas a name outside
                        before = re.sub(r"^static\b(?=[^;{}()]*\Z)", "inline", before, flags=re.MULTILINE)
                        if not re.search(r"\btemplate\s*<[^;{}()]*\Z", before):
                            before = re.sub(r"^(?!inline|extern|template)(?=\w[^;{}()\n]*\Z)", "inline ", before,
                                            flags=re.MULTILINE)
                    text = before + text[match.start():brace.end()] + body + text[last - 1:]
                    at = len(before) + brace.end() - match.start() + len(body)
        for name in sorted(self.shared):
            text = self.own_pipes(text, name)
        return text

    @staticmethod
    def own_pipes(text: str, name: str) -> str:
        """A pipe is a type. An empty lambda, whose type is new at each call, gives each call its own."""
        out, at = [], 0
        for match in re.finditer(rf"\b{re.escape(name)}\s*(?:<[^;{{}}]*?>\s*)?\(", text):
            end = closing(text, match.end() - 1)
            defined = re.search(r"[\w*&>]\s+$", text[:match.start()]) and not re.search(
                r"\breturn\s+$", text[:match.start()])
            empty = not text[match.end():end - 1].strip()
            out += [text[at:match.end()], "auto /* caller */" if defined else "[] {}", "" if empty else ", "]
            at = match.end()
        return "".join([*out, text[at:]])

    def body(self, text: str) -> str:
        parts = chunks(text)
        depths = {m.group(1): m.group(2) for p in parts
                  if (m := re.match(r"\s*#pragma hlsbridge stream var\s*=\s*(\w+) depth\s*=\s*(\S+)", p))}
        made = set()
        for i, part in enumerate(parts):
            declared = STREAMS.fullmatch(part)
            if declared:
                parts[i] = "".join(self.pipe(declared.group(1), v.strip(), depths) for v in declared.group(2).split(","))
                made |= set(re.findall(r"(\w+)(?:\[[^\]]*\])?\s*(?:,|$)", declared.group(2)))
        parts = [p for p in parts if not ((m := re.match(r"\s*#pragma hlsbridge stream var\s*=\s*(\w+)", p))
                                          and m.group(1) in made)]
        # Without streams of its own, a function works in turn: its calls share arrays.
        if made and any(re.match(r"\s*#pragma hlsbridge dataflow\b", p) for p in parts):
            parts = self.region([p for p in parts if not re.match(r"\s*#pragma hlsbridge dataflow\b", p)])
        return "".join(parts)

    @staticmethod
    def pipe(kind: str, declared: str, depths: dict[str, str]) -> str:
        name, _, many = declared.rstrip("]").partition("[")
        what = f"{name}_id, {one_line(kind)}, {depths.get(name, '2')}"
        port = f"hls_ports<hls_pipes<{what}>, {many}>" if many else f"hls_port<hls_pipe<{what}>>"
        return f"\n    struct {name}_id;\n    {port} {name};"

    def region(self, parts: list[str]) -> list[str]:
        """The statements of a dataflow function, or of an unrolled loop in one."""
        # A variable that is no constant belongs to the calls that use it, which run in turn.
        own: dict[str, list[int]] = {}
        calls: list[int] = []
        parts = self.with_else(parts)
        first = ""  # what sets variables before the calls, in the kernel itself
        for i, part in enumerate(parts):
            code = without_comments(part).strip()
            variable = re.match(r"(?!return\b|const\b|constexpr\b|static\b|struct\b|using\b|typedef\b)"
                                r"[\w:]+(?:<.*>)?\s+(\w+\s*(?:\[[^;]*\]|=[^;]*|\{[^;]*\}|,[^;]*)?);", code, re.DOTALL)
            choice = re.match(r"(if|switch)\b", code)
            if (choice or re.match(r"\w+\s*=(?!=)", code)) and not calls and not re.search(
                    r"\b(?!(?:if|switch|while|for|sizeof)\b)[A-Za-z_]\w*\s*(?:<[^;{}()=]*>\s*)?\(", code):
                first += code
            elif CALL.match(code) or COUNTED.match(part) or re.match(r"(for|while|do)\b", code):
                calls.append(i)
            elif variable:
                names = re.findall(r"(?:^|,)\s*(\w+)", re.sub(r"\[[^\]]*\]|\{[^}]*\}|\([^)]*\)", "", variable.group(1)))
                if not calls and len(names) == 1 and self.fixed(names[0], i, parts, own):
                    continue
                own["|".join(names)] = [i, *(
                    j for j, p in enumerate(parts)
                    if re.match(rf"\s*#pragma hlsbridge \w+ var\s*=\s*(?:{'|'.join(names)})\b", p))]
            elif re.match(r"(if|switch|\{)", code):
                self.notes.append(f"{self.function}: '{one_line(code)[:60]}' in a dataflow function has no task")
        groups = [[i] for i in calls]
        own = {name: lines for name, lines in own.items() if not any(word_in(n, first) for n in name.split("|"))}
        for name, lines in own.items():
            using = [g for g in groups if any(word_in(n, parts[i]) for n in name.split("|") for i in g)]
            if using:
                groups = [g for g in groups if not any(g is u for u in using)]
                groups.append(sorted({*lines, *(i for g in using for i in g)}))
        groups = self.without_sharing(groups, parts)
        used = [self.memory.used(self.function, "".join(parts[i] for i in g)) for g in groups]
        # One group stays in the kernel and uses its arrays: the one that changes most of them.
        kept = max(range(len(groups)), key=lambda g: (sum(used[g].values()), len(used[g])), default=-1)
        if kept >= 0 and not used[kept]:
            # Or the one that reads the caller's stream: only one kernel or task may read a pipe, and the
            # caller may read this one elsewhere too.
            kept = next((g for g, group in enumerate(groups) for name in sorted(self.incoming.get(self.function, ()))
                         if any(CALL.match(parts[i].strip()) and word_in(name, parts[i]) for i in group)), -1)
        starting = [g for g, group in enumerate(groups) if any(
            word_in(name, parts[i]) for name in self.starts for i in group)]
        if starting:
            kept = starting[0]
        if len(starting) > 1:
            self.notes.append(f"{self.function}: several of its calls start tasks, which only the kernel can: "
                              + ", ".join(f"'{one_line(parts[groups[g][-1]])[:40]}'" for g in starting))
        gone: set[int] = set()
        made: dict[int, str] = {}
        sent, stays, back = "", "", ""
        loops: list[str] = []
        for g, group in enumerate(groups):
            rounds = self.unrolled(parts, group[0], gone) if len(group) == 1 else []
            gone |= set(group)
            if rounds:
                loops += rounds
                if used[g] or g in starting:
                    self.notes.append(f"{self.function}: rounds of an unrolled loop use {', '.join(sorted(used[g]))}"
                                      if used[g] else f"{self.function}: rounds of an unrolled loop start tasks")
                continue
            code = "".join(parts[i] for i in group)
            if g == kept:
                stays = code
                continue
            made[max(group)], to, fro = self.task(code, used[g])
            sent, back = sent + to, back + fro
        out = [made.get(i, "" if i in gone else p) for i, p in enumerate(parts)]
        last = next((i for i, p in enumerate(parts) if re.match(r"\s*return\b", p)), len(out) - 1)
        rest = sent + stays + back
        for loop in reversed(loops):
            rest = f"{loop}, [&] {{{rest}\n    }});"
        return [*out[:last], rest, *out[last:]]

    def fixed(self, name: str, at: int, parts: list[str], own: dict[str, list[int]]) -> bool:
        """Whether a variable keeps its first value, which needs no stream or memory: each task can have a copy."""
        first = without_comments(parts[at]).partition("=")[2]
        others = [without_comments(p) for i, p in enumerate(parts) if i != at]
        streams = {n for p in parts for n in re.findall(r"\bhls_ports?<.*>\s*(\w+);", p)}
        taken = {n for names in own for n in names.split("|")} | streams | self.incoming.get(self.function, set())
        if not first or re.search(r"[\[&*]\s*\w+\s*\]?\s*;|\[|\.\s*read\b", first) or any(word_in(n, first) for n in taken):
            return False
        for p in others:
            if re.search(rf"(?:\+\+|--|(?<!&)&)\s*{name}\b|\b{name}\s*(?:\+\+|--|\[|\.|(?:[-+*/%&|^]|<<|>>)?=(?!=))", p):
                return False
            for call in re.finditer(r"\b(\w+)\s*(?:<[^;{}()=]*>\s*)?\(", p):
                given = [g.strip() for g in arguments_of(p, call.end() - 1)]
                if name in given and call.group(1) not in ("if", "while", "for", "switch") and not self.by_value(call.group(1), given.index(name)):
                    return False
        return True

    def by_value(self, function: str, argument: int) -> bool:
        """Whether every function of this name in the file only gets a copy, or cannot change what it gets."""
        found = False
        for m in re.finditer(rf"[\w*&>]\s+{re.escape(function)}\s*\(", self.text):
            end = closing(self.text, m.end() - 1)
            if re.match(r"\s*(?:const\s*)?[;{]", self.text[end:]) and not re.search(r"\breturn\s+$", self.text[:m.start() + 1] + " "):
                given = arguments_of(self.text, m.end() - 1)
                if argument < len(given):
                    found = True
                    if re.search(r"[&*\[]", given[argument]) and not re.match(r"\s*const\b[^*]*&", given[argument]):
                        return False
        return found

    @staticmethod
    def with_else(parts: list[str]) -> list[str]:
        """An 'if' and its 'else' are one statement."""
        out: list[str] = []
        for part in parts:
            if out and re.match(r"else\b", without_comments(part).strip()):
                at = next((i for i in range(len(out) - 1, -1, -1) if without_comments(out[i]).strip()), 0)
                out[at:] = ["".join([*out[at:], part])]
            else:
                out.append(part)
        return out

    def without_sharing(self, groups: list[list[int]], parts: list[str]) -> list[list[int]]:
        """Joins calls if one changes what another one uses: they run in turn."""
        done: list[list[int]] = []
        for group in sorted(groups):
            use = self.memory.used(self.function, "".join(parts[i] for i in group))
            for other in list(done):
                those = self.memory.used(self.function, "".join(parts[i] for i in other))
                if any((use[v] or those[v]) for v in use.keys() & those.keys()):
                    done.remove(other)
                    group = sorted({*group, *other})
            done.append(group)
        return done

    def unrolled(self, parts: list[str], at: int, gone: set[int]) -> list[str]:
        """An unrolled loop, with a task for each round: the start of a call of hls_parallel. A loop with
        several calls becomes several loops."""
        loop = COUNTED.match(parts[at])
        before = at - 1
        while before >= 0 and re.fullmatch(r"\s*(\w+\s*:|//[^\n]*)", parts[before]):
            before -= 1
        if not loop or before < 0 or not UNROLL.fullmatch(parts[before]):
            return []
        body = parts[at][loop.end():].strip()
        inner = [p for p in chunks(body[1:-1] if body.startswith("{") else body) if p.strip()]
        calls = [p for p in inner if CALL.match(p.strip())]
        if len(calls) > 1 and len(calls) < len(inner):  # what is not a call can belong to several
            self.notes.append(f"{self.function}: an unrolled loop has more than calls: '{one_line(inner[0])[:40]}'")
        gone |= set(range(before, at))
        return [f"\n    hls_parallel<{loop.group(2).strip()}>([=](auto {loop.group(1)}) mutable {{{p}\n    }}"
                for p in (calls if len(calls) == len(inner) else ["".join(inner)])]

    def task(self, code: str, used: dict[str, bool]) -> tuple[str, str, str]:
        """A task; what the kernel sends it, and what it gets back."""
        name = f"task_{self.count}"
        self.count += 1
        ids = first = names = last = to = fro = ""
        for v, change in sorted(used.items()):
            own = f"{name}_{v}"
            self.memory.need_size(self.function, v)
            ids += f"\n    struct {own}_in;" + (f"\n    struct {own}_out;" if change else "")
            first += f"\n    hls_own<decltype({v})> {own};\n    hls_receive<{own}_in>({own});"
            names += f"\n    {'' if change else 'const '}auto& {v} = {own};"
            to += f"\n    hls_send<{own}_in>({v});"
            if change:
                last += f"\n    hls_send<{own}_out>({own});"
                fro += f"\n    hls_receive<{own}_out>({v});"
        if used:
            code = f"{first}\n    {{{names}{code}\n    }}{last}"
        return (f"{ids}\n    auto {name}_code = [=]() mutable {{{code}\n    }};\n"
                f"    hls_task<decltype({name}_code)> {name};\n    {name}.async({name}_code);", to, fro)


__all__ = ["Function", "Memory", "Port", "Tasks", "Top", "problem", "rename_body", "replace_globals", "replace_statics", "write_kernels"]
