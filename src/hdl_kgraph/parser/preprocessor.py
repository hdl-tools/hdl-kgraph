"""Lightweight SystemVerilog preprocessor (M2).

tree-sitter cannot expand macros, so heavily ``ifdef``'d code parses to
garbage and macro-defined module bodies are invisible without expansion
(ROADMAP.md risk #3). This module expands one compilation unit at a time,
in compile order, sharing one :class:`MacroTable` across files the way
simulators carry ``+define+`` and earlier-file defines forward.

* ``\\`define`` (with arguments and per-argument defaults), ``\\`undef``,
  ``\\`undefineall`` (every macro but those of the command line, #538),
  ``\\`ifdef``/``\\`ifndef``/``\\`elsif``/``\\`else``/``\\`endif`` branch
  selection, and ``\\`include`` resolution (including-file directory first,
  then incdirs in order). Included text is spliced into the output so
  header-defined macros are visible. A directive may share a line with
  code or other directives: such a line is read as segments in order (#422,
  #432). So are the directives in a macro's text: a use whose expansion holds
  one is read as if the text stood in place of the use (#433).
* A condition is a macro name or IEEE 1800-2023's parenthesised expression
  over them (:func:`_read_condition`, #453), which may span lines. One that
  cannot be read counts as false and warns; its text never becomes code.
* One comment state runs through each file (:func:`_scan_lines`), in skipped
  branches too: nothing inside a ``/* */`` comment is a directive or a macro
  use, whichever line opened it (#434). A comment does not cross the end of
  its file: one left open there warns, and an includer's text goes on as code.
* Every output line carries a :class:`LineOrigin` mapping it back to the
  original file and line — node spans stay accurate after substitution.
  Directive and suppressed lines become empty output lines, and multi-line
  macro expansions map every produced line to the invocation line.
* **Both-branches mode** (used when no define set is configured): every
  branch of a conditional on an *undefined* name is emitted; the branch
  normal evaluation would select keeps full confidence while the alternative
  branches are stamped ``ambiguous`` (consumers emit them at
  ``CONFIDENCE_AMBIGUOUS``). For an expression, "undefined" means that its
  value depends on a name that is (:func:`_evaluate`). The asymmetry keeps
  ``\\`ifndef`` include guards and default-``\\`define`` fallbacks at full
  confidence.
* :class:`PreprocEmitter` converts the recorded events into MACRO /
  INCLUDE_FILE / FILE nodes and DEFINES_MACRO / USES_MACRO / INCLUDES edges,
  deduplicated across compilation units that share headers.

Out of scope (best effort, documented): ``\\`"`` stringification and
``\\`\\`` token pasting are textually stripped during substitution; macro
invocations must close their argument list on the invocation line.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
from collections.abc import Container, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, NamedTuple

from hdl_kgraph.ids import decl_node_id, file_node_id, stub_node_id
from hdl_kgraph.parser.base import FileIR, within_root
from hdl_kgraph.parser.macro_texts import LOST, NEVER, MacroTexts, Text
from hdl_kgraph.schema import (
    CONFIDENCE_AMBIGUOUS,
    CONFIDENCE_RESOLVED,
    Edge,
    EdgeKind,
    Node,
    NodeKind,
)

#: Directives that are part of the language proper: passed through to the
#: parser untouched and never treated as macro uses.
STANDARD_DIRECTIVES = frozenset(
    {
        "timescale",
        "default_nettype",
        "resetall",
        "celldefine",
        "endcelldefine",
        "pragma",
        "line",
        "unconnected_drive",
        "nounconnected_drive",
        "begin_keywords",
        "end_keywords",
    }
)

_CONDITIONAL_DIRECTIVES = frozenset({"ifdef", "ifndef", "elsif", "else", "endif"})
#: The conditional directives that take a condition.
_TESTING_DIRECTIVES = frozenset({"ifdef", "ifndef", "elsif"})
_PREPROC_DIRECTIVES = _CONDITIONAL_DIRECTIVES | {"define", "undef", "undefineall", "include"}

_DIRECTIVE_RE = re.compile(r"^\s*`(\w+)")
_NAME_RE = re.compile(r"\w+")
#: The macro name after an `ifdef / `ifndef / `elsif / `undef (#422).
_ARG_NAME_RE = re.compile(r"[ \t]*(\w+)")
#: One token of a conditional's expression (#453): a blank (also a comment, or
#: a backslash at the end of a line), a macro name, an operator or parenthesis,
#: what cannot stand in one and so ends it, or anything else.
_EXPR_TOKEN_RE = re.compile(
    r"(?P<blank>\s+|/\*.*?(?:\*/|\Z)|//[^\n]*|\\[ \t]*\n)"
    r"|(?P<name>[A-Za-z_]\w*)|(?P<op>&&|\|\||<->|->|[!()])"
    r"|(?P<end>;|`(?:" + "|".join(sorted(_PREPROC_DIRECTIVES)) + r")\b)"
    r'|"(?:[^"\\\n]|\\.)*"?|\\\S+|`?\w+|.',
    re.DOTALL,
)
#: The rest of a line, up to a ``//`` comment or a preprocessor directive.
_EXPR_REST_RE = re.compile(
    r'(?:/\*.*?(?:\*/|\Z)|"(?:[^"\\\n]|\\.)*"?|(?!//|`(?:'
    + "|".join(sorted(_PREPROC_DIRECTIVES))
    + r")\b)[^\n])*",
    re.DOTALL,
)
#: How tight each operator binds (IEEE 1800-2023 Table 11-2); ``->`` and
#: ``<->`` associate to the right, ``&&`` and ``||`` to the left.
_EXPR_PRECEDENCE = {"(": 0, "->": 1, "<->": 1, "||": 2, "&&": 3, "!": 4}
#: The path after an `include: "file", <file> or a `MACRO (#422); see
#: :func:`_include_token` for the macro's arguments.
_INCLUDE_TOKEN_RE = re.compile(r'[ \t]*(?:(?P<macro_quote>`)?"[^"]*"|<[^>]*>|(?P<macro>`\w+))')
#: Lexical tokens that matter when looking for directives inside a line: a
#: string literal or an escaped identifier (skipped), a comment opener, or a
#: backtick word (#422). An escaped identifier stops at a quote or a backtick,
#: except that a directive word in it is part of the name (#432).
_LINE_TOKEN_RE = re.compile(
    r'"(?:[^"\\]|\\.)*(?P<close>"?)|//|/\*'
    r"|(?<!`)\\(?:[^\s`\"]|`(?:" + "|".join(sorted(_PREPROC_DIRECTIVES)) + r")\b)+"
    r"|`(?P<word>\w+)"
)
#: The rest of a string literal continued from the line before (#434).
_STRING_REST_RE = re.compile(r'(?:[^"\\]|\\.)*(?P<close>"?)')
#: The quote of a macro text in which arguments and macros are substituted
#: (IEEE 1800 22.5.1). :func:`_substitute` leaves it, so that it can be told
#: from one of a string literal; :meth:`Preprocessor._expand` makes it plain.
_MACRO_QUOTE = '`"'
#: A string literal, and what may hold a quote that opens none (#485): a string
#: in macro quotes, a comment, an escaped identifier.
_LITERAL_RE = re.compile(
    r'`"(?:(?!`").)*(?:`")?|/\*.*?(?:\*/|\Z)|//[^\n]*|(?<!`)\\[^\s`"]+'
    r'|(?P<string>"(?:[^"\\]|\\.)*(?P<close>"?))',
    re.DOTALL,
)
#: Whitespace and ``/* */`` comments, as between a directive and its argument
#: (#434); an unterminated comment runs to the end.
_BLANK_RE = re.compile(r"(?:\s|/\*.*?(?:\*/|\Z))*", re.DOTALL)
#: What a line starts or ends inside of (:class:`_Scan`): nothing, a
#: ``/* */`` comment, or a string literal continued with a backslash.
_CODE, _COMMENT, _STRING = "", "/*", '"'
_MACRO_USE_RE = re.compile(r"`(\w+)")
#: A string literal (skipped), a plain word, or a macro use that stays in the
#: text (which is no keyword), for :func:`_unit_words` (#408).
_WORD_TOKEN_RE = re.compile(r'"(?:[^"\\]|\\.)*"?|\\\S+|`?[A-Za-z_]\w*')
#: Design-unit (and class) keywords: each opener -> its closer (#408).
_UNIT_OPENERS = {
    "module": "endmodule",
    "macromodule": "endmodule",
    "interface": "endinterface",
    "package": "endpackage",
    "program": "endprogram",
    "checker": "endchecker",
    "primitive": "endprimitive",
    "class": "endclass",
    "config": "endconfig",
}
_UNIT_CLOSERS = {closer: opener for opener, closer in reversed(_UNIT_OPENERS.items())}
#: Matches in every text that holds one of them (each closer ends in an opener).
_UNIT_HINT_RE = re.compile(rf"(?:{'|'.join(_UNIT_OPENERS)})\b")
_INCLUDE_ARG_RE = re.compile(r'"([^"]+)"|<([^>]+)>')

DEFAULT_MAX_INCLUDE_DEPTH = 64
DEFAULT_MAX_EXPANSION_DEPTH = 64


class BranchTest(NamedTuple):
    """A condition a branch of an `` `ifdef `` chain depends on (#488)."""

    condition: str  # as written, a name or an expression; "" once decided
    holds: bool  # what it must be for a compile to read the branch
    default: bool  # what it is with the macros defined where it is tested


def same_compile(here: Sequence[BranchTest], other: Sequence[BranchTest]) -> bool:
    """Whether the compile that reads the branch *here*, and defines no more
    than that takes, reads the branch *other* too (#488). Conditions are the
    same if they are written the same."""
    assumed = {test.condition: test.holds for test in here if test.condition}
    return all(assumed.get(test.condition, test.default) == test.holds for test in other)


class ColumnSpan(NamedTuple):
    """Where a run of expanded text comes from (#435); it ends where the next
    one starts. All columns are 0-based and count characters."""

    at: int  # where the run starts in the expanded text
    column: int  # the source column of its first character
    fixed: bool  # a macro's text: all of it stands at the use's column
    # What the `ifdef branches the run is in depend on, if the line has code of
    # several; None: LineOrigin.branches (#488).
    branches: tuple[BranchTest, ...] | None = None


class ColumnMap(NamedTuple):
    """The runs of the text one source line expands to, in order, and where in
    that text an output line starts (a macro's text may have several) (#435)."""

    spans: Sequence[ColumnSpan]
    start: int


class OtherText(NamedTuple):
    """What a source line expands to in the compiles that have another text of a macro."""

    macro: str
    compiles: str  # ``with FPGA``
    text: str


class OtherTexts(NamedTuple):
    """The other *texts* of a source line, and how many output lines it has here."""

    rows: int
    texts: tuple[OtherText, ...]


@dataclass(frozen=True)
class LineOrigin:
    """Original source location of one expanded output line."""

    file: str  # relpath of the file the line came from
    line: int  # 1-based line number in that file
    ambiguous: bool = False  # from a non-selected both-branches region
    # None: every character is at its source column, as in a line without a
    # macro use or a directive. No part of the line's identity.
    columns: ColumnMap | None = field(default=None, compare=False)
    # Both-branches mode: what the `ifdef branches the line is in depend on, the
    # selected ones included (#488). Not compared either: it follows from
    # where in the text the line is.
    branches: tuple[BranchTest, ...] = field(default=(), compare=False)
    # It has the text of a macro that is another one in some compile (#664).
    varied: bool = field(default=False, compare=False)
    # On the first line of a source line's text: what that is in such compiles.
    others: OtherTexts | None = field(default=None, compare=False)

    def branches_at(self, column: int) -> tuple[BranchTest, ...]:
        """*branches* for the character at *column* of the output line."""
        if self.columns is not None:
            spans, start = self.columns
            for span in reversed(spans):
                if span.at <= start + column:
                    return self.branches if span.branches is None else span.branches
        return self.branches

    def source_column(self, column: int) -> int:
        """The source column of the character at *column* of the output line."""
        if self.columns is None:
            return column
        spans, start = self.columns
        at = start + column
        for span in reversed(spans):
            if span.at <= at:
                return span.column if span.fixed else span.column + at - span.at
        return column  # before the first run, on the first line


@dataclass
class MacroDef:
    """One ``\\`define``; ``params`` is None for object-like macros."""

    name: str
    params: list[tuple[str, str | None]] | None  # (name, default)
    body: str  # may contain newlines (backslash continuations)
    file: str  # defining file relpath
    line: int


#: What the branches around a `` `define `` test, as ``(condition, holds)``, sorted (#755).
Under = tuple[tuple[str, bool], ...]
#: What a test of a macro finds: :meth:`MacroTable.tested`.
TestResult = bool | str | None


@dataclass
class MacroEvent:
    """One :class:`MacroTable` mutation, in textual processing order.

    Recorded so M4's incremental ``update`` can replay an unchanged unit's
    effect on the shared table (``\\`define`` params are not recoverable from
    the graph's MACRO nodes) without re-preprocessing the unit.
    """

    op: Literal["define", "undef", "undefineall", "settle", "open", "loosen"]
    # "" for op="undefineall", which acts on the table it meets (#538), and for
    # those with *names*
    name: str
    macro: MacroDef | None = None  # the definition, for op="define"
    skipped: bool = False  # in a branch a compile without defines skips (#493)
    # In a branch it reads, but another compile may not: what is known there (#755)
    under: Under | None = None
    # The macros that every compile has defined behind a conditional ("settle"),
    # that one of its branches undefines ("open"), or that an include guard with
    # another branch defines in its own ("loosen") (#755)
    names: tuple[str, ...] = ()
    # The tests of the branches around it, None if every compile reads it, and whether
    # the last change of the macro was in the same branch: see MacroTexts (#771)
    where: Under | None = None
    again: bool = False


