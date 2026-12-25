"""Parser backend interface.

Design (see ROADMAP.md, "Two-pass build architecture"):

* **Pass 1 (parse):** a :class:`ParserBackend` parses one file independently
  into a per-file IR — declared nodes plus unresolved references (instance
  targets, package imports, include paths). Pass 1 is parallelizable (the
  pipeline currently runs it serially; see issue #26) and is the only stage
  re-run for changed files during incremental updates.
* **Pass 2 (link):** the graph builder resolves references across files with
  confidence scoring (see :mod:`hdl_kgraph.schema`).

Backends are intentionally swappable: the tree-sitter grammar choice (the #1
project risk) is isolated here, and M7 adds elaboration-accurate backends
(pyslang, GHDL/pyVHDLModel) behind the same interface with capability flags.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Generic, Protocol, TypeVar

from tree_sitter import Node as TSNode

from hdl_kgraph.schema import CONFIDENCE_RESOLVED, Edge, EdgeKind, Node, NodeKind

#: A walker's per-language declaration-scope type (see :class:`_WalkerBase`).
ScopeT = TypeVar("ScopeT")

#: The kinds whose nodes say in which generate block they are (#476): what a name
#: declares there, and what refers to one.
SCOPED_KINDS = frozenset(
    {
        NodeKind.SIGNAL,
        NodeKind.INSTANCE,
        NodeKind.PROCESS,
        NodeKind.ASSERTION,
        NodeKind.COVERPOINT,
    }
)

#: Per-file cap on recorded parse-error *details*; ``parse_error_count``
#: stays exact beyond it (a garbage/minified file must not bloat the store).
MAX_PARSE_ERRORS = 20

#: Whether a net name looks like a reset. Shared by the SystemVerilog and VHDL
#: backends so the two cannot drift (they held identical private copies).
#:
#: The reset token may be followed by polarity and qualifier segments —
#: `rst_n_i`, `rst_ni`, `wr_rst_n_i`, `m_rst_sync_n` are all resets. An earlier
#: pattern anchored `$` immediately after the optional polarity, so any further
#: suffix defeated it; since `_i`/`_o` port suffixes are a common convention,
#: that silently misclassified a design's resets as *clocks*. With no term in
#: `@(posedge clk_i or negedge rst_n_i)` recognised as a reset, both terms fell
#: through to the ambiguous-sensitivity branch and were emitted as
#: low-confidence CLOCKED_BY; the process then had two clock domains,
#: :mod:`hdl_kgraph.graph.clocks` skipped it as ambiguous, and CDC detection
#: went blind on exactly the modules where clock crossings live.
#:
#: The trailing segments are a **whitelist**, not `.*`, which is what keeps
#: `rst_count`, `reset_value`, and `clear_count` out: those are data signals
#: named after a reset, not resets. `restart`, `wrist_data`, `crystal_en`, and
#: `color_reg` are excluded by the leading `(?:^|_)` token boundary.
#:
#: One free word *is* allowed between the reset token and a polarity suffix
#: (#212): `rst_tck_n`, `rst_a_n`, `rst_core_n`, `rst_sys_n_i`. The same word in
#: front (`tck_rst_n`) always matched; in the middle it did not, so a design
#: that names its per-domain resets `rst_<domain>_n` had every one read as a
#: clock. The polarity suffix is what makes it safe: `rst_count` and
#: `reset_value` carry none and stay excluded. Names are only the fallback —
#: :func:`reset_test_term` classifies a multi-edge process by its structure first.
#:
#: Bus-protocol resets (#226) carry the bus's letter in front of the token:
#: AMBA APB `presetn`, AHB `hresetn`, AXI `aresetn` (and `s_axi_aresetn`,
#: `m_axi_aresetn` through the `_` boundary). `a` was always allowed, with or
#: without a polarity suffix (`areset`, `arst`). `p` and `h` require the
#: polarity suffix — `presetn`, `preset_n`, `prst_n`, `hresetn` — because
#: `preset` alone is an ordinary word (a preset value, `preset_cnt`), and
#: the suffix is what makes the name a reset. Names are the only evidence
#: for a *synchronous* reset (`if (!presetn)` in `always_ff @(posedge pclk)`):
#: the if-template needs a second edge term. Unrecognised, such a reset got no
#: RESETS edge, its tests counted as data reads, and a reset released by a
#: register in another clock domain was listed as a CDC crossing.
#: Port-direction suffix words (`data_i`, `valid_o`, `rd_in`, `wr_out`). One
#: list, shared by :data:`RESET_NAME_RE` and :func:`strip_direction_suffix`, so
#: the reset classifier and the protocol recogniser cannot disagree on what a
#: suffix is (#175 was a missing suffix in one of them).
DIRECTION_SUFFIX_WORDS = ("i", "o", "in", "out")
_DIRECTION_SUFFIX_ALT = "|".join(DIRECTION_SUFFIX_WORDS)

#: A polarity suffix, optionally after one domain word (#212): `n`, `_n`,
#: `ni`, `b`, `_core_n`.
_RESET_POLARITY = r"(?:_?[nb]i?|_[a-z0-9]+_[nb]i?)"

RESET_NAME_RE = re.compile(
    r"(?:^|_)"
    rf"(?:(?:a?rst|a?reset|clr|clear){_RESET_POLARITY}?|[ph](?:rst|reset){_RESET_POLARITY})"
    rf"(?:_(?:sync|async|n|b|{_DIRECTION_SUFFIX_ALT}))*$",
    re.IGNORECASE,
)

#: A one-bit literal on the other side of a reset comparison: `1'b0`, `'0`, `0`.
_BIT_LITERAL = r"(?:1?'[bBhHdD]?[01]|[01])"
_IDENT = r"[A-Za-z_][A-Za-z0-9_$]*"
#: A net or a part of one, without blanks: ``x``, ``x[0]``, ``x[i[1]]``, ``x.a``, ``pk::x``.
_TERM = rf"(?:{_IDENT}::)?{_IDENT}(?:\.{_IDENT}|\[(?:[^\[\]]|\[[^\[\]]*\])*\])*"
_TERM_RE = re.compile(_TERM)
_RESET_TEST_RES = (
    re.compile(rf"[!~]?(?P<name>{_TERM})"),
    re.compile(rf"(?P<name>{_TERM})(?:===?|!==?){_BIT_LITERAL}"),
    re.compile(rf"{_BIT_LITERAL}(?:===?|!==?)(?P<name>{_TERM})"),
)


def _strip_parens(text: str) -> str:
    """*text* without parentheses that enclose all of it (``((x))`` -> ``x``)."""
    while text.startswith("(") and text.endswith(")"):
        depth = 0
        for i, ch in enumerate(text):
            depth += ch == "("
            depth -= ch == ")"
            if depth == 0 and i < len(text) - 1:
                return text  # `(a) & (b)`: the outer pair is not one group
        text = text[1:-1]
    return text


def net_term(text: str) -> str | None:
    """The net or part of a net (``x``, ``x[0]``, ``x.a``) that the expression
    *text* is, without blanks and enclosing parentheses; else ``None``."""
    text = _strip_parens("".join(text.split()))
    return text if _TERM_RE.fullmatch(text) else None


def reset_test_term(condition: str) -> str | None:
    """The single net an ``if`` condition tests in the async-reset template (#212).

    ``x``, ``!x``, ``~x``, ``x == 1'b0``, ``x == 0``, ``1'b1 === x`` and their
    parenthesised forms yield ``x``, and ``!x[0]`` the part ``x[0]`` (#622,
    :func:`net_term`); anything else (``a & b``, ``cnt == 3``) yields ``None``.
    In a multi-edge ``always`` the edge term the outermost ``if`` tests this way
    is the asynchronous reset (or set) and the term it never tests is the clock
    — the synthesis template, independent of naming.
    """
    text = _strip_parens("".join(condition.split()))
    if text[:1] in "!~" and len(text) > 1:
        text = text[0] + _strip_parens(text[1:])
    for pattern in _RESET_TEST_RES:
        match = pattern.fullmatch(text)
        if match:
            return match["name"]
    return None


#: One or more trailing direction suffixes (`valid_o`, `wdata_i`, `x_in_o`).
DIRECTION_SUFFIX_RE = re.compile(rf"(?:_(?:{_DIRECTION_SUFFIX_ALT}))+$", re.IGNORECASE)


def strip_direction_suffix(name: str) -> str:
    """*name* without its trailing port-direction suffixes (``valid_o`` -> ``valid``).

    A name that is *only* a suffix-shaped word is returned unchanged, so this
    never produces an empty string.
    """
    return DIRECTION_SUFFIX_RE.sub("", name) or name


class GrammarMismatchError(RuntimeError):
    """A loaded tree-sitter grammar is missing node types/fields the parser
    dispatches on.

    The parsers walk the tree with hardcoded ``node.type``/field-name string
    literals (the Query API churns across releases — see ROADMAP Risk #5). A
    syntax error is loud (it shows up in ``parse_error_count``), but an upstream
    *rename* of a node type that still parses cleanly would silently turn a
    handler into a no-op — missing nodes, no error. :func:`validate_grammar`
    checks the expected names at parser construction and raises this so the
    drift is a loud, actionable failure instead. See issue #71.
    """


def validate_grammar(
    language: Any,
    node_types: Iterable[str],
    *,
    field_names: Iterable[str] = (),
    grammar: str = "tree-sitter grammar",
) -> None:
    """Raise :class:`GrammarMismatchError` if the loaded *language* is missing any
    of the named node types or fields the parser dispatches on.

    Uses the tree-sitter ``Language`` introspection API
    (``id_for_node_kind``/``field_id_for_name``), which returns ``None`` for an
    unknown name — so a grammar that renamed a construct fails loudly here rather
    than under-extracting in silence.
    """
    missing_types = sorted(
        t for t in dict.fromkeys(node_types) if language.id_for_node_kind(t, True) is None
    )
    missing_fields = sorted(
        f for f in dict.fromkeys(field_names) if language.field_id_for_name(f) is None
    )
    if not missing_types and not missing_fields:
        return
    parts = []
    if missing_types:
        parts.append(f"node types {missing_types}")
    if missing_fields:
        parts.append(f"fields {missing_fields}")
    raise GrammarMismatchError(
        f"the loaded {grammar} is missing " + " and ".join(parts) + ". "
        "hdl-kgraph dispatches on these names, so a grammar rename would silently "
        "under-extract; pin a compatible grammar version or update the parser."
    )


class UnsupportedBackendError(NotImplementedError):
    """Raised by a registered-but-not-yet-implemented parser backend.

    Subclasses :class:`NotImplementedError` (so existing call sites keep
    working) but is a distinct, greppable type a future suffix router can
    catch to skip-with-warning instead of aborting the build. The stub
    backends (SDC/UPF/Tcl/Perl/SLN) are intentionally kept out of the
    discovery/pipeline routing path until implemented; this is the clean
    error they raise if one is ever dispatched to directly. See issue #77.
    """


def within_root(path: Path, root: Path) -> bool:
    """True if *path* resolves inside *root* (or equals it).

    Used to confine filelist source/``-y``/``-v`` tokens, ``+incdir+`` dirs, and
    ``\\`include`` resolution to the build root, so a crafted ``.f`` token —
    ``..`` segments or a ``$VAR`` that expands to an absolute/out-of-tree path —
    cannot pull in (and disclose the HDL structure of) files outside the tree
    being analyzed. See issue #68.
    """
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


def source_column(source: bytes, node: TSNode) -> int:
    """The column (1-based, in characters) *node* starts at in *source*."""
    start = node.start_byte
    return len(source[start - node.start_point[1] : start].decode(errors="replace")) + 1


def error_snippet(text: str, limit: int = 50) -> str:
    """First line of *text*, trimmed to *limit* chars, for error messages."""
    first, _, rest = text.strip().partition("\n")
    first = first.strip()
    if len(first) > limit or rest:
        return first[:limit].rstrip() + "..."
    return first


@dataclass
class UnresolvedRef:
    """A cross-file reference recorded in pass 1 and resolved in pass 2.

    ``attrs`` carries the per-kind payload the linker needs:

    ================= ============================== ====================================
    ``edge_kind``     ``src_id`` / ``target_name``   ``attrs``
    ================= ============================== ====================================
    ``INSTANTIATES``  INSTANCE node / target module  --
    ``CONNECTS``      INSTANCE node / target module  ``port_name: str | None``,
      (per binding)                                  ``position: int | None``,
                                                     ``wildcard: bool``, ``expr_text: str``,
                                                     ``expr_facts: dict`` (an expression),
                                                     ``pieces: list`` (VHDL ``d(0) => a``)
    ``PARAMETERIZES`` INSTANCE node / target module  ``param_name: str | None``,
      (per override)                                 ``position: int | None``,
                                                     ``value_text: str``
    ``IMPORTS``       importing scope / package      ``symbol``: ``"*"`` or explicit name
    ``EXTENDS``       CLASS node / base class        ``package: str | None``,
                                                     ``param_args_text: str | None``
    ``DRIVES``/       PROCESS (or other site) /      ``role``: ``lhs``/``rhs``/
    ``READS``         signal name                    ``sensitivity``
    ``CLOCKED_BY``/   PROCESS, ASSERTION, COVER-     ``evidence``, ``edge``,
    ``RESETS``        GROUP, ... / clock or reset    ``is_async``, ``part`` (RESETS;
                                                     a part of the net only)
    ``ASSERTS_ON``/   ASSERTION/PROPERTY/SEQUENCE/   --
    ``COVERS``        COVERPOINT / name in scope
    ================= ============================== ====================================

    Positional ``CONNECTS``/``PARAMETERIZES`` resolve against the target's
    PORT/PARAMETER children via their declaration-order ``attrs["index"]``,
    those of skipped `` `ifdef `` branches apart from the others (#487). Such a ref
    has its ``branches`` and, once per branch, the list as the ``compile`` that reads
    it has it (#579, :mod:`hdl_kgraph.parser.positional`). A blank positional
    connection has an empty ``expr_text``, as ``.port()`` has (#508).
    ``expr_facts`` is what an assign of the expression to the port would record
    (#520): ``op``, ``data``, ``index``,
    ``elements``, ``select_drops``. For a VHDL select the linker adds it to the
    edge (#574). ``genvars`` lists the generate loop variables the text names.
    The M5 dataflow kinds (the last three rows) are **scoped**: ``target_name``
    resolves against the referring node's enclosing design unit's children,
    never globally — see :mod:`hdl_kgraph.graph.builder`. ``confidence`` on
    these carries the *evidence* score (1.0 sensitivity proof, 0.4 name
    heuristic), which the linker min-combines with resolution confidence.
    """

    edge_kind: EdgeKind
    src_id: str  # id of the referring node (present in FileIR.nodes)
    target_name: str  # bare name to resolve (module/package/class name)
    line_span: tuple[int, int] = (0, 0)
    attrs: dict[str, Any] = field(default_factory=dict)
    # Confidence of the reference *site* itself; below 1.0 for references in
    # non-selected both-branches preprocessor regions. The linker emits
    # min(resolution confidence, this).
    confidence: float = CONFIDENCE_RESOLVED


def match_positional(
    connections: Sequence[tuple[bool, str]], declared: Sequence[bool]
) -> list[int | None]:
    """The port each positional connection of an instance binds to (#487), as an
    index into *declared*; None for no port. Parameters bind alike, and so do
    the arguments of a task or function call (#510).

    *connections* holds ``(conditional, expression)``, with an empty expression
    for a blank (#508), and *declared* whether a port is ``conditional``, both in
    source order. Conditional means that a
    compile without defines skips the branch it stands in (both-branches mode).

    1. The n-th unconditional connection binds to the n-th unconditional port,
       as in that compile. With more such connections than ports, which that
       compile rejects, the first conditional ports that make up the number
       count as unconditional. A blank behind the last port, as a comma too
       many leaves it, is not one more: it binds to none.
    2. Conditional connections bind, in order, to the conditional ports that
       stand behind as many unconditional ones; to none when there is none
       left. When there are too many, those that repeat an unconditional
       connection are passed over first: a port that both branches of an
       `` `ifdef `` declare is one port (#408, #444).
    """
    missing = sum(not cond for cond, _ in connections) - sum(not cond for cond in declared)
    for text in [text for cond, text in connections if not cond][::-1]:
        if missing <= 0 or text:
            break
        missing -= 1
    ports: list[int] = []
    spare: defaultdict[int, list[int]] = defaultdict(list)  # unconditional before -> ports
    for index, cond in enumerate(declared):
        if cond and missing <= 0:
            spare[len(ports)].append(index)
        else:
            ports.append(index)
            missing -= cond
    bound: list[int | None] = [None] * len(connections)
    waiting: defaultdict[int, list[int]] = defaultdict(list)
    seen = 0
    for at, (cond, _) in enumerate(connections):
        if cond:
            waiting[seen].append(at)
        else:
            bound[at] = ports[seen] if seen < len(ports) else None
            seen += 1
    unconditional = {text for cond, text in connections if not cond}
    for before, group in waiting.items():
        excess = len(group) - len(spare[before])
        for at in group:
            if excess > 0 and connections[at][1] in unconditional:
                excess -= 1
            elif spare[before]:
                bound[at] = spare[before].pop(0)
    return bound


def loop_nets(
    generate: list[str],
    declared: list[frozenset[str]],
    text: str,
    words: list[str] | None = None,
) -> dict[str, int]:
    """The INSTANCE ``loop_nets`` attr (#416), for both HDL parsers: the
    names in an instance's *text* that a generate scope inside a ``for``
    loop declares, each with the number of scopes of its *generate* attr
    down to the innermost one declaring it (*declared*, parallel to it).
    *words*, when given, are the identifiers of *text*."""
    out: dict[str, int] = {}
    for name in sorted(set(re.findall(r"[A-Za-z_][\w$]*", text) if words is None else words)):
        depth = max((i for i, names in enumerate(declared, 1) if name in names), default=0)
        if any(scope.endswith("[]") for scope in generate[:depth]):
            out[name] = depth
    return out


@dataclass
class FileIR:
    """Pass-1 result for a single source file."""

    path: str
    nodes: list[Node] = field(default_factory=list)
    # Edges whose endpoints are both local to this file (e.g. DECLARES).
    local_edges: list[Edge] = field(default_factory=list)
    # References to be resolved in pass 2 (instance targets, imports, extends).
    unresolved_refs: list[UnresolvedRef] = field(default_factory=list)
    parse_error_count: int = 0
    # Human-readable ``file:line: message`` details for the first
    # MAX_PARSE_ERRORS errors (so `build -v`/`status --errors` can point at
    # the offending source, not just count it).
    parse_errors: list[str] = field(default_factory=list)
    # Pass-1 warnings of a file with no preprocessor (an SDC/XDC file whose
    # constraint commands inside Tcl control flow were not evaluated, #264).
    # Reported like preprocessor warnings and stored on the file's row, not
    # in the IR encoding (a reused unit carries its row's warnings forward).
    warnings: list[str] = field(default_factory=list, compare=False)
    # SystemVerilog: the first and last row of the parsed text each error
    # covers, in the order (and for all) of the errors that have a location.
    # Only for comparing two parses of one file (#441); never stored.
    error_rows: list[tuple[int, int]] = field(default_factory=list, compare=False)

    def record_parse_error(self, message: str, rows: tuple[int, int] | None = None) -> None:
        """Count one parse error, keeping the first MAX_PARSE_ERRORS details."""
        self.parse_error_count += 1
        if rows is not None:
            self.error_rows.append(rows)
        if len(self.parse_errors) < MAX_PARSE_ERRORS:
            self.parse_errors.append(message)


class ParserBackend(Protocol):
    """A pass-1 parser for one or more languages."""

    #: File suffixes this backend handles (e.g. ``{".v", ".sv", ".svh"}``).
    suffixes: frozenset[str]

    def parse(self, path: Path, text: str) -> FileIR:
        """Parse one file into its per-file IR. Must tolerate syntax errors."""
        ...


class _WalkerBase(Generic[ScopeT]):
    """Shared tree-walking machinery for the tree-sitter parsers (issue #72).

    Holds the language-agnostic traversal that the SystemVerilog and VHDL
    walkers used to re-implement independently (and drift apart on): node-text
    extraction, typed child lookup, the dispatch-driven :meth:`visit`, and
    parse-error counting. A subclass provides ``source`` and ``scopes``, its
    ``_DISPATCH`` table (``node.type`` → handler), language-specific node
    handlers and ``_new_node``, and :meth:`_record_parse_error` (file/line
    attribution differs — VHDL uses the raw row, SV maps through the
    preprocessor line map). Parameterized by the subclass's scope type so
    ``self.scope`` stays precisely typed.

    The ERROR-node policy is an **explicit, documented** decision point rather
    than accidental drift: SystemVerilog *skips* an ERROR subtree (keep partial
    results from the siblings), while VHDL *descends* into it because its grammar
    wraps whole regions — often the entire ``design_file`` — in a single ERROR
    node with intact design units inside, so skipping would discard salvageable
    declarations. Subclasses set :attr:`ERROR_POLICY` accordingly.
    """

    #: ``"skip"`` the ERROR subtree (return) or ``"descend"`` into it.
    ERROR_POLICY: str = "skip"
    #: ``node.type`` → ``handler(self, node)``. Subclasses define this.
    _DISPATCH: dict[str, Any] = {}

    source: bytes
    scopes: list[ScopeT]

    @property
    def scope(self) -> ScopeT:
        return self.scopes[-1]

    def _text(self, node: TSNode) -> str:
        return self.source[node.start_byte : node.end_byte].decode(errors="replace")

    def _column(self, node: TSNode) -> int:
        """The column (1-based, in characters) *node* starts at in the source."""
        return source_column(self.source, node)

    @staticmethod
    def _child(node: TSNode, *types: str) -> TSNode | None:
        for child in node.children:
            if child.type in types:
                return child
        return None

    @staticmethod
    def _children(node: TSNode, *types: str) -> list[TSNode]:
        return [c for c in node.children if c.type in types]

    def visit(self, node: TSNode) -> None:
        if node.is_missing:
            self._record_parse_error(node)
        if node.type == "ERROR":
            self._record_parse_error(node)
            if self.ERROR_POLICY == "skip":
                return  # partial results: keep going with siblings
        handler = self._DISPATCH.get(node.type)
        if handler is not None:
            handler(self, node)
        else:
            for child in node.children:
                self.visit(child)

    def _visit_children(self, node: TSNode) -> None:
        for child in node.children:
            self.visit(child)

    def _count_subtree_errors(self, node: TSNode) -> None:
        """Keep ``parse_error_count`` honest for subtrees a handler consumes
        without re-dispatching (mirrors :meth:`visit`'s counting)."""
        if node.is_missing:
            self._record_parse_error(node)
        if node.type == "ERROR":
            self._record_parse_error(node)
            return
        for child in node.children:
            self._count_subtree_errors(child)

    def _record_parse_error(self, node: TSNode) -> None:
        # Subclass responsibility: the file/line attribution is language-specific.
        raise NotImplementedError
