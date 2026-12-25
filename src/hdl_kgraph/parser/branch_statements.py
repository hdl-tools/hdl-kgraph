"""`` `ifdef `` branches inside a statement, written as statements of their own (#737).

Without defines the text of a file holds the code of every branch. The grammar takes
that where a branch holds whole statements, items or connections, but not in::

    always_ff @(posedge cb) q <=
    `ifdef X
      a
    `else
      d
    `endif
      ;

:func:`split_statements` writes such a statement once per choice of branches, each with
the code that the compiles of that choice read, and says of each line in which branch it
now is. The commas between connections come later (``sv_normalize.separate_branches``).
Every token keeps its source line and column. So the parser reads what it reads where the
branches hold whole statements.

The smallest piece is written again that is a statement in each compile:

* a connection of an instance, or a parameter override: ``.c(`` ... ``)``;
* a statement between ``begin`` and ``end``, or an item of a ``case``, with all that
  hangs on it (``if (en)``, the ``else``);
* the only statement of a process, which gets a ``begin`` and an ``end`` for that;
* a whole process (branches in its event), an ``assign``, a net declaration with a value;
* an instance with branches in front of its ports: its module, parameters, name, range.

A header (of a module, a port list, a subroutine) is not written twice, and neither is a
statement whose text with all branches parses, one with more than :data:`MAX_CHOICES`
choices, or one that is no statement in some choice. Then the text stays as it is, and
:mod:`.fallback` drops the skipped branches.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from typing import Literal, NamedTuple

from hdl_kgraph.parser.positional import is_skipped
from hdl_kgraph.parser.preprocessor import STANDARD_DIRECTIVES, BranchTest, LineOrigin
from hdl_kgraph.parser.sv_normalize import TOKEN_RE, lists_connections

#: How often one statement is written, at most.
MAX_CHOICES = 8

#: What a piece of the text is in: a design unit or the file, a process or subroutine,
#: the only statement of a process, the items of a `case` in either, or the connections
#: of an instance.
Kind = Literal["item", "statement", "only", "case item", "case statement", "connection"]
#: Whether a text parses as one of a :data:`Kind`.
Parses = Callable[[str, Kind], bool]

_CASES = frozenset({"case", "casez", "casex", "randcase"})
_LOOPS = frozenset({"for", "foreach", "while", "repeat", "wait"})
_PROCESSES = frozenset({"always", "always_comb", "always_ff", "always_latch", "initial", "final"})
_ASSERTIONS = frozenset({"assert", "assume", "cover"})
_FORKS = frozenset({"join", "join_any", "join_none"})
#: Design units whose items are read, and subroutines.
_UNITS = {
    "module": "endmodule",
    "macromodule": "endmodule",
    "interface": "endinterface",
    "program": "endprogram",
    "package": "endpackage",
}
_SUBROUTINES = {"function": "endfunction", "task": "endtask"}
#: What is passed over up to its end.
_OPAQUE = {
    "class": "endclass",
    "checker": "endchecker",
    "primitive": "endprimitive",
    "config": "endconfig",
    "covergroup": "endgroup",
    "property": "endproperty",
    "sequence": "endsequence",
    "clocking": "endclocking",
    "specify": "endspecify",
    "randsequence": "endsequence",
}
#: The first word of an item that is written again as a whole, besides a process:
#: an `assign`, and with a value the declaration of a net or variable.
_NETS = frozenset(
    {"wire", "tri", "wand", "wor", "triand", "trior", "uwire", "logic", "reg", "bit", "var"}
)
_OPENING = {"(": ")", "[": "]", "{": "}"}
#: What no statement starts with.
_CLOSING = frozenset(
    {
        *_OPENING.values(),
        *_UNITS.values(),
        *_SUBROUTINES.values(),
        *_OPAQUE.values(),
        *_FORKS,
        "else",
        "end",
        "endcase",
        "endgenerate",
    }
)
_WORD_RE = re.compile(r"\w+")
_NAME_RE = re.compile(r"[A-Za-z_][\w$]*")


class Token(NamedTuple):
    """One token of the text, with the `ifdef branches it is in."""

    text: str
    row: int
    column: int
    branches: tuple[BranchTest, ...]
    silent: bool  # an attribute, which is no part of the statement
    dead: bool = False  # no compile reads it: in the `else of an `ifdef X inside of X


class _Split(Exception):
    """What comes next depends on *test*, which is not decided."""

    def __init__(self, test: BranchTest) -> None:
        self.test = test


class _TooMany(Exception):
    """A statement has more than :data:`MAX_CHOICES` choices."""


class _Unreadable(Exception):
    """The text is no list of statements as this module reads them."""


class _Inner(NamedTuple):
    """The statements between ``begin`` and ``end`` and the like."""

    start: int
    kind: Kind
    ends: frozenset[str]


@dataclass
class _Choice:
    """A statement as the compiles read it that a choice of branches stands for."""

    known: tuple[BranchTest, ...]
    end: int = 0  # the token behind it
    own: set[int] = field(default_factory=set)  # its tokens without those of *inner*
    cases: set[int] = field(default_factory=set)  # where a `case` ends
    heads: set[int] = field(default_factory=set)  # behind them is the "only" statement
    inner: list[_Inner] = field(default_factory=list)
    spans: dict[int, int] = field(default_factory=dict)  # from where to where these are
    pieces: list[_Piece] = field(default_factory=list)  # to write again in *inner*


@dataclass
class _Piece:
    """The tokens from *start* to before *end*, to be written once per choice."""

    start: int
    end: int
    kind: Kind
    choices: list[_Choice]
    known: tuple[BranchTest, ...]  # around it


class Split(NamedTuple):
    """The result of :func:`split_statements`."""

    text: str
    line_map: list[LineOrigin]
    rows: list[int]  # per line, that of the text it was made from


def split_statements(text: str, line_map: Sequence[LineOrigin], parses: Parses) -> Split | None:
    """*text* with each statement that has `` `ifdef `` branches in it, and does not parse
    for that, written once per choice; None if there is none.

    Code that no compile reads, as its branch excludes one around it, is left out, but for
    whole statements beside others, which stay like those of any branch."""
    lines = text.split("\n")
    tokens = list(read_tokens(text, line_map))
    if not any(token.branches for token in tokens):
        return None
    reader = _Reader(tokens, parses)
    try:
        pieces = reader.whole()
    except (_Unreadable, _Split, RecursionError):
        return None
    for at in reader.gone:
        token = tokens[at]
        line, end = lines[token.row], token.column + len(token.text)
        lines[token.row] = line[: token.column] + " " * len(token.text) + line[end:]
    return _write(lines, line_map, tokens, pieces) if pieces or reader.gone else None


def read_tokens(text: str, line_map: Sequence[LineOrigin]) -> Iterator[Token]:
    """The tokens of *text*, less blanks and the lines of directives."""
    row, line_start, passed = 0, 0, -1
    for match in TOKEN_RE.finditer(text):
        column, here = match.start() - line_start, row
        breaks = match[0].count("\n")
        if breaks:
            row += breaks
            line_start = match.start() + match[0].rindex("\n") + 1
        if match["blank"] or here == passed or here >= len(line_map):
            continue
        if match[0] == "`" and _directive(text, match.end()) in STANDARD_DIRECTIVES:
            passed = here  # `timescale and the like take their line
            continue
        origin = line_map[here]
        for offset, part in enumerate(match[0].split("\n")):
            if part.strip():
                start = column if not offset else len(part) - len(part.lstrip())
                branches = origin.branches_at(column)
                yield Token(
                    part.strip(),
                    here + offset,
                    start,
                    branches,
                    bool(match["attribute"]),
                    _contradict(branches),
                )


def _contradict(branches: Sequence[BranchTest]) -> bool:
    """Whether no compile reads the code of *branches*."""
    held: dict[str, bool] = {}
    return any(
        test.holds
        != (held.setdefault(test.condition, test.holds) if test.condition else test.default)
        for test in branches
    )


def _directive(text: str, at: int) -> str:
    match = _WORD_RE.match(text, at)
    return match[0] if match else ""


def _reads(known: Sequence[BranchTest], token: Token) -> bool | BranchTest:
    """Whether a compile of which *known* is known reads *token*, or what decides it."""
    for test in token.branches:
        if not test.condition:
            continue
        held = next((t.holds for t in known if t.condition == test.condition), None)
        if held is None:
            return test
        if held != test.holds:
            return False
    return True


def _inside(
    known: tuple[BranchTest, ...], branches: tuple[BranchTest, ...], depth: int
) -> tuple[BranchTest, ...]:
    """What is known in the first *depth* of *branches*, inside code of which *known* is."""
    if not depth or branches[: len(known)] == known:
        return branches[:depth] if depth else known
    held = {test.condition for test in known} | {""}
    return (*known, *(test for test in branches[:depth] if test.condition not in held))


def _is_instance(words: Sequence[str]) -> bool:
    """Whether *words* have the form of an instance: ``cell u (..);``,
    ``cell #(..) u [1:0] (..);``. Whether they parse is not looked at."""

    def behind(at: int) -> int:
        """The place behind the bracket that opens at *at*."""
        depth = 0
        for place in range(at, len(words)):
            depth += (words[place] in _OPENING) - (words[place] in _OPENING.values())
            if not depth:
                return place + 1
        return len(words)

    if words[-1] != ";" or not _NAME_RE.fullmatch(words[0]):
        return False
    at = behind(2) if words[1] == "#" else 1
    if at >= len(words) or not _NAME_RE.fullmatch(words[at]):
        return False
    at += 1
    while at < len(words) and words[at] == "[":
        at = behind(at)
    return at < len(words) and words[at] == "("