@dataclass
class MacroUse:
    name: str
    file: str  # use-site relpath
    line: int
    macro: MacroDef | None  # None: undefined at the use site
    ambiguous: bool = False


@dataclass
class IncludeEvent:
    path_text: str  # as written between quotes/brackets
    file: str  # includer relpath
    line: int
    resolved: str | None  # header relpath, None if not found


#: A conditional as warnings name it: ``(file, line, "`ifdef NAME")``. Every
#: reading of one (in a header included twice, or a macro used twice on a
#: line) has the same name.
Conditional = tuple[str, int, str]


@dataclass
class PreprocessedFile:
    """Expansion result for one compilation unit."""

    path: str  # unit relpath
    text: str = ""
    line_map: list[LineOrigin] = field(default_factory=list)
    macro_defs: list[MacroDef] = field(default_factory=list)
    macro_events: list[MacroEvent] = field(default_factory=list)
    macro_uses: list[MacroUse] = field(default_factory=list)
    includes: list[IncludeEvent] = field(default_factory=list)
    included_relpaths: set[str] = field(default_factory=set)
    warnings: list[str] = field(default_factory=list)
    #: Both-branches mode: every conditional that kept a branch normal
    #: evaluation skips, in order (#408).
    ambiguous_conditionals: list[Conditional] = field(default_factory=list)
    #: The subset whose skipped branch opens or closes a design unit it does
    #: not close or open (each also got a warning) (#408).
    structural_conditionals: list[Conditional] = field(default_factory=list)
    #: Both-branches mode: ``(first row, last row, conditional)`` in the output
    #: text, for every conditional whose skipped branches kept code or changed
    #: a macro, in the order they end (#440).
    alternatives: list[tuple[int, int, Conditional]] = field(default_factory=list)
    #: The conditionals :meth:`Preprocessor.selecting` was to resolve that are
    #: not in a branch this text drops, in order (#440).
    resolved_conditionals: list[Conditional] = field(default_factory=list)
    #: ``(row of the first directive, row of the `endif, conditional)`` of each of them in
    #: the output text (#664).
    resolved_rows: list[tuple[int, int, Conditional]] = field(default_factory=list)
    #: ``(name, last definition before, MacroTable.plain's before)`` per table
    #: mutation, in order: undoing them gives the table this unit started
    #: from (#408), with MacroTable.optional as it was (#755).
    prior_macros: list[tuple[str, MacroDef | None, MacroDef | None]] = field(default_factory=list)
    prior_optional: dict[str, tuple[Under, ...]] = field(default_factory=dict)
    #: :attr:`MacroTable.texts` when the unit started, and the state of the macros
    #: with another text that the unit uses then (:meth:`MacroTable.state`, #664).
    prior_texts: dict[str, tuple[Text, ...]] = field(default_factory=dict)
    macro_states: dict[str, list[Any]] = field(default_factory=dict)
    #: ``(file, line, macro)`` of the uses that have another text in some compile.
    varied: set[tuple[str, int, str]] = field(default_factory=set)
    #: The other texts of those, each with the compiles that have it.
    others: dict[tuple[str, int, str], tuple[tuple[str, MacroDef], ...]] = field(
        default_factory=dict
    )
    #: #446: the macro state this unit read but did not set itself, so an
    #: earlier unit set it (or left it unset). ``tested``: name ->
    #: :meth:`MacroTable.tested` when the unit started, per
    #: `` `ifdef`` / `` `ifndef`` / `` `elsif`` (an include guard among them),
    #: every name of an expression whatever the others decide (#453);
    #: ``expanded``: name -> :func:`macro_signature` (None: undefined), per use.
    #: ``update`` re-parses a stored unit whose recorded state no longer holds.
    macro_tests: dict[str, TestResult] = field(default_factory=dict)
    #: The macros set behind a test of them, so that two tests of one may differ in
    #: a compile; ``"*"``: maybe any, by an `` `undefineall `` or a header that is
    #: not read (#755).
    retested: set[str] = field(default_factory=set)
    macro_expands: dict[str, str | None] = field(default_factory=dict)
    #: #484: the includes that only the other texts of the file have, the one in
    #: use or not, when the both-branches text does not parse: the choice
    #: depends on them. None when no other text was tried.
    fallback_includes: list[IncludeEvent] | None = None
    #: #543: the content hash of each header this unit read (:func:`header_hash`).
    header_hashes: dict[str, str] = field(default_factory=dict)

    def macro_deps_json(self) -> str:
        """:attr:`macro_tests` / :attr:`macro_expands` as stored (#446), with
        the headers of :attr:`fallback_includes` and the includes among them
        that resolve to no file (#484). For a unit with includes also
        ``includes``: file -> name as written -> what it resolved to, and
        ``headers``: the hashes of what was read (#543)."""
        deps: dict[str, object] = {"expanded": self.macro_expands, "tested": self.macro_tests}
        if self.macro_states:
            deps["varied"] = self.macro_states
        if self.fallback_includes is not None:
            events = self.fallback_includes
            deps["fallback"] = {
                "included": sorted({e.resolved for e in events if e.resolved is not None}),
                "unresolved": sorted({e.path_text for e in events if e.resolved is None}),
            }
        includes: dict[str, dict[str, str | None]] = {}
        for event in [*self.includes, *(self.fallback_includes or [])]:
            includes.setdefault(event.file, {})[event.path_text] = event.resolved
        if includes:
            deps["includes"] = includes
            deps["headers"] = self.header_hashes
        return json.dumps(deps, sort_keys=True)


def header_hash(data: bytes | None) -> str:
    """The hash of a header's content as ``update`` compares it (#543); ``""`` if
    it cannot be read."""
    return "" if data is None else hashlib.sha256(data).hexdigest()


class MacroTable:
    """Macro definitions carried across files in compile order.

    In both-branches mode a `` `define `` or `` `undef `` may stand in a branch
    that a compile without defines skips. Such a *skipped* mutation leaves
    :attr:`plain`, what that compile has, as it is: a test (#493) and a use
    (#511) go by it. Only where that compile has no definition does a use find
    the last one read. (Inside the skipped branch, :meth:`Preprocessor._macro`
    finds that branch's own.)"""

    def __init__(self, defines: dict[str, str | None] | None = None) -> None:
        #: The last definitions read, whichever branch they are in.
        self._defs: dict[str, MacroDef] = {}
        #: The macros a compile without defines has defined here.
        self.plain: dict[str, MacroDef] = {}
        #: Those of :attr:`plain` that another compile may not have: only a branch
        #: that it need not read defines them (#755). With what is known in each such
        #: branch: under the same conditions, the macro is defined; empty if in none.
        self.optional: dict[str, tuple[Under, ...]] = {}
        self._conditions: set[str] = set()  # the macros that these conditions name
        #: Those that every compile had until an open branch undefined them; if
        #: the branch defines them again, all have them behind it, too (#755).
        self.undone: set[str] = set()
        #: The macros whose own text may name a directive (#433): one of a
        #: skipped branch stays until selected code sets it. While there is
        #: none, no expansion holds one and no line is looked at for it.
        self.directive_names: set[str] = set()
        #: The macros that have another text in some compile (#664, #771).
        self.texts = MacroTexts(_names)
        #: The macros of the command line (`-D`, `+define+`, config): what an
        #: `` `undefineall `` of the source leaves defined (#538).
        self.options = {
            name: MacroDef(name=name, params=None, body=value or "", file="", line=0)
            for name, value in (defines or {}).items()
        }
        for macro in self.options.values():
            self.define(macro)

    def define(self, macro: MacroDef, *, skipped: bool = False, under: Under | None = None) -> None:
        """Define *macro*, in a *skipped* branch, or *under* conditions: in one that a
        compile without defines reads and another may not."""
        self._forget(macro.name)
        if not skipped:
            if under is None:
                self.optional.pop(macro.name, None)
            elif self.tested(macro.name) is not True and macro.name not in self.undone:
                known = self.optional.get(macro.name, ())
                if under not in known and len(known) < 4:
                    known = (*known, under)
                self.optional[macro.name] = known
                self._conditions.update(name for test, _ in under for name in _names(test))
            self.undone.discard(macro.name)
        self._defs[macro.name] = macro
        if not skipped:
            self.plain[macro.name] = macro
            self.directive_names.discard(macro.name)
        if _names_directive(macro):
            self.directive_names.add(macro.name)

    def undef(self, name: str, *, skipped: bool = False, under: Under | None = None) -> None:
        self._forget(name)
        if not skipped:
            if under is None:
                self.undone.discard(name)
            elif self.tested(name) is True:
                self.undone.add(name)
            self.optional.pop(name, None)
        self._defs.pop(name, None)
        if not skipped:
            self.plain.pop(name, None)
            self.directive_names.discard(name)

    def _forget(self, name: str) -> None:
        """*name* changes: a condition that names it is not the one it was."""
        if name in self._conditions:
            self._conditions.discard(name)
            for macro, known in self.optional.items():
                self.optional[macro] = tuple(
                    under for under in known if not any(name in _names(test) for test, _ in under)
                )

    def settle(self, names: Iterable[str]) -> None:
        """Every compile has *names* defined, whichever branches it reads (#755)."""
        for name in names:
            self.optional.pop(name, None)

    def reopen(self, names: Iterable[str]) -> None:
        """Some compile has *names* undefined (#755)."""
        for name in names:
            self.undone.discard(name)
            if name in self.plain:
                self.optional[name] = ()

    def loosen(self, names: Iterable[str]) -> None:
        """No condition tells any more that *names* are defined (#755)."""
        self.optional.update({name: () for name in names if name in self.optional})

    def undefined(self, changes: Mapping[str, MacroDef | None]) -> None:
        """An `` `undefineall `` made *changes*: some compile has none of these."""
        self.reopen(name for name, macro in changes.items() if macro is None)
        self.undone.clear()

    def undefineall_changes(self) -> dict[str, MacroDef | None]:
        """What `` `undefineall `` changes here (#538): name -> its definition
        behind it. A macro of the sources has none. One of the command line that
        is defined has the command line's text again."""
        now = {**self.plain, **self._defs}
        behind = {name: self.options.get(name) for name in now}
        return {name: macro for name, macro in behind.items() if macro is not now[name]}

    def set(
        self,
        name: str,
        macro: MacroDef | None,
        *,
        skipped: bool = False,
        under: Under | None = None,
    ) -> None:
        """:meth:`define` *macro*, or :meth:`undef` *name* if it is None."""
        if macro is None:
            self.undef(name, skipped=skipped, under=under)
        else:
            self.define(macro, skipped=skipped, under=under)

    def apply(self, event: MacroEvent) -> None:
        """Replay one recorded mutation (M4 incremental update)."""
        if event.op == "undefineall":
            changes = self.undefineall_changes()
            self.texts.change_all(changes, self.plain, event.where, self.options)
            for name, macro in changes.items():
                self.set(name, macro, skipped=event.skipped, under=event.under)
            self.undefined(changes)
        elif event.op == "settle":
            self.settle(event.names)
        elif event.op == "open":
            self.reopen(event.names)
        elif event.op == "loosen":
            self.loosen(event.names)
        else:
            self.texts.change(
                event.name, event.macro, self.plain.get(event.name), event.where, event.again
            )
            self.set(event.name, event.macro, skipped=event.skipped, under=event.under)

    def get(self, name: str) -> MacroDef | None:
        """What a use of *name* outside any skipped branch that sets it stands
        for: the definition a compile without defines has, else the last one."""
        return self.plain.get(name) or self._defs.get(name)

    def last(self, name: str) -> MacroDef | None:
        """The last definition of *name*, whichever branch it is in."""
        return self._defs.get(name)

    def defined(self, name: str) -> bool:
        return name in self._defs

    def tested(self, name: str) -> TestResult:
        """What a test of *name* finds (#493): True if it is defined, whatever
        the undefined names are; None if a compile without defines defines it
        but a skipped branch undefines it, or another compile need not read the
        definition (#755); False if such a compile does not define it, also when
        a skipped branch does. The conditions of the branches that define it, as
        text, stand for None if they are known."""
        if name not in self.plain:
            return False
        if name not in self._defs:
            return None
        known = self.optional.get(name)
        return True if known is None else json.dumps(known) if known else None

    def defined_under(self, name: str, tests: Container[tuple[str, bool]]) -> bool:
        """Whether every compile that reads code behind *tests* has *name*."""
        state = self.tested(name)
        return state is True or (
            isinstance(state, str)
            and any(all(test in tests for test in under) for under in self.optional[name])
        )

    def stale_dependency(self, deps_json: str) -> str | None:
        """Why a unit's recorded macro state (#446) no longer holds, or None.

        *deps_json* is :meth:`PreprocessedFile.macro_deps_json` as stored;
        this table must be the one the unit would start from now."""
        deps = json.loads(deps_json) if deps_json else {}
        for name, before in sorted(deps.get("tested", {}).items()):
            now = self.tested(name)
            if now != before:
                if now is False:
                    return f"`{name} no longer defined"
                return f"`{name} {'now defined' if before is False else 'changed'}"
        for name, before in sorted(deps.get("varied", {}).items()):
            if self.state(name) != before:
                return f"`{name} changed"
        for name, signature in sorted(deps.get("expanded", {}).items()):
            macro = self.get(name)
            varied = name in self.texts.known and name not in deps.get("varied", {})
            if varied or (None if macro is None else macro_signature(macro)) != signature:
                return f"`{name} changed"
        return None

    def state(self, name: str) -> list[Any]:
        """The texts that *name* may have, as :meth:`PreprocessedFile.macro_deps_json`
        has them."""
        return [
            [[list(test) for test in tests], None if macro is None else macro_signature(macro)]
            for tests, macro in self.texts.known.get(name, (((), self.plain.get(name)),))
        ]

    def copy(self) -> MacroTable:
        table = MacroTable()
        table._defs = dict(self._defs)
        table.plain = dict(self.plain)
        table.optional = dict(self.optional)
        table._conditions = set(self._conditions)
        table.undone = set(self.undone)
        table.directive_names = set(self.directive_names)
        table.texts = self.texts.copy()
        table.options = self.options
        return table

    def before(self, pp: PreprocessedFile) -> MacroTable:
        """A copy of this table as it was before *pp*'s unit ran (#408).

        Valid only while *pp* is the last unit preprocessed against it."""
        table = self.copy()
        for name, last, plain in reversed(pp.prior_macros):
            table.undef(name)
            if plain is not None:
                table.define(plain)
            if last is None:
                table.undef(name, skipped=True)
            elif last is not plain:
                table.define(last, skipped=True)
        table.optional = dict(pp.prior_optional)
        table._conditions = {
            name
            for known in table.optional.values()
            for under in known
            for test, _ in under
            for name in _names(test)
        }
        table.undone.clear()  # nothing is, between two units
        table.texts.restore(pp.prior_texts)
        return table


