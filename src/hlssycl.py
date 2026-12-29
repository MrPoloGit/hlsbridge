# SPDX-License-Identifier: MIT
"""Rewrites some SYCL forms to simpler ones with the same meaning, before hlsaltera.py reads them.

Lines keep their numbers, so messages still point to the original."""
from __future__ import annotations

import re

from hlsaxi import blank, pieces
from hlskernel import closing

BLOCK = re.compile(r"\b(?:::\s*)?(?:\w+\s*::\s*)*(fpga_loop_fuse_independent|fpga_loop_fuse|math_dsp_control)\s*(?=[<(])")
TASKS = re.compile(r"\b(?:::\s*)?(?:\w+\s*::\s*)*task_sequence\s*(?=<)")
AUTORUN = re.compile(r"\b(?:fpga_tools\s*::\s*)?(Autorun|AutorunForever)\s*(?=<)")


def behind(plain: str, at: int) -> int:
    """The place behind the '>' that belongs to the '<' at a place."""
    depth = 0
    for i in range(at, len(plain)):
        depth += (plain[i] == "<") - (plain[i] == ">" and plain[i - 1] != "-")
        if not depth:
            return i + 1
    return len(plain)


def lines(old: str, new: str) -> str:
    """New text with as many line ends as the old one."""
    return new + "\n" * (old.count("\n") - new.count("\n"))


def constant_value(text: str, known: dict[str, str]) -> int | None:
    """The value of a constant expression with these names."""
    for _ in range(30):
        name = re.search(r"\b[A-Za-z_]\w*\b", text)
        if not name:
            break
        if name.group() not in known:
            return None
        text = f"({known[name.group()]})".join(re.split(rf"\b{name.group()}\b", text))
    if len(text) > 500 or not re.fullmatch(r"[\d\s()+*/%-]+", text) or re.search(r"\*\s*\*|/\s*/", text):
        return None
    try:
        return int(eval(text.replace("/", "//"), {"__builtins__": {}}))  # only digits and signs
    except (SyntaxError, TypeError, ZeroDivisionError):
        return None


def constants(code: str) -> dict[str, str]:
    return {m.group(1): m.group(2).strip() for m in re.finditer(
        r"\bconstexpr\s+(?:static\s+)?[\w:]+\s+(\w+)\s*[={]\s*([^;{}]*?)\s*\}?\s*;", blank(code))}