class _Reader:
    """Reads the statements of the text, as the compiles do of which *known* is known."""

    def __init__(self, tokens: Sequence[Token], parses: Parses) -> None:
        self.tokens = tokens
        self.parses = parses
        self.now = _Choice(())
        self.gone: set[int] = set()  # dead tokens between statements to leave out
        self.steps = 100 * len(tokens) + 10_000  # nested choices take their product

    def whole(self) -> list[_Piece]:
        self.now = _Choice(())
        self.inside(_Inner(0, "item", frozenset()))
        return self.now.pieces

    # -- tokens ------------------------------------------------------------------

    def ahead(self, at: int) -> tuple[int, bool | BranchTest]:
        """The next token that a compile may read, and whether it does."""
        while at < len(self.tokens):
            self.steps -= 1
            if self.steps < 0:
                raise _Unreadable
            if not self.tokens[at].silent and not self.tokens[at].dead:
                reads = _reads(self.now.known, self.tokens[at])
                if reads is not False:
                    return at, reads
            at += 1
        return at, True

    def next(self, at: int) -> int:
        """The next token; it has to be decided."""
        at, reads = self.ahead(at)
        if at == len(self.tokens):
            raise _Unreadable
        if isinstance(reads, BranchTest):
            raise _Split(reads)
        return at

    def word(self, at: int) -> str:
        """The next token as text; empty if that is not decided."""
        at, reads = self.ahead(at)
        return self.tokens[at].text if at < len(self.tokens) and reads is True else ""

    def take(self, at: int, *expected: str) -> int:
        """The place behind the next token, one of *expected*."""
        at = self.next(at)
        if expected and self.tokens[at].text not in expected:
            raise _Unreadable
        self.now.own.add(at)
        return at + 1

    def take_brackets(self, at: int) -> int:
        """The place behind the next token and, if it opens a bracket, all of that."""
        stack: list[str] = []
        while True:
            at = self.next(at)
            text = self.tokens[at].text
            at = self.take(at)
            if text in _OPENING:
                stack.append(_OPENING[text])
            elif text in _OPENING.values() and (not stack or stack.pop() != text):
                raise _Unreadable
            if not stack:
                return at

    def take_up_to(self, at: int, end: str) -> int:
        """The place behind the next *end* outside of any bracket."""
        while True:
            at = self.next(at)
            if self.tokens[at].text == end:
                return self.take(at)
            at = self.take_brackets(at)

    # -- lists -------------------------------------------------------------------

    def inside(self, inner: _Inner) -> int:
        """Read the statements of *inner*; the place of what ends them."""
        self.now.inner.append(inner)
        at = inner.start
        while True:
            behind = at
            at, reads = self.ahead(at)
            self.pass_dead(behind, at, inner.kind)
            if at == len(self.tokens):
                if inner.ends or inner.kind == "only":
                    raise _Unreadable
                return at
            text = self.tokens[at].text
            if inner.kind == "only":
                self.now.spans[inner.start] = at = self.element(at, reads, "only")
                return at
            if text in inner.ends:
                at = self.next(at)
                self.now.spans[inner.start] = at
                return at
            if inner.kind == "connection" and text == ",":
                at += 1
                continue
            at = self.element(at, reads, inner.kind)

    def pass_dead(self, start: int, end: int, kind: Kind) -> None:
        """Note the dead tokens in front of a statement if they are none themselves, or
        connections."""
        dead = {at for at in range(start, end) if self.tokens[at].dead}
        if dead and (
            kind in ("only", "connection") or not self.parses(self.outline(dead, ()), kind)
        ):
            self.gone |= dead

    def element(self, at: int, reads: bool | BranchTest, kind: Kind) -> int:
        """The place behind the statement at *at*. If branches are in it, it is noted
        to be written again."""
        outer = self.now
        first = self.tokens[at].branches
        depths = [0]
        if isinstance(reads, BranchTest) and kind != "only":
            # The branch itself holds the statement, or else what is around it does.
            held = {test.condition for test in outer.known} | {""}
            inside = [n + 1 for n, test in enumerate(first) if test.condition not in held]
            depths = [*reversed(inside), 0]
        for depth in depths:
            known = _inside(outer.known, first, depth)
            try:
                choices, whole = self.choices(at, known, kind), True
            except _TooMany:
                choices, whole = [self.selected(at, known, kind)], False
            end = max(choice.end for choice in choices)
            within = [token for token in self.tokens[at:end] if not token.dead]
            if all(token.branches[:depth] == first[:depth] for token in within):
                break
        self.now = outer
        if end <= at:
            raise _Unreadable
        unread = self.unread(at, end, choices) if whole else set()
        if len(choices) == 1 and not unread:
            outer.pieces += choices[0].pieces
        elif self.readable(choices, unread, kind) or not self.divisible(choices, kind):
            # What is inside does not depend on the branches, or is not read.
            if all(choice.inner == choices[0].inner for choice in choices):
                self.now = _Choice(known)
                try:
                    for inner in choices[0].inner:
                        self.inside(inner)
                    outer.pieces += self.now.pieces
                except _Split:  # what ends the list is in a branch
                    pass
                self.now = outer
        else:
            outer.pieces.append(_Piece(at, end, kind, choices, outer.known))
        return end

    def selected(self, at: int, known: tuple[BranchTest, ...], kind: Kind) -> _Choice:
        """What a compile without defines reads at *at*, with nothing to write again."""
        while True:
            self.now = _Choice(known)
            try:
                return _Choice(known, self.read(at, kind))
            except _Split as split:
                known = (*known, split.test._replace(holds=split.test.default))

    def choices(self, at: int, known: tuple[BranchTest, ...], kind: Kind) -> list[_Choice]:
        """What stands at *at*, for each choice of the branches in it. All end at the
        same place, so one may have more than one statement."""
        found: list[_Choice] = []
        pending = [known]
        least = 0
        while pending:
            choice = self.now = _Choice(pending.pop())
            try:
                choice.end = self.read(at, kind)
                while choice.end < least and self.ahead(choice.end)[0] < least:
                    choice.end = self.read(choice.end, kind)
            except _Split as split:
                test = split.test
                pending += [
                    (*choice.known, test._replace(holds=not test.holds)),
                    (*choice.known, test),
                ]
                if len(pending) + len(found) > MAX_CHOICES:
                    raise _TooMany from None
                continue
            if choice.end > least and found:
                found, pending = [], [known]  # the others go on up to there
            else:
                found.append(choice)
            least = max(least, choice.end)
        return found

    # -- statements --------------------------------------------------------------

    def read(self, at: int, kind: Kind) -> int:
        """The place behind one element of a list of *kind*."""
        at = self.next(at)
        if kind == "connection":
            if self.tokens[at].text == ",":
                at = self.take(at)
            return self.connection(at)
        if kind == "case item" or kind == "case statement":
            return self.case_item(at, "item" if kind == "case item" else "statement")
        return self.item(at) if kind == "item" else self.statement(at)

    def body(self, at: int, kind: Kind) -> int:
        return self.item(at) if kind == "item" else self.statement(at)

    def connection(self, at: int) -> int:
        while True:
            ahead, _reads = self.ahead(at)
            if ahead == len(self.tokens):
                raise _Unreadable
            if self.tokens[ahead].text == ",":
                return at
            if self.tokens[self.next(at)].text == ")":
                return at
            at = self.take_brackets(at)

    def case_item(self, at: int, kind: Kind) -> int:
        if self.word(at) == "default":
            at = self.take(at)
            if self.word(at) == ":":
                at = self.take(at)
        else:
            at = self.take_up_to(at, ":")
        return self.body(at, kind)

    def common(self, at: int, kind: Kind) -> int | None:
        """The place behind what items and statements have in common; None: it is
        something else."""
        text = self.tokens[self.next(at)].text
        if text == "begin":
            at = self.name(self.take(at))
            return self.closed(at, kind, frozenset({"end"}))
        if text == "if":
            while True:
                at = self.body(self.take_brackets(self.take(at, "if")), kind)
                if not self.has_else(at):
                    return at
                at = self.take(at, "else")
                if self.tokens[self.next(at)].text != "if":
                    return self.body(at, kind)
        if text in _CASES:
            at = self.take(at)
            if text != "randcase":
                at = self.take_brackets(at)
            if self.word(at) in ("inside", "matches"):
                at = self.take(at)
            within: Kind = "case item" if kind == "item" else "case statement"
            at = self.closed(at, within, frozenset({"endcase"}))
            self.now.cases.add(at - 1)
            return at
        if text == "for":
            return self.body(self.take_brackets(self.take(at)), kind)
        if text in _OPAQUE:
            return self.passed(at, _OPAQUE[text])
        if text in _CLOSING:
            raise _Unreadable
        return None

    def has_else(self, at: int) -> bool:
        ahead, reads = self.ahead(at)
        if ahead == len(self.tokens) or self.tokens[ahead].text != "else":
            return False
        if isinstance(reads, BranchTest):
            raise _Split(reads)
        return True

    def name(self, at: int) -> int:
        """The place behind ``: name``, if there is one."""
        return self.take(self.take(at)) if self.word(at) == ":" else at

    def closed(self, at: int, kind: Kind, ends: frozenset[str]) -> int:
        """The place behind a list and what ends it."""
        return self.name(self.take(self.inside(_Inner(at, kind, ends))))

    def passed(self, at: int, end: str) -> int:
        """The place behind the next *end*, whatever branches are before it."""
        while True:
            at, _reads = self.ahead(at)
            if at == len(self.tokens):
                raise _Unreadable
            if self.tokens[at].text == end:
                return self.name(self.take(at))
            at += 1

    def header(self, at: int) -> int:
        """The place behind the header of a design unit or subroutine."""
        depth = 0
        while True:
            at, _reads = self.ahead(at)
            if at == len(self.tokens):
                raise _Unreadable
            text = self.tokens[at].text
            depth += (text in _OPENING) - (text in _OPENING.values())
            at += 1
            if text == ";" and depth <= 0:
                return at

    def item(self, at: int) -> int:
        """The place behind an item of a design unit."""
        at = self.next(at)
        found = self.common(at, "item")
        if found is not None:
            return found
        text = self.tokens[at].text
        if text in ("default", "global") and self.word(at + 1) == "clocking":
            at = self.take(at)
            while self.word(at) != ";" and self.word(at) not in ("@", ""):
                at = self.take(at)
            return self.take(at) if self.word(at) == ";" else self.passed(at, "endclocking")
        if text in _PROCESSES:
            return self.process(self.take(at))
        if text == "generate":
            return self.closed(self.take(at), "item", frozenset({"endgenerate"}))
        if text == "interface" and self.word(at + 1) == "class":
            return self.passed(at, "endclass")
        if text in _UNITS:
            return self.closed(self.header(at), "item", frozenset({_UNITS[text]}))
        if text in _SUBROUTINES:
            return self.closed(self.header(at), "statement", frozenset({_SUBROUTINES[text]}))
        begun: list[str] = []
        while True:
            at = self.next(at)
            text = self.tokens[at].text
            begun.append(text)
            if text == ";":
                return self.take(at)
            if text == "(" and lists_connections(begun):
                at = self.take(self.inside(_Inner(self.take(at), "connection", frozenset(")"))))
            else:
                at = self.take_brackets(at)

    def process(self, at: int) -> int:
        """The place behind a process, from behind its first word."""
        if self.word(at) == "@":
            at = self.take_brackets(self.take(at))
            while self.word(at) == ".":
                at = self.take(self.take(at))
        if self.word(at) in ("begin", "@", "#"):
            return self.statement(at)
        self.now.heads.add(at - 1)
        return self.inside(_Inner(at, "only", frozenset()))

    def statement(self, at: int) -> int:
        """The place behind a statement of a process or subroutine."""
        at = self.next(at)
        found = self.common(at, "statement")
        if found is not None:
            return found
        text = self.tokens[at].text
        if text == "fork":
            return self.closed(self.name(self.take(at)), "statement", _FORKS)
        if text in ("forever", "unique", "unique0", "priority"):
            return self.statement(self.take(at))
        if text in _LOOPS and self.word(at + 1) == "(":
            return self.statement(self.take_brackets(self.take(at)))
        if text == "do":
            at = self.take(self.statement(self.take(at)), "while")
            return self.take(self.take_brackets(at), ";")
        if text in _ASSERTIONS and self.word(at + 1) in ("(", "#", "final"):
            at = self.take(at)
            while self.word(at) != "(":
                at = self.take(at)
            at = self.take_brackets(at)
            if not self.has_else(at):
                at = self.statement(at)
            return self.statement(self.take(at)) if self.has_else(at) else at
        if text in ("@", "#"):
            while self.word(at) in ("@", "#"):
                at = self.take(at)
            at = self.take_brackets(at)
            while self.word(at) == ".":
                at = self.take(self.take(at))
            return self.statement(at)
        if self.word(at + 1) == ":" and text not in _OPENING:
            return self.statement(self.take(self.take(at)))
        return self.take_up_to(at, ";")

    # -- what to write again -------------------------------------------------------

    def unread(self, at: int, end: int, choices: Sequence[_Choice]) -> set[int]:
        """The tokens of the statement that no compile reads: those of an `ifdef X inside
        the `else of another one."""
        found: set[int] = set()
        while at < end:
            inner = max(choice.spans.get(at, 0) for choice in choices)
            if inner > at:
                at = inner
                continue
            token = self.tokens[at]
            if token.dead or (
                not token.silent and all(_reads(c.known, token) is False for c in choices)
            ):
                found.add(at)
            at += 1
        return found

    def readable(self, choices: Sequence[_Choice], unread: set[int], kind: Kind) -> bool:
        """Whether the statement parses with all the code in it."""
        own = unread.union(*(choice.own for choice in choices))
        return self.parses(self.outline(own, choices), kind)

    def divisible(self, choices: Sequence[_Choice], kind: Kind) -> bool:
        """Whether each of the *choices* parses, and is of a kind to be written again."""
        if kind == "case item":
            return False  # it holds instances and the like
        if kind == "item":
            for choice in choices:
                first, *others = (self.tokens[at].text for at in sorted(choice.own))
                if first in _NETS:
                    if "=" not in others:
                        return False
                elif (
                    first != "assign"
                    and first not in _PROCESSES
                    and not _is_instance([first, *others])
                ):
                    return False
        return all(self.parses(self.outline(choice.own, [choice]), kind) for choice in choices)

    def outline(self, own: set[int], choices: Sequence[_Choice]) -> str:
        """The text of the tokens *own*, without what stands in lists of statements."""
        cases = set().union(*(choice.cases for choice in choices))
        heads = set().union(*(choice.heads for choice in choices))
        words: list[str] = []
        behind = (-1, 0)
        for at in sorted(own):
            token = self.tokens[at]
            if at in cases:
                words.append(" default: ;")
            words.append(token.text if (token.row, token.column) == behind else f" {token.text}")
            behind = (token.row, token.column + len(token.text))
            if at in heads:
                words.append(" ;")
        return "".join(words)