def macro_signature(macro: MacroDef) -> str:
    """A short fingerprint of what a use of *macro* expands to (#446)."""
    text = json.dumps([macro.file, macro.params, macro.body])
    return hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest()[:16]


def _names(condition: str) -> list[str]:
    """The macros that *condition* names."""
    return _NAME_RE.findall(condition)


def _names_directive(macro: MacroDef) -> bool:
    """True if the text of *macro* names a preprocessor directive, or takes
    the name behind a backtick from a parameter (#433)."""
    if "`" not in macro.body:
        return False
    params = {name for name, _ in macro.params or ()}
    words = _MACRO_USE_RE.findall(macro.body.replace("``", ""))
    return any(word in _PREPROC_DIRECTIVES or word in params for word in words)


@dataclass
class _Frame:
    """One ``\\`ifdef`` nesting level."""

    dead: bool  # enclosing context was not emitting at push time
    selected: bool  # current branch is the one normal evaluation picks
    ever_selected: bool
    ambiguous: bool  # both-branches chain: non-selected branches still emit
    never: bool = False  # current branch: an `elsif known to be false (#453)
    resolved: bool = False  # read in select mode, whatever the mode (#440)
    # #408: where the chain starts, and the current branch's directive/line
    file: str = ""
    line: int = 0
    directive: str = ""  # "`ifdef NAME" / "`ifndef (A && B)"
    branch: str = ""  # "" for the first branch, else "`elsif NAME" / "`else"
    branch_line: int = 0
    # closer keyword -> openers minus closers seen in the current branch
    units: dict[str, int] = field(default_factory=dict)
    kept: bool = False  # a skipped branch of this chain emitted code
    changed: bool = False  # ... or defined or undefined a macro (#440)
    row: int = 0  # the output row the chain starts at (#440)
    tests: tuple[BranchTest, ...] = ()  # what the current branch takes (#488)
    # The macros the current branch, a skipped one, defined (or undefined:
    # None): a compile that reads it has them so up to its end (#493, #511).
    macros: dict[str, MacroDef | None] = field(default_factory=dict)
    cleared: bool = False  # ... and undefined all the others (#538)
    # The macros the current branch set, whether that defines them in every
    # compile that reads it up to here (True), or not in each (False), and the
    # same for the branches before it that are read (#755).
    sets: dict[str, bool] = field(default_factory=dict)
    before: list[dict[str, bool]] = field(default_factory=list)
    # All of them, in order, and whether some compile does not read what set it.
    names: dict[str, bool] = field(default_factory=dict)
    # For MacroTexts (#771): it is that of an include guard; a test of it was decided by
    # what a skipped branch around it has set last; and the macros changed since it started.
    once: bool = False
    unsure: bool = False
    touched: set[str] = field(default_factory=set)
    # Those whose last change stands in the current branch, so that all compiles that read
    # the code have it; behind an `undefineall ("*") all but the ones changed since ("-X").
    last: set[str] = field(default_factory=set)

    def is_read(self) -> bool:
        """Whether some compile reads the current branch."""
        return self.selected or (self.ambiguous and not self.never)

    def has_set(self, name: str) -> bool:
        """Whether the last change of *name* stands in the current branch."""
        return name in self.last or ("*" in self.last and f"-{name}" not in self.last)

    def guards(self) -> bool:
        """Whether this is the branch of an include guard, `` `ifndef G `` or
        `` `ifndef (G || H)``, behind the definition of one of its names."""
        if self.branch or not any(self.sets.values()):
            return False
        guard = self.directive.partition("`ifndef ")[2]
        return not re.search(r"[!&>]", guard) and any(map(self.sets.get, _names(guard)))


def _with_tested(frame: _Frame) -> dict[str, bool]:
    """What the current branch of *frame* sets, and the macros that it tests to be
    defined: all branches of `` `ifdef W .. `else `define W .. `endif`` have W (#755)."""
    held = {t.condition: True for t in frame.tests if t.holds and _NAME_RE.fullmatch(t.condition)}
    return {**held, **frame.sets}


