#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Give Catapult's blocks AXI4 masters, from the memory pointers of a top function that hlsread.py read.

Catapult has no pragma for one: a pointer argument would become memory inside the block. So a pointer
becomes the channels of an AXI4 port and an address, in every function that it reaches, and hls_axi.h
does the accesses. Blocks that run side by side get a port each, since a channel has one writer and one
reader. The design has the suffix _axi; a function with the original's name and arguments runs it for
the C test."""
from __future__ import annotations

import re
from typing import NamedTuple

from hlskernel import CALLED, Function, angles, closing, word_in

AXI = "_axi"  # added to the top function's name
CORE = "_core"  # the same, if a block with registers starts it
LITE = {"aw": "hls_lite_address", "w": "hls_lite_write", "b": "hls_axi_response", "ar": "hls_lite_address",
        "r": "hls_lite_data"}
READ = ("ar", "r")
WRITE = ("aw", "w", "b")
CHANNELS = {"read": READ, "write": WRITE, "both": READ + WRITE}
KINDS = {"read": "hls_reader", "write": "hls_writer", "both": "hls_memory"}
LEAD = re.compile(r"(?:\s+|#[^\n]*\n|//[^\n]*\n|/\*.*?\*/)*", re.DOTALL)
ASSIGNED = r"\s*(?:=(?!=)|(?:[-+*/%&|^]|<<|>>)=|\+\+|--)"
COUNTED = re.compile(r"\bfor\s*\(\s*[\w:]+(?:\s+(?:int|long))*\s+(\w+)\s*=\s*([^;]+);\s*\1\s*(<=?)\s*([^;]+);\s*"
                     r"(?:\1\s*\+\+|\+\+\s*\1|\1\s*\+=\s*1)\s*\)")
HINT = re.compile(r"[ \t]*#pragma hlsbridge burst port\s*=\s*(\w+)\s+start\s*=\s*(\S.*?)\s+count\s*=\s*(\S[^\n]*)\n")


class Use(NamedTuple):
    """One place where a function uses a pointer."""
    how: str  # read, write, both, call, copy, move (p += n); or bad
    start: int
    end: int
    form: str = ""  # [], *, *( or the called function
    at: str = ""  # the index
    argument: str = ""  # of the called function


def blank(code: str) -> str:
    """The same length, without comments, preprocessor lines and strings."""
    return re.sub(r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\"|^[ \t]*#(?:[^\n]*\\\n)*[^\n]*",
                  lambda m: re.sub(r"[^\n]", " ", m.group()), code, flags=re.DOTALL | re.MULTILINE)


def bodies(texts: list[str], names: list[str]) -> dict[str, str]:
    """The functions' bodies, as they stand in the files."""
    out = {}
    for text in texts:
        plain = blank(text)
        for m in CALLED.finditer(plain):
            if m.group(1) in names and re.search(r"[\w*&>]\s+$", plain[:m.start()]):
                brace = re.compile(r"\s*\{").match(plain, closing(plain, m.end() - 1))
                if brace:
                    out[m.group(1)] = text[brace.end() - 1:closing(text, brace.end() - 1)]
    return out


def pieces(code: str, at: int) -> list[tuple[int, int]]:
    """Where the arguments are, in the brackets that open at a position; without comments before them."""
    plain = blank(code)
    end = closing(plain, at) - 1
    out, start, i = [], at + 1, at + 1
    while i < end:
        if plain[i] in "([{":
            i = closing(plain, i)
            continue
        if angles(plain, i):
            i = angles(plain, i)
            continue
        if plain[i] == ",":
            out.append((start, i))
            start = i + 1
        i += 1
    if out or plain[start:end].strip():
        out.append((start, end))
    lead = [LEAD.match(code, a, b) for a, b in out]
    return [(m.end() if m else a, len(code[:b].rstrip())) for m, (a, b) in zip(lead, out)]