# -- the new text ------------------------------------------------------------------


def _write(
    lines: Sequence[str],
    line_map: Sequence[LineOrigin],
    tokens: Sequence[Token],
    pieces: Sequence[_Piece],
) -> Split:
    split = Split("", [], [])
    out: list[str] = []

    def emit(text: str, row: int, branches: tuple[BranchTest, ...] | None = None) -> None:
        origin = line_map[row]
        if branches is not None:
            columns = origin.columns
            if columns is not None:
                spans = [span._replace(branches=branches) for span in columns.spans]
                columns = columns._replace(spans=spans)
            origin = replace(
                origin, ambiguous=is_skipped(branches), columns=columns, branches=branches
            )
        out.append(text)
        split.line_map.append(origin)
        split.rows.append(row)

    row, column = 0, 0  # up to where the text is written
    for piece in sorted(pieces, key=lambda p: p.start):
        first, last = tokens[piece.start], tokens[piece.end - 1]
        while row < first.row:
            emit(" " * column + lines[row][column:], row)
            row, column = row + 1, 0
        emit(" " * column + lines[row][column : first.column], row)
        for text, at, branches in _runs(tokens, piece):
            emit(text, at, branches)
        row, column = last.row, last.column + len(last.text)
    for at in range(row, len(lines)):
        emit(" " * column + lines[at][column:], min(at, len(line_map) - 1))
        column = 0
    return split._replace(text="\n".join(out))