class Preprocessor:
    """Expands compilation units against a shared :class:`MacroTable`."""

    def __init__(
        self,
        *,
        base: Path,
        incdirs: Sequence[Path] = (),
        auto_incdirs: Sequence[Path] = (),
        macros: MacroTable | None = None,
        branch_mode: Literal["select", "both"] = "select",
        max_include_depth: int = DEFAULT_MAX_INCLUDE_DEPTH,
        max_expansion_depth: int = DEFAULT_MAX_EXPANSION_DEPTH,
    ) -> None:
        self.base = base.resolve()
        self.incdirs = [Path(d).resolve() for d in incdirs]
        # Fallback search dirs (discovered source dirs); explicit incdirs win.
        self.auto_incdirs = [Path(d).resolve() for d in auto_incdirs]
        self.macros = macros if macros is not None else MacroTable()
        self.branch_mode = branch_mode
        # The conditionals read in select mode whatever the mode, and recorded
        # as such; None is all of them (#440).
        self._resolved: frozenset[Conditional] | None = frozenset()
        # More uses that count as those of PreprocessedFile.varied (#664).
        self.varied: Container[tuple[str, int, str]] = frozenset()
        self.others: Mapping[tuple[str, int, str], tuple[tuple[str, MacroDef], ...]] = {}
        # A macro with the text of another compile, for the line expanded now.
        self._instead: dict[str, MacroDef] = {}
        # The lines of the file that is read now, and the place in them.
        self._reading: tuple[Sequence[str], Sequence[_Scan], int] = ((), (), 0)
        self._line = ("", 0)
        self.max_include_depth = max_include_depth
        self.max_expansion_depth = max_expansion_depth
        # Memoize resolution so a header included from many files is stat'd once.
        self._include_cache: dict[tuple[Path, str], Path | None] = {}

    def selecting(
        self, macros: MacroTable, conditionals: Iterable[Conditional] | None = None
    ) -> Preprocessor:
        """A twin of this preprocessor over *macros* that reads every
        conditional in select mode (#408), or only *conditionals* (#440): the
        others keep every branch, as here.

        Shares the include search and cache; used to re-expand one unit whose
        both-branches text does not parse."""
        twin = Preprocessor(
            base=self.base,
            macros=macros,
            branch_mode="select" if conditionals is None else self.branch_mode,
            max_include_depth=self.max_include_depth,
            max_expansion_depth=self.max_expansion_depth,
        )
        twin.incdirs = self.incdirs
        twin.auto_incdirs = self.auto_incdirs
        twin._include_cache = self._include_cache
        twin._resolved = None if conditionals is None else frozenset(conditionals)
        return twin

    def preprocess(self, path: Path, text: str | None = None) -> PreprocessedFile:
        path = path.resolve()
        relpath = self._relpath(path)
        pp = PreprocessedFile(path=relpath)
        if text is None:
            text = path.read_text(errors="replace")
        self._cond: list[_Frame] = []
        self._branches: tuple[BranchTest, ...] = ()  # of every frame of _cond (#488)
        self._out: list[str] = []
        self._pp = pp
        # The names this unit defined or undefined, and what a test and a use
        # of each found before; those it did so in code a compile without
        # defines reads (#493).
        self._touched: dict[str, tuple[TestResult, MacroDef | None]] = {}
        pp.prior_optional = dict(self.macros.optional)
        self._settled: set[str] = set()
        #: What MacroTable.state had of the names this unit set, ``None`` for one that
        #: code which every compile reads has set since, and whether the line read now
        #: uses a macro that has another text in some compile (#664).
        self._states: dict[str, list[Any] | None] = {}
        self._varied = False
        self._other: dict[str, tuple[tuple[str, MacroDef], ...]] = {}
        #: Whether such code undefined all but the command line's.
        self._all_certain = False
        pp.prior_texts = dict(self.macros.texts.known)
        # ... and whether that code undefined all but the command line's (#538).
        self._all_settled = False
        # The same for code that every compile reads, not only that one (#755).
        self._decided: set[str] = set()
        self._tested: set[str] = set()  # the names tested so far
        self._all_decided = False
        self._process(path, relpath, text, include_stack=(path,))
        if self._cond:
            pp.warnings.append(f"{relpath}: unterminated `ifdef at end of file")
            while self._cond:
                self._close(self._cond.pop())
        pp.text = "\n".join(self._out) + ("\n" if self._out else "")
        return pp

    # -- the line loop ---------------------------------------------------------

    def _process(
        self, path: Path, relpath: str, text: str, include_stack: tuple[Path, ...]
    ) -> None:
        lines = text.splitlines()
        scans = _scan_lines(lines)
        i = 0
        # The comment open here was opened on a line whose text is not in the
        # output (a directive's, or a skipped one): neither is the rest of it.
        hidden = False
        while i < len(lines):
            if scans[i].words:
                _join_condition(lines, scans, i)
            raw, scan = lines[i], scans[i]
            self._varied, self._line = False, (relpath, i + 1)
            self._other = {}
            self._reading = lines, scans, i
            carried = scan.before
            if hidden:
                if scan.whole:
                    self._emit_blanks(relpath, i + 1, 1)
                    i += 1
                    continue
                raw = " " * scan.start + raw[scan.start :]
                carried = _CODE
            consumed = 1
            written = False
            directives = scan.words
            # A line that starts inside a comment (or a string) has no
            # line-start directive (#434); one behind the comment's end is
            # read as a segment, so the `*/` stays in the output.
            match = None if carried else _DIRECTIVE_RE.match(raw)
            name = match.group(1) if match else None
            arg_start = _blank_end(raw, match.end()) if match else 0
            segments = name != "define" and (
                _needs_segments(raw, match, directives)
                or (
                    name not in _PREPROC_DIRECTIVES
                    and bool(self.macros.directive_names)
                    and self._emitting()
                    and self._holds_directive(raw, directives, stack=())
                )
            )
            has_define = name == "define" or (
                segments and any(d == "define" for _, d in directives)
            )
            if has_define:
                # Join backslash continuations even in dead branches so body
                # lines are never misread as directives or source text.
                raw, consumed = _join_continued(raw, lines, i)
            if segments:
                # #422, #432: a directive after code (or a comment), code after
                # a directive, or several directives on one line; #433: a macro
                # use that expands to a directive. Lines without one never
                # come here, so their output stays byte-identical.
                written = self._process_segments(
                    raw, directives, path, relpath, i + 1, include_stack, carried
                )
                self._emit_blanks(relpath, i + 2, consumed - 1)
            elif name == "define":
                if self._emitting():
                    self._handle_define(raw, relpath, i + 1)
                self._emit_blanks(relpath, i + 1, consumed)
            elif name in _CONDITIONAL_DIRECTIVES:
                self._handle_conditional(name, raw[arg_start:], relpath, i + 1)
                self._emit_blanks(relpath, i + 1, 1)
            elif name == "undef" and self._emitting():
                arg = _NAME_RE.search(raw[arg_start:])
                if arg is not None:
                    self._set(self._change("undef", arg.group(0)))
                self._emit_blanks(relpath, i + 1, 1)
            elif name == "undefineall" and self._emitting():
                self._undefineall()
                self._emit_blanks(relpath, i + 1, 1)
            elif name == "include" and self._emitting():
                self._emit_blanks(relpath, i + 1, 1)
                self._handle_include(raw[arg_start:], path, relpath, i + 1, include_stack)
            elif not self._emitting():
                self._emit_blanks(relpath, i + 1, 1)
            else:
                origin = LineOrigin(
                    file=relpath,
                    line=i + 1,
                    ambiguous=self._ambiguous(),
                    branches=self._branches,
                )
                spans: list[ColumnSpan] = []
                expanded = self._expand(raw, origin, stack=(), carried=carried, spans=spans)
                if origin.ambiguous:
                    self._count_units(expanded, [(raw, carried, ())])
                others = self._other_texts(raw, expanded, origin, carried)
                self._emit_lines(expanded, origin, spans, others)
                written = True
            i += consumed
            hidden = scans[i - 1].after == _COMMENT and not written
        if scans and scans[-1].after == _COMMENT:
            opened = max(n for n, scan in enumerate(scans, start=1) if not scan.whole)
            self._pp.warnings.append(f"{relpath}:{opened}: unterminated /* comment at end of file")
            if len(include_stack) > 1 and self._emitting() and not hidden:
                # The includer's next line is code again, for the parser too.
                self._out[-1] += " */"

    def _process_segments(
        self,
        raw: str,
        words: Sequence[tuple[int, str]],
        path: Path,
        relpath: str,
        line: int,
        include_stack: tuple[Path, ...],
        carried: str = _CODE,
    ) -> bool:
        """Evaluate one line as code / directive segments, in order (#422).

        A code segment is kept or dropped by the frame in force where it
        stands, and expanded there; a directive segment updates the frame or
        the macro table. Kept code goes out in source order, one output line
        per run of segments with the same ``ambiguous`` flag (all mapped to
        this source line), each padded to its source column; so code from a
        selected branch keeps full confidence next to an alternative.
        *carried* is what the line starts inside of (:class:`_Scan`), *words*
        its backtick words.

        A kept macro use whose expansion holds a directive is replaced by the
        macro's text, and reading goes on at the start of that text (#433).
        So its directives act in order, with the macro table as it stands
        there, on whatever follows them: the rest of the text, of the line,
        and of the file. False if a `` `define `` took the end of the line.

        Replacing changes what is ahead, never what is behind a position, so
        the places kept across it are given as characters left on the line.
        """
        pieces: list[_Piece] = []
        emitted = 0
        width = len(raw)
        pos = 0  # *raw* is read up to here
        # The current code segment: its text as read and as expanded, its
        # source column, and what it starts inside of. *parts* is the text as
        # :meth:`_count_units` takes it.
        source = expanded = ""
        spans: list[ColumnSpan] = []  # where *expanded* comes from (#435)
        parts: list[tuple[str, str, tuple[str, ...]]] = []
        column = 0
        inside = carried
        # The macros whose text is being read, innermost last: the name, and
        # what is left behind that text; the column of the outermost one's use.
        reading: list[tuple[str, int]] = []
        used_at = 0

        def read(end: int) -> None:
            """Add the text up to *end* to the segment, expanding each part
            inside the macros it stands in."""
            nonlocal pos, source, expanded
            origin = LineOrigin(file=relpath, line=line, ambiguous=self._ambiguous())
            while True:
                while reading and len(raw) - reading[-1][1] <= pos:
                    reading.pop()
                if pos >= end:
                    return
                stop = min(end, len(raw) - reading[-1][1]) if reading else end
                part = raw[pos:stop]
                if self._emitting():
                    names = tuple(name for name, _ in reading)
                    state = _CODE if source else inside
                    base, at = len(expanded), used_at if names else width - len(raw) + pos
                    spans.append(ColumnSpan(base, at, fixed=bool(names)))
                    inner: list[ColumnSpan] | None = None if names else []
                    done = self._expand(part, origin, names, carried=state, spans=inner)
                    expanded += done.replace(_MACRO_QUOTE, '"') if names else done
                    spans.extend(
                        ColumnSpan(base + s.at, at + s.column, s.fixed) for s in inner or ()
                    )
                    parts.append((part, state, names))
                source += part
                pos = stop

        def code(end: int) -> None:
            """Close the segment at *end*."""
            read(end)
            if source.strip() and self._emitting():
                ambiguous = self._ambiguous()
                if ambiguous:
                    self._count_units(expanded, parts)
                pieces.append(_Piece(column, expanded, ambiguous, self._branches, spans))

        ahead = [(width - start, name) for start, name in reversed(words)]  # next word last
        unread = width  # the words before it are read
        while ahead:
            left, name = ahead.pop()
            if left > unread:  # inside an argument already consumed
                continue
            start = len(raw) - left
            end = start + 1 + len(name)
            if name in _CONDITIONAL_DIRECTIVES:
                code(start)
                arg = ""
                if name in _TESTING_DIRECTIVES:
                    arg, end = _condition_token(raw, end)
                self._handle_conditional(name, arg, relpath, line)
            elif name == "undef":
                code(start)
                found = _ARG_NAME_RE.match(raw, _blank_end(raw, end))
                if found is not None:
                    end = found.end()
                    if self._emitting():
                        self._set(self._change("undef", found.group(1)))
            elif name == "undefineall":
                code(start)
                if self._emitting():
                    self._undefineall()
            elif name == "define":
                # The macro text runs to the end of the line: the source line,
                # or one inside the text of the macro being read (#433).
                code(start)
                end = raw.find("\n", start, len(raw) - reading[0][1]) if reading else -1
                if end < 0:
                    end = len(raw)
                if self._emitting():
                    self._handle_define(raw[start:end], relpath, line)
                if end == len(raw):
                    self._emit_pieces(pieces, relpath, line, blank=emitted == 0)
                    return False
            elif name == "include":
                code(start)
                arg, end = _include_token(raw, end, in_macro=bool(reading))
                if self._emitting():
                    emitted += self._emit_pieces(pieces, relpath, line, blank=True)
                    pieces = []
                    self._handle_include(arg, path, relpath, line, include_stack)
            else:  # a macro use or a standard directive: part of the code
                if not (self.macros.directive_names and self._emitting()):
                    continue
                stack = tuple(outer for outer, rest in reading if rest < left)
                macro = self._expandable(name, stack)
                if macro is None or len(stack) >= self.max_expansion_depth:
                    continue
                body, stop, _ = _substitute(macro, raw, end)
                rest = len(raw) - stop
                if body is None or _directive_before(ahead, rest):
                    continue  # its arguments are not readable, or hold a directive
                if not self._holds_directive(body, _scan(body).words, (*stack, name)):
                    unread = rest
                    continue
                read(start)
                if not stack:
                    used_at = width - left
                self._note_expand(name)
                origin = LineOrigin(file=relpath, line=line, ambiguous=self._ambiguous())
                self._expand_one(macro, raw, end, origin)
                # A macro whose text ends in this one's name, with the
                # arguments behind it, is read to its end.
                reading = [(outer, behind) for outer, behind in reading if behind <= rest]
                reading.append((name, rest))
                while ahead and ahead[-1][0] > rest:
                    ahead.pop()
                raw, pos, unread = body + raw[stop:], 0, len(body) + rest
                within = _scan(f"{body}`_").words
                if within and within[-1][0] == len(body):
                    within = within[:-1]
                else:  # it ends inside a string: what follows reads differently
                    ahead, within = [], _scan(raw).words
                ahead.extend((len(raw) - at, word) for at, word in reversed(within))
                continue
            pos, unread = end, len(raw) - end
            source = expanded = ""
            spans, parts = [], []
            in_macro = any(behind < unread for _, behind in reading)
            column = used_at if in_macro else width - unread
            inside = _CODE
        code(len(raw))
        self._emit_pieces(pieces, relpath, line, blank=emitted == 0)
        return True

    def _emit_pieces(self, pieces: list[_Piece], relpath: str, line: int, *, blank: bool) -> int:
        """Write *pieces* as output lines (see :meth:`_process_segments`)."""
        if not pieces:
            if blank:
                self._emit_blanks(relpath, line, 1)
                return 1
            return 0
        groups: list[tuple[bool, str, list[ColumnSpan]]] = []
        for column, text, ambiguous, branches, spans in pieces:
            if groups and groups[-1][0] == ambiguous:
                _, joined, known = groups.pop()
                joined += " " * max(column - len(joined.rsplit("\n", 1)[-1]), 1)
            else:
                joined, known = " " * column, []
            known += [span._replace(at=len(joined) + span.at, branches=branches) for span in spans]
            groups.append((ambiguous, joined + text, known))
        count = 0
        for ambiguous, joined, spans in groups:
            origin = LineOrigin(file=relpath, line=line, ambiguous=ambiguous)
            count += self._emit_lines(joined.rstrip(), origin, spans)
        return count

    def _other_texts(
        self, raw: str, expanded: str, origin: LineOrigin, carried: str
    ) -> tuple[OtherText, ...]:
        """What the line *raw*, here *expanded*, is where a macro in it has another text."""
        found: list[OtherText] = []
        if not self._other:
            return ()
        kept, self._pp = self._pp, PreprocessedFile(path=self._pp.path)
        try:
            for name, texts in self._other.items():
                for compiles, macro in texts:
                    self._instead = {name: macro}
                    text = self._expand(raw, origin, stack=(), carried=carried)
                    if text.split() != expanded.split():
                        found.append(OtherText(name, compiles, text))
        finally:
            self._pp, self._instead = kept, {}
        return tuple(found)

    def _emit_lines(
        self,
        text: str,
        origin: LineOrigin,
        spans: Sequence[ColumnSpan],
        others: tuple[OtherText, ...] = (),
    ) -> int:
        """Write *text*, whose runs come from *spans* (#435), as output lines."""
        lines = text.split("\n")
        self._out += lines
        if self._varied:
            origin = replace(origin, varied=True)
        first = len(self._pp.line_map)
        self._map_lines(lines, origin, spans)
        if others:
            line_map = self._pp.line_map
            line_map[first] = replace(line_map[first], others=OtherTexts(len(lines), others))
        return len(lines)

    def _map_lines(
        self, lines: Sequence[str], origin: LineOrigin, spans: Sequence[ColumnSpan]
    ) -> None:
        """Map the output *lines* of one source line."""
        if not spans:
            self._pp.line_map += [origin] * len(lines)
            return
        start = 0
        for out_line in lines:
            columns = ColumnMap(spans, start)
            self._pp.line_map.append(
                LineOrigin(
                    origin.file,
                    origin.line,
                    origin.ambiguous,
                    columns,
                    origin.branches,
                    origin.varied,
                )
            )
            start += len(out_line) + 1

    def _defined(self, name: str, dead: bool) -> tuple[bool, bool]:
        """Whether *name* is defined for a test here, and whether that is
        decided whatever the undefined names are (#493).

        In a skipped branch that set it itself, it is as the branch left it.
        Elsewhere it is what a compile without defines has: not defined if only
        a skipped branch defines it, which decides nothing, and defined, but not
        decided, if an open branch does (#755), save in that branch. Unless the
        conditional is *dead*, the state this unit started from is recorded
        (#446); the unit's own skipped branches do not replace it."""
        self._tested.add(name)
        frame = self._setting(name)
        here = next((f.sets[name] for f in reversed(self._cond) if name in f.sets), None)
        if frame is not None:
            defined = frame.macros.get(name) is not None
            return defined, defined and here is True
        defined = name in self.macros.plain
        if not dead and here is not True and not self._is_decided(name):
            state, _ = self._touched.get(name, (self.macros.tested(name), None))
            self._pp.macro_tests.setdefault(name, state)
        if here is None:
            return defined, self.macros.defined_under(name, self._under(name) or ())
        return defined, defined and here

    def _macro(self, name: str) -> MacroDef | None:
        """The definition a use of *name* here expands (#511): the one of the
        innermost skipped branch open here that sets it, as in a compile that
        reads that branch, else what :meth:`MacroTable.get` finds."""
        if name in self._instead:
            return self._instead[name]
        frame = self._setting(name)
        return self.macros.get(name) if frame is None else frame.macros.get(name)

    def _setting(self, name: str) -> _Frame | None:
        """The innermost skipped branch open here that defines or undefines *name*."""
        cleared = name not in self.macros.options
        for frame in reversed(self._cond):
            if name in frame.macros or (cleared and frame.cleared):
                return frame
        return None

    def _note_expand(self, name: str) -> None:
        """Record a use of a name whose definition an earlier unit set, or
        could set (#446), and whether another compile has another (#664)."""
        if self._instead:
            return
        macros, use = self.macros, (*self._line, name)
        ours = any(frame.has_set(name) for frame in self._cond)
        if not ours and (name in self._states or name in macros.texts.known):
            if name not in self._states:
                self._states[name] = self._start_state(name)
            state = self._states[name]
            if state is not None:
                self._pp.macro_states.setdefault(name, state)
            found = tuple(
                macros.texts.others(name, self._macro(name), macros.plain.get(name), self._where())
            )
            if found:
                self._pp.varied.add(use)
                self._pp.others[use] = found
        if others := self._pp.others.get(use) or self.others.get(use):
            self._other[name] = others
        self._varied |= use in self._pp.varied or use in self.varied
        if self._is_settled(name) or self._setting(name) is not None:
            return
        macro = self.macros.get(name)
        if name in self._touched:
            # Only this unit's skipped branches set it: their text is found
            # here unless a compile without defines has one from before (#511).
            tested, macro = self._touched[name]
            self._pp.macro_tests.setdefault(name, tested)
            if tested is False:
                return
        self._pp.macro_expands.setdefault(name, None if macro is None else macro_signature(macro))

    def _is_settled(self, name: str) -> bool:
        """Whether code of this unit that every compile reads set *name*, so
        that no earlier unit's state of it shows here (#446)."""
        return name in self._settled or (self._all_settled and name not in self.macros.options)

    def _is_decided(self, name: str) -> bool:
        """Whether a test of *name* finds the same whatever an earlier unit did:
        code of this unit that every compile reads set it, or all branches of a
        conditional did (#755)."""
        return name in self._decided or (self._all_decided and name not in self.macros.options)

    def _where(self) -> Under | None:
        """The tests of the branches open here, None if every compile reads them, and
        only :data:`NEVER` if none does (#771)."""
        tests: set[tuple[str, bool]] = set()
        for frame in self._cond:
            if (frame.ambiguous or frame.resolved) and not frame.once:
                for test in frame.tests:
                    if not test.condition:
                        if frame.unsure:
                            tests.add(LOST)
                        elif test.holds != test.default:
                            return (NEVER,)
                    elif "*" in frame.touched or frame.touched.intersection(_names(test.condition)):
                        tests.add(LOST)
                    elif (test.condition, not test.holds) in tests:
                        return (NEVER,)
                    else:
                        tests.add((test.condition, test.holds))
        return tuple(sorted(tests)) or None

    def _start_state(self, name: str) -> list[Any] | None:
        """The state of *name*, not yet set here, as this unit found it: None if an
        `` `undefineall `` here removed it."""
        gone = self._all_certain and name not in self.macros.options
        return None if gone else self.macros.state(name)

    def _change(
        self,
        op: Literal["define", "undef", "undefineall"],
        name: str,
        macro: MacroDef | None = None,
    ) -> MacroEvent:
        """This unit sets the macro *name* to *macro* now, by *op*. Records what it was
        before (#408), and the skipped branch that does it (#440). The event says whether
        there is one, as a compile without defines then does not (#493), what is known
        there if another compile may not read it (#755), and what tells the texts of
        the macro apart (#771)."""
        macros = self.macros
        self._touched.setdefault(name, (macros.tested(name), macros.get(name)))
        self._pp.prior_macros.append((name, macros.last(name), macros.plain.get(name)))
        event = MacroEvent(op=op, name=name, macro=macro, where=self._where())
        if event.where is None:  # nothing from before counts in this unit
            self._states[name] = None
        elif name not in self._states:
            self._states[name] = self._start_state(name)
        if name in self._tested:
            self._pp.retested.add(name)
        if self._cond and op != "undefineall":
            here = self._cond[-1]
            here.sets[name] = macro is not None
            here.names[name] = self._under(name) is not None
            event.again = event.where is not None and name in here.last
            for frame in self._cond:
                frame.touched.add(name)
                frame.last.discard(name)
                frame.last.update({f"-{name}"} if "*" in frame.last else ())
            here.last.discard(f"-{name}")
            here.last.add(name)
        for frame in reversed(self._cond):
            if not frame.selected:
                frame.changed = True
                frame.macros[name] = macro
                event.skipped = True
                return event
        self._settled.add(name)
        event.under = self._under(name)
        if event.under is None:
            self._decided.add(name)
        return event

    def _under(self, name: str) -> Under | None:
        """What is known in the code here, or None if every compile reads it (#755).
        An include guard is no condition: its macros come with it. Nor is it one that
        *name* is not defined, as this then holds the default."""
        frames = [frame for frame in self._cond if frame.ambiguous]
        if not frames:
            return None
        tests = {
            (test.condition, test.holds)
            for frame in frames
            for test in frame.tests
            if test.condition
            and not frame.guards()
            and (test.condition, test.holds) != (name, False)
        }
        return tuple(sorted(tests))

    def _close(self, frame: _Frame) -> None:
        """Record where the text of a chain that ends here stands (#440), and
        which macros all of its branches define."""
        if frame.kept or frame.changed:
            self._pp.alternatives.append(
                (frame.row, len(self._out), (frame.file, frame.line, frame.directive))
            )
        if frame.names:
            self._join_branches(frame)

    def _join_branches(self, frame: _Frame) -> None:
        """What the branches of the chain *frame*, which ends here, say together
        of the macros they set (#755): all have it defined, one has it undefined,
        or else it is as it was."""
        ways = [*frame.before, _with_tested(frame)] if frame.is_read() else frame.before
        guard = frame.directive.partition("`ifndef ")[2]
        if (frame.ambiguous or not frame.ever_selected) and not (
            frame.branch == "`else"
            # An include guard: its other macros come with the one it tests.
            or frame.guards()
        ):
            ways = [*ways, {guard: True}]  # a compile that reads no branch
        found: dict[str, bool] = {}
        for name in frame.names:
            states = {way.get(name) for way in ways}
            if False in states or None not in states:
                found[name] = False not in states
        if self._cond:
            self._cond[-1].sets.update(found)
            for name, open_ in frame.names.items():
                self._cond[-1].names[name] = open_ or self._cond[-1].names.get(name, False)
        if any(outer.ambiguous for outer in self._cond):
            return
        # As events, whatever these macros were before: that is not of this unit.
        settled = tuple(n for n, defined in found.items() if defined and frame.names[n])
        opened = tuple(n for n, defined in found.items() if not defined and frame.names[n])
        self._decided.update(settled)
        if settled:
            self.macros.settle(settled)
            self._pp.macro_events.append(MacroEvent("settle", "", names=settled))
        if opened:
            self.macros.reopen(opened)
            self._pp.macro_events.append(MacroEvent("open", "", names=opened))

    def _set(self, event: MacroEvent) -> None:
        self.macros.apply(event)
        self._pp.macro_events.append(event)

    def _undefineall(self) -> None:
        """`` `undefineall ``: undefine every macro that the sources define (#538).

        One event says so, not one per name: the names depend on the units
        before this one, and `update` replays it without reading this one."""
        frame = next((frame for frame in reversed(self._cond) if not frame.selected), None)
        under = self._under("") if frame is None else None
        changes = self.macros.undefineall_changes()
        for name, macro in changes.items():
            if macro is not None and not self._is_decided(name):
                # Defined behind it only if an earlier unit left it defined.
                state, _ = self._touched.get(name, (self.macros.tested(name), None))
                self._pp.macro_tests.setdefault(name, state)
            self._change("undefineall", name, macro)
        event = MacroEvent(
            op="undefineall", name="", skipped=frame is not None, under=under, where=self._where()
        )
        for name in self.macros.texts.known.keys() - self._states.keys():
            self._states[name] = self._start_state(name)
        self._set(event)
        self._pp.retested.update("*" if self._tested else "")
        if self._cond:
            here = self._cond[-1]
            for name in sorted(
                {n for f in self._cond for n in f.sets} - self.macros.options.keys()
            ):
                here.sets[name] = False
                here.names[name] = self._under("") is not None
        self._all_decided |= frame is None and under is None
        if event.where is None:
            self._all_certain = True
            self._states = {
                n: s if n in self.macros.options else None for n, s in self._states.items()
            }
        for outer in self._cond:
            outer.touched.add("*")
            outer.last = {"*"} if outer is self._cond[-1] else set()
        if frame is None:
            self._all_settled = True
        else:
            frame.changed = frame.cleared = True
            options = self.macros.options
            frame.macros = {name: m for name, m in frame.macros.items() if name in options}

    def _count_units(
        self, expanded: str, parts: Sequence[tuple[str, str, tuple[str, ...]]]
    ) -> None:
        """Count design-unit keywords of a kept line a compile skips (#408),
        in the text its macro uses stand for (#442).

        *expanded* is the line's output; *parts* is what it was expanded from:
        each source text, what that starts inside of, and the macros whose text
        it is part of. The keywords go to the innermost frame on a branch
        normal evaluation skips: that frame's branch holds the line whichever
        branches the frames inside it pick."""
        words: list[str] = []
        if _UNIT_HINT_RE.search(expanded):
            words = _unit_words("".join(self._code_text(*part) for part in parts), parts[0][1])
        for frame in reversed(self._cond):
            if not frame.selected:
                if not frame.kept:
                    frame.kept = True
                    self._pp.ambiguous_conditionals.append(
                        (frame.file, frame.line, frame.directive)
                    )
                for word in words:
                    closer = _UNIT_OPENERS.get(word)
                    if closer is not None:
                        frame.units[closer] = frame.units.get(closer, 0) + 1
                    else:
                        frame.units[word] = frame.units.get(word, 0) - 1
                return

    def _end_branch(self, frame: _Frame) -> None:
        """Warn if the branch closing now is a skipped one that a design unit
        crosses: both-branches text then opens or closes a unit twice (#408)."""
        units, frame.units = frame.units, {}
        crossing = [(closer, count) for closer, count in units.items() if count]
        if not crossing:
            return
        closer, count = crossing[0]
        opener = _UNIT_CLOSERS[closer]
        if count < 0:
            what = f"closes a design unit it does not open (`{closer}` without `{opener}`)"
        else:
            what = f"opens a design unit it does not close (`{opener}` without `{closer}`)"
        branch = (
            f"the `{frame.directive.split()[0][1:]} branch"
            if not frame.branch
            else f"the {frame.branch} branch (line {frame.branch_line})"
        )
        self._pp.structural_conditionals.append((frame.file, frame.line, frame.directive))
        self._pp.warnings.append(
            f"{frame.file}:{frame.line}: {frame.directive}: both-branches mode keeps {branch}, "
            f"which a compile without defines skips, and it {what}; pass the compile's "
            "defines (-D NAME or +define+NAME) to pick one branch"
        )

    def _emitting(self) -> bool:
        return all(not f.dead and (f.selected or (f.ambiguous and not f.never)) for f in self._cond)

    def _ambiguous(self) -> bool:
        return any(f.ambiguous and not f.selected for f in self._cond if not f.dead)

    def _emit_blanks(self, relpath: str, line: int, count: int) -> None:
        for offset in range(count):
            self._out.append("")
            self._pp.line_map.append(LineOrigin(file=relpath, line=line + offset))

    # -- directives --------------------------------------------------------------

    def _handle_define(self, raw: str, relpath: str, line: int) -> None:
        after = raw.index("`define") + len("`define")
        match = _NAME_RE.match(raw, _blank_end(raw, after))
        if match is None:
            self._pp.warnings.append(f"{relpath}:{line}: malformed `define ignored")
            return
        name = match.group()
        # IEEE 1800 22.5.1: a comment in the macro text is not part of the
        # substituted text; kept, a trailing `// ...` would swallow the rest
        # of every line the macro is used on (the `;` after it, for one).
        # Stripped before the parameters are read, which it may also sit among.
        rest = _strip_comments(raw[match.end() :])
        params: list[tuple[str, str | None]] | None = None
        if rest.startswith("("):  # function-like only when '(' touches the name
            inner, length = _scan_parens(rest)
            if inner is None:
                self._pp.warnings.append(
                    f"{relpath}:{line}: unterminated `define parameter list ignored"
                )
                return
            params = []
            if inner.strip():
                for piece in _split_top_commas(inner):
                    pname, sep, default = piece.partition("=")
                    params.append((pname.strip(), default.strip() if sep else None))
            rest = rest[length:]
        body = rest.strip()
        macro = MacroDef(name=name, params=params, body=body, file=relpath, line=line)
        self._pp.macro_defs.append(macro)
        self._set(self._change("define", name, macro))

    def _handle_conditional(self, name: str, arg: str, relpath: str, line: int) -> None:
        self._switch_branch(name, arg, relpath, line)
        if self.branch_mode == "both":
            self._branches = tuple(test for frame in self._cond for test in frame.tests)

    def _switch_branch(self, name: str, arg: str, relpath: str, line: int) -> None:
        if name in ("ifdef", "ifndef"):
            dead = not self._emitting()
            true, decided, directive = self._test(name, arg, relpath, line, dead)
            selected = true if name == "ifdef" else not true
            resolved = self._resolved is None or (relpath, line, directive) in self._resolved
            ambiguous = self.branch_mode == "both" and not (decided or dead or resolved)
            if resolved and not dead:
                self._pp.resolved_conditionals.append((relpath, line, directive))
            self._cond.append(
                _Frame(
                    dead=dead,
                    selected=selected,
                    ever_selected=selected,
                    ambiguous=ambiguous,
                    resolved=resolved,
                    file=relpath,
                    line=line,
                    directive=directive,
                    branch_line=line,
                    row=len(self._out),
                    tests=(self._branch_test(directive, decided, name == "ifdef", true),),
                    once=(ambiguous or resolved) and selected and self._is_guard(directive),
                    unsure=self._is_unsure(directive, decided),
                )
            )
            return
        if not self._cond:
            self._pp.warnings.append(f"{relpath}:{line}: `{name} without matching `ifdef")
            return
        frame = self._cond[-1]
        if frame.units:
            self._end_branch(frame)
        if name != "endif":
            if frame.is_read():
                frame.before.append(_with_tested(frame))
            if frame.guards():  # but no include guard: the branch is a condition
                names = tuple(n for n in frame.sets if frame.directive != f"`ifndef {n}")
                if names:
                    self.macros.loosen(names)
                    self._pp.macro_events.append(MacroEvent("loosen", "", names=names))
            frame.sets = {}
            frame.once, frame.last = False, set()
        frame.macros, frame.cleared = {}, False  # an `elsif is not tested in the branch before it
        if name != "endif":  # the test of the branch that ends here fails
            last = frame.tests[-1]
            frame.tests = (*frame.tests[:-1], last._replace(holds=not last.holds))
        if name == "elsif":
            true, decided, frame.branch = self._test(name, arg, relpath, line, frame.dead)
            frame.selected = not frame.ever_selected and true
            frame.ever_selected |= frame.selected
            frame.ambiguous |= self.branch_mode == "both" and not (
                decided or frame.dead or frame.resolved
            )
            frame.never = decided and not true
            frame.unsure |= self._is_unsure(frame.branch, decided)
            frame.tests += (self._branch_test(frame.branch, decided, True, true),)
            frame.branch_line = line
        elif name == "else":
            frame.selected = not frame.ever_selected
            frame.ever_selected = True
            frame.never = False
            frame.branch, frame.branch_line = "`else", line
        else:  # endif
            if frame.resolved and not frame.dead:
                known = (frame.file, frame.line, frame.directive)
                self._pp.resolved_rows.append((frame.row, len(self._out), known))
            self._close(self._cond.pop())

    def _is_guard(self, directive: str) -> bool:
        """Whether *directive*, which is read now, is that of an include guard: an
        `` `ifndef `` of macros that no source has defined so far, one of which its only
        branch defines. Every compile reads such a branch (#771)."""
        guard = directive.partition("`ifndef ")[2]
        names = _names(guard)
        if not names or re.search(r"[!&>]", guard) or not _defines_one_of(names, *self._reading):
            return False
        for name in names:
            if name not in self._states:
                self._states[name] = self._start_state(name)
            if (state := self._states[name]) is not None:
                self._pp.macro_states.setdefault(name, state)
        texts = self.macros.texts.known
        return not any(name in self.macros.plain or name in texts for name in names)

    def _is_unsure(self, directive: str, decided: bool) -> bool:
        """Whether :meth:`_branch_test` goes by what a conditional in an open branch has
        set last, which not every compile that reads the branch has (#771)."""
        names = _names(directive.partition(" ")[2])
        return not decided and not all(any(f.has_set(n) for f in self._cond) for n in names)

    def _branch_test(self, directive: str, decided: bool, holds: bool, default: bool) -> BranchTest:
        """The test of a *directive*, as warnings name it (`` `ifdef NAME``). It is decided
        also if the skipped branches open here set every macro in it (#737): behind an
        `` `undef X`` in the branch of `` `ifdef X``, X is not what the branch tests."""
        condition = directive.partition(" ")[2]
        names = _names(condition)
        decided = decided or (
            bool(names) and all(any(name in f.macros for f in self._cond) for name in names)
        )
        return BranchTest("" if decided else condition, holds, default)

    def _test(
        self, name: str, arg: str, relpath: str, line: int, dead: bool
    ) -> tuple[bool, bool, str]:
        """Evaluate the condition *arg* of the directive *name*.

        Returns whether it is true with the macros defined here (as
        :meth:`_defined` has them), whether that is decided whatever the
        undefined names are (a plain name is, once defined), and the directive
        as warnings name it. Every name in it is recorded as tested (#446),
        unless the conditional is *dead*."""
        if not arg.startswith(("(", "!")):
            tested = _NAME_RE.search(arg)
            if tested is None:
                self._pp.warnings.append(f"{relpath}:{line}: `{name} without a macro name")
                return False, False, f"`{name}"
            return *self._defined(tested.group(0), dead), f"`{name} {tested.group(0)}"
        condition = _read_condition(arg, 0)
        directive = f"`{name} {condition.text}"
        if condition.problem:
            if not dead:
                if self.branch_mode == "both":
                    kept = "is used, the others are kept only as alternatives"
                    skipped = "is kept only as an alternative"
                else:
                    kept, skipped = "is used", "is skipped"
                self._pp.warnings.append(
                    f"{relpath}:{line}: {directive}: cannot read the condition "
                    f"({condition.problem}); it counts as false, so the `{name} branch "
                    f"{kept if name == 'ifndef' else skipped}"
                )
            return False, False, directive
        known: dict[str, bool | None] = {}
        now: dict[str, bool | None] = {}
        for item in condition.postfix:
            if item not in _EXPR_PRECEDENCE and item not in known:
                now[item], decided = self._defined(item, dead)
                known[item] = True if decided else None
        value = _evaluate(condition.postfix, known)
        if value is not None:
            return value, True, directive
        return bool(_evaluate(condition.postfix, now)), False, directive

    def _handle_include(
        self, arg: str, path: Path, relpath: str, line: int, include_stack: tuple[Path, ...]
    ) -> None:
        origin = LineOrigin(file=relpath, line=line, ambiguous=self._ambiguous())
        if "`" in arg:  # `include `MY_HEADER
            # Not the standard's reading, but `include "`DIR/x.svh" is in use,
            # and the header would be missing.
            arg = self._expand(arg, origin, stack=(), in_strings=True)
        match = _INCLUDE_ARG_RE.search(arg)
        if match is None:
            self._pp.warnings.append(f"{relpath}:{line}: malformed `include ignored")
            return
        path_text = match.group(1) or match.group(2)
        resolved = self._resolve_include(path_text, path.parent)
        event = IncludeEvent(path_text=path_text, file=relpath, line=line, resolved=None)
        self._pp.includes.append(event)
        if resolved is None:
            self._pp.retested.update("*" if self._tested else "")
            self._pp.warnings.append(f'{relpath}:{line}: cannot resolve `include "{path_text}"')
            return
        if not self._within_allowed(resolved):
            # A `..`/absolute include path that resolved to a real file outside
            # the build root (and outside every configured incdir) would splice
            # (and disclose) out-of-tree source; drop it rather than read it (#68).
            self._pp.warnings.append(
                f'{relpath}:{line}: `include "{path_text}" escapes the build root, skipped'
            )
            return
        header_rel = self._relpath(resolved)
        event.resolved = header_rel  # the INCLUDES edge is real even if not spliced
        if resolved in include_stack:
            self._pp.warnings.append(f"{relpath}:{line}: include cycle via {path_text} skipped")
            return
        if len(include_stack) >= self.max_include_depth:
            self._pp.warnings.append(f"{relpath}:{line}: include depth limit reached")
            return
        self._pp.included_relpaths.add(header_rel)
        try:
            data = resolved.read_bytes()
        except OSError as exc:
            self._pp.header_hashes[header_rel] = header_hash(None)
            self._pp.warnings.append(f"{relpath}:{line}: cannot read {path_text}: {exc}")
            return
        # Of the content in use, so an edit from here on is a change. Read more
        # than once, the first counts: a later one that differs is one too.
        self._pp.header_hashes.setdefault(header_rel, header_hash(data))
        text = io.TextIOWrapper(io.BytesIO(data), errors="replace").read()  # as `read_text`
        self._process(resolved, header_rel, text, include_stack=(*include_stack, resolved))

    def include_targets(self, path: Path, text: str | None = None) -> list[str]:
        """The files that *path*'s `` `include `` directives name, as relpaths (#443).

        A cheap lexical scan, without expansion: directives in comments and
        strings are ignored, conditionals are not evaluated (a directive in
        either branch counts), and `` `include `MACRO `` is skipped. An
        `` `include `` in the text of a `` `define `` counts: a use of the
        macro includes the file (#433). Each
        target is resolved by the same search as :meth:`preprocess`; a
        target that does not resolve, or escapes the build root, is left out.
        Returned in order of first appearance, without duplicates."""
        path = path.resolve()
        if text is None:
            text = path.read_text(errors="replace")
        found: list[str] = []
        lines = text.splitlines()
        for raw, scan in zip(lines, _scan_lines(lines), strict=True):
            for column, name in scan.words:
                if name != "include":
                    continue
                token, _ = _include_token(raw, column + len("`include"))
                match = _INCLUDE_ARG_RE.match(token.strip())
                if match is None:
                    continue
                resolved = self._resolve_include(match.group(1) or match.group(2), path.parent)
                if resolved is None or not self._within_allowed(resolved):
                    continue
                relpath = self._relpath(resolved)
                if relpath not in found:
                    found.append(relpath)
        return found

    def find_include(self, path_text: str, directory: str) -> str | None:
        """The relpath of what `` `include "path_text" `` in a file of *directory*
        (a relpath) reads now, or None (#543)."""
        resolved = self._resolve_include(path_text, (self.base / directory).resolve())
        if resolved is None or not self._within_allowed(resolved):
            return None
        return self._relpath(resolved)

    def _resolve_include(self, path_text: str, includer_dir: Path) -> Path | None:
        key = (includer_dir, path_text)
        if key in self._include_cache:
            return self._include_cache[key]
        resolved: Path | None = None
        # Explicit incdirs win over the auto-discovered fallback; the loop stops
        # at the first hit, so an already-resolvable include never stats the
        # auto dirs.
        for directory in [includer_dir, *self.incdirs, *self.auto_incdirs]:
            candidate = (directory / path_text).resolve()
            if candidate.is_file():
                resolved = candidate
                break
        self._include_cache[key] = resolved
        return resolved

    def _within_allowed(self, path: Path) -> bool:
        """True if *path* is inside the build root or any configured incdir.

        Confines ``\\`include`` resolution so a crafted ``..``/absolute path
        cannot reach out-of-tree source, while still honoring incdirs the
        operator explicitly trusted (e.g. shared vendor headers); see #68.
        Filelist ``+incdir+`` dirs are already root-contained at parse time.
        """
        return any(within_root(path, root) for root in (self.base, *self.incdirs))

    # -- macro expansion -----------------------------------------------------------

    def _expand(
        self,
        text: str,
        origin: LineOrigin,
        stack: tuple[str, ...],
        carried: str = _CODE,
        spans: list[ColumnSpan] | None = None,
        in_strings: bool = False,
    ) -> str:
        """Expand the macro uses of *text*, which starts inside *carried*.

        A ``/* */`` comment is copied as it is: a name in it is no use of the
        macro, nor a dependency on it (#434). So is a string literal, unless
        *in_strings* (#485), but not one in macro quotes, which are left in the
        result if *text* is that of a macro. A directive in an expansion is
        text here: :meth:`_process_segments` reads those that count (#433).
        A use behind ``//`` whose expansion has several lines is copied too,
        or all but the first of them would come out as code. *spans*, if given,
        gets the runs of the result that a macro use moves (#435)."""
        if "`" not in text:
            return text
        out: list[str] = []

        def moved(start: int, stop: int) -> None:
            """The last of *out* stands for the use at *start* up to *stop*."""
            if spans is not None:
                size = sum(map(len, out[:-1]))
                spans.append(ColumnSpan(size, start, fixed=True))
                spans.append(ColumnSpan(size + len(out[-1]), stop, fixed=False))

        pos = 0
        special = carried or '"' in text or "/*" in text or "//" in text
        scan = _scan(text, carried) if special else _PLAIN_SCAN
        copied = list(scan.comments)
        if special and not in_strings:
            copied += _literals(text, scan)
        while True:
            match = _MACRO_USE_RE.search(text, pos)
            if match is None:
                out.append(text[pos:])
                break
            end = next((e for b, e in copied if b <= match.start() < e), None)
            if end is not None:
                out.append(text[pos:end])
                pos = end
                continue
            out.append(text[pos : match.start()])
            name = match.group(1)
            pos = match.end()
            if name == "__FILE__":
                out.append(f'"{origin.file}"')
                moved(match.start(), pos)
                continue
            if name == "__LINE__":
                out.append(str(origin.line))
                moved(match.start(), pos)
                continue
            if name in STANDARD_DIRECTIVES or name in _PREPROC_DIRECTIVES or name in stack:
                out.append(match.group(0))  # passthrough / recursion guard
                continue
            macro = self._macro(name)
            self._note_expand(name)
            if macro is None:
                self._pp.macro_uses.append(
                    MacroUse(
                        name=name,
                        file=origin.file,
                        line=origin.line,
                        macro=None,
                        ambiguous=origin.ambiguous,
                    )
                )
                out.append(match.group(0))  # leave for tree-sitter's error tolerance
                continue
            replacement, pos = self._expand_one(macro, text, pos, origin)
            if len(stack) >= self.max_expansion_depth:
                self._pp.warnings.append(
                    f"{origin.file}:{origin.line}: macro expansion depth limit at `{name}"
                )
            else:
                replacement = self._expand(
                    replacement, origin, stack=(*stack, name), in_strings=in_strings
                )
            if not stack:
                replacement = replacement.replace(_MACRO_QUOTE, '"')
            if "\n" in replacement and any(b <= match.start() < e for b, e in scan.remarks):
                replacement = text[match.start() : pos]
            out.append(replacement)
            moved(match.start(), pos)
        return "".join(out)

    def _code_text(self, text: str, carried: str, stack: tuple[str, ...]) -> str:
        """*text* with the macro uses in its code expanded, as :meth:`_expand`
        does, but not those in a string literal: a quote in such a macro's text
        would make code of the rest of the string (#442). Records nothing."""
        if "`" not in text:
            return text
        out: list[str] = []
        pos = 0
        for start, name in _scan(text, carried).words:
            macro = self._expandable(name, stack) if start >= pos else None
            if macro is None:
                continue
            body, end, _ = _substitute(macro, text, start + 1 + len(name))
            if body is None:
                continue
            if len(stack) < self.max_expansion_depth:
                body = self._code_text(body, _CODE, (*stack, name))
            out += (text[pos:start], body)
            pos = end
        return "".join(out) + text[pos:]

    def _expandable(self, name: str, stack: tuple[str, ...]) -> MacroDef | None:
        """The macro a use of *name* expands, inside the macros of *stack*."""
        if name in STANDARD_DIRECTIVES or name in _PREPROC_DIRECTIVES or name in stack:
            return None
        return self._macro(name)

    def _holds_directive(
        self, text: str, words: Sequence[tuple[int, str]], stack: tuple[str, ...]
    ) -> bool:
        """True if *text* (its backtick *words*) names a preprocessor directive,
        itself or through the macros it uses (#433). Records nothing."""
        skip = 0
        for start, name in words:
            if name in _PREPROC_DIRECTIVES:
                return True
            if start < skip or len(stack) >= self.max_expansion_depth:
                continue
            macro = self._expandable(name, stack)
            if macro is None:
                continue
            body, skip, _ = _substitute(macro, text, start + 1 + len(name))
            if (
                body is not None
                and "`" in body
                and self._holds_directive(body, _scan(body).words, (*stack, name))
            ):
                return True
        return False

    def _expand_one(
        self, macro: MacroDef, text: str, pos: int, origin: LineOrigin
    ) -> tuple[str, int]:
        """Substitute one use of *macro* found at *pos*; returns (text, new pos)."""
        body, pos, problems = _substitute(macro, text, pos)
        for problem in problems:
            self._pp.warnings.append(f"{origin.file}:{origin.line}: {problem}")
        self._pp.macro_uses.append(
            MacroUse(
                name=macro.name,
                file=origin.file,
                line=origin.line,
                macro=None if body is None else macro,
                ambiguous=origin.ambiguous,
            )
        )
        return f"`{macro.name}" if body is None else body, pos

    def _relpath(self, path: Path) -> str:
        """POSIX path relative to the build root; may contain ``..``."""
        return Path(os.path.relpath(path, self.base)).as_posix()


