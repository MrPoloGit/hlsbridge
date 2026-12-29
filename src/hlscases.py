# SPDX-License-Identifier: MIT
"""#pragma HLS if (CONDITION) with a condition on template arguments, for tools that have no such pragma.

The function gets a copy for each case. std::enable_if lets the compiler pick one, so calls stay as they are."""
from __future__ import annotations

import itertools
import re
from pathlib import Path
from typing import Any

from hlsprepare import NAME, Text, edited, uncommented
from hlsread import SOURCES, Reader, ReadError

CONDITIONAL = re.compile(r"^[ \t]*#[ \t]*pragma[ \t]+HLS[ \t]+if\b[ \t]*(\((?:[^\n\\]|\\\n|\\.)*)(?:\n|\Z)", re.MULTILINE | re.IGNORECASE)
MOST_CASES = 16
ON = "hls_on"


def parts(text: str) -> tuple[str, str]:
    """'(N == 0) pipeline off': the condition, and the pragma."""
    text = re.sub(r"\\\n", " ", text)
    depth = 0
    for i, letter in enumerate(text):
        depth += (letter == "(") - (letter == ")")
        if depth == 0:
            return " ".join(text[1:i].split()), text[i + 1:].strip()
    raise ReadError(f"cannot read '#pragma HLS if {text.strip()}'")


def normal(condition: str) -> tuple[str, bool]:
    """A condition and whether it stands for itself, so that N != 0 is the opposite of N == 0."""
    text, holds = condition.replace(" ", ""), True
    while text.startswith("!") and not text.startswith("!=") and re.fullmatch(r"!(\w+|\([^()]*\))", text):
        text, holds = text[1:], not holds
        if text.startswith("("):
            text = text[1:-1]
    if text.count("!=") == 1 and not re.search(r"&&|\|\||[?]", text):
        text, holds = text.replace("!=", "=="), not holds
    for less, more in (("<=", ">"), (">=", "<")):
        if text.count(less) == 1 and not re.search(r"&&|\|\||[?]", text):
            text, holds = text.replace(less, more), not holds
    if re.fullmatch(r"\w+", text):  # N alone
        text, holds = f"{text}==0", not holds
    return text, holds


def possible(case: dict[str, bool]) -> bool:
    """False if a case wants two values for one name."""
    equal = [m.groups() for c, holds in case.items() if holds and (m := re.fullmatch(r"(\w+)==(\d+)", c))]
    return len({n for n, _ in equal}) == len(equal)


def split(reader: Reader, paths: list[Path]) -> bool:
    """Rewrites the functions in the reader's files; False if there are none."""
    files = [f for f in reader.root.rglob("*") if f.suffix in SOURCES and f.is_file()
             and CONDITIONAL.search(reader.bytes_of(f).decode(errors="surrogateescape"))]
    if not files:
        return False
    edits: dict[Path, set[tuple[int, int, str]]] = {}
    kinds = reader.clang.CursorKind
    functions = (kinds.FUNCTION_TEMPLATE, kinds.CXX_METHOD, kinds.FUNCTION_DECL, kinds.CONSTRUCTOR)
    for path in paths:
        tree = reader.parse(path.resolve())
        reader.learn(tree, reader.own_files(tree, path.resolve()))
        found = [c for c in reader.walk_own(tree) if c.kind in functions]
        cases: dict[str, list[dict[str, bool]]] = {}
        for c in found:
            if c.is_definition():
                conditions = conditions_of(reader, c)
                if conditions:
                    cases[c.get_usr()] = conditions
        for c in found:
            if c.get_usr() in cases:
                file = Path(c.location.file.name).resolve()
                a, b, new = copies(reader, c, cases[c.get_usr()])
                edits.setdefault(file, set()).add((a, b, new))
    for file, found_here in edits.items():
        old = reader.bytes_of(file).decode(errors="surrogateescape")
        text = Text(old, reader.lines.get(file) or list(range(1, old.count("\n") + 2)))
        made = edited(text, [(0, 0, "#include <type_traits>\n"), *found_here])
        reader.changed[file], reader.lines[file] = made.code.encode(errors="surrogateescape"), made.lines
    return bool(edits)


