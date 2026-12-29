# SPDX-License-Identifier: MIT
"""For Altera: class templates that hold streams, such as the images of AMD's Vitis Vision.

A pipe is a type there, so an object can only hold the name of one. The class gets that name as one more template argument,
and so does each function that takes such an object. Each variable of the class brings a name of its own."""
from __future__ import annotations

import re

from hlsaxi import blank
from hlskernel import closing

ID = "HLS_ID"


def behind_angles(plain: str, at: int) -> int:
    """The end of the template arguments that open at a place."""
    depth = 0
    for i in range(at, len(plain)):
        if plain[i] == "(":
            depth += 1000
        elif plain[i] == ")":
            depth -= 1000
        elif depth < 1000:
            depth += (plain[i] == "<") - (plain[i] == ">" and plain[i - 1] != "-")
        if depth == 0:
            return i + 1
    return len(plain)


class Objects:
    def __init__(self, texts: list[str], names: list[str]) -> None:
        self.names = []  # those that are templates
        self.count: dict[str, int] = {}  # of template arguments
        self.defaults: dict[str, list[str]] = {}  # their values, "" for those without
        for n in names:
            for text in texts:
                plain = blank(text)
                for m in re.finditer(rf"\btemplate\s*(?=<)[^;{{}}]*?\bclass\s+{re.escape(n)}\s*\{{", plain):
                    end = behind_angles(plain, plain.index("<", m.start()))
                    if re.fullmatch(rf"\s*class\s+{re.escape(n)}\s*\{{", plain[end:m.end()]):
                        self.names.append(n)
                        given = pieces_of(text[plain.index("<", m.start()):end])
                        self.count[n] = len(given)
                        self.defaults[n] = [g.partition("=")[2].strip() for g in given]

    def complete(self, text: str) -> str:
        """With the template arguments that a use leaves out: the name comes behind them."""
        for n in self.names:
            plain, at, out = blank(text), 0, ""
            for m in re.finditer(rf"\b{n}\s*(?=<)", plain):
                end = behind_angles(plain, m.end())
                given = pieces_of(plain[m.end():end])
                more = self.defaults[n][len(given):]
                if more and all(more) and m.end() >= at:
                    out += text[at:end - 1] + "".join(f", {d}" for d in more)
                    at = end - 1
            text = out + text[at:]
        return text

    def used_in(self, text: str) -> bool:
        return any(re.search(rf"\b{n}\s*<", text) for n in self.names)

    def variable(self, text: str, owner: str) -> tuple[str, list[str]]:
        """The declaration of an object in a top function, with a name for its pipe that all kernels know."""
        ids: list[str] = []
        for n in self.names:
            m = re.search(rf"\b{n}\s*(?=<)", text)
            if not m:
                continue
            text = self.complete(text)
            end = behind_angles(blank(text), m.end())
            name = re.match(r"\s*(\w+)", text[end:])
            if name:
                ids.append(f"{owner}_{name.group(1)}_object_id")
                text = f"{text[:end - 1]}, {ids[-1]}>{text[end:]}"
        return text, ids

    def convert(self, text: str, depths: list[str]) -> str:
        """A file. ``depths`` are those that its classes' streams had."""
        text = self.complete(text)
        for n in self.names:
            text = self.one(text, n, depths)
        return text

    def one(self, text: str, n: str, depths: list[str]) -> str:
        plain = blank(text)
        edits: set[tuple[int, int, str]] = set()
        # The class itself.
        inside = (0, 0)
        for m in re.finditer(rf"\btemplate\s*(?=<)[^;{{}}]*?\bclass\s+{n}\s*\{{", plain):
            head = behind_angles(plain, plain.index("<", m.start()))
            if not re.fullmatch(rf"\s*class\s+{n}\s*\{{", plain[head:m.end()]):
                continue
            inside = m.start(), closing(plain, m.end() - 1)
            edits.add((head - 1, head - 1, f", class {ID} = void"))
            streams = list(re.finditer(r"\bchannel\s*(?=<)", plain[m.end():inside[1]]))
            for k, s in enumerate(streams):
                at = m.end() + s.start()
                end = behind_angles(plain, m.end() + s.end())
                item = text[m.end() + s.end() + 1:end - 1].strip()
                depth = f"({depths[0]}) > 2 ? ({depths[0]}) : 2" if depths else "2"
                edits.add((at, end, f"hls_port<hls_pipe<{ID}, {item}, ({depth})>>"))
        for m in re.finditer(rf"\b(?:\w+\s*::\s*)*\b{n}\s*(?=<)", plain):
            if inside[0] <= m.start() < inside[1]:
                continue
            end = behind_angles(plain, m.end())
            if len(pieces_of(plain[m.end():end])) != self.count[n]:
                continue
            before = max(plain.rfind(c, 0, m.start()) for c in ";{}") + 1
            rest = re.compile(r"\s*(?:::|&\s*" + n + r"\s*<)").match(plain, end)
            member = rest or re.compile(rf"\s*{n}\s*<[^;{{}}()]*>\s*::").match(plain, end)
            if member and re.match(r"\s*template\b", self.clean(plain[before:])):
                # A member function that is defined outside the class.
                edits.add((end - 1, end - 1, f", {ID}"))
                start = plain.index("<", before)
                at = behind_angles(plain, start) - 1
                edits.add((at, at, f", class {ID}"))
                continue
            open_ = self.bracket(plain, m.start())
            if open_ >= 0 and re.match(r"\s*(?:&\s*)?\w*\s*[,)=\[]", plain[end:]) and re.search(r"[\w*&>]\s+[\w:<>]+\s*$|\boperator\b.*$", plain[before:open_]):
                own = f"{ID}_{len([1 for x in re.finditer(rf'{n}[ ]*<', plain[open_:m.start()])])}"
                close = closing(plain, open_)
                if not re.match(r"\s*(?:const\s*)?[;{]", plain[close:]):
                    continue
                edits.add((end - 1, end - 1, f", {own}"))
                template = re.search(r"\btemplate\s*(?=<)", self.clean(plain[before:open_]))
                start = before + len(plain[before:open_]) - len(self.clean(plain[before:open_]).lstrip())
                if template:
                    at = behind_angles(plain, plain.index("<", before + template.start())) - 1
                    edits.add((at, at, f", class {own}"))
                else:
                    edits.add((start, start, f"template <class {own}>\n    "))
                continue
            name = re.compile(r"\s+(\w+)\s*(?:\([^;{}]*\)|\{[^;{}]*\})?\s*;").match(plain, end)
            if name and open_ < 0:
                edits.add((end - 1, end - 1, f", {name.group(1)}_object_id"))
                edits.add((m.start(), m.start(), f"struct {name.group(1)}_object_id;\n    "))
        merged: dict[tuple[int, int], str] = {}
        for a, b, new in sorted(edits):
            merged[a, b] = merged.get((a, b), "") + new
        out, last = "", 0
        for (a, b), new in sorted(merged.items()):
            out += text[last:a] + new
            last = b
        return out + text[last:]

    @staticmethod
    def clean(plain: str) -> str:
        """Without preprocessor lines and access words, whose place stays."""
        return re.sub(r"^[ \t]*#[^\n]*|\b(?:public|private|protected)\s*:(?!:)", lambda m: " " * len(m.group()), plain, flags=re.MULTILINE)

    @staticmethod
    def bracket(plain: str, at: int) -> int:
        """The '(' around a place in the same statement, or -1."""
        depth = 0
        for i in range(at - 1, -1, -1):
            if plain[i] in ";{}":
                return -1
            depth += (plain[i] == ")") - (plain[i] == "(")
            if depth < 0:
                return i
        return -1