class _Piece(NamedTuple):
    """A run of kept code of one line (:meth:`Preprocessor._process_segments`)."""

    column: int
    text: str  # expanded
    ambiguous: bool
    branches: tuple[BranchTest, ...]
    spans: list[ColumnSpan]  # where *text* comes from (#435)


class _Scan(NamedTuple):
    """One source line as the preprocessor reads it (#422, #434).

    ``before`` / ``after`` say what the line starts and ends inside of:
    :data:`_CODE`, :data:`_COMMENT` or :data:`_STRING`."""

    before: str
    start: int  # column where what it starts inside of ends (or the line does)
    whole: bool  # nothing on the line is outside what it starts inside of
    words: Sequence[tuple[int, str]]  # (column of the backtick, name), in order
    comments: Sequence[tuple[int, int]]  # /* */ comments, as column ranges
    remarks: Sequence[tuple[int, int]]  # // comments, likewise
    after: str


_PLAIN_SCAN = _Scan(_CODE, 0, False, (), (), (), _CODE)


def _scan(text: str, before: str = _CODE) -> _Scan:
    """The backtick words of *text* outside strings and comments, its block
    comments, and what it ends inside of. *text* starts inside *before*."""
    words: list[tuple[int, str]] = []
    comments: list[tuple[int, int]] = []
    remarks: list[tuple[int, int]] = []
    start = 0
    if before == _COMMENT:
        close = text.find("*/")
        if close < 0:
            return _Scan(before, len(text), True, words, [(0, len(text))], remarks, _COMMENT)
        start = close + 2
        comments.append((0, start))
    elif before == _STRING:
        rest = _STRING_REST_RE.match(text)
        assert rest is not None  # it matches the empty string
        if not rest["close"]:
            after = _STRING if text.rstrip().endswith("\\") else _CODE
            return _Scan(before, len(text), True, words, comments, remarks, after)
        start = rest.end()
    pos = start
    after = _CODE
    while (token := _LINE_TOKEN_RE.search(text, pos)) is not None:
        pos = token.end()
        if token["word"] is not None:
            words.append((token.start(), token["word"]))
        elif token[0] == "//":
            pos = text.find("\n", pos)
            remarks.append((token.start(), len(text) if pos < 0 else pos))
            if pos < 0:
                break
        elif token[0] == "/*":
            close = text.find("*/", pos)
            pos = len(text) if close < 0 else close + 2
            comments.append((token.start(), pos))
            if close < 0:
                after = _COMMENT
        elif (
            token["close"] == "" and text.rstrip().endswith("\\") and not text[pos:].strip(" \t\\")
        ):  # a string literal continued on the next line
            pos = len(text)
            after = _STRING
    return _Scan(before, start, False, words, comments, remarks, after)