class Masters:
    """Which arguments point to memory outside the block, and the ports that they need."""

    def __init__(self, functions: dict[str, Function], tops: dict[str, set[str]], blocks: set[str],
                 elements: dict[tuple[str, str], str], registers: dict[str, dict[str, int]]) -> None:
        self.functions, self.blocks = functions, blocks
        self.tops = tops
        self.elements = elements
        self.registers = registers  # by top function: the arguments in them, and their bits; negative: only a place
        self.order = {n: [a for a, _, _ in f.arguments] for n, f in functions.items()}
        self.from_top: dict[tuple[str, str], set[tuple[str, str]]] = {}
        self.left: dict[tuple[str, str], str] = {}  # pointers of tops that stay as they were, and why
        self.reach()
        for top, pointer in self.left:
            if pointer in self.registers.get(top, {}):
                self.registers[top][pointer] = -64  # the place stays free, so that the next ones do not move

    def reach(self) -> None:
        self.from_top = {(t, p): {(t, p)} for t, ports in self.tops.items() for p in sorted(ports)}
        more = True
        while more:
            more = False
            for (function, pointer), tops in list(self.from_top.items()):
                for use in self.uses(function, pointer):
                    if use.how == "call":
                        there = self.from_top.setdefault((use.form, use.argument), set())
                        more |= not tops <= there
                        there |= tops
        bad: dict[tuple[str, str], str] = {}
        for (function, pointer), tops in self.from_top.items():
            wrong = next((u for u in self.uses(function, pointer)
                          if u.how == "bad" or (u.how == "call" and u.form == function)), None)
            if wrong:
                bad |= dict.fromkeys(tops, f"'{self.functions[function].body[wrong.start:wrong.end]}' in {function}")
        for name, f in self.functions.items():  # an array of the block's own where others give a pointer
            for callee, argument, start, end in self.passed(f.body):
                base = re.match(r"[\s&*(]*(\w+)", f.body[start:end])
                if (callee, argument) in self.from_top and not (base and (name, base.group(1)) in self.from_top):
                    known = base is None or base.group(1) in f.arrays or base.group(1) in self.order[name]
                    if known and self.used_by_top(name):  # else in an #if that does not hold
                        bad |= dict.fromkeys(self.from_top[callee, argument],
                                             f"{callee} is also called with memory inside the block")
        if bad:
            for tops in self.from_top.values():  # a function has one type for each argument
                if tops & bad.keys():
                    bad |= {t: bad.get(t, "it shares functions with such a pointer") for t in tops}
            self.left |= bad
            self.tops = {t: {p for p in ports if (t, p) not in bad} for t, ports in self.tops.items()}
            self.reach()

    def used_by_top(self, name: str) -> bool:
        found, new = {name}, {name}
        while new:
            new = {n for n, f in self.functions.items() if any(
                m.group(1) in found for m in CALLED.finditer(f.body))} - found
            found |= new
        return bool(found & self.tops.keys())

    def passed(self, code: str) -> list[tuple[str, str, int, int]]:
        """Arguments of the calls in some code: function, its argument, and where the value is."""
        plain = blank(code)
        out = []
        for m in CALLED.finditer(plain):
            if m.group(1) in self.functions:
                given, names = pieces(code, m.end() - 1), self.order[m.group(1)]
                if len(given) <= len(names):  # else another function with the same name
                    out += [(m.group(1), name, a, b) for name, (a, b) in zip(names, given)]
        return out

    def uses(self, function: str, pointer: str) -> list[Use]:
        return self.uses_in(self.functions[function].body, pointer) if function in self.functions else []

    def uses_in(self, code: str, pointer: str) -> list[Use]:
        plain = blank(code)
        calls = self.passed(code)
        copies = [(m, pieces(code, m.end() - 1)) for m in re.finditer(r"\b(?:std::)?memcpy\s*\(", plain)]
        out = []
        for m in re.finditer(rf"(?<![\w.])(?<!->){re.escape(pointer)}\b", plain):
            start, end, form, index = m.start(), m.end(), "", ""
            call = next((c for c in calls if c[2] <= start < c[3]), None)
            if call and re.fullmatch(rf"{pointer}(?:\s*\+.*)?|&\s*{pointer}\s*\[[^\]]*\]", plain[call[2]:call[3]], re.DOTALL):
                out.append(Use("call", call[2], call[3], call[0], "", call[1]))
                continue
            copy = next(((c, n) for c, a in copies for n, (x, y) in enumerate(a[:2]) if x <= start < y), None)
            if copy:
                x, y = pieces(code, copy[0].end() - 1)[copy[1]]
                value = re.sub(r"^\((?:const |volatile )*\w[\w:<> ]*\*\s*\)\s*", "", plain[x:y])
                good = re.fullmatch(rf"{pointer}(?:\s*\+.*)?|&\s*{pointer}\s*\[[^\]]*\]", value, re.DOTALL)
                out.append(Use("copy" if good else "bad", x, y, "write" if copy[1] == 0 else "read", value))
                continue
            before = plain[:start]
            star = re.search(r"(\*)\s*(\(\s*)?$", before)  # a pointer cannot be multiplied
            moves = re.match(r"\s*(?:[-+]=|\+\+\s*;|--\s*;)", plain[end:])
            if moves and re.search(r"[;{}:]\s*$", before):
                out.append(Use("move", start, end + moves.end()))
                continue
            if re.match(r"\s*\[", plain[end:]):
                opens = plain.index("[", end)
                end, form = closing(plain, opens), "[]"
                index = code[opens + 1:end - 1]
            elif star and star.group(2):
                opens = plain.rindex("(", 0, start)
                index = re.sub(r"^\s*\+", "", code[m.end():closing(plain, opens) - 1])
                start, end, form = star.start(1), closing(plain, opens), "*("
            elif star:
                start, form = star.start(1), "*"
            after = plain[end:]
            how = "read"
            if not form or re.match(r"\s*\[", after) or re.search(r"(?:\+\+|--|[(,=]\s*&)\s*$", plain[:start]):
                how = "bad"
            elif re.match(r"\s*=(?!=)", after):
                how = "write"
            elif re.match(r"\s*[-+]=", after):
                how = "both"
            elif re.match(ASSIGNED, after) or re.match(r"\s*(?:\.|->)\s*[\w.]+(?:\[[^\]]*\])?" + ASSIGNED, after):
                how = "bad"
            out.append(Use(how, start, end, form, index))
        return out

    def ports(self, function: str, pointer: str) -> tuple[str, list[str]]:
        """What the function itself does with the memory ("" for nothing), and its blocks' ports after that."""
        own: set[str] = set()
        blocks: list[str] = []
        for use in self.uses(function, pointer):
            if use.how == "call":
                core, others = self.ports(use.form, use.argument)
                if use.form in self.blocks:
                    blocks += [core] * bool(core)
                elif core:
                    own.add(core)
                blocks += others
            elif use.how != "move":
                own.add(use.form if use.how == "copy" else use.how)
        return "both" if len(own) > 1 else next(iter(own), ""), blocks

    def channels(self, function: str, pointer: str) -> list[tuple[str, str]]:
        """Of all ports: the names, and which channel it is."""
        core, blocks = self.ports(function, pointer)
        return [(f"{name}_{c}", c) for n, mode in enumerate([core] * bool(core) + blocks)
                for name in [f"{pointer}_{n}" if n else pointer] for c in CHANNELS[mode]]

    def body(self, function: str, types: dict[str, str]) -> str:
        """The function's body with ports in place of the pointers. ``types`` are those of their elements."""
        code = self.functions[function].body
        edits: list[tuple[int, int, str]] = []
        begin = ""
        if function in self.registers and not re.search(r"#pragma hlsbridge interface control port\s*=\s*return\b", code):
            begin = "\n#pragma hlsbridge interface control port = return"
        for pointer, element in types.items():
            core, _ = self.ports(function, pointer)
            taken = 1 if core else 0
            names = ", ".join(f"{pointer}_{c}" for c in CHANNELS.get(core, ()))
            uses = self.uses(function, pointer)
            moves = any(u.how == "move" for u in uses)
            const = "" if moves else "const "
            if core:
                begin += f"\n    {const}{KINDS[core]}<{element}> {pointer}({names}, {pointer}_at);"
            elif uses:
                begin += f"\n    {const}hls_pointer<{element}> {pointer}({pointer}_at);"
            changes, burst = self.bursts(code, pointer, element, uses)
            edits += changes
            for use in uses:
                if use.how == "call":
                    mode, others = self.ports(use.form, use.argument)
                    given = []
                    if mode and use.form not in self.blocks:
                        given += [f"{pointer}_{c}" for c in CHANNELS[mode]]
                        rest = others
                    else:
                        rest = [mode] * bool(mode) + others
                    for m in rest:
                        name = f"{pointer}_{taken}" if taken else pointer
                        given += [f"{name}_{c}" for c in CHANNELS[m]]
                        taken += 1
                    value = code[use.start:use.end]
                    inside = re.fullmatch(r"&\s*(\w+)\s*\[(.*)\]", value, re.DOTALL)
                    value = f"{inside.group(1)} + ({inside.group(2)})" if inside else value
                    at = f"{pointer}_at" if value == pointer and not moves else f"({value}).address"
                    edits.append((use.start, use.end, ", ".join([*given, at])))
                elif use.how == "copy":
                    inside = re.fullmatch(r"&\s*(\w+)\s*\[(.*)\]", use.at, re.DOTALL)
                    edits.append((use.start, use.end, f"{inside.group(1)} + ({inside.group(2)})" if inside else use.at))
                elif core == "both" and use.how == "read" and use not in burst:
                    if use.form == "[]":
                        opens = code.index("[", use.start)
                        edits += [(opens, opens + 1, ".read("), (use.end - 1, use.end, ")")]
                    else:
                        edits.append((use.start, use.start + 1, f"{pointer}.read") if use.form == "*("
                                     else (use.start, use.end, f"{pointer}.read(0)"))
        for found in re.finditer(r"\b(?:std::)?memcpy\s*(?=\()", blank(code)):
            for n, (a, b) in enumerate(pieces(code, found.end())[:2]):
                if any(u.how == "copy" and u.start == a for p in types for u in self.uses(function, p)):
                    edits.append((found.start(), found.end(), "hls_axi_load" if n else "hls_axi_save"))
        for a, b, new in sorted(edits, key=lambda e: e[:2], reverse=True):
            code = code[:a] + new + code[b:]
        return "{" + begin + HINT.sub("", code[1:])

    def bursts(self, code: str, pointer: str, element: str, uses: list[Use]) -> tuple[list[tuple[int, int, str]], list[Use]]:
        """Loops that read or write elements in a row: found by themselves, or by a hint before them."""
        plain = blank(code)
        hints = {m.end(): m for m in HINT.finditer(code) if m.group(1) == pointer}
        edits: list[tuple[int, int, str]] = []
        done: list[Use] = []
        for loop in re.finditer(r"\bfor\s*\(", plain):
            head = closing(plain, loop.end() - 1)
            at = re.compile(r"\s*").match(plain, head).end()  # type: ignore[union-attr]
            end = closing(plain, at) if plain[at:at + 1] == "{" else plain.find(";", at) + 1
            if any(u.how == "move" and at <= u.start < end for u in uses):
                continue
            before = re.search(r"(?:^[ \t]*(?:#pragma[^\n]*|//[^\n]*|\w+[ \t]*:(?!:)[ \t]*)?\n)*[ \t]*(?:\w+[ \t]*:(?!:)\s*)?\Z",
                               code[:loop.start()], re.MULTILINE)
            first = before.start() if before else loop.start()
            if not re.search(r"(?:^|[{};])\s*$", plain[:first]) or re.search(r"#pragma hls_unroll", code[first:loop.start()]):
                continue
            inner = [u for u in uses if at <= u.start < end]
            if len(inner) != 1 or inner[0].how not in ("read", "write") or inner[0].form != "[]" or inner[0] in done:
                continue
            use = inner[0]
            opens = code.index("[", use.start)
            statement = max(plain.rfind(c, 0, use.start) for c in ";{}:") + 1
            assigns = plain[statement:use.start].strip() == ""
            if use.how == "write" and not assigns:
                continue
            hint = next((m for m in hints.values() if first <= m.start() and m.end() <= loop.start()), None)
            if hint:
                start, count = hint.group(2), hint.group(3).strip()
            else:
                found = COUNTED.match(plain, loop.start(), head)
                plan = self.in_a_row(found, plain[at:end], use, plain[at:use.start]) if found else None
                if not plan:
                    continue
                start, count = plan
            name = f"{pointer}_burst_{len(done) + 1}"
            names = ", ".join(f"{pointer}_{c}" for c in CHANNELS[use.how])
            edits += [(first, first, f"    hls_{use.how}_burst<{element}> {name}({names}, {pointer} + ({start}), {count});\n"),
                      (end, end, f"\n    {name}.finish();")]
            if use.how == "read":
                edits += [(use.start, opens + 1, f"{name}.read({pointer} + ("), (use.end - 1, use.end, "))")]
            else:
                equals = plain.index("=", use.end)
                stop = equals
                while plain[stop] != ";":
                    stop = closing(plain, stop) if plain[stop] in "([{" else stop + 1
                edits += [(use.start, opens + 1, f"{name}.write({pointer} + ("), (use.end - 1, equals + 1, "),"),
                          (stop, stop, ")")]
            done.append(use)
        return edits, done

    @staticmethod
    def in_a_row(loop: re.Match[str], body: str, use: Use, before: str) -> tuple[str, str] | None:
        """The first index and the number of elements, if each round uses the next one."""
        variable, first, compare, last = (g.strip() for g in loop.groups())
        statement = re.split(r"[;{}]|\w\s*:(?!:)", before)[-1]
        if (re.search(r"\b(?:break|continue|return|goto|while|do)\b", body) or before.count("{") - before.count("}") > 1
                or re.search(r"^\s*(?:if|else|for|switch|case)\b|\?|&&|\|\|", statement)
                or (not before.startswith("{") and before.strip())
                or re.search(r"\b(?:if|for|else)\b[^;{}]*$", before)):
            return None
        parts = re.fullmatch(rf"(?:([\w\s*+().-]+?)\s*\+\s*)?{variable}(?:\s*\+\s*([\w\s*+().]+))?", use.at.strip())
        if not parts or any(p and p.count("(") != p.count(")") for p in parts.groups()):
            return None
        base = " + ".join(p for p in parts.groups() if p)
        for name in set(re.findall(r"[A-Za-z_]\w*", f"{base} {last} {variable}")):
            if re.search(rf"(?:\+\+|--)\s*{name}\b|\b{name}\b{ASSIGNED}", body) or (name == variable and word_in(name, base)):
                return None
        if re.search(r"\w\s*\(", base + last):  # a call may not give the same each time
            return None
        start = " + ".join(p for p in (base, "" if first == "0" else first) if p) or "0"
        count = last if first == "0" else f"static_cast<int64_t>({last}) - static_cast<int64_t>({first})"
        return start, f"{count} + 1" if compare == "<=" else count

    def rewrite(self, text: str) -> str:
        """All functions of a file."""
        for name in {**{f: None for f, _ in self.from_top}, **dict.fromkeys(self.registers)}:
            pointers = [p for f, p in self.from_top if f == name]
            at = 0
            for match in iter(lambda: re.compile(rf"\b{re.escape(name)}\s*\(").search(text, at), None):
                end = closing(blank(text), match.end() - 1)
                brace = re.compile(r"\s*\{").match(blank(text), end)
                at = end
                typed = re.search(r"(?<!\breturn)(?<!\belse)[\w*&>]\s+$", blank(text)[:match.start()])
                if typed and name not in self.tops and name not in self.registers and re.match(r"\s*;", blank(text)[end:]):
                    given = self.header(name, pointers, text, match.start(), end)[0]  # only declared here
                    text = given + text[end:]
                    at = len(given)
                if brace and typed:
                    last = closing(text, brace.end() - 1)
                    new = self.definition(name, pointers, text, match.start(), end, brace.end() - 1, last)
                    first = text.rfind("\n", 0, match.start()) + 1
                    if not text[first:match.start()].strip():  # the type is on the line before
                        first = text.rfind("\n", 0, first - 1) + 1
                    if name in self.tops or name in self.registers:
                        new = self.with_wrapper(name, pointers, text[first:end], new[first:])
                        above = text[:first]
                        if name in self.registers:
                            above = re.sub(r"#pragma hls_design top\n\Z", "#pragma hls_design\n", above)
                        text = above + new + text[last:]
                        at = len(above) + len(new)
                    else:
                        text = new + text[last:]
                        at = len(new)
        return text

    def header(self, name: str, pointers: list[str], text: str, start: int, end: int) -> tuple[str, dict[str, str]]:
        """The file up to the end of a function's arguments, and what the pointers point to."""
        opens = text.index("(", start)
        types, defaults = {}, {}
        header = text[:end]
        parts = pieces(text, opens)
        for n, (a, b) in reversed(list(enumerate(parts))):
            pointer, element = declared(text[a:b])
            if len(parts) == len(self.order[name]):  # a declaration may use other names
                pointer = self.order[name][n]
            if pointer in pointers:
                if not re.search(r"[*\[]", text[a:b]):  # a template argument is the pointer
                    kind, element = element, self.elements[min(self.from_top[name, pointer])]
                    defaults[kind] = f"{element}*"  # it can no longer be found from the argument
                types[pointer] = element
                kinds = channel_types(element)
                header = header[:a] + ", ".join([
                    *(f"channel<{kinds[c]}>& {n}" for n, c in self.channels(name, pointer)),
                    f"uint64_t {pointer}_at"]) + header[b:]
        at = header.rfind("template", 0, start)
        for kind, pointer in defaults.items():
            header = header[:at] + re.sub(rf"\b(class|typename) {kind}\b", rf"\1 {kind} = {pointer}", header[at:], count=1)
        return header, types

    def definition(self, name: str, pointers: list[str], text: str, start: int, end: int, brace: int, last: int) -> str:
        """The file up to the end of the converted function."""
        header, types = self.header(name, pointers, text, start, end)
        # The file's own text: the reader's copy of the body is the same.
        self.functions[name] = self.functions[name]._replace(body=text[brace:last])
        return header + text[end:brace] + self.body(name, {p: types[p] for p in pointers if p in types})

    def address_map(self, top: str) -> tuple[dict[str, int], int]:
        """Where Vitis HLS puts the registers: each has a free word behind it. And the bytes of them all."""
        out, at = {}, 0x10
        for name, bits in self.registers.get(top, {}).items():
            if bits > 0:
                out[name] = at
            at += 12 if abs(bits) > 32 else 8
        return out, at

    def with_wrapper(self, name: str, pointers: list[str], original: str, new: str) -> str:
        """The design, and a function with the original's arguments that runs it."""
        places, size = self.address_map(name)
        core = name + (CORE if places or name in self.registers else AXI)
        new = re.sub(rf'^((?:extern\s+"C"\s+)?)(.*?)\b{re.escape(name)}(?=\s*\()', rf"\2{core}", new, count=1, flags=re.DOTALL)
        opens = blank(original).index("(", re.search(rf"\b{re.escape(name)}\s*\(", blank(original)).start())  # type: ignore[union-attr]
        returns = " ".join(re.sub(r'\b(?:static|inline|extern)\b|"C"', " ", blank(original[:opens]).rsplit(name, 1)[0]).split())
        given = passed = asked = from_registers = original[opens + 1:-1]
        members, made, puts, gets = "", "", "", ""
        names: list[str] = []
        for a, b in reversed(pieces(original, opens)):
            a, b = a - opens - 1, b - opens - 1
            pointer, element = declared(given[a:b])
            if name in self.registers and pointer not in self.order[name]:  # in an #if that does not hold
                asked, passed = asked[:a] + asked[b:], passed[:a] + passed[b:]
                continue
            ports, value, port, taken = [], pointer, given[a:b], pointer
            if pointer in pointers:
                kinds = channel_types(element)
                channels = self.channels(name, pointer)
                ports = [n for n, _ in channels]
                made = "".join(f"    static channel<{kinds[c]}> {n};\n" for n, c in channels) + made
                element, value = "uint64_t", f"reinterpret_cast<uint64_t>({pointer})"
                port, taken = ", ".join(f"channel<{kinds[c]}>& {n}" for n, c in channels), f"{pointer}_at"
            if pointer in places:
                members = f"    {element} {taken};\n{members}"
                gets = f"        hls_given.{taken} = hls_held.template get<{element}>({places[pointer]});\n" + gets
                puts = f"    hls_host.put({places[pointer]}, {f'static_cast<{element}>({value})' if value == pointer else value});\n" + puts
                value, taken = "", f"hls_given.{taken}"
                names = [*ports, *names]
            elif pointer in pointers:
                port = ", ".join(p for p in (port, f"uint64_t {pointer}_at") if p)
                names = [*ports, taken, *names]
            else:
                names = [pointer, *names]
            asked = asked[:a] + (port if pointer not in places or pointer in pointers else "") + asked[b:]
            passed = passed[:a] + ", ".join(v for v in [*ports, value] if v) + passed[b:]
            from_registers = from_registers[:a] + ", ".join([*ports, taken]) + from_registers[b:]
        lines = "\n" if re.search(r"^#", given, re.MULTILINE) else ""
        back = "" if returns == "void" else "return "
        note = "#ifndef __SYNTHESIS__\n// For the C test: the original's arguments, with the test's own memory.\n"
        if name not in self.registers:
            return f"{new}\n{note}{original} {{\n{made}    {back}{name}{AXI}({passed}{lines});\n}}\n#endif"
        asked, passed = without_gaps(asked), without_gaps(passed)
        result = returns if back else "bool"
        lite = "".join(f"channel<{kind}>& control_{c}, " for c, kind in LITE.items())
        calls = "".join(f"control_{c}, " for c in LITE)
        comma = ", " if asked.strip() else ""
        call = f"{core}({from_registers}{lines})"
        return f"""{new}
struct {name}_arguments {{
{members or "    bool none;" + chr(10)}}};
#pragma hls_design
void {name}_registers({lite}channel<{name}_arguments>& hls_start, channel<{result}>& hls_done) {{
    static hls_registers<{size}> hls_held;
    {result} hls_result;
    if (hls_done.nb_read(hls_result)) {{
        hls_held.finish();
{f"        hls_held.put({places['return']}, hls_result);{chr(10)}" if back else ""}    }}
    if (hls_held.step({calls.rstrip(", ")})) {{
        {name}_arguments hls_given;
{gets or "        hls_given.none = true;" + chr(10)}        hls_start.write(hls_given);
    }}
}}
#pragma hls_design
void {name}_run(channel<{name}_arguments>& hls_start, channel<{result}>& hls_done{comma}{asked}) {{
#ifndef __SYNTHESIS__
    if (!hls_start.available(1)) {{
        return;
    }}
#endif
    {name}_arguments hls_given = hls_start.read();
{f"    hls_done.write({call});" if back else f"    {call};{chr(10)}    hls_done.write(true);"}
}}
#pragma hls_design top
void {name}{AXI}({lite}{asked if asked.strip() else ""}) {{
    static channel<{name}_arguments> hls_start;
    static channel<{result}> hls_done;
    {name}_registers({calls}hls_start, hls_done);
    {name}_run(hls_start, hls_done{comma}{", ".join(names)});
}}
{note}{original} {{
{made}{"".join(f"    static channel<{kind}> control_{c};{chr(10)}" for c, kind in LITE.items())}    auto hls_run = [&] {{ {name}{AXI}({calls}{passed}); }};
    hls_lite_host<decltype(hls_run)> hls_host{{{calls}hls_run}};
{puts}    hls_host.start_and_wait();
{f"    return hls_host.template get<{result}>({places['return']});{chr(10)}" if back else ""}}}
#endif""".replace(", )", ")")


def channel_types(element: str) -> dict[str, str]:
    return {"ar": "hls_axi_address", "aw": "hls_axi_address", "r": element, "w": f"hls_axi_write<{element}>",
            "b": "hls_axi_response"}


def without_gaps(arguments: str) -> str:
    """Arguments again, after some became empty."""
    return ", ".join(p for a, b in pieces(f"({arguments})", 0) if (p := f"({arguments})"[a:b].strip()))


def declared(argument: str) -> tuple[str, str]:
    """An argument's name, and what it points to."""
    argument = re.sub(r"\s*=[^=]*$", "", blank(argument)).strip()
    inside = re.search(r"\(\s*[&*]\s*(\w+)\s*\)", argument)
    if inside:
        return inside.group(1), ""
    found = re.fullmatch(r"(.*?)[\s*&]*\b(\w+)\s*(?:\[[^\]]*\]\s*)*", argument, re.DOTALL)
    if not found:
        return argument, ""
    element = re.sub(r"\b(?:const|volatile|__restrict__|__restrict|restrict)\b|[*&]\s*$", "", found.group(1))
    return found.group(2), " ".join(element.replace("*", " ").split())


__all__ = ["AXI", "CORE", "HINT", "LITE", "Masters", "bodies"]
