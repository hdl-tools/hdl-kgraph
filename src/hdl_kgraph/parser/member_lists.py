"""Concatenations with a struct member that the grammar takes for a target (#757).

``({v[1], s.b} == 2'b11)`` is a syntax error for ``tree-sitter-systemverilog`` 0.3.1, and
so are ``({y, s.a, s.b})`` and ``(d ? {v[1], s.b} : 2'b0)``. An expression in parentheses may be
an assignment, ``({a, b} = x)``. With some lists the grammar settles on that and has no way
back. The whole statement is lost then, with the crossings over the nets that it writes.
Parentheses around a member, ``({v[1], (s.b)} == 2'b11)``, mean the same and make the list an
expression.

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
    directly in it, but for those that are assigned to."""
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
        if at in pairs:
            inside = bool(open_) and open_[-1].grouping
            grouping = _opens_expression(before) if word == "(" else word == "{" and inside
            open_.append(_Bracket(word, token.start(), grouping))
        elif at in closing:
            done = open_.pop()
            if not done.members:
                continue
            if done.text == "(":
                found.append(((done.start, token.end()), done.members))
            elif open_[-1].text == "{" or not _ASSIGNS_RE.match(text, _next(tokens, at)):
                open_[-1].members += done.members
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
    """The place behind the member (``s.b``, ``t.w[0]``, ``u.f(x)``) that starts at *at*; 0
    if none does."""
    end, dots = at, 0
    while end < len(tokens) and _WORD_RE.fullmatch(tokens[end][0]):
        end += 1
        while end in pairs and tokens[end][0] in "[(":
            end = pairs[end] + 1
        if end >= len(tokens) or tokens[end][0] != ".":
            break
        end, dots = end + 1, dots + 1
    else:
        return 0
    behind = "".join(token[0] for token in tokens[end : end + 2])
    return 0 if not dots or behind in ("++", "--", "::") else end