def _literals(text: str, scan: _Scan) -> list[tuple[int, int]]:
    """The string literals of *text* (its *scan*), as column ranges: IEEE 1800
    22.5.1 substitutes no macro there (#485).

    Not a string in macro quotes, nor one that is not closed, as nothing says
    where it ends; but one that goes on in the next line."""
    found = [(0, scan.start)] if scan.before == _STRING else []
    for token in _LITERAL_RE.finditer(text, scan.start):
        if token["string"] is not None and (token["close"] or scan.after == _STRING):
            found.append(token.span())
    return found


def _scan_lines(lines: Sequence[str]) -> list[_Scan]:
    """Scan the lines of one file, carrying comments and strings across them.

    This is the one place that decides what is inside a comment; it does not
    depend on macros or conditionals. IEEE 1800 22.6: a skipped branch still
    follows the lexical conventions for comments and strings, so a comment
    opened there hides the directives in it like any other."""
    scans: list[_Scan] = []
    state = _CODE
    for raw in lines:
        if state or "`" in raw or "/*" in raw or "\\" in raw:
            scans.append(_scan(raw, state))
            state = scans[-1].after
        else:
            scans.append(_PLAIN_SCAN)
    return scans


def _defines_one_of(
    names: Sequence[str], lines: Sequence[str], scans: Sequence[_Scan], at: int
) -> bool:
    """Whether the `` `ifndef `` in ``lines[at]`` has one branch, and a `` `define `` of one
    of *names* directly in it."""
    words = list(scans[at].words) if at < len(lines) else []
    while words and words[0][1] != "ifndef":
        words.pop(0)
    words, depth, found = words[1:], 1, False
    while at < len(lines):
        count = 1
        for start, word in words:
            if word in ("ifdef", "ifndef"):
                depth += 1
            elif word == "endif":
                depth -= 1
                if not depth:
                    return found
            elif word in ("else", "elsif") and depth == 1:
                return False
            elif word == "define":  # its text is the rest of the line
                name = _NAME_RE.match(lines[at], _blank_end(lines[at], start + len("`define")))
                found |= depth == 1 and name is not None and name.group() in names
                count = _join_continued(lines[at], lines, at)[1]
                break
        at += count
        words = list(scans[at].words) if at < len(lines) else []
    return False