def place(reader: Reader, c: Any) -> tuple[str, int, int, int]:
    """The file's text, and where the function starts, ends and has its name, in characters."""
    data = reader.bytes_of(Path(c.extent.start.file.name))
    a, b, name = (len(data[:x].decode(errors="surrogateescape")) for x in (
        c.extent.start.offset, c.extent.end.offset, c.location.offset))
    return data.decode(errors="surrogateescape"), a, b, name


def template_end(text: str, at: int) -> int:
    """After the parameters of a template, which start here."""
    depth = round_brackets = 0
    for i in range(at, len(text)):
        round_brackets += (text[i] == "(") - (text[i] == ")")
        if round_brackets == 0 and not text.startswith("->", i - 1):
            depth += (text[i] == "<") - (text[i] == ">")
        if depth == 0:
            return i + 1
    raise ReadError("cannot read these template parameters")


def conditions_of(reader: Reader, c: Any) -> list[dict[str, bool]]:
    """The cases of a function, each with the truth of its conditions."""
    text, a, b, _ = place(reader, c)
    names: list[str] = []
    for m in CONDITIONAL.finditer(uncommented(text)[a:b]):
        condition, _ = parts(m.group(1))
        if reader.value(f"({condition})") is None and normal(condition)[0] not in names:
            names.append(normal(condition)[0])
    if not names:
        return []
    where = f"{Path(c.extent.start.file.name).name}:{text.count(chr(10), 0, a) + 1}: '{c.spelling.partition('<')[0]}'"
    kinds = reader.clang.CursorKind
    in_class = c.lexical_parent is not None and c.lexical_parent.kind in (
        kinds.CLASS_DECL, kinds.STRUCT_DECL, kinds.CLASS_TEMPLATE, kinds.CLASS_TEMPLATE_PARTIAL_SPECIALIZATION)
    if c.kind == kinds.CONSTRUCTOR or (c.kind != kinds.FUNCTION_TEMPLATE and not in_class) or (
            not in_class and c.semantic_parent.kind not in (kinds.TRANSLATION_UNIT, kinds.NAMESPACE)):
        raise ReadError(f"{where}: '#pragma HLS if' needs a function template or a function inside its class, "
                        "or a condition of numbers and macros")
    found = [case for truth in itertools.product((True, False), repeat=len(names))
             if possible(case := dict(zip(names, truth)))]
    if len(found) > MOST_CASES:
        raise ReadError(f"{where}: more than {MOST_CASES} cases of '#pragma HLS if'")
    return found


def copies(reader: Reader, c: Any, cases: list[dict[str, bool]]) -> tuple[int, int, str]:
    """A function or its declaration once for each case."""
    text, a, b, name = place(reader, c)
    head, own = "", re.match(r"template\s*(?=<)", text[a:b])
    if own:
        head = text[a:template_end(uncommented(text, strings=True), a + own.end())]
    before = text[a + len(head):name]
    words = re.match(r"\s*(?:(?:static|inline|constexpr|friend|extern|virtual|explicit)\b\s*)*", before)
    lead = words.group() if words else ""
    returns = before[len(lead):].strip()
    if not returns or re.search(r"\bauto\b", returns) or "virtual" in lead:
        raise ReadError(f"{Path(c.extent.start.file.name).name}: '{c.spelling}': cannot copy this function for '#pragma HLS if'")
    parameters = set(NAME.findall(head))
    body = text[name:b]
    line = text[text.rfind("\n", 0, a) + 1:a]
    indent = line if not line.strip() else ""
    out = []
    for case in cases:
        condition = " && ".join(("" if holds else "!") + f"({x})" for x, holds in case.items())
        mine = head
        if not all(set(NAME.findall(x)) & parameters for x in case):  # only the class knows these names
            mine = head[:-1] + f", bool {ON} = true>" if head else f"template <bool {ON} = true>"
            condition = f"{ON} && {condition}"

        def chosen(m: re.Match[str], case: dict[str, bool] = case) -> str:
            text, pragma = parts(m.group(1))
            key, holds = normal(text)
            if key not in case:
                return m.group()
            return f"#pragma HLS {pragma}\n" if case[key] == holds else ""
        out.append(f"{mine.rstrip()}\n{indent}{lead.lstrip()}typename std::enable_if<{condition}, {returns}>::type "
                   + CONDITIONAL.sub(chosen, body))
    return a, b, ((";" if not c.is_definition() else "\n") + "\n" + indent).join(out)
