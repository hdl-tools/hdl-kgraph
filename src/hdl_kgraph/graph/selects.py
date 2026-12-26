"""Expressions made of nets and parts of nets, read from their text (#661).

``{cb, ca}``, ``{2{ck[1:0]}}`` and ``clk & en[i]`` say bit by bit what reaches the
left side of an ``assign`` or a port. :func:`read_net_expr` reads such a text into
:data:`NetExpr`; :func:`bit_of` tells what one bit of it is. An operator that is no
bitwise AND, OR or NOT makes the piece it is in :data:`UNKNOWN`, and no more: in
``{a + b, ca}`` the last bit is still ``ca``.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

#: One of
#:
#: * ``("net", name, select)``: ``select`` is ``""``, or text as ``[1]``, ``.a``;
#: * ``("cat", (expr, ...))``: a concatenation, the leftmost first;
#: * ``("times", count, expr)``: a replication, *count* its text;
#: * ``("gate", (expr, ...))``: a bitwise AND, OR or NOT of some expressions;
#: * ``("constant", width)``: its number of bits, ``0`` when it has none of its own;
#: * :data:`UNKNOWN`.
NetExpr = tuple[Any, ...]
UNKNOWN: NetExpr = ("unknown",)

#: The value, in ``attrs["select_drops"]``, of a select of several bits of which one is
#: 1 (#693): true as a condition, but not in ``~s`` or ``s == 1'b1``.
SOME_BIT = "some"

_TOKEN_RE = re.compile(
    r"\s*(?:(?P<sized>\d*\s*'\s*[sS]?[bodhBODH]\s*[0-9a-fA-FxXzZ?_]+)|(?P<fill>'[01xXzZ])"
    r"|(?P<number>\d[\d_]*)|(?P<name>[A-Za-z_$][\w$]*)|(?P<op>&&|\|\||~&|~\||~\^|\^~|<<|>>|[=!<>]=|::|.))"
)
_WIDTH_RE = re.compile(r"\d+")
#: Deeper texts are left unknown.
_MAX_DEPTH = 64
#: The most copies that a replication is written out as.
_MAX_TIMES = 256


_COMMENT_RE = re.compile(r"//[^\n]*|/\*.*?\*/", re.DOTALL)
_VHDL_COMMENT_RE = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)


def without_comments(text: str) -> str:
    """The SystemVerilog expression *text* without its comments."""
    return _COMMENT_RE.sub(" ", text)


def split_select(select: str) -> list[str] | None:
    """The steps of a select text without blanks: ``[1][3:0].a`` -> ``["[1]",
    "[3:0]", ".a"]``; ``None`` for another text."""
    out: list[str] = []
    at = 0
    while at < len(select):
        if select[at] == ".":
            word = re.match(r"\.[A-Za-z_]\w*", select[at:])
            if word is None:
                return None
            end = at + word.end()
        elif select[at] == "[":
            end = closing(select, at)
            if end < 0:
                return None
        else:
            return None
        out.append(select[at:end])
        at = end
    return out


def closing(text: str, at: int) -> int:
    """The index behind the bracket that closes the one at *at*, or -1."""
    if text[at] not in "[({":
        return -1
    depth = 0
    for i in range(at, len(text)):
        depth += (text[i] in "[({") - (text[i] in "])}")
        if depth == 0:
            return i + 1
    return -1


_VHDL_MEMBER_RE = re.compile(r"(?:\s*\.\s*[A-Za-z]\w*)+")
_VHDL_RANGE_RE = re.compile(r"\s+(?:downto|to)\s+", re.IGNORECASE)
#: Blanks, but those between two words: ``k mod 2``.
_BLANKS_RE = re.compile(r"(?<!\w)\s+|\s+(?!\w)")


def vhdl_select(text: str) -> str:
    """A VHDL select in the form of a SystemVerilog one: ``(1)`` -> ``[1]``,
    ``(3 downto 2)`` -> ``[3:2]``, ``(1, 0).a`` -> ``[1][0].a``."""
    out, text = _member(_VHDL_COMMENT_RE.sub(" ", text).strip())
    while text.startswith("("):
        end = closing(text, 0)
        if end < 0:
            return out + text
        inner, depth, at = text[1 : end - 1], 0, 0
        parts: list[str] = []
        for i, ch in enumerate(inner):
            depth += (ch in "[({") - (ch in "])}")
            if ch == "," and depth == 0:
                parts.append(inner[at:i])
                at = i + 1
        for part in [*parts, inner[at:]]:
            index = _BLANKS_RE.sub("", _VHDL_RANGE_RE.sub(":", part)).lower()
            out += f"[{' '.join(index.split())}]"
        member, text = _member(text[end:].strip())
        out += member
    return out + "".join(text.split()).lower()


def _member(text: str) -> tuple[str, str]:
    """The members, ``.r.a``, at the start of the VHDL select *text*, and the rest."""
    found = _VHDL_MEMBER_RE.match(text)
    end = found.end() if found else 0
    return "".join(text[:end].split()).lower(), text[end:].strip()


def range_bounds(step: str) -> tuple[str, str, str]:
    """``(left, operator, right)`` of an index step: ``[7:0]`` -> ``("7", ":",
    "0")``, ``[i +: 2]`` -> ``("i", "+:", "2")``, ``[3]`` -> ``("3", "", "")``.
    The ``::`` of ``pk::K`` is no operator."""
    inner, depth = step[1:-1], 0
    for i, ch in enumerate(inner):
        depth += (ch in "[({") - (ch in "])}")
        if ch == ":" and "::" in (inner[i : i + 2], inner[max(i - 1, 0) : i + 1]):
            continue
        if depth == 0 and ch == ":" and "?" not in inner[:i]:
            signed = i > 0 and inner[i - 1] in "+-"
            return inner[: i - signed], inner[i - signed : i + 1], inner[i + 1 :]
    return inner, "", ""


class _Reader:
    def __init__(self, text: str) -> None:
        self.text = text
        self.at = 0

    def peek(self) -> tuple[str, str]:
        found = _TOKEN_RE.match(self.text, self.at)
        if found is None or found.lastgroup is None:
            return "", ""
        return found.lastgroup, found.group(found.lastgroup)

    def take(self) -> tuple[str, str]:
        found = _TOKEN_RE.match(self.text, self.at)
        if found is None or found.lastgroup is None:
            return "", ""
        self.at = found.end()
        return found.lastgroup, found.group(found.lastgroup)

    def gate(self, depth: int) -> NetExpr:
        """Terms joined by ``&`` and ``|``; unknown behind another operator."""
        terms = [self.term(depth)]
        while self.peek()[1] in ("&", "|"):
            self.take()
            terms.append(self.term(depth))
        if self.peek()[1] not in ("", ",", "}", ")"):
            self.skip()
            return UNKNOWN
        if len(terms) == 1:
            return terms[0]
        return UNKNOWN if UNKNOWN in terms else ("gate", tuple(terms))

    def skip(self) -> None:
        """Go to the end of this piece of the text."""
        while self.at < len(self.text) and self.peek()[1] not in ("", ",", "}", ")"):
            _kind, token = self.take()
            if token in ("(", "{", "["):
                end = closing(self.text, self.at - 1)
                self.at = end if end > 0 else len(self.text)

    def term(self, depth: int) -> NetExpr:
        if depth > _MAX_DEPTH:
            self.at = len(self.text)
            return UNKNOWN
        kind, token = self.take()
        if token == "~":
            inner = self.term(depth + 1)
            return inner if inner == UNKNOWN else ("gate", (inner,))
        if token == "(":
            inner = self.gate(depth + 1)
            return inner if self.take()[1] == ")" else UNKNOWN
        if token == "{":
            return self.pieces(depth + 1)
        if kind == "sized":
            width = _WIDTH_RE.match(token)
            return ("constant", int(width.group()) if width else 0)
        if kind in ("fill", "number"):
            return ("constant", 0)
        if kind == "name":
            return self.net(token)
        return UNKNOWN

    def net(self, name: str) -> NetExpr:
        start = self.at
        while True:
            rest = self.text[self.at :]
            blanks = len(rest) - len(rest.lstrip())
            if rest.lstrip().startswith("["):
                end = closing(self.text, self.at + blanks)
                if end < 0:
                    self.at = len(self.text)
                    return UNKNOWN
                self.at = end
            elif member := re.match(r"\s*\.\s*[A-Za-z_]\w*", rest):
                self.at += member.end()
            else:
                break
        if self.peek()[1] in ("(", "::", "'", "."):
            return UNKNOWN  # a call, a name of a package, a cast
        return ("net", name, "".join(self.text[start : self.at].split()))

    def pieces(self, depth: int) -> NetExpr:
        """What stands behind a ``{``, to its ``}``."""
        opened = self.at
        while opened < len(self.text) and self.text[opened] not in "{},":
            opened = max(closing(self.text, opened), opened + 1)
        if self.text[opened : opened + 1] == "{" and (count := self.text[self.at : opened].strip()):
            self.at = opened + 1  # ``{N{...}}``
            inner = self.pieces(depth + 1)
            if self.take()[1] == "}":
                return ("times", "".join(count.split()), inner)
            self.at = len(self.text)
            return UNKNOWN
        out: list[NetExpr] = []
        while True:
            out.append(self.gate(depth))
            token = self.take()[1]
            if token == "}":
                return ("cat", tuple(out)) if len(out) > 1 else out[0]
            if token != ",":
                self.at = len(self.text)
                return UNKNOWN


def read_net_expr(text: str) -> NetExpr:
    """The :data:`NetExpr` of the SystemVerilog expression *text*."""
    text = without_comments(text)
    reader = _Reader(text)
    out = reader.gate(0)
    return out if not text[reader.at :].strip() else UNKNOWN


_VHDL_TOKEN_RE = re.compile(
    r"\s*(?:(?P<name>[A-Za-z]\w*)|(?P<bit>'[^']')|(?P<string>\"[01]+\")|(?P<op>=>|.))", re.DOTALL
)


def vhdl_net_text(text: str) -> str | None:
    """The VHDL expression *text* as :func:`read_net_expr` reads it: ``ck(1) & ca``
    -> ``{ck[1],ca}``, ``clk and not en(i)`` -> ``clk&~en[i]``, ``(others => ca)`` ->
    ``{$all{ca}}``; ``None`` when it is made of anything else."""
    text = _VHDL_COMMENT_RE.sub(" ", text)
    reader = _VhdlReader(text)
    out = reader.logic()
    return out if out is not None and not text[reader.at :].strip() else None


class _VhdlReader:
    def __init__(self, text: str) -> None:
        self.text = text
        self.at = 0
        self.depth = 0

    def token(self, *ops: str) -> str:
        """The next token in lower case, passed if it is one of *ops*."""
        found = _VHDL_TOKEN_RE.match(self.text, self.at)
        token = found.group().strip().lower() if found else ""
        if found and token in ops:
            self.at = found.end()
        return token

    def logic(self) -> str | None:
        parts = [self.concat()]
        joint = ""
        while (word := self.token("and", "or")) in ("and", "or"):
            joint += "&" if word == "and" else "|"
            parts.append(self.concat())
        found = [part for part in parts if part is not None]
        if len(found) != len(parts):
            return None
        return found[0] + "".join(op + part for op, part in zip(joint, found[1:], strict=True))

    def concat(self) -> str | None:
        parts = [self.term()]
        while self.token("&") == "&":
            parts.append(self.term())
        found = [part for part in parts if part is not None]
        if len(found) != len(parts):
            return None
        return found[0] if len(found) == 1 else f"{{{','.join(found)}}}"

    def term(self) -> str | None:
        if self.depth > _MAX_DEPTH:
            return None
        self.depth += 1
        found = self.one()
        self.depth -= 1
        return found

    def one(self) -> str | None:
        if self.token("not") == "not":
            inner = self.term()
            return None if inner is None else f"~{inner}"
        if self.token("(") == "(":
            return self.group()
        found = _VHDL_TOKEN_RE.match(self.text, self.at)
        if found is None or found["op"]:
            return None
        self.at = found.end()
        if found["bit"]:
            return "1'b" + (found["bit"][1] if found["bit"][1] in "01" else "x")
        if found["string"]:
            return f"{len(found['string']) - 2}'b{found['string'][1:-1]}"
        start = self.at
        while selected := re.match(r"\s*(?:(\()|\.\s*[A-Za-z]\w*)", self.text[self.at :]):
            opened = self.at + selected.end() - 1
            self.at = closing(self.text, opened) if selected[1] else self.at + selected.end()
            if self.at <= 0:
                return None
        return found["name"].lower() + vhdl_select(self.text[start : self.at])

    def group(self) -> str | None:
        """What stands behind a ``(``, to its ``)``: an expression or an aggregate."""
        if self.token("others") == "others":
            inner = self.logic() if self.token("=>") == "=>" else None
            return f"{{$all{{{inner}}}}}" if inner is not None and self.token(")") == ")" else None
        parts = [self.logic()]
        while self.token(",") == ",":
            parts.append(self.logic())
        found = [part for part in parts if part is not None]
        if len(found) != len(parts) or self.token(")") != ")":
            return None
        return f"({found[0]})" if len(found) == 1 else f"{{{','.join(found)}}}"


def nets_in(expr: NetExpr) -> list[tuple[str, str]]:
    """``(name, select)`` of the nets *expr* is made of."""
    if expr[0] == "net":
        return [(expr[1], expr[2])]
    if expr[0] in ("cat", "gate"):
        return [net for part in expr[1] for net in nets_in(part)]
    return nets_in(expr[2]) if expr[0] == "times" else []


def is_read(expr: NetExpr) -> bool:
    """Whether every part of *expr* is understood."""
    if expr[0] in ("cat", "gate"):
        return all(map(is_read, expr[1]))
    return is_read(expr[2]) if expr[0] == "times" else expr[0] in ("net", "constant")


def is_part_copy(lhs: str, rhs: str) -> bool:
    """Whether ``assign lhs = rhs`` copies or gates nets of which one is written
    with a select or in a concatenation: what a whole-net copy (#198) and a gate of
    names (#216) do not record."""
    if not any(ch in lhs or ch in rhs for ch in "[{."):
        return False
    left, right = read_net_expr(lhs), read_net_expr(rhs)
    return left[0] in ("net", "cat") and bool(nets_in(left)) and bool(nets_in(right))


def moved_parts(expr: NetExpr) -> list[NetExpr] | None:
    """The nets and constants of *expr*, the leftmost first, when it only puts them side
    by side or inverts them (``{b, ~a[1:0]}``), so that no bit is made of two; ``None``
    for anything else, such as a replication whose count is no number (#798)."""
    if expr[0] in ("net", "constant"):
        return [expr]
    if expr[0] == "cat" or (expr[0] == "gate" and len(expr[1]) == 1):
        out: list[NetExpr] = []
        for part in expr[1]:
            found = moved_parts(part)
            if found is None:
                return None
            out += found
        return out
    if expr[0] == "times" and expr[1].isdecimal() and 0 < int(expr[1]) <= _MAX_TIMES:
        found = moved_parts(expr[2])
        return None if found is None else found * int(expr[1])
    return None


def width_of(expr: NetExpr, net_width: Callable[[str, str], int | None], count: Any) -> int | None:
    """The number of bits of *expr*, ``None`` when not known. *net_width* gives that
    of a net or part, *count* the value of a text."""
    if expr[0] == "net":
        return net_width(expr[1], expr[2])
    if expr[0] == "constant":
        return expr[1] or None
    if expr[0] == "times":
        times, inner = count(expr[1]), width_of(expr[2], net_width, count)
        return None if times is None or inner is None else times * inner
    if expr[0] in ("cat", "gate"):
        widths = [width_of(part, net_width, count) for part in expr[1]]
        known = [w for w in widths if w is not None]
        if len(known) != len(widths):
            return None
        return sum(known) if expr[0] == "cat" else max(known)
    return None


def bit_of(
    expr: NetExpr, at: int, net_width: Callable[[str, str], int | None], count: Any
) -> NetExpr:
    """Bit *at* of *expr*, counted from the right: ``("bit", name, select, n)``, the
    bit *n* of that net or part, a ``("gate", (bit, ...))`` of such, a constant, or
    :data:`UNKNOWN`."""
    if expr[0] == "net":
        width = net_width(expr[1], expr[2])
        if width is not None and at >= width:
            return ("constant", 1)
        return ("bit", expr[1], expr[2], at)
    if expr[0] == "constant":
        return expr
    if expr[0] == "cat":
        for part in reversed(expr[1]):
            width = width_of(part, net_width, count)
            if width is None:
                # The leftmost piece may be of any width.
                return bit_of(part, at, net_width, count) if part is expr[1][0] else UNKNOWN
            if at < width:
                return bit_of(part, at, net_width, count)
            at -= width
        return ("constant", 1)
    if expr[0] == "times" and expr[1] == "$all":  # ``(others => ...)`` in VHDL
        return bit_of(expr[2], 0, net_width, count)
    if expr[0] == "times":
        width = width_of(expr[2], net_width, count)
        if width is None or width <= 0:
            return UNKNOWN
        return bit_of(expr[2], at % width, net_width, count)
    if expr[0] == "gate":
        parts = [bit_of(part, at, net_width, count) for part in expr[1]]
        if UNKNOWN in parts:
            return UNKNOWN
        terms: list[NetExpr] = []
        for part in parts:
            terms += part[1] if part[0] == "gate" else () if part[0] == "constant" else (part,)
        return ("gate", tuple(dict.fromkeys(terms))) if terms else ("constant", 1)
    return UNKNOWN