def _blank_end(text: str, pos: int) -> int:
    """The first position from *pos* on past whitespace and block comments."""
    match = _BLANK_RE.match(text, pos)
    return match.end() if match is not None else pos


def _join_continued(raw: str, lines: Sequence[str], index: int) -> tuple[str, int]:
    """*raw*, the text of ``lines[index]``, joined with the lines its trailing
    backslashes continue it on, and how many lines that is: the text of a
    `` `define `` on it goes on to the last of them."""
    count = 1
    while raw.rstrip().endswith("\\") and index + count < len(lines):
        raw = raw.rstrip()[:-1] + "\n" + lines[index + count]
        count += 1
    return raw, count


class _Condition(NamedTuple):
    """The expression of an `` `ifdef `` / `` `ifndef `` / `` `elsif `` (#453)."""

    text: str  # on one line, without comments
    postfix: Sequence[str]  # macro names and operators, operands first
    problem: str  # why it cannot be read, else ""
    end: int  # where it ends
    cut: bool  # the text ended before it did


def _read_condition(text: str, pos: int) -> _Condition:
    """Read the parenthesised expression at *pos* of *text* (#453).

    IEEE 1800-2023 22.6: macro names, ``!``, ``&&``, ``||``, ``->``, ``<->``
    and parentheses. It ends with the ``)`` that closes it, readable or not.
    One that a ``;``, a preprocessor directive or the end of *text* comes
    before ends with the line that holds the last of it that could be read,
    so none of it is taken for code. A ``!`` without the parentheses ends
    behind its operand. Nesting is not recursion: the input sets its depth."""
    if text[pos] == "!":
        at = pos
        while (token := _EXPR_TOKEN_RE.match(text, at)) and (token["blank"] or token[0] == "!"):
            at = token.end()
        if token is not None and token[0] == "(":
            at = _read_condition(text, at).end
        elif token is not None and token["name"]:
            at = token.end()
        problem = "an expression must stand in parentheses"
        return _Condition(_one_line(text[pos:at]), (), problem, at, False)
    postfix: list[str] = []
    pending: list[str] = []  # operators and open parentheses, innermost last
    problem = ""
    operand = True  # a macro name (or what may precede one) comes next
    depth = 0
    at = read = pos  # up to here it is scanned, and could be read
    while (token := _EXPR_TOKEN_RE.match(text, at)) is not None and not token["end"]:
        at = token.end()
        word = token[0]
        if token["blank"]:
            continue
        depth += (word == "(") - (word == ")")
        if problem:
            pass
        elif operand and token["name"]:
            postfix.append(word)
            operand = False
        elif operand and word in ("(", "!"):
            pending.append(word)
        elif operand:
            problem = f"expected a macro name before {word!r}"
        elif word == ")":
            while pending[-1] != "(":
                postfix.append(pending.pop())
            pending.pop()
        elif token["op"] and word not in ("(", "!"):
            binds = _EXPR_PRECEDENCE[word]
            while (top := _EXPR_PRECEDENCE[pending[-1]]) > binds or top == binds > 1:
                postfix.append(pending.pop())
            pending.append(word)
            operand = True
        else:
            problem = f"expected an operator before {word!r}"
        if not problem:
            read = at
        if depth == 0:
            return _Condition(_one_line(text[pos:at]), postfix, problem, at, False)
    rest = _EXPR_REST_RE.match(text, read)
    end = rest.end() if rest is not None else read
    problem = problem or "no ')' closes it"
    return _Condition(_one_line(text[pos:end]), postfix, problem, end, token is None)


def _one_line(text: str) -> str:
    """The expression *text* on one line, without comments."""
    return " ".join(re.sub(r"\\[ \t]*\n", " ", _strip_comments(text)).split())


def _evaluate(postfix: Sequence[str], names: Mapping[str, bool | None]) -> bool | None:
    """The value of a readable expression (:func:`_read_condition`) (#453).

    None is a name that may or may not be defined; the result is None if it
    depends on one: ``A || B`` is true once either is, ``A && B`` is not."""
    stack: list[bool | None] = []
    for item in postfix:
        if item not in _EXPR_PRECEDENCE:
            stack.append(names[item])
            continue
        right = stack.pop()
        if item == "!":
            stack.append(None if right is None else not right)
            continue
        left = stack.pop()
        if item == "<->":
            stack.append(None if left is None or right is None else left == right)
            continue
        if item == "->":  # A -> B is !A || B
            left = None if left is None else not left
        settles = item != "&&"  # the operand value that decides || (or &&)
        if left is settles or right is settles:
            stack.append(settles)
        else:
            stack.append(None if left is None or right is None else not settles)
    return stack[0]


def _condition_token(raw: str, pos: int) -> tuple[str, int]:
    """The condition of the directive ending at *pos*, a macro name or an
    expression (#453), and where it ends. Empty, ending at *pos*, if neither
    follows."""
    start = _blank_end(raw, pos)
    if raw.startswith(("(", "!"), start):
        end = _read_condition(raw, start).end
        return raw[start:end], end
    found = _ARG_NAME_RE.match(raw, start)
    return ("", pos) if found is None else (found.group(1), found.end())


def _join_condition(lines: list[str], scans: list[_Scan], index: int) -> None:
    """Move an expression that goes on past ``lines[index]`` onto that line, in
    place (#453), so that everything else reads conditions within one line.

    The lines it leaves are blank up to its end: what follows it there keeps
    its line and column. Only the last directive of a line can be open, and
    only the lines up to the next directive are looked at."""
    acted = [(start, name) for start, name in scans[index].words if name in _PREPROC_DIRECTIVES]
    if not acted or acted[-1][1] not in _TESTING_DIRECTIVES:
        return
    if any(name == "define" for _, name in acted):
        return  # part of the macro's text
    line = lines[index]
    behind = acted[-1][0] + 1 + len(acted[-1][1])
    start = _blank_end(line, behind)
    if line.startswith("(", start):
        if not _read_condition(line, start).cut:
            return
    elif start < len(line) and not line.startswith("//", start):
        return  # a macro name, say
    last = index + 1
    while last < len(lines) and not any(w in _PREPROC_DIRECTIVES for _, w in scans[last].words):
        last += 1
    text = "\n".join(lines[index : last + 1])
    start = behind
    while (blank := _EXPR_TOKEN_RE.match(text, start)) is not None and blank["blank"]:
        start = blank.end()
    if not text.startswith("(", start):
        return  # no condition at all
    condition = _read_condition(text, start)
    stop = index + text.count("\n", 0, condition.end)
    if stop == index:
        return
    column = condition.end - text.rindex("\n", 0, condition.end) - 1
    lines[index] = f"{line[:behind]} {condition.text}"
    lines[index + 1 : stop] = [""] * (stop - index - 1)
    lines[stop] = " " * column + lines[stop][column:]
    state = scans[index].before
    for at in range(index, stop + 1):
        scans[at] = _scan(lines[at], state)
        state = scans[at].after