def pieces_of(arguments: str) -> list[str]:
    """The arguments between < and >."""
    found, depth, start = [], 0, 1
    for i in range(1, len(arguments) - 1):
        depth += (arguments[i] in "<([") - (arguments[i] in ">)]")
        if arguments[i] == "," and depth == 0:
            found.append(arguments[start:i])
            start = i + 1
    return [*found, arguments[start:-1]]


def overloads(text: str) -> str:
    """Streams become ``auto&&`` for Altera. Functions of one name that only differ in what their streams carry say it."""
    plain = blank(text)
    if not re.search(r"\bchannel\s*<", plain):
        return text
    found: dict[tuple[int, str, str], list[list[tuple[int, int, str]]]] = {}
    opened, at = [-1], 0
    for m in re.finditer(r"[{}]|\b(\w+)\s*(\()", plain):
        if m.start() < at:
            continue
        if m.group() == "{":
            opened.append(m.start())
        elif m.group() == "}":
            opened = opened[:-1] or [-1]
        else:
            close = closing(plain, m.start(2))
            before = plain[max(plain.rfind(c, 0, m.start()) for c in ";{}:\n") + 1:m.start()]
            if not re.match(r"\s*(?:const\s*)?(?:[;{]|:(?!:))", plain[close:]) or re.search(r"\breturn\b|=|\bnew\b", before):
                continue
            key, streams, start = [], [], m.end()
            for piece in pieces_of("(" + plain[m.end():close]):
                s = re.fullmatch(r"\s*(channel\s*<.*>\s*&)\s*\w+\s*", piece, re.DOTALL)
                if s:
                    a, b = start + s.start(1), start + s.end(1)
                    streams.append((a, b, text[a:b][text[a:b].index("<") + 1:text[a:b].rindex(">")].strip()))
                key.append("auto&&" if s else re.sub(r"\s*\b\w+\s*(?:=.*)?$", "", piece.strip(), flags=re.DOTALL))
                start += len(piece) + 1
            if streams:
                found.setdefault((opened[-1], m.group(1), ",".join(key)), []).append(streams)
            at = m.end()
    edits = [e for same in found.values() if len(same) > 1 for streams in same for e in streams]
    for a, b, item in sorted(edits, reverse=True):
        text = f"{text[:a]}hls_carries<{item}> auto&&{text[b:]}"
    return text


__all__ = ["Objects", "overloads"]