class Simple:
    def __init__(self) -> None:
        self.hints: list[str] = []
        self.aliases: dict[str, str] = {}
        self.endless: set[str] = set()  # kernel classes that start again by themselves

    def names_of(self, codes: list[str]) -> None:
        """Remembers 'namespace a = sycl::b;' of all files."""
        for code in codes:
            self.aliases |= dict(re.findall(r"\bnamespace\s+(\w+)\s*=\s*((?:::)?\s*(?:sycl|cl)\s*::[\w:\s]*?)\s*;", blank(code)))

    def text(self, code: str) -> str:
        for name, full in self.aliases.items():
            code = re.sub(rf"(?<![\w:]){name}\s*::", f"{full}::", code)
        code = self.pointers(self.names(self.unroll(self.constants(code))))
        return self.tasks(self.autorun(self.blocks(code)))

    def constants(self, code: str) -> str:
        """Our ac_fixed cannot be constexpr."""
        names = [r"ac_u?(?:int|fixed)\s*<[^;=]*>", *re.findall(r"\busing\s+(\w+)\s*=\s*ac_\w+\s*<", code)]
        return re.sub(rf"\bconstexpr(?=\s+(?:{'|'.join(names)})\s+\w+\s*[={{(])", "const", code)

    def names(self, code: str) -> str:
        """The name of a pipe that a function declares moves in front of the function, where kernels can use it."""
        while m := re.search(r"^[ \t]+using\s+\w+\s*=\s*[\w:]*\bpipe\s*<\s*(class\s+(\w+))\s*,", plain := blank(code), re.MULTILINE):
            before = plain[:m.start()]
            last = max((x.end() for x in re.finditer(r"^(?:\}[^\n]*|#[^\n]*|(?:class|using)\b[^\n]*;[ \t]*)\n", before, re.MULTILINE)), default=0)
            first = re.compile(r"^\w", re.MULTILINE).search(before, last)
            at = first.start() if first else last
            code = code[:at] + f"class {m.group(2)}; " + code[at:m.start(1)] + m.group(2) + code[m.end(1):]
        return code

    def pointers(self, code: str) -> str:
        """host_ptr<T> p(q); is a pointer."""
        return re.sub(r"\b(?:::\s*)?(?:\w+\s*::\s*)*(?:host_ptr|device_ptr)\s*<\s*([\w:]+)\s*>\s+(\w+)\s*\(([^()]*)\)\s*;",
                      r"\1* \2 = \3;", code)

    def unroll(self, code: str) -> str:
        """Writes out the rounds of loops that count in the type of a pipe, and copies of a kernel."""
        if not re.search(r"\bPipeAt\s*<", code):
            return code
        known = constants(code)
        pattern = re.compile(r"\b(?:\w+\s*::\s*)*(UnrolledLoop|SubmitComputeUnits)\s*(?=<)")
        at = 0
        while m := pattern.search(plain := blank(code), at):
            at = m.end()
            end = behind(plain, m.end())
            head = re.compile(r"\s*\((\s*\w+\s*,)?\s*\[[^\]]*\]\s*\(\s*auto\s+(\w+)\s*\)\s*(?=\{)").match(plain, end)
            if not head:
                continue
            last = closing(plain, head.end())
            tail = re.compile(r"\s*\)\s*;").match(plain, last)
            body = re.sub(r"//[^\n]*|/\*.*?\*/", "", code[head.end():last], flags=re.DOTALL)
            inside = "(" + code[m.end() + 1:end - 1] + ")"
            given = [inside[a:b].strip() for a, b in pieces(inside, 0)]
            units = m.group(1) == "SubmitComputeUnits"
            bounds = [constant_value(g, known) for g in (given[:1] if units else given)]
            if not tail or not re.search(r"\bPipeAt\s*<", body) or "#" in body or None in bounds or len(bounds) > 2:
                continue
            rounds = []
            for n in range(*(b for b in bounds if b is not None)):
                one = " ".join(re.sub(rf"\b{head.group(2)}\b", str(n), body).split())
                rounds.append(f"{head.group(1).strip(' ,')}.single_task<{given[1]}<{n}>>([=] {one});" if units and head.group(1) else one)
            code = code[:m.start()] + lines(code[m.start():tail.end()], "{ " + " ".join(rounds) + " }") + code[tail.end():]
            at = m.start()

        def index(m: re.Match[str]) -> str:
            numbers = [constant_value(x, known) for x in m.group(1).split(",")]
            return m.group() if None in numbers else f"PipeAt<{', '.join(map(str, numbers))}>"
        return re.sub(r"\bPipeAt\s*<([^<>]*)>", index, code)

    def blocks(self, code: str) -> str:
        """fpga_loop_fuse([&] { ... }); becomes a block with a pragma."""
        at = 0
        while m := BLOCK.search(plain := blank(code), at):
            at = m.end()
            start = behind(plain, m.end()) if plain[m.end()] == "<" else m.end()
            head = re.compile(r"\s*\(\s*\[\s*&\s*\]\s*(?:\(\s*\)\s*)?(?=\{)").match(plain, start)
            if not head:
                continue
            end = closing(plain, head.end())
            tail = re.compile(r"\s*\)\s*;").match(plain, end)
            if not tail:
                continue
            mark = ""
            if m.group(1) == "math_dsp_control":
                self.hints.append("'math_dsp_control' has no counterpart; choose with BIND_OP if it matters")
            else:
                mark = f" [[hlsbridge::{'merge_force' if 'independent' in m.group(1) else 'merge'}]];"
            code = (code[:m.start()] + lines(code[m.start():head.end()], "") + "{" + mark + code[head.end() + 1:end]
                    + lines(code[end:tail.end()], "") + code[tail.end():])
            at = m.start() + 1
        return code

    def autorun(self, code: str) -> str:
        """A global fpga_tools::Autorun becomes an object that starts the kernel."""
        def uses(plain: str) -> list[re.Match[str]]:
            return [x for x in AUTORUN.finditer(plain) if re.compile(r"\s*\w+\s*[{(]").match(plain, behind(plain, x.end()))]
        while found := uses(plain := blank(code)):
            m = found[0]
            end = behind(plain, m.end())
            named = re.compile(r"\s*(\w+)\s*(?=[{(])").match(plain, end)
            assert named is not None
            last = closing(plain, named.end())
            inside = "(" + code[named.end() + 1:last - 1] + ")"
            parts = [inside[a:b].strip() for a, b in pieces(inside, 0)]
            kernel = re.match(r"(?:\w+::)*(\w+)", parts[-1])
            if m.group(1) == "AutorunForever" and kernel:
                self.endless.add(kernel.group(1))
            name = named.group(1)
            code = code[:m.start()] + lines(code[m.start():last], (
                f"struct {name}_start {{ {name}_start() {{ sycl::queue q{{{parts[0]}}}; "
                f"q.single_task<{code[m.end() + 1:end - 1].strip()}>({parts[-1]}); }} }} {name}")) + code[last:]
        return code

    def tasks(self, code: str) -> str:
        """Calls through a task_sequence become calls; results wait in a queue."""
        found = []
        for m in TASKS.finditer(plain := blank(code)):
            end = behind(plain, m.end())
            named = re.compile(r"\s*(\w+)\s*;").match(plain, end)
            if named:
                inside = "(" + code[m.end() + 1:end - 1] + ")"
                function = inside[slice(*pieces(inside, 0)[0])].strip()
                found.append((m.start(), named.end(), named.group(1), function))
        for start, end, name, function in reversed(found):
            result = re.search(rf"(?:^|[;}}\]\n])\s*((?:[\w:]+(?:<[^;{{}}]*?>)?[\s*&]+)+?){re.escape(function.split('::')[-1])}\s*\(", plain)
            kind = re.sub(r"\b(?:static|inline|SYCL_EXTERNAL)\b", "", result.group(1)).strip() if result else "void"
            scope = plain.rfind("{", 0, start)
            depth, last = 1, start
            while depth and last < len(plain):
                depth += (plain[last] == "{") - (plain[last] == "}")
                last += 1
            body = code[end:last]
            if kind == "void":
                body = re.sub(rf"\b{name}\s*\.\s*async\s*\(", f"{function}(", body)
                body = re.sub(rf"\b{name}\s*\.\s*get\s*\(\s*\)\s*;", "", body)
                new = " [[hlsbridge::tasks]];"
                if "[[hlsbridge::tasks]]" in body:  # one is enough for all
                    body = body.replace(" [[hlsbridge::tasks]];", "", 1)
            else:
                while call := re.search(rf"\b{name}\s*\.\s*async\s*(?=\()", blank(body)):
                    after = closing(blank(body), call.end())
                    body = body[:call.start()] + f"{name}.write({function}{body[call.end():after]})" + body[after:]
                body = re.sub(rf"\b{name}\s*\.\s*get\s*\(\s*\)", f"{name}.read()", body)
                new = f"hls_results<{kind}, 16> {name};"
            assert scope >= 0
            code = code[:start] + lines(code[start:end], new) + body + code[last:]
            plain = blank(code)
        if found:
            self.hints.append("tasks of a 'task_sequence' are plain calls now")
        return code
