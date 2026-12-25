"""The nets of statements that a syntax error keeps out of the graph (#774).

Where the grammar cannot read a statement, the tree holds an ``ERROR`` node in its place.
What such a statement writes has no driver then, and every crossing over it is missing.
:func:`warning` names these nets, read from the tokens of the error.

An error often holds a part of a statement only (``a & ;``), of which the graph has the
rest, or text behind it that is read all the same. So a name counts only if nothing in the
graph writes, reads or connects it on that line. And one in ``@(posedge ck)`` can leave a
process without its clock: then what the process writes counts as missing.

Where a ``;`` or an ``end`` is missing, the tree can give a statement to the one before it.
Such a mix-up is not always seen.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from itertools import pairwise

from hdl_kgraph.parser.base import FileIR
from hdl_kgraph.parser.preprocessor import LineOrigin
from hdl_kgraph.parser.sv_normalize import TOKEN_RE
from hdl_kgraph.schema import EdgeKind, Node, NodeKind

#: Marks the warning, for the reports of crossings that repeat it.
NOTE = "a statement with a syntax error is not read, so crossings over these nets may be missing: "
#: How many errors of a file, and nets of each, the warning names.
MAX_NAMED = 3
_BLOCKS = """begin end else assign always always_comb always_latch initial final do fork join
join_any join_none generate endgenerate endcase endmodule endfunction endtask"""
#: What stands before a statement.
_STARTS = frozenset({";", *_BLOCKS.split()})
#: Words that start a declaration of nets, whose names are no use of them.
_NETS = """logic wire reg bit input output inout parameter localparam typedef genvar integer int
tri wand wor byte shortint longint var function task import"""
_DECLARES = frozenset(_NETS.split())
_OTHERS = """always_ff if case casez casex casexz inside default for foreach forever while repeat
posedge negedge edge or and iff unique unique0 priority disable return break continue module
macromodule interface program package endinterface endprogram endpackage signed unsigned struct
packed union enum string real assert assume cover property wait force release deassign"""
#: No names of nets, modules or instances.
_RESERVED = _STARTS | _DECLARES | frozenset(_OTHERS.split())
_EDGES = frozenset({"posedge", "negedge"})
_OPENING = {"(": ")", "[": "]", "{": "}"}
_SIGNALS = frozenset({NodeKind.SIGNAL, NodeKind.PORT})


@dataclass(frozen=True)
class SyntaxErrorAt:
    """A syntax error: its text, that of the process, instance or assignment around it, if
    there is one, and the first row of each."""

    row: int
    text: str
    item_row: int
    item_text: str


@dataclass(frozen=True)
class _Token:
    text: str
    row: int


def _tokens(text: str, row: int) -> list[_Token]:
    out = []
    for match in TOKEN_RE.finditer(text):
        if not match["blank"] and not match["attribute"]:
            out.append(_Token(match[0], row))
        row += match[0].count("\n")
    return out


def _text(tokens: list[_Token], at: int) -> str:
    return tokens[at].text if 0 <= at < len(tokens) else ""


def _is_name(token: _Token) -> bool:
    first = token.text[0]
    return (first.isalpha() or first in "_\\") and token.text not in _RESERVED


def _behind(tokens: list[_Token], at: int) -> int:
    """The index behind the bracket that opens at *at*, or behind the last token."""
    closers = []
    for i in range(at, len(tokens)):
        text = tokens[i].text
        if text in _OPENING:
            closers.append(_OPENING[text])
        elif closers and text == closers[-1]:
            closers.pop()
            if not closers:
                return i + 1
    return len(tokens)


def _target(tokens: list[_Token], at: int) -> tuple[list[_Token], int]:
    """The nets that the target of an assignment at *at* names, without those in its
    selects, and the index behind it."""
    names: list[_Token] = []
    if tokens[at].text == "{":
        end = _behind(tokens, at)
        i = at + 1
        while i < end - 1:
            if tokens[i].text == ",":
                i += 1
                continue
            found, i = _target(tokens, i)
            if not found:
                return [], at
            names += found
        return names, end
    if not _is_name(tokens[at]):
        return [], at
    names.append(tokens[at])
    at += 1
    while at < len(tokens) and tokens[at].text in ("[", "."):
        at = _behind(tokens, at) if tokens[at].text == "[" else at + 2
    return names, min(at, len(tokens))


def _assigns(tokens: list[_Token], at: int) -> bool:
    """Whether an assignment operator stands at *at*."""
    two = [token.text for token in tokens[at : at + 2]]
    return two[:1] == ["="] and two != ["=", "="] or two == ["<", "="]


def _written(tokens: list[_Token]) -> Iterator[_Token]:
    """The names that the statements in *tokens* write."""
    start = True
    i = 0
    while i < len(tokens):
        text = tokens[i].text
        if text == "for" and tokens[i + 1 : i + 2] and tokens[i + 1].text == "(":
            i = _behind(tokens, i + 1)  # its header writes the loop variable only
            start = True
            continue
        if start:
            names, end = _target(tokens, i)
            if names and (_assigns(tokens, end) or _text(tokens, i - 1) == "assign"):
                yield from names
                i, start = end, False
                continue
        # Behind `if (a)`, `@(posedge ck)`, `case item:` and the like, too.
        start = text in _STARTS or text in (")", ":")
        i += 1


def _connected(tokens: list[_Token]) -> Iterator[tuple[str, list[_Token]]]:
    """The ports ``.p(x)`` in *tokens*, each with the names in its connection, and the
    instances ``m u (x, y)`` with all of theirs."""
    for i in range(len(tokens) - 2):
        first, second = tokens[i], tokens[i + 1]
        if tokens[i + 2].text != "(" or not _is_name(second):
            continue
        held = tokens[i + 3 : _behind(tokens, i + 2)]
        nets = [token for token in held if _is_name(token)]
        if first.text == ".":
            yield f".{second.text}", nets
        elif _is_name(first) and all(token.text != "." for token in held):
            yield second.text, nets


#: What writes (true), or else reads or connects, each name.
_Known = dict[str, list[tuple[Node, bool]]]


def _known(ir: FileIR) -> _Known:
    sites = {n.id: n for n in ir.nodes}
    out: _Known = defaultdict(list)
    for ref in ir.unresolved_refs:
        site = sites.get(ref.src_id)
        if site is None:
            continue
        if ref.edge_kind is EdgeKind.CONNECTS:
            for match in TOKEN_RE.finditer(str(ref.attrs.get("expr_text") or "")):
                out[match[0]].append((site, False))
        elif ref.edge_kind in (EdgeKind.DRIVES, EdgeKind.READS):
            out[ref.target_name].append((site, ref.edge_kind is EdgeKind.DRIVES))
    return out


def warning(
    ir: FileIR, errors: Sequence[SyntaxErrorAt], origin: Callable[[int], LineOrigin]
) -> str:
    """The warning that names the nets of the *errors*; empty when the graph has all of
    them."""
    if not errors:
        return ""
    signals = {n.name for n in ir.nodes if n.kind in _SIGNALS}
    known = _known(ir)
    clocked = {ref.src_id for ref in ir.unresolved_refs if ref.edge_kind is EdgeKind.CLOCKED_BY}

    def missing(
        token: _Token, written: bool = False, by_clock: bool = False, at_port: bool = False
    ) -> bool:
        at = origin(token.row)
        return not any(
            site.file == at.file
            and site.line_span[0] <= at.line <= site.line_span[1]
            and (writes or not written)
            and (not by_clock or site.id in clocked)
            and (not at_port or site.kind is NodeKind.INSTANCE)
            for site, writes in known.get(token.text, ())
        )

    def is_clocked(row: int) -> bool:
        at = origin(row)
        return any(
            site.file == at.file and site.line_span[0] <= at.line <= site.line_span[1]
            for site in ir.nodes
            if site.id in clocked
        )

    found: dict[str, None] = {}
    told: set[tuple[int, str, str]] = set()
    for error in errors:
        tokens = _tokens(error.item_text, error.item_row)
        if not tokens:
            continue
        edges = any(token.text in _EDGES for token in tokens)
        count = sum(token.text.startswith("always") for token in tokens)
        one = count == 1
        # Several are read as one process, of which the clock and the reads are mixed up.
        names = [t.text for t in _written(tokens) if count > 1 or missing(t, True, edges and one)]
        for port, nets in _connected(tokens):
            held = [n.text for n in nets if n.text in signals and missing(n, at_port=True)]
            names += [f"{name} at {port}" for name in dict.fromkeys(held)]
        if not names and tokens[0].text not in _DECLARES:
            # No statement to be seen, as in `r d;` or `@(posedge ck r <= d;`.
            clocks = {b for a, b in pairwise(t.text for t in tokens) if a in _EDGES}
            ports = {id(b) for a, b in pairwise(tokens) if a.text == "."}
            nets = [
                t
                for t in tokens
                if t.text in signals and t.text not in clocks and id(t) not in ports
            ]
            lost = edges and one and not any(is_clocked(t.row) for t in nets)
            names = [t.text for t in nets if lost or missing(t)]
        names = list(dict.fromkeys(names))
        this = (error.item_row, error.item_text, ",".join(names))
        if names and this not in told:  # one item can have several errors
            told.add(this)
            at = origin(error.row)
            more = f" and {len(names) - MAX_NAMED} more" if len(names) > MAX_NAMED else ""
            found[f"{', '.join(names[:MAX_NAMED])}{more} ({at.file}:{at.line})"] = None
    if not found:
        return ""
    listed = list(found)
    if len(listed) > MAX_NAMED:
        listed = [*listed[:MAX_NAMED], f"and in {len(listed) - MAX_NAMED} more"]
    return f"{ir.path}: {NOTE}{', '.join(listed)}"