def _runs(
    tokens: Sequence[Token], piece: _Piece
) -> Iterator[tuple[str, int, tuple[BranchTest, ...]]]:
    """The lines of *piece*: the text, the row it comes from, and its branches. What
    stands on one row in one branch is one line."""
    text, row = "", -1
    here: tuple[BranchTest, ...] = ()
    for token, branches in _chosen(tokens, piece):
        if (token.row, branches) != (row, here) or len(text) > token.column:
            if text:
                yield text, row, here
            text, row, here = "", token.row, branches
        text = text.ljust(token.column) + token.text
    if text:
        yield text, row, here


def _chosen(
    tokens: Sequence[Token], piece: _Piece
) -> Iterator[tuple[Token, tuple[BranchTest, ...]]]:
    """The tokens of *piece*, choice by choice, each with its branches."""
    if piece.kind == "only":
        yield Token("begin", tokens[piece.start].row, 0, (), False), piece.known
    for choice in piece.choices:
        inner = {p.start: p for p in choice.pieces}
        held = {test.condition for test in choice.known}
        at = piece.start
        while at < piece.end:
            if at in inner:
                yield from _chosen(tokens, inner[at])
                at = inner[at].end
                continue
            token = tokens[at]
            if not token.dead and _reads(choice.known, token) is not False:
                rest = (t for t in token.branches if t.condition and t.condition not in held)
                yield token, (*choice.known, *rest)
            at += 1
    if piece.kind == "only":
        yield Token("end", tokens[piece.end - 1].row, 0, (), False), piece.known
