# SPDX-License-Identifier: MIT
"""What happens to a design before a reader sees it, for every vendor's dialect.

_Pragma becomes a pragma line, also where a macro makes it. A design whose pragmas depend on #if is
converted once for each setting, and merge() puts the results together again with #if."""
from __future__ import annotations

import difflib
import itertools
import re
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, NamedTuple

from hlsread import OWN_HEADERS, SOURCES, ReadError, load_clang, resolved

MARK = "// hls_variant"  # on lines that only one variant has
MOST_SETTINGS = 256  # to look at, for one group of macros
MOST_VARIANTS = 16  # to convert
LOOPS = "for|while"
Setting = dict[str, 'str | None']
LEXEME = re.compile(r'//(?:[^\n\\]|\\\n|\\.)*|/\*.*?\*/|"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'|\w+|[^\w"\'/]+|/', re.DOTALL)
DIRECTIVE = re.compile(r"^[ \t]*#[ \t]*(ifdef|ifndef|if|elif|else|endif|define|undef|include)\b((?:[^\n\\]|\\\n|\\.)*)(?:\n|\Z)",
                       re.MULTILINE)
PRAGMA = re.compile(r"^[ \t]*#[ \t]*pragma[ \t]+(?:HLS|hls_\w+|hlsbridge|design|pipeline_init_interval|unroll)\b((?:[^\n\\]|\\\n|\\.)*)",
                    re.MULTILINE | re.IGNORECASE)
# These are translated where they stand, also in code that is left out.
IN_PLACE = re.compile(r"\s*(?:interface|dataflow)\b", re.IGNORECASE)
NAME = re.compile(r"[A-Za-z_]\w*")
# Macros of the compiler, and of this program.
FIXED = re.compile(r"__cplusplus|__(?:GNU|clang|has_|INTEL|SYCL|linux|unix|x86|SIZEOF|STDC|COUNTER|FILE|LINE)\w*|_?_?WIN\w*|_MSC\w*|"
                   r"HLSBRIDGE_TARGET_\w+|HLS_TYPES_\w+|defined|true|false|and|or|not")
OF_TOOL = re.compile(r"HLSBRIDGE_TARGET_\w+")  # what code in the generic form is compiled for
AMD_ONLY = re.compile(r"\b(?:__VITIS_HLS__|__VIVADO_HLS__|__AUTOPILOT__|AESL_SYN)\b")


class Branch(NamedTuple):
    condition: str  # empty for #else
    start: int  # of its directive
    body: tuple[int, int]


class Chain(NamedTuple):
    """#if to #endif."""
    branches: list[Branch]
    end: int  # after #endif
    at: int  # its number in the file


class Text(NamedTuple):
    """A changed file, with the original line of each line."""
    code: str
    lines: list[int]


Files = dict[Path, Text]


class Variant(NamedTuple):
    files: Files
    flags: list[str]
    holds: dict[str, bool]  # each condition


def uncommented(code: str, strings: bool = False) -> str:
    """The same length, without comments, and without strings on request."""
    return LEXEME.sub(lambda m: re.sub(r"[^\n]", " ", m.group()) if m.group().startswith(("//", "/*")) or (
        strings and m.group()[0] in "\"'") else m.group(), code)


def edited(text: Text, edits: Iterable[tuple[int, int, str]]) -> Text:
    code, lines, at = "", [], 0
    number = 0  # of the line that ``at`` is in
    for start, end, new in [*sorted(edits, key=lambda e: e[:2]), (len(text.code), len(text.code), "")]:
        if start < at:
            continue  # inside a part that is already replaced
        kept = text.code[at:start]
        for piece, moves in ((kept, True), (new, False)):
            for _ in range(piece.count("\n")):
                lines.append(text.lines[min(number, len(text.lines) - 1)])
                number += moves
        code += kept + new
        number += text.code.count("\n", start, end)
        at = end
    return Text(code, [*lines, text.lines[min(number, len(text.lines) - 1)]])


def one_line(text: str) -> str:
    return " ".join(re.sub(r"\\\n", " ", text).split())


def chains(code: str) -> list[Chain]:
    """Every #if of a file, without include guards."""
    plain = uncommented(code, strings=True)
    found: list[Chain] = []
    stack: list[tuple[int, list[tuple[str, int, int]]]] = []
    for m in DIRECTIVE.finditer(plain):
        word, rest = m.group(1), one_line(plain[m.start(2):m.end(2)])
        if word in ("if", "ifdef", "ifndef"):
            condition = {"if": rest, "ifdef": f"defined({rest})", "ifndef": f"!defined({rest})"}[word]
            stack.append((len(found) + len(stack), [(condition, m.start(), m.end())]))
        elif word in ("elif", "else") and stack:
            stack[-1][1].append((rest if word == "elif" else "", m.start(), m.end()))
        elif word == "endif" and stack:
            _, parts = stack.pop()
            branches = [Branch(c, a, (b, end)) for (c, a, b), end in zip(parts, [*(p[1] for p in parts[1:]), m.start()])]
            guard = re.fullmatch(r"!defined\((\w+)\)", branches[0].condition)
            whole = len(branches) == 1 and not plain[:branches[0].start].strip() and not plain[m.end():].strip()
            if not (guard and (whole or re.match(rf"\s*#\s*define\s+{guard.group(1)}\b", plain[branches[0].body[0]:]))):
                found.append(Chain(branches, m.end(), len(found)))
    return found


class Preparer:
    def __init__(self, root: Path, includes: list[Path], flags: list[str], files: list[Path]) -> None:
        self.clang = load_clang()
        self.root, self.includes, self.flags = root.resolve(), includes, flags
        self.main = [f.resolve() for f in files]
        self.files: Files = {}
        for file in self.reached(self.main):
            code = file.read_text(errors="surrogateescape")
            self.files[file] = Text(code, list(range(1, code.count("\n") + 2)))
        self.hints: list[str] = []
        self.conditions: list[str] = []
        self.seen: set[tuple[Path, int, int]] = set()

    def included(self, file: Path, name: str) -> Path | None:
        """A header of the design."""
        for folder in [file.parent, *self.includes, self.root]:
            path = (folder / name).resolve()
            if path.is_file() and path.is_relative_to(self.root) and path.suffix in SOURCES and path.name not in OWN_HEADERS:
                return path
        return None

    def reached(self, files: list[Path]) -> list[Path]:
        found: list[Path] = []
        todo = list(files)
        while todo:
            file = todo.pop(0)
            if file in found or not file.is_file() or not file.is_relative_to(self.root):
                continue
            found.append(file)
            for m in re.finditer(r'^[ \t]*#[ \t]*include[ \t]*[<"]([^>"]+)[>"]', file.read_text(errors="replace"), re.MULTILINE):
                if (header := self.included(file, m.group(1))) is not None:
                    todo.append(header)
        return found

    # Macros

    def macros_with(self, word: str, files: Files) -> set[str]:
        """Macros that make this word, by themselves or with others."""
        bodies: dict[str, str] = {}
        for text in files.values():
            for m in DIRECTIVE.finditer(uncommented(text.code)):
                name = NAME.match(m.group(2).strip())
                if m.group(1) == "define" and name:
                    bodies[name.group()] = bodies.get(name.group(), "") + m.group(2).strip()[name.end():]
        found = {n for n, b in bodies.items() if re.search(rf"\b(?:{word})\b", b)}
        while more := {n for n, b in bodies.items() if n not in found and found & set(NAME.findall(b))}:
            found |= more
        return found

    def is_needed(self) -> bool:
        return any("_Pragma" in t.code for t in self.files.values()) or bool(
            self.macros_with(LOOPS, self.files) or self.relevant(self.files))

    def relevant(self, files: Files) -> dict[Path, list[Chain]]:
        """The #ifs with pragmas inside that depend on the code around them."""
        macros = self.macros_with("_Pragma", files)
        used = re.compile(rf"\b(?:_Pragma|{'|'.join(sorted(macros)) or '_Pragma'})\b")
        out = {}
        for file, text in files.items():
            plain = uncommented(text.code)
            places = [m.start() for m in PRAGMA.finditer(plain) if not IN_PLACE.match(
                re.sub(r"^\s*function\b", "", m.group(1)))] + [m.start() for m in used.finditer(plain)]
            every = [m.start() for m in PRAGMA.finditer(plain)]

            def whole_function(c: Chain) -> bool:
                """Whether a branch has a function with pragmas: left out, it has no place to put them."""
                return any(b.body[0] <= p < b.body[1] and plain.count("{", b.body[0], p) > plain.count("}", b.body[0], p)
                           for b in c.branches for p in every)
            found = [c for c in chains(text.code) if (any(c.branches[0].body[0] <= p < c.end for p in places) or whole_function(c))
                     and not re.fullmatch(r"!?defined\((__cplusplus|__GNUC__|_WIN32|_MSC_VER)\)", c.branches[0].condition)]
            if found:
                out[file] = found
        return out

    def parse(self, file: Path, files: Files, flags: list[str]) -> Any:
        """For the preprocessor's record only: headers from outside the design are left out."""
        def cut(at: Path, code: str) -> str:
            return re.sub(r'^([ \t]*#[ \t]*include[ \t]*[<"])([^>"]+)([>"][^\n]*)', lambda m: m.group() if self.included(
                at, m.group(2)) else " " * len(m.group()), code, flags=re.MULTILINE)
        unsaved = [(str(f), cut(f, t.code)) for f, t in files.items()]
        return self.clang.Index.create().parse(
            str(file), args=["-x", "c++", "-std=c++17", "-Wno-everything", "-ferror-limit=0", f"-I{self.root}",
                             *(f"-I{i}" for i in self.includes), *flags], unsaved_files=unsaved,
            options=self.clang.TranslationUnit.PARSE_DETAILED_PROCESSING_RECORD)

    def selected(self, chosen: dict[Path, list[Chain]], files: Files, flags: list[str]) -> dict[tuple[Path, int], int]:
        """The branch that each #if takes with these flags. It parses the directives alone, with a
        declaration in each branch."""
        bare: Files = {}
        for number, (file, text) in enumerate(files.items()):
            plain = uncommented(text.code)
            code = [(m.end(), m.group() if m.group().endswith("\n") else m.group() + "\n") for m in DIRECTIVE.finditer(plain)
                    if m.group(1) != "include" or re.search(r'[<"]', m.group(2))]
            code += [(b.body[0], f"extern int hls_at_{number}_{c.at}_{i};\n") for c in chosen.get(file, [])
                     for i, b in enumerate(c.branches)]
            # A declaration comes after its directive, and #else exists, to see that no branch is taken.
            bare[file] = Text(("#pragma once\n" if re.search(r"#\s*pragma\s+once", plain) else "") + "".join(x for _, x in sorted(code, key=lambda c: c[0])), [1])
        out: dict[tuple[Path, int], int] = {}
        names = list(files)
        for main in self.main:
            for c in self.parse(main, bare, flags).cursor.get_children():
                m = re.fullmatch(r"hls_at_(\d+)_(\d+)_(\d+)", c.spelling)
                if m:
                    key = names[int(m.group(1))], int(m.group(2))
                    if out.setdefault(key, int(m.group(3))) != int(m.group(3)):
                        line = files[key[0]].code.count("\n", 0, chosen[key[0]][0].branches[0].start) + 1
                        raise ReadError(f"{key[0].name}:{line}: two files take different branches of an #if with pragmas")
        return out

    def macro_values(self, chosen: dict[Path, list[Chain]]) -> list[dict[str, list[str | None]]]:
        """Values to try for the macros in these conditions. Macros that one #if uses together, or an #if
        and one inside it, are in one group."""
        given = {m.group(1) for f in self.flags if (m := re.match(r"-[DU](\w+)", f))}
        conditions = [b.condition for found in chosen.values() for c in found for b in c.branches]
        open_ = not any(OF_TOOL.fullmatch(g) for g in given)  # the generic form is for every tool

        def names_in(texts: list[str]) -> set[str]:
            return {n for c in texts for n in NAME.findall(c) if not FIXED.fullmatch(n) or (open_ and OF_TOOL.fullmatch(n))} - given
        groups: list[set[str]] = []
        for found in chosen.values():
            for c in found:
                together = names_in([b.condition for o in found for b in o.branches if o is c or any(
                    x.body[0] <= c.branches[0].start < x.body[1] for x in o.branches)])
                if together:
                    groups = [g for g in groups if not g & together] + [together.union(*(g for g in groups if g & together))]
        out = []
        for group in sorted(groups, key=sorted):
            choices: dict[str, list[str | None]] = {}
            for name in sorted(group):
                uses = [c for c in conditions if name in NAME.findall(c)]
                choices[name] = ["1"] if OF_TOOL.fullmatch(name) else ["1", None]
                if any(re.search(rf"\b{name}\b", re.sub(r"defined\s*(?:\(\s*\w+\s*\)|\w+)", "", c)) for c in uses):
                    numbers = {int(n, 0) for c in uses for n in re.findall(r"\b(?:0x[\da-fA-F]+|[1-9]\d*|0)(?=[uUlL]*\b)", c)}
                    if any(re.search(r"[<>]", c) for c in uses):
                        numbers |= {n + d for n in numbers for d in (-1, 1)}
                    choices[name] = [str(n) for n in sorted(numbers | {0, 1}) if n >= 0]
                    if not any(re.search(rf"^[ \t]*#[ \t]*define[ \t]+{name}\b", t.code, re.MULTILINE) for t in self.files.values()):
                        choices[name].append(None)  # else the code may use its value
            out.append(choices)
        return out

    def with_setting(self, setting: Setting, files: Files) -> tuple[Files, list[str]]:
        """A value for each macro: with -D, or after the design's own #define."""
        out, flags = dict(files), list(self.flags)
        for name, value in setting.items():
            own = False
            for file, text in out.items():
                plain = uncommented(text.code)
                edits = []
                guards = [c for c in re.finditer(rf"^[ \t]*#[ \t]*(?:ifndef[ \t]+{name}\b|if[ \t]+!\s*defined\s*\(?\s*{name}\b)",
                                                 plain, re.MULTILINE)]
                for m in DIRECTIVE.finditer(plain):
                    if m.group(1) == "define" and re.match(rf"\s*{name}\b", m.group(2)):
                        if guards and value is not None:
                            continue  # -D is enough
                        own = True
                        edits.append((m.end(), m.end(), f"#undef {name} {MARK}\n" + (
                            f"#define {name} {value} {MARK}\n" if value is not None else "")))
                out[file] = edited(text, edits)
            if value is not None and not own:
                flags.append(f"-D{name}={value}")
        return out, flags

    def groups(self) -> list[list[Setting]]:
        """For each group of macros, the settings that select different code. An empty one is the
        design as it is; it is not listed."""
        chosen = self.relevant(self.files)
        self.conditions = sorted({b.condition for cs in chosen.values() for c in cs for b in c.branches if b.condition})
        if not chosen:
            return []

        def key(setting: Setting) -> tuple[tuple[tuple[Path, int], int], ...]:
            files, flags = self.with_setting(setting, self.files)
            taken = self.selected(self.relevant(files), files, flags)
            self.seen |= {(f, at, i) for (f, at), i in taken.items()}
            return tuple(sorted(taken.items()))
        out = []
        for choices in self.macro_values(chosen):
            total = 1
            for values in choices.values():
                total *= len(values) + 1
            if total > MOST_SETTINGS:
                raise ReadError(f"pragmas depend on too many macros ({', '.join(choices)}); set some with -D")
            found: dict[Any, Setting] = {key({}): {}}
            settings = [{n: v for n, v in zip(choices, values_now) if v != "as it is"}
                        for values_now in itertools.product(*(["as it is", *v] for v in choices.values()))]
            # The tool comes first: other macros may also switch off what the code needs.
            for setting in sorted(settings, key=lambda s: sum(not OF_TOOL.fullmatch(n) for n in s)):
                found.setdefault(key(setting), setting)
            out.append([s for s in found.values() if s])
        for file, cs in chosen.items():
            for c in cs:
                for i, b in enumerate(c.branches):
                    inside = any(o is not c and any(x.body[0] <= c.branches[0].start < x.body[1] for x in o.branches) for o in cs)
                    if (file, c.at, i) not in self.seen and not inside:
                        self.hints.append(f"{file.relative_to(self.root)}:{self.files[file].code.count(chr(10), 0, b.start) + 1}: "
                                          "no setting selects this code, so it is left out")
        return [g for g in out if g]

    def variant(self, setting: Setting) -> Variant:
        """The design with one setting: only the selected code of the #ifs with pragmas."""
        files, flags = self.with_setting(setting, self.files)
        here = self.relevant(files)
        if here:
            taken = self.selected(here, files, flags)
            for file, cs in here.items():
                edits: list[tuple[int, int, str]] = []
                for c in cs:
                    at = taken.get((file, c.at))
                    edits += [(c.branches[0].start, c.end, "")] if at is None else [
                        (c.branches[0].start, c.branches[at].body[0], ""), (c.branches[at].body[1], c.end, "")]
                files[file] = without_nested(files[file], edits)
        return self.pragma_lines(Variant(files, flags, self.truth(self.conditions, files, flags)))

    def truth(self, conditions: list[str], files: Files, flags: list[str]) -> dict[str, bool]:
        """Which conditions hold at the end of the design's files."""
        main = self.main[0]
        code = "".join(f"\n#if {c}\nextern int hls_at_{i};\n#endif\n" for i, c in enumerate(conditions))
        bare = {f: Text("".join(m.group() if m.group().endswith("\n") else m.group() + "\n"
                                for m in DIRECTIVE.finditer(uncommented(t.code))), [1]) for f, t in files.items()}
        bare[main] = Text(bare[main].code + code, [1])
        found = {c.spelling for c in self.parse(main, bare, flags).cursor.get_children()}
        return {c: f"hls_at_{i}" in found for i, c in enumerate(conditions)}

    # _Pragma

    def pragma_lines(self, variant: Variant) -> Variant:
        """_Pragma("HLS ...") as #pragma HLS ... on a line of its own, after expanding the macros that make
        it. Macros that hide a loop are expanded too: pragmas have to find it."""
        files = variant.files
        kinds = self.clang.CursorKind
        pragmas, loops = self.macros_with("_Pragma", files), self.macros_with(LOOPS, files)
        makers = pragmas | loops
        if not makers and not any("_Pragma" in t.code for t in files.values()):
            return variant
        macros: dict[str, tuple[list[str] | None, str]] = {}
        edits: dict[Path, set[tuple[int, int, str]]] = {f: set() for f in files}
        for main in self.main:
            tree = self.parse(main, files, variant.flags)
            uses = []
            for c in tree.cursor.get_children():
                if c.location.file is None or (file := resolved(c.location.file.name)) not in files:
                    continue
                data = files[file].code.encode(errors="surrogateescape")
                a, b = c.extent.start.offset, c.extent.end.offset
                if c.kind == kinds.MACRO_DEFINITION:
                    macros[c.spelling] = definition(data[a:b].decode(errors="surrogateescape"))
                elif c.kind == kinds.MACRO_INSTANTIATION and c.spelling in makers:
                    before = len(data[:a].decode(errors="surrogateescape"))
                    uses.append((file, before, before + len(data[a:b].decode(errors="surrogateescape"))))
            for file, a, b in uses:
                edits[file].add((a, b, expand(files[file].code[a:b], macros, makers)))
        out = {}
        for file, text in files.items():
            plain = uncommented(text.code)
            tested = {n for m in DIRECTIVE.finditer(plain) if m.group(1) in ("if", "ifdef", "ifndef", "elif")
                      for n in NAME.findall(m.group(2))}
            defines = [m for m in DIRECTIVE.finditer(plain) if m.group(1) in ("define", "undef")]
            for m in defines:
                name = NAME.match(m.group(2).strip())
                if name and name.group() in pragmas:
                    edits[file].add((m.start(), m.end(), f"#define {name.group()}\n" if name.group() in tested
                                     and m.group(1) == "define" else ""))
            out[file] = own_lines(edited(text, edits[file]))
        return variant._replace(files=out)


def without_nested(text: Text, edits: list[tuple[int, int, str]]) -> Text:
    """Removes ranges that may lie in each other."""
    merged: list[tuple[int, int, str]] = []
    for a, b, _ in sorted(edits):
        if merged and a < merged[-1][1]:
            merged[-1] = merged[-1][0], max(b, merged[-1][1]), ""
        else:
            merged.append((a, b, ""))
    return edited(text, merged)


def definition(text: str) -> tuple[list[str] | None, str]:
    """The parameters of a macro, or none, and its text."""
    name = NAME.match(text)
    rest = text[name.end():] if name else ""
    body = re.sub(r"[ \t]*\\\n", "\n", rest)
    if not rest.startswith("("):
        return None, uncommented(body).strip()
    inside, _, body = body[1:].partition(")")
    return [p.strip() for p in inside.split(",") if p.strip()], uncommented(body).strip()


def call_end(code: str, at: int) -> tuple[int, list[str]]:
    """The end of a macro's call from its bracket, and the arguments."""
    depth, start, found = 0, at + 1, []
    for m in LEXEME.finditer(code, at):
        if m.group()[0] in "\"'/" and len(m.group()) > 1:
            continue
        for i, letter in enumerate(m.group(), m.start()):
            depth += (letter in "([{") - (letter in ")]}")
            if (letter == "," and depth == 1) or depth == 0:
                found.append(code[start:i].strip())
                start = i + 1
            if depth == 0:
                return i + 1, found
    raise ReadError(f"cannot read the macro call '{code[at:at + 40]}'")


def expand(code: str, macros: dict[str, tuple[list[str] | None, str]], names: set[str] | None,
           busy: frozenset[str] = frozenset()) -> str:
    """Replaces the macros in ``names``, or all. The text of _Pragma is worked out completely."""
    out, at = "", 0
    while at < len(code):
        m = LEXEME.match(code, at)
        if m is None:
            break
        word, at = m.group(), m.end()
        bracket = re.compile(r"\s*\(").match(code, at)
        if word == "_Pragma" and bracket:
            at, (text, *_) = call_end(code, bracket.end() - 1)
            if not text.startswith('"'):
                text = expand(text, macros, None, busy)
            out += f"_Pragma({text})"
            continue
        parameters, body = macros.get(word, (None, ""))
        if word not in macros or word in busy or (names is not None and word not in names) or (
                parameters is not None and not bracket):
            out += word
            continue
        if parameters is not None and bracket:
            at, given = call_end(code, bracket.end() - 1)
            if parameters and parameters[-1].endswith("..."):
                n = len(parameters) - 1
                parameters = [*parameters[:n], parameters[n][:-3].strip() or "__VA_ARGS__"]
                given = [*given[:n], ", ".join(given[n:])]
            body = fill(body, dict(zip(parameters, given)), macros, names, busy)
        out += expand(re.sub(r"\s*##\s*", "", body), macros, names, busy | {word})
    return out


def fill(body: str, given: dict[str, str], macros: dict[str, tuple[list[str] | None, str]], names: set[str] | None,
         busy: frozenset[str]) -> str:
    """A macro's text with its arguments."""
    def one(m: re.Match[str]) -> str:
        text = m.group()
        if text[0] in "\"'":
            return text
        name = text.lstrip("#").strip()
        if name not in given:
            return text
        if text.startswith("#") and not text.startswith("##"):
            return '"' + " ".join(given[name].split()).replace("\\", "\\\\").replace('"', '\\"') + '"'
        pasted = text.startswith("##") or re.match(r"\s*##", body[m.end():])
        return ("##" if text.startswith("##") else "") + (given[name] if pasted else expand(given[name], macros, names, busy))
    return re.sub(r'"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'|(?:##?\s*)?[A-Za-z_]\w*', one, body)


def own_lines(text: Text) -> Text:
    edits = []
    for m in re.finditer(r'(?<!\w)_Pragma\s*\(\s*"((?:[^"\\]|\\.)*)"\s*\)[ \t]*;?', uncommented(text.code)):
        line = text.code[text.code.rfind("\n", 0, m.start()) + 1:m.start()]
        pragma = re.sub(r"\\(.)", r"\1", m.group(1)).strip()
        if "#" in line and re.match(r"\s*#\s*define\b", line):
            continue
        after = "" if re.match(r"[ \t]*(?:\n|\Z)", text.code[m.end():]) else "\n"
        edits.append((m.start(), m.end(), ("\n" if line.strip() else "") + f"#pragma {pragma}" + after))
    return edited(text, edits)


# Putting the variants together

def units(text: str) -> list[str]:
    """Lines; those of one comment or one directive stay together."""
    out, start = [], 0
    plain = LEXEME.sub(lambda m: m.group().replace("\n", " ") if m.group().startswith("/*") else m.group(), text)
    plain = plain.replace("\\\n", "  ")
    for m in re.finditer(r"\n|\Z", plain):
        if m.end() > start:
            out.append(text[start:m.end()])
        start = m.end()
    return out


def balanced(lines: list[str]) -> tuple[bool, bool]:
    """Whether an #if starts before these lines, and whether one is still open after them."""
    depth, before = 0, False
    for line in lines:
        m = re.match(r"\s*#\s*(if|ifdef|ifndef|elif|else|endif)\b", line)
        if not m:
            continue
        if m.group(1) in ("elif", "else"):
            before = before or depth == 0
        else:
            depth += -1 if m.group(1) == "endif" else 1
            if depth < 0:
                before, depth = True, 0
    return before, depth > 0


def combine(condition: str, yes: str, no: str) -> str:
    """One text that is ``yes`` where the condition holds, and else ``no``."""
    a, b = units(yes), units(no)
    parts: list[tuple[list[str], list[str]] | list[str]] = []
    for tag, i, j, k, n in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        parts.append(a[i:j] if tag == "equal" else (a[i:j], b[k:n]))
    at = 0
    while at < len(parts):
        part = parts[at]
        if isinstance(part, list):
            at += 1
            continue
        early = any(balanced(side)[0] for side in part)
        late = any(balanced(side)[1] for side in part)
        near = at - 1 if early else at + 1
        if (not early and not late) or not 0 <= near < len(parts):
            at += 1
            continue
        other = parts[near]  # equal lines: take one, or the next difference
        if isinstance(other, tuple):
            parts[min(at, near):max(at, near) + 1] = [tuple(x + y if near > at else y + x for x, y in zip(part, other))]  # type: ignore[list-item]
            at = min(at, near)
            continue
        line = [other.pop(-1 if early else 0)]
        parts[at] = tuple(line + side if early else side + line for side in part)  # type: ignore[assignment]
        if not other:
            parts.pop(near)
            at -= early
    out = ""
    for part in parts:
        if isinstance(part, list):
            out += "".join(part)
            continue
        first, second = ("".join(x + ("" if x.endswith("\n") else "\n") for x in side) for side in part)
        if out and not out.endswith("\n"):
            out += "\n"
        if first:
            out += f"#if {condition}\n{first}" + (f"#else\n{second}" if second else "") + "#endif\n"
        else:
            out += f"#if !({condition})\n{second}#endif\n"
    return out


def merge(texts: list[tuple[str, dict[str, bool]]], written: Callable[[str], str] = str) -> str:
    """The texts of all variants as one. ``written`` gives the condition as it stands in the result."""
    if len({t for t, _ in texts}) == 1:
        return texts[0][0]
    # The condition that leaves the least to merge.
    best, least = "", len(texts)
    for condition in texts[0][1]:
        yes = sum(h[condition] for _, h in texts)
        if 0 < yes < len(texts) and max(yes, len(texts) - yes) < least + (best == ""):
            best, least = condition, max(yes, len(texts) - yes)
    if not best:
        raise ReadError("cannot tell which macros these pragmas depend on; set them with -D")
    return combine(written(best), merge([t for t in texts if t[1][best]], written),
                   merge([t for t in texts if not t[1][best]], written))


class Conflict(Exception):
    """Two groups of macros change the same lines."""


def overlay(base: str, others: list[str]) -> str:
    """The changes that each of the others makes to one text, together."""
    lines = units(base)
    changes: list[tuple[int, int, list[str], int]] = []
    for number, other in enumerate(others):
        new = units(other)
        changes += [(i, j, new[k:n], number) for tag, i, j, k, n in difflib.SequenceMatcher(
            None, lines, new, autojunk=False).get_opcodes() if tag != "equal"]
    changes.sort(key=lambda c: c[:2])
    for (_, end, _, x), (start, _, _, y) in zip(changes, changes[1:]):
        if start <= end and x != y:
            raise Conflict(x, y)
    out, at = [], 0
    for start, end, new, _ in changes:
        out += [*lines[at:start], *new]
        at = end
    return "".join([*out, *lines[at:]])


def as_written(target: str) -> Callable[[str], str]:
    """Macros that only AMD's compiler sets: other tools must see that code too."""
    if target in ("vitis", "generic"):
        return str
    macro = "__SYCL_DEVICE_ONLY__" if target == "altera" else "__SYNTHESIS__"
    if target == "altera":
        return lambda c: re.sub(r"\b__SYNTHESIS__\b", macro, AMD_ONLY.sub(macro, c))
    return lambda c: AMD_ONLY.sub(macro, c)
