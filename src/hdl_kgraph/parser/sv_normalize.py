"""Source-level workarounds for ``tree-sitter-systemverilog`` grammar gaps.

The bundled grammar (gmlarumbe ``tree-sitter-systemverilog``, up to 0.5.0, the
latest release as of writing) rejects a *function call* used as the casting type of a
size cast — for example ``$clog2(QDEPTH)'(1)`` — even though the IEEE 1800 BNF
permits a ``constant_function_call`` there (``casting_type ::=
... | constant_primary | ...``). The construct is common in RTL that sizes a
literal to a derived width.

:func:`normalize_sv_source` rewrites such casts into a form the grammar accepts
by parenthesizing the casting type:

    $clog2(QDEPTH)'(1)   ->   ($clog2(QDEPTH))'(1)

The rewrite is semantically identical and only ever inserts ``(`` / ``)``
*within* a line, never adding or removing newlines. That keeps the
preprocessor's line map (which is line-level only) valid: every output line
still maps to the same original source line.

The grammar also has no attribute without a connection behind it, as in
``cap u (clk, (* keep *), q);`` (IEEE 1800 §23.3.2.1: an ordered port connection
is ``{ attribute_instance } [ expression ]``). :func:`blank_open_attributes`
writes blanks for one, so the list parses like ``cap u (clk, , q);`` (#577).

The grammar puts the comments of the text among the nodes of the code, between any two
tokens. The walker needs none of them, so :func:`blank_comments` takes them out (#588).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import NamedTuple

_BLANKS = r"(?:\s|//[^\n]*(?:\n|\Z)|/\*(?:(?!\*/).)*\*/)*"
_STRING = r'"(?:\\.|[^"\\])*"'
#: ``(* ... *)``, but not the ``(*)`` of an event control.
_ATTRIBUTE = rf"\(\*(?!\s*\))(?:{_STRING}|(?!\*\)).)*\*\)"
_ATTRIBUTE_RE = re.compile(_ATTRIBUTE, re.DOTALL)
#: Matches in every text that has an attribute with nothing behind it.
_OPEN_ATTRIBUTE_HINT_RE = re.compile(rf"\*\){_BLANKS}[,)]", re.DOTALL)
#: One token as :func:`blank_open_attributes` needs them: blanks and comments, the
#: attributes, or anything else; a string and an escaped name are one token.
TOKEN_RE = re.compile(
    rf"(?P<blank>\s+|//[^\n]*|/\*.*?(?:\*/|\Z))|(?P<attribute>{_ATTRIBUTE})"
    rf"|{_STRING}|\\\S+|[\w$]+|.",
    re.DOTALL,
)

#: A comment, or what may hold the start of one.
_COMMENT_RE = re.compile(r'//[^\n]*|/\*.*?(?:\*/|\Z)|"(?:\\.|[^"\\\n])*"|\\\S+', re.DOTALL)

_IDENT_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_$")


def _prev_significant(text: str, index: int) -> int:
    """Index of the nearest non-whitespace char before *index* (or -1)."""
    j = index - 1
    while j >= 0 and text[j] in " \t":
        j -= 1
    return j


def original_column(original: str, before: str) -> int:
    """The column of the line *original* that follows *before*, the start of
    the same line as :func:`normalize_sv_source` returned it (#435).

    That only inserts ``(`` before a function call and ``)`` behind it, and
    :mod:`.member_lists` its parentheses around a member (#757), so a character
    that does not match the original is an inserted one.
    """
    column = 0
    for char in before:
        if original[column : column + 1] == char:
            column += 1
    return column


def without_attributes(text: str) -> str:
    """*text* with blanks for its attributes; every line keeps its length."""
    return _ATTRIBUTE_RE.sub(_blanked, text)


def blank_comments(text: str) -> str:
    """*text* without its line comments and with blanks for the others (#588), but not
    for what looks like one in a string or an escaped name. What is left keeps its line
    and column."""
    if "//" not in text and "/*" not in text:
        return text

    def blank(held: re.Match[str]) -> str:
        if held[0].startswith("//"):
            return ""
        return _blanked(held) if held[0].startswith("/*") else held[0]

    return _COMMENT_RE.sub(blank, text)


def _blanked(match: re.Match[str]) -> str:
    return re.sub(r"[^\n]", " ", match[0])


def blank_open_attributes(text: str) -> str:
    """*text* with blanks for each attribute that stands alone in a list, between
    a ``(`` or ``,`` and a ``,`` or ``)`` (#577). Only a connection may be left
    out behind one. Lines and columns are unchanged."""
    if _OPEN_ATTRIBUTE_HINT_RE.search(text) is None:
        return text
    out: list[str] = []
    kept = 0  # *text* is copied up to here
    held: list[re.Match[str]] = []  # the attributes since *opened* was set
    opened = False  # the last token is a `(` or `,`
    for token in TOKEN_RE.finditer(text):
        if token["blank"]:
            continue
        if token["attribute"]:
            if opened:
                held.append(token)
            continue
        if token[0] in (",", ")"):
            for attribute in held:
                out += (text[kept : attribute.start()], _blanked(attribute))
                kept = attribute.end()
        held = []
        opened = token[0] in ("(", ",")
    return "".join(out) + text[kept:]


#: Goes between the connections of two `` `ifdef `` branches that share the comma
#: behind the `` `endif `` (:func:`separate_branches`). The form feed, a blank of
#: the grammar, tells it from a comma of the source.
BRANCH_COMMA = ",\f"
#: What a statement that has no connection list starts with, among those whose
#: second word stands before a parenthesis.
_NO_TARGETS = frozenset(
    # fmt: off
    {
        "module",
        "macromodule",
        "interface",
        "program",
        "primitive",
        "package",
        "class",
        "checker",
        "function",
        "task",
        "property",
        "sequence",
        "covergroup",
        "clocking",
        "modport",
        "import",
        "export",
        "extern",
        "pure",
        "virtual",
        "static",
        "protected",
        "local",
        "const",
        "typedef",
        "assign",
        "deassign",
        "force",
        "release",
        "alias",
        "input",
        "output",
        "inout",
        "parameter",
        "localparam",
        "specparam",
        "genvar",
        "initial",
        "final",
        "always",
        "always_comb",
        "always_ff",
        "always_latch",
        "foreach",
        "while",
        "repeat",
        "wait",
        "return",
        "case",
        "casez",
        "casex",
        "assert",
        "assume",
        "cover",
        "expect",
        "restrict",
        "bind",
        "defparam",
        "let",
        "constraint",
    }
    # fmt: on
)
_WORD_RE = re.compile(r"\\\S+|[\w$]+")
#: What the header of a unit with ports starts with.
_HEADERS = frozenset({"module", "macromodule", "interface", "program"})
#: The name :func:`separate_branches` gives an ordered connection beside the named
#: ones of another branch: the grammar has no list with both (#735). An escaped name
#: with a control character, which no source has.
ORDERED_NAME = "\\\x01"
_ORDERED_START = f".{ORDERED_NAME}\f("

Place = tuple[int, int]
Exclusive = Callable[[Place, Place], bool]


class _Item(NamedTuple):
    """A token of a list outside of any bracket in it, or such a bracket."""

    word: str
    start: int
    end: int
    place: Place
    match: re.Match[str]


def separate_branches(text: str, exclusive: Exclusive, *, strict: bool = False) -> str:
    """*text* with :data:`BRANCH_COMMA` between two connections of an instance, two
    parameter overrides, or two ports or parameters of a header (#735) that no compile
    reads together (#579)::

        cap u (clk,
        `ifdef X
          a_q
        `else
          b_q
        `endif
          , q);

    Ordered connections get the name :data:`ORDERED_NAME` if those of another branch
    are named. *exclusive* tells of two places, each a line and a column from 0, that
    the compile that reads the first and defines no more than that takes does not read
    the second. *strict* takes only what is an entry of its own for the compiles
    that read it, not what looks like one."""
    edits: list[tuple[int, str]] = []
    line, line_start = 0, 0
    begun: list[str] = []  # the tokens of the statement outside of any bracket
    header = False  # `module m import p::*; #(...) (...);`
    stack: list[str] = []
    items: list[_Item] | None = None  # of the list that is open
    connects = False  # it is one of connections
    for token in TOKEN_RE.finditer(text):
        word, place = token[0], (line, token.start() - line_start)
        breaks = word.count("\n")
        if breaks:
            line += breaks
            line_start = token.start() + word.rindex("\n") + 1
        if token["blank"]:
            continue
        if items is not None and (len(stack) == 1 or (len(stack) == 2 and word in (")", "]", "}"))):
            items.append(_Item(word, token.start(), token.end(), place, token))
        if token["attribute"]:
            continue
        if word in ("(", "[", "{"):
            if not stack:
                begun.append(word)
                connects = lists_connections(begun)
                if word == "(" and (connects or header):
                    items = [_Item(word, token.start(), token.end(), place, token)]
            stack.append(word)
        elif word in (")", "]", "}"):
            if stack:
                stack.pop()
            if not stack:
                if items is not None:
                    edits += _separated(text, items, exclusive, connects, strict)
                    items = None
                if begun in (["if", "("], ["for", "("]):
                    begun = []  # `if (G) cap u (...);`
        elif not stack:
            if (
                word in (";", "begin", "generate", "else")
                or word.startswith("end")
                or begun == [":"]
            ):
                header = header and word == ";" and "import" in begun
                begun = []
            elif word == ":" and not header:  # also `0: cap u (...);`
                begun = [] if begun else [":"]
            else:
                header = header or (not begun and word in _HEADERS)
                begun.append(word)
    if not edits:
        return text
    out: list[str] = []
    kept = 0
    for at, added in edits:
        out += (text[kept:at], added)
        kept = at
    return "".join(out) + text[kept:]


def _separated(
    text: str, items: Sequence[_Item], exclusive: Exclusive, connects: bool, strict: bool
) -> list[tuple[int, str]]:
    """What :func:`separate_branches` adds to the list of *items*, its brackets
    included: positions in *text*, in order, and what goes there."""
    commas = {
        at
        for at in range(2, len(items) - 1)
        # Only a connection may be blank.
        if (connects or (items[at - 1].word != "," and items[at].word != ","))
        and not items[at - 1].match["attribute"]
        and exclusive(items[at - 1].place, items[at].place)
        and (
            _alone(items, at, exclusive)
            or (
                connects
                and not strict
                and _ends_operand(items[at - 1].word)
                and _starts_operand(text, items[at].match, items[at - 1].word)
            )
        )
    }
    # An escaped name ends with a blank only.
    escaped = {item.end for item in items if item.word[0] == "\\"}
    edits = [
        (end, "\f" + BRANCH_COMMA if end in escaped else BRANCH_COMMA)
        for end in (items[at - 1].end for at in sorted(commas))
    ]
    if not commas or not connects:
        return edits
    entries: list[list[_Item]] = [[]]  # without the attributes in front
    ends: list[int] = []  # where the entry ends
    for at, item in enumerate(items[1:], start=1):
        if at in commas:
            ends.append(items[at - 1].end)
            entries.append([])
        if item.word == "," or at == len(items) - 1:
            ends.append(item.start)
            entries.append([])
        if item.word != "," and (entries[-1] or not item.match["attribute"]):
            entries[-1].append(item)
    entries.pop()
    named = [entry[0] for entry in entries if entry and entry[0].word == "."]
    ordered = [entry[0] for entry in entries if entry and entry[0].word != "."]
    if not named or not ordered:
        return edits
    pairs = [(one.place, other.place) for one in ordered for other in named]
    if not all(exclusive(one, other) and exclusive(other, one) for one, other in pairs):
        return edits  # a list no compile can read
    for entry, end in zip(entries, ends, strict=True):
        if not entry:
            edits.append((end, f"{_ORDERED_START})"))
        elif entry[0].word != ".":
            close = "\f)" if entry[-1].end in escaped else ")"
            edits += ((entry[0].start, _ORDERED_START), (entry[-1].end, close))
    # The `)` of an entry goes in front of the comma behind it.
    return sorted(edits, key=lambda edit: (edit[0], edit[1].endswith(BRANCH_COMMA)))


def _alone(items: Sequence[_Item], at: int, exclusive: Exclusive) -> bool:
    """Whether the item *at* starts an entry of its own for the compiles that read it,
    and the one in front ends one for those that read that."""
    last, first = items[at - 1].place, items[at].place
    ahead = (i for i in reversed(items[:at]) if not i.match["attribute"])
    before = next((i.word for i in ahead if not exclusive(first, i.place)), "")
    behind = next((i.word for i in items[at:] if not exclusive(last, i.place)), "")
    return before in ("(", ",") and behind in (",", ")")


def lists_connections(begun: Sequence[str]) -> bool:
    """Whether the bracket open behind the tokens *begun* of a statement holds
    the connections of an instance, or its parameter overrides."""
    words = [w for w in begun if _WORD_RE.fullmatch(w)]
    if not words or begun[0] in _NO_TARGETS or begun[0] != words[0] or {"=", "."} & {*begun}:
        return False
    return begun[-2] == "#" or (len(words) > 1 and begun[-1] == "(")


def _ends_operand(token: str) -> bool:
    return token in (")", "]", "}") or token[0] == '"' or _WORD_RE.fullmatch(token) is not None


def _starts_operand(text: str, token: re.Match[str], last: str) -> bool:
    if token["attribute"]:
        return True
    if token[0] == ".":  # `.port(net)` behind another one, not a member
        return last == ")"
    if token[0] in "~!":
        return text[token.end() : token.end() + 1] not in ("^", "&", "|", "=")
    return token[0] in ("(", "{", "'") or token[0][0] == '"' or bool(_WORD_RE.fullmatch(token[0]))


def normalize_sv_source(text: str) -> str:
    """Return *text* with function-call size casts made grammar-parseable.

    Wraps a function-call casting type in parentheses so the bundled
    tree-sitter grammar can parse the size cast (see module docstring). The
    result has the same number of lines as the input. When no such cast is
    present the original string is returned unchanged.
    """
    # Collected as (position, char) insertions, applied after the scan so that
    # earlier insertions never disturb indices computed later in the pass.
    inserts: list[tuple[int, str]] = []

    # Stack of (open_paren_index, is_call) for currently open parens, where
    # ``is_call`` records whether the char before "(" is an identifier char.
    stack: list[tuple[int, bool]] = []
    # The most recently closed paren group, kept only while nothing but
    # whitespace has followed it: (open_index, close_index, is_call).
    prev_close: tuple[int, int, bool] | None = None

    in_line_comment = False
    in_block_comment = False
    in_string = False

    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""

        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue
        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue
        if in_string:
            if ch == "\\":
                i += 2  # skip escaped char (e.g. \")
                continue
            if ch == '"':
                in_string = False
            i += 1
            continue

        if ch == "/" and nxt == "/":
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue
        if ch == '"':
            in_string = True
            i += 1
            continue

        if ch == "(":
            j = _prev_significant(text, i)
            is_call = j >= 0 and text[j] in _IDENT_CHARS
            stack.append((i, is_call))
            prev_close = None
            i += 1
            continue
        if ch == ")":
            if stack:
                open_index, is_call = stack.pop()
                prev_close = (open_index, i, is_call)
            i += 1
            continue

        if ch == "'" and nxt == "(":
            # Size-cast operator. If the casting type is a function call we just
            # closed (``name(...)``), wrap it: name(...) -> (name(...)).
            j = _prev_significant(text, i)
            if (
                j >= 0
                and text[j] == ")"
                and prev_close is not None
                and prev_close[1] == j
                and prev_close[2]
            ):
                open_index = prev_close[0]
                start = open_index - 1
                while start >= 0 and text[start] in _IDENT_CHARS:
                    start -= 1
                name_start = start + 1
                inserts.append((name_start, "("))
                inserts.append((i, ")"))
            i += 1
            continue

        if ch not in " \t\n":
            prev_close = None
        i += 1

    if not inserts:
        return text

    inserts.sort()
    out: list[str] = []
    last = 0
    for pos, char in inserts:
        out.append(text[last:pos])
        out.append(char)
        last = pos
    out.append(text[last:])
    return "".join(out)
