"""Statements of which the text says what one compile takes, not another (#664).

An `` `ifdef `` branch may be a part of an expression whose bits count::

    assign w = {a,
    `ifdef X
      b,
    `endif
      c};

Read with all branches, ``w[1]`` is ``b``; without ``X`` it is ``a``. And where the text of
all branches does not parse, :mod:`.fallback` reads some conditionals as one compile does:
then a branch of the statement is missing altogether. In both cases nothing in what is left
says that another compile takes other bits.

:func:`mark` sets ``attrs["cut"]`` of every process, instance and declaration in such a
statement, so that the analyses count all bits there. A statement that
:mod:`.branch_statements` writes once per branch is none.

A macro with another text per branch does the same (``x[`IDX]``). There the value is
``"macro"``: what the graph holds is right for a compile without defines, by which the kind of
a synchronizer goes.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from hdl_kgraph.parser.branch_statements import Token, read_tokens
from hdl_kgraph.parser.preprocessor import BranchTest, LineOrigin
from hdl_kgraph.schema import Node, NodeKind

#: What the bits that something takes of a net depend on.
_MARKED = frozenset(
    {
        NodeKind.PROCESS,
        NodeKind.INSTANCE,
        NodeKind.PORT,
        NodeKind.SIGNAL,
        NodeKind.PARAMETER,
        NodeKind.TYPEDEF,
        NodeKind.STRUCT,
        NodeKind.ENUM,
        NodeKind.ENUM_MEMBER,
    }
)
#: Words that open a block, and what closes it.
_BLOCKS = {
    "begin": ("end",),
    "fork": ("join", "join_any", "join_none"),
    "case": ("endcase",),
    "casez": ("endcase",),
    "casex": ("endcase",),
    "randcase": ("endcase",),
}
_CLOSERS = frozenset(word for words in _BLOCKS.values() for word in words)
#: Design units, whose header holds declarations with a comma between them.
_UNITS = frozenset({"module", "macromodule", "interface", "program", "checker", "primitive"})
_PARAMETERS = frozenset({"parameter", "localparam"})
#: What stands before the brace around the members of a type.
_MEMBERS = frozenset({"struct", "union", "packed", "tagged", "signed", "unsigned"})


@dataclass
class _Statement:
    """A statement, or a declaration in a header, by the rows of its text."""

    first: int
    last: int
    #: The row of the last word that is its own: not the `)` behind a header, which may
    #: share its row with the next declaration.
    own: int = -1
    #: The row of the end of the block that it opens, else :attr:`last`.
    end: int = -1
    #: The statement whose condition it depends on, too: the ``if`` of an ``else``; for a
    #: name in a header the declaration before, which has its type.
    after: _Statement | None = None
    #: It declares parameters, whose values count.
    values: bool = False
    #: Some compile does not read all of an expression whose bits count.
    partial: bool = False
    #: It has a macro that is another one in some compile, and is a loop.
    varied: bool = False
    loops: bool = False
    #: It has a value, or anything else in brackets than dimensions.
    more: bool = False

    @property
    def rows_end(self) -> int:
        return self.last if self.own < 0 else self.own

    def is_open_at(self, row: int) -> bool:
        return self.first < row <= self.last


def _open(token: Token) -> tuple[BranchTest, ...]:
    """The branches of *token* that some compile does not take."""
    return tuple(test for test in token.branches if test.condition)


def _statements(tokens: Iterable[Token], line_map: Sequence[LineOrigin]) -> list[_Statement]:
    out: list[_Statement] = []
    blocks: list[tuple[tuple[str, ...], _Statement]] = []
    before: list[_Statement | None] = [None]  # the last statement at each level
    here: _Statement | None = None
    words = row = 0
    header = False
    # The brackets around: whether the bits of the text in one count, and its branches.
    around: list[tuple[bool, tuple[BranchTest, ...]]] = []
    base: tuple[BranchTest, ...] = ()
    last = ["", ""]

    for token in tokens:
        word, row, branches = token.text, token.row, _open(token)
        if token.silent:
            continue
        if here is None:
            here, words, base = _Statement(row, row), 0, branches
            header = header or (not around and word in _UNITS)
            here.values = word in _PARAMETERS
            if word == "else":
                here.after = before[-1]
            out.append(here)
        own, here.last = here.last, max(here.last, row)
        here.varied |= line_map[row].varied
        here.loops |= word == "for"
        words += 1
        if around and around[-1][0]:
            here.partial |= branches != around[-1][1]
        here.partial |= here.values and branches != base
        # `[3:0]` in one branch and `[0:3]` in the other read as two dimensions.
        here.partial |= word == "[" and not here.more and branches != base
        here.more |= word in ("=", "(", "{")
        if word in ("(", "[", "{"):
            counts = (
                bool(around and around[-1][0])
                or word == "["
                or (word == "{" and last[1] not in _MEMBERS)
                or (word == "(" and (last[0] == "." or last[1] == "for"))
            )
            around.append((counts, branches))
        elif word in (")", "]", "}") and around:
            around.pop()
        last = [last[1], word]
        if header:
            if words == 2 and word in (",", ")", "[", "=") and len(out) > 1:
                here.after = out[-2]
                here.values = out[-2].values
            inside = len(around)
            if (
                (word == "(" and inside == 1)
                or (word == "," and inside == 1)
                or (word in (")", ";") and not inside)
            ):
                here.own = own
                header = word != ";"
                before[-1] = here
                here = None
            continue
        if around and word not in _CLOSERS:
            continue
        if word in _BLOCKS:
            blocks.append((_BLOCKS[word], here))
            before.append(None)
            if word in ("begin", "fork"):
                here = None
        elif word in _CLOSERS:
            around.clear()
            while blocks and any(word in closers for closers, _opener in blocks):
                closers, opener = blocks.pop()
                before.pop()
                opener.end = row
                before[-1] = opener
                if word in closers:
                    break
            here = None
        elif word in (";", "generate") or word.startswith("end"):
            before[-1] = here
            here = None
    for _closers, opener in blocks:
        opener.end = row
    return out


def _cut_rows(
    text: str, line_map: Sequence[LineOrigin], spans: Iterable[tuple[int, int]]
) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """The rows of the statements that some compile reads otherwise, and of those that have
    another macro there."""
    lines = text.split("\n")
    statements = _statements(read_tokens(text, line_map), line_map)
    cut = {id(statement) for statement in statements if statement.partial}
    for first, last in spans:
        # A directive has a row for itself, but for one in the middle of a line.
        inline = any(row < len(lines) and lines[row].strip() for row in (first, last))
        cut.update(
            id(statement)
            for statement in statements
            if statement.is_open_at(first)
            or statement.is_open_at(last)
            or (inline and statement.first <= last and statement.last >= first)
        )
    for statement in statements:  # what it comes after stands before it
        if statement.after is not None:
            statement.varied |= statement.after.varied
            if id(statement.after) in cut:
                cut.add(id(statement))
    return (
        [(s.first, max(s.rows_end, s.end)) for s in statements if id(s) in cut],
        [(s.first, max(s.rows_end, s.end if s.loops else 0)) for s in statements if s.varied],
    )


def mark(
    nodes: Iterable[Node],
    text: str,
    line_map: Sequence[LineOrigin],
    spans: Sequence[tuple[int, int]] = (),
) -> None:
    """Mark those of *nodes*, the parse of *text*, that are of a statement of which some
    compile reads another part. *spans* are the rows of each `` `ifdef `` and its
    `` `endif `` between which *text* has one branch only."""
    if not spans and not any(origin.branches or origin.varied for origin in line_map):
        return
    lines: dict[str, dict[int, bool | str]] = defaultdict(dict)
    cut, varied = _cut_rows(text, line_map, spans)
    values: list[tuple[list[tuple[int, int]], bool | str]] = [(varied, "macro"), (cut, True)]
    for rows, value in values:
        for first, last in rows:
            for origin in line_map[first : last + 1]:
                lines[origin.file][origin.line] = value
    for node in nodes:
        held = lines.get(node.file)
        if held and node.kind in _MARKED:
            first, last = node.line_span
            found = {held[line] for line in range(first, last + 1) if line in held}
            if found:
                node.attrs["cut"] = True if True in found else "macro"