def _include_token(raw: str, pos: int, in_macro: bool = False) -> tuple[str, int]:
    """What the `` `include `` ending at *pos* names, and where that ends: a
    path in its quotes or brackets, or a macro use with its arguments. Empty,
    ending at *pos*, if nothing of the kind follows. The text of a macro
    (*in_macro*) may have the path in macro quotes, given as plain ones."""
    found = _INCLUDE_TOKEN_RE.match(raw, _blank_end(raw, pos))
    if found is None or (found["macro_quote"] and not in_macro):
        return "", pos
    end = found.end()
    if found["macro_quote"]:
        return raw[found.start() : end].replace(_MACRO_QUOTE, '"'), end
    if found["macro"] is not None:
        rest = raw[end:].lstrip(" \t")
        if rest.startswith("(") and (used := _scan_parens(rest)[1]):
            end = len(raw) - len(rest) + used
    return raw[found.start() : end], end


def _unit_words(text: str, carried: str) -> list[str]:
    """The design-unit keywords of *text*, outside comments and strings (#408).

    *text* starts inside *carried* (see :class:`_Scan`). Keywords that
    open nothing are left out: ``virtual interface`` (a type), the
    ``interface`` of ``interface class``, and ``typedef class`` / ``extern
    module`` forward declarations."""
    if carried:
        text = text[_scan(text, carried).start :]
    words = [w for w in _WORD_TOKEN_RE.findall(_strip_comments(text)) if w[0] not in '"\\']
    found: list[str] = []
    for index, word in enumerate(words):
        if word not in _UNIT_OPENERS and word not in _UNIT_CLOSERS:
            continue
        before = words[index - 1] if index else ""
        after = words[index + 1] if index + 1 < len(words) else ""
        if before in ("typedef", "extern") or (
            word == "interface" and (before == "virtual" or after == "class")
        ):
            continue
        found.append(word)
    return found


def _needs_segments(
    raw: str, match: re.Match[str] | None, directives: Sequence[tuple[int, str]]
) -> bool:
    """True if *raw* holds a directive the line-start reading would miss, or
    code it would drop (#422, #432).

    That is a preprocessor directive after code, after a comment or after
    another directive, or code after a line-start one. A lone directive at
    the start of the line, followed by nothing but comments, keeps the
    line-start path. So does an `` `undef `` or `` `include `` whose argument
    is not readable as one: nothing says where it ends.
    """
    acted = sum(name in _PREPROC_DIRECTIVES for _, name in directives)
    if not acted:
        return False
    first_start, first = directives[0]
    if match is None or match.start(1) - 1 != first_start:
        return True  # code, or a comment, before the first directive
    if first not in _PREPROC_DIRECTIVES or acted > 1:
        return True
    end = match.end()
    if first == "include":
        token, end = _include_token(raw, end)
        if not token:
            return False
    elif first in _TESTING_DIRECTIVES:
        _, end = _condition_token(raw, end)
    elif first not in ("else", "endif", "undefineall"):
        found = _ARG_NAME_RE.match(raw, _blank_end(raw, end))
        if found is not None:
            end = found.end()
        elif first == "undef":
            return False
    return bool(_strip_comments(raw[end:]).strip())


def _directive_before(ahead: Sequence[tuple[int, str]], rest: int) -> bool:
    """True if a preprocessor directive stands before the last *rest* characters
    of the line whose words *ahead* holds, next one last (#433)."""
    for left, word in reversed(ahead):
        if left <= rest:
            break
        if word in _PREPROC_DIRECTIVES:
            return True
    return False


def _substitute(macro: MacroDef, text: str, pos: int) -> tuple[str | None, int, list[str]]:
    """The text one use of *macro* stands for: *pos* is just behind its name in
    *text*. Returns that text (None: the arguments are not readable), where
    the use ends, and what is wrong with it."""
    body = macro.body
    problems: list[str] = []
    if macro.params is not None:
        while pos < len(text) and text[pos] in " \t":
            pos += 1
        inner, length = _scan_parens(text[pos:]) if text[pos : pos + 1] == "(" else (None, 0)
        if inner is None:
            problems.append(
                f"`{macro.name} arguments must open and "
                "close on the invocation line; left unexpanded"
            )
            return None, pos, problems
        pos += length
        args = [a.strip() for a in _split_top_commas(inner)] if inner.strip() else []
        if len(args) > len(macro.params):
            problems.append(f"too many arguments for `{macro.name}")
            args = args[: len(macro.params)]
        bindings: dict[str, str] = {}
        for index, (pname, default) in enumerate(macro.params):
            if index < len(args) and args[index]:
                bindings[pname] = args[index]
            elif default is not None:
                bindings[pname] = default
            else:
                problems.append(f"missing argument {pname!r} for `{macro.name}")
                bindings[pname] = ""
        if bindings:
            # Substitute all parameters in one pass so an argument value that
            # happens to contain another parameter's name is never re-expanded.
            pattern = re.compile("|".join(rf"\b{re.escape(p)}\b" for p in bindings))
            body = pattern.sub(lambda m: bindings[m.group(0)], body)
    # Best-effort macro operators: stringification and token pasting. The macro
    # quotes stay (_MACRO_QUOTE).
    texts = body.replace('`\\`"', '\\"').split(_MACRO_QUOTE)
    body = _MACRO_QUOTE.join(text.replace("``", "") for text in texts)
    return body, pos, problems


def _scan_parens(text: str) -> tuple[str | None, int]:
    """Scan a balanced ``(...)`` at ``text[0]``; returns (inner, chars consumed)."""
    depth = 0
    in_string = False
    for index, char in enumerate(text):
        if in_string:
            if char == '"' and text[index - 1] != "\\":
                in_string = False
        elif char == '"':
            in_string = True
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return text[1:index], index + 1
    return None, 0


def _strip_comments(text: str) -> str:
    """Drop ``//`` and ``/* */`` comments outside string literals.

    A ``//`` comment ends at the newline (a backslash-continued body keeps
    its later lines); a ``/* */`` comment becomes one space so the tokens
    on either side stay apart. An unterminated ``/*`` runs to the end. An
    escaped identifier may hold either, as for :func:`_scan`.
    """
    out: list[str] = []
    index = 0
    in_string = False
    while index < len(text):
        char = text[index]
        if in_string:
            out.append(char)
            if char == "\\" and index + 1 < len(text):
                out.append(text[index + 1])
                index += 2
                continue
            if char == '"':
                in_string = False
            index += 1
        elif char == '"':
            in_string = True
            out.append(char)
            index += 1
        elif char == "\\" and (escaped := _LINE_TOKEN_RE.match(text, index)) is not None:
            out.append(escaped[0])
            index = escaped.end()
        elif text.startswith("//", index):
            newline = text.find("\n", index)
            index = len(text) if newline < 0 else newline
        elif text.startswith("/*", index):
            close = text.find("*/", index + 2)
            index = len(text) if close < 0 else close + 2
            out.append(" ")
        else:
            out.append(char)
            index += 1
    return "".join(out)


def _split_top_commas(text: str) -> list[str]:
    """Split on commas not nested in parens/brackets/braces/strings."""
    pieces: list[str] = []
    depth = 0
    in_string = False
    start = 0
    for index, char in enumerate(text):
        if in_string:
            if char == '"' and text[index - 1] != "\\":
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif char == "," and depth == 0:
            pieces.append(text[start:index])
            start = index + 1
    pieces.append(text[start:])
    return pieces


class PreprocEmitter:
    """Converts preprocessor events into nodes/edges, deduplicated across units.

    Units sharing a header would otherwise re-emit the header's MACRO nodes
    and DEFINES_MACRO/INCLUDES edges; one emitter instance spans the whole
    build and keeps first occurrences only. Minimal FILE nodes are emitted
    for headers so edges never dangle — the pass-2 linker keeps the parser's
    richer FILE node when one exists.
    """

    def __init__(self) -> None:
        self._macro_ids: dict[tuple[str, str, int], str] = {}
        self._used_macro_ids: set[str] = set()
        self._seen_nodes: set[str] = set()
        self._seen_edges: set[tuple[str, str, str]] = set()

    def emit(self, pp: PreprocessedFile, ir: FileIR) -> None:
        """Append *pp*'s MACRO/FILE/INCLUDE_FILE nodes and edges to *ir*. The FILE node
        of the unit names the macros it undefines (``"*"``: all of them, #737), and
        those it sets behind a test of them (#755)."""
        gone = {
            event.name or "*" for event in pp.macro_events if event.op in ("undef", "undefineall")
        }
        for node in ir.nodes[:1]:
            if gone and node.kind is NodeKind.FILE:
                node.attrs["undefines"] = sorted(gone)
            if pp.retested and node.kind is NodeKind.FILE:
                node.attrs["retested"] = sorted(pp.retested)
        for macro in pp.macro_defs:
            macro_id = self._ensure_macro_node(ir, macro)
            self._file_stub(ir, macro.file)
            self._add_edge_once(
                ir, Edge(src=file_node_id(macro.file), dst=macro_id, kind=EdgeKind.DEFINES_MACRO)
            )

        for use in self._aggregate_uses(pp):
            if use.macro is None:
                dst = stub_node_id(NodeKind.MACRO, use.name)
                self._add_node_once(
                    ir,
                    Node(
                        id=dst,
                        kind=NodeKind.MACRO,
                        name=use.name,
                        qualified_name=use.name,
                        attrs={"unresolved": True},
                    ),
                )
            else:
                # Also materializes macros that came from +define+/--define/
                # config rather than a `define in some source file.
                dst = self._ensure_macro_node(ir, use.macro)
            self._file_stub(ir, use.file)
            self._add_edge_once(
                ir,
                Edge(
                    src=file_node_id(use.file),
                    dst=dst,
                    kind=EdgeKind.USES_MACRO,
                    confidence=CONFIDENCE_AMBIGUOUS if use.ambiguous else CONFIDENCE_RESOLVED,
                    attrs={"line": use.line},
                ),
            )

        for event in pp.includes:
            if event.resolved is None:
                dst = stub_node_id(NodeKind.INCLUDE_FILE, event.path_text)
                self._add_node_once(
                    ir,
                    Node(
                        id=dst,
                        kind=NodeKind.INCLUDE_FILE,
                        name=event.path_text,
                        qualified_name=event.path_text,
                        attrs={"unresolved": True},
                    ),
                )
            else:
                dst = file_node_id(event.resolved)
                self._file_stub(ir, event.resolved)
            self._file_stub(ir, event.file)
            self._add_edge_once(
                ir,
                Edge(
                    src=file_node_id(event.file),
                    dst=dst,
                    kind=EdgeKind.INCLUDES,
                    attrs={"line": event.line},
                ),
            )

    def _macro_id(self, macro: MacroDef) -> str:
        key = (macro.file, macro.name, macro.line)
        macro_id = self._macro_ids.get(key)
        if macro_id is None:
            if macro.file:
                macro_id = decl_node_id(macro.file, NodeKind.MACRO, macro.name)
            else:  # +define+/--define/config: no defining file
                macro_id = f"macro:{macro.name}"
            if macro_id in self._used_macro_ids:  # redefinition later in the file
                macro_id = f"{macro_id}@{macro.line}"
            self._used_macro_ids.add(macro_id)
            self._macro_ids[key] = macro_id
        return macro_id

    def _ensure_macro_node(self, ir: FileIR, macro: MacroDef) -> str:
        macro_id = self._macro_id(macro)
        self._add_node_once(
            ir,
            Node(
                id=macro_id,
                kind=NodeKind.MACRO,
                name=macro.name,
                qualified_name=macro.name,
                file=macro.file,
                line_span=(macro.line, macro.line),
                attrs={
                    "body": macro.body,
                    "arity": None if macro.params is None else len(macro.params),
                    **({} if macro.file else {"from_options": True}),
                },
            ),
        )
        return macro_id

    def _aggregate_uses(self, pp: PreprocessedFile) -> list[MacroUse]:
        """First use per (file, macro, ambiguity); repeats add no information."""
        seen: set[tuple[str, str, int | None, bool]] = set()
        firsts: list[MacroUse] = []
        for use in pp.macro_uses:
            key = (
                use.file,
                use.name,
                None if use.macro is None else use.macro.line,
                use.ambiguous,
            )
            if key not in seen:
                seen.add(key)
                firsts.append(use)
        return firsts

    def _file_stub(self, ir: FileIR, relpath: str) -> None:
        self._add_node_once(
            ir,
            Node(
                id=file_node_id(relpath),
                kind=NodeKind.FILE,
                name=relpath.rsplit("/", 1)[-1],
                qualified_name=relpath,
                file=relpath,
            ),
        )

    def _add_node_once(self, ir: FileIR, node: Node) -> bool:
        if node.id in self._seen_nodes:
            return False
        self._seen_nodes.add(node.id)
        ir.nodes.append(node)
        return True

    def _add_edge_once(self, ir: FileIR, edge: Edge) -> None:
        key = (edge.src, edge.dst, edge.kind.value)
        if key not in self._seen_edges:
            self._seen_edges.add(key)
            ir.local_edges.append(edge)
