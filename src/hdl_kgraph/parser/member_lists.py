"""Concatenations that the grammar takes for a target (#757, #775).

``{{v[1], s.b}, c}`` is a syntax error for ``tree-sitter-systemverilog`` 0.5.0, and so are
``{{a, pk::K}, c}``, ``{(a + v[pk::K])}`` and ``mem[({v[1], s.b})]``; for 0.3.1 it was
``({v[1], s.b} == 2'b11)``. An expression may hold an assignment, ``({a, b} = x)``. With some
lists the grammar settles on that and has no way back. The whole statement is lost then, with
the crossings over the nets that it writes. Parentheses around a member or the item of a
package, ``{{v[1], (s.b)}, c}``, mean the same and make the list an expression.

:func:`bracketed` puts them in, for the errors of a text. They are marked, so that
:func:`unmarked` takes them out of what the walker reads, and stand within a line. As no
character of theirs is what follows in the text, ``sv_normalize.original_column`` tells them
from it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from hdl_kgraph.parser.sv_normalize import TOKEN_RE

#: White space of the grammar that no source has around a parenthesis.
_OPEN, _CLOSE = "(\v\f", "\f\v)"
_CLOSED_BY = {"(": ")", "[": "]", "{": "}"}
_WORD_RE = re.compile(r"\\\S+|[A-Za-z_$][\w$]*")
# fmt: off
#: Words with an expression behind them, whose parentheses are a part of it.
_BEFORE_EXPRESSION = frozenset({
    "accept_on", "and", "else", "iff", "implies", "inside", "intersect", "not", "or",
    "reject_on", "return", "s_until", "s_until_with", "throughout", "until", "until_with",
    "within",
})
# fmt: on
#: What makes the concatenation in front of it a target.
_ASSIGNS_RE = re.compile(r"=(?![=?])|(?:[-+*/%&^]|\|(?!=>)|<<<?|>>>?)=(?!=)|\+\+|--")

#: The first byte, and the one behind the last.
Extent = tuple[int, int]
#: A ``(`` .. ``)`` of an expression, and the members in the lists directly in it.
Lists = tuple[Extent, list[Extent]]


@dataclass
class _Bracket:
    """One that is open at some token."""

    text: str
    start: int
    #: A ``(`` of an expression, or a ``{`` directly in one or in another such ``{``.
    grouping: bool
    #: The members in the lists directly in it.
    members: list[Extent] = field(default_factory=list)
    #: Those of a list in a list.
    nested: list[Extent] = field(default_factory=list)
    #: The package items that start an index in it (``v[pk::K]``).
    indices: list[Extent] = field(default_factory=list)


def unmarked(text: str) -> str:
    """*text* without the parentheses of :func:`bracketed`."""
    return text.replace(_OPEN, "").replace(_CLOSE, "")


def bracketed(
    source: bytes, lists: Sequence[Lists], errors: Sequence[Extent]
) -> tuple[bytes, list[int]]:
    """*source* with parentheses around the members of those of its *lists*
    (:func:`member_lists`) that one of the *errors* touches. Also returns the place of each
    byte that is put in, in the new text."""
    text = source.decode("latin-1")
    edits: list[tuple[int, str]] = []
    for (start, end), members in lists:
        if any(start <= last and first <= end for first, last in errors):
            for first, last in members:
                edits += (first, _OPEN), (last, _CLOSE)
    out: list[str] = []
    added: list[int] = []
    done = 0
    for at, mark in sorted(edits):
        out += text[done:at], mark
        added += range(at + len(added), at + len(added) + len(mark))
        done = at
    return "".join([*out, text[done:]]).encode("latin-1"), added


def member_lists(source: bytes) -> list[Lists]:
    """Each ``(`` .. ``)`` of an expression in *source* that has members in the lists
    directly in it, but for those that are assigned to, and each ``{`` .. ``}`` that is
    in none, with the members of the lists in it. Also each outermost bracket that has
    indices starting with an item of a package in it, with these."""
    text = source.decode("latin-1")  # a character for each byte
    found: list[Lists] = []
    tokens = [m for m in TOKEN_RE.finditer(text) if not m["blank"] and not m["attribute"]]
    pairs = _pairs(tokens)
    closing = set(pairs.values())
    open_: list[_Bracket] = []
    for at, token in enumerate(tokens):
        word = token[0]
        before = tokens[at - 1][0] if at else ""
        if open_ and open_[-1].text == "{" and open_[-1].grouping and before in ("{", ","):
            end = _member(tokens, pairs, at)
            if end:
                open_[-1].members.append((token.start(), tokens[end - 1].end()))
        if len(open_) > 1 and before == "[" and _scope(tokens, pairs, at) > at:
            end = _member(tokens, pairs, at)
            if end:
                open_[-1].indices.append((token.start(), tokens[end - 1].end()))
        if at in pairs:
            inside = bool(open_) and open_[-1].grouping
            grouping = word in "({" and (word == "{" and inside or _opens_expression(before))
            open_.append(_Bracket(word, token.start(), grouping))
        elif at in closing:
            done = open_.pop()
            if open_:
                open_[-1].indices += done.indices
            elif done.indices:
                found.append(((done.start, token.end()), done.indices))
            if not done.members:
                continue
            if done.text == "(":
                found.append(((done.start, token.end()), done.members))
            elif open_ and open_[-1].grouping:
                if open_[-1].text == "{":
                    open_[-1].members += done.members
                    open_[-1].nested += done.members
                elif not _ASSIGNS_RE.match(text, _next(tokens, at)):
                    open_[-1].members += done.members
            elif not _ASSIGNS_RE.match(text, _next(tokens, at)):
                in_index = bool(open_) and open_[-1].text == "["  # ``mem[{a, s.b}]``
                members = done.members if in_index else done.nested
                if members:
                    found.append(((done.start, token.end()), members))
    return found


def _pairs(tokens: Sequence[re.Match[str]]) -> dict[int, int]:
    """The place of each bracket that is closed -> that of the one that closes it."""
    pairs: dict[int, int] = {}
    open_: list[int] = []
    for at, token in enumerate(tokens):
        if token[0] in _CLOSED_BY:
            open_.append(at)
        elif token[0] in _CLOSED_BY.values():
            # One that is not closed ends with the bracket around it.
            match = next((o for o in reversed(open_) if _CLOSED_BY[tokens[o][0]] == token[0]), None)
            if match is not None:
                pairs[match] = at
                del open_[open_.index(match) :]
    return pairs


def _next(tokens: Sequence[re.Match[str]], at: int) -> int:
    """Where the token behind the one at *at* starts."""
    return tokens[at + 1].start() if at + 1 < len(tokens) else tokens[at].end()


def _opens_expression(before: str) -> bool:
    """Whether a ``(`` behind the token *before* is a part of an expression, and not of a
    call, a list of ports or a statement."""
    if _WORD_RE.fullmatch(before):
        return before in _BEFORE_EXPRESSION
    return before not in ("", "]", "}", "'", "#", "@", ".")


def _member(tokens: Sequence[re.Match[str]], pairs: dict[int, int], at: int) -> int:
    """The place behind the member (``s.b``, ``t.w[0]``, ``u.f(x)``) or the item of a package
    or a class (``pk::K``, ``c#(1)::K``, ``pk::t'(x)``) that starts at *at*; 0 if none does."""
    end = scope = _scope(tokens, pairs, at)
    dots = 0
    while end < len(tokens) and _WORD_RE.fullmatch(tokens[end][0]):
        end += 1
        while end in pairs and tokens[end][0] in "[(":
            end = pairs[end] + 1
        if end >= len(tokens) or tokens[end][0] != ".":
            break
        end, dots = end + 1, dots + 1
    else:
        return 0
    if scope > at and end + 1 in pairs and tokens[end][0] == "'":
        return pairs[end + 1] + 1
    behind = "".join(token[0] for token in tokens[end : end + 2])
    return 0 if not dots and scope == at or behind in ("++", "--") or behind[:1] == "#" else end


def _scope(tokens: Sequence[re.Match[str]], pairs: dict[int, int], at: int) -> int:
    """The place behind the last ``::`` of the name at *at* (``pk::c#(1)::``), or *at*."""
    end = at
    while end < len(tokens) and _WORD_RE.fullmatch(tokens[end][0]):
        colons = end + 1
        if _is(tokens, colons, "#") and colons + 1 in pairs:
            colons = pairs[colons + 1] + 1
        if not (_is(tokens, colons, ":") and _is(tokens, colons + 1, ":")):
            break
        end = colons + 2
    return end


def _is(tokens: Sequence[re.Match[str]], at: int, text: str) -> bool:
    return at < len(tokens) and tokens[at][0] == text
