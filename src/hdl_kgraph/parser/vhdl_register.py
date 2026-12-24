"""Registers written as a concurrent VHDL assignment (#519).

``q <= '0' when rst = '1' else d when rising_edge(clk);`` is a flip-flop, like
the process with the ``if``. :func:`read_register` reads such a statement: its
clocks, its asynchronous resets and the register-transfer facts
:mod:`hdl_kgraph.graph.synchronizers` judges a synchronizer by. The facts claim
a plain copy only for the synthesis form; whatever else the statement holds is
recorded as logic, which no synchronizer has.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterator
from dataclasses import dataclass, field

from tree_sitter import Node as TSNode

from hdl_kgraph.names import vhdl_name
from hdl_kgraph.parser.base import RESET_NAME_RE

EDGE_FUNCTIONS = {"rising_edge": "posedge", "falling_edge": "negedge"}

#: A condition that tests one net for a level: ``rst``, ``not rst_n``,
#: ``rst = '1'``, ``'0' = rst_n``.
_LEVEL_RE = re.compile(
    r"(?:not\s+)?(?P<a>\w+|\\[^\\]+\\)(?:\s*/?=\s*(?:'[01]'|true|false))?"
    r"|(?:'[01]'|true|false)\s*/?=\s*(?P<b>\w+|\\[^\\]+\\)",
    re.IGNORECASE,
)
_WORD_RE = re.compile(r"(?!(?:true|false)$)[a-z]\w*", re.IGNORECASE)
_LITERAL_LEVEL = {"'1'": "posedge", "'0'": "negedge"}


@dataclass
class ClockedAssignment:
    """What a clocked concurrent assignment does."""

    #: Clock net -> ``posedge`` / ``negedge`` (``None``: not known).
    clocks: dict[str, str | None] = field(default_factory=dict)
    #: The reset-named nets whose level loads a constant without the clock.
    resets: list[str] = field(default_factory=list)
    #: The nets tested before the clock edge, *resets* included.
    async_tests: set[str] = field(default_factory=set)
    #: ``[target, op, sources, []]`` per value, as the SystemVerilog parser
    #: records them; ``None``: the facts cannot be told.
    assigns: list[list[object]] | None = None
    cond_reads: list[str] = field(default_factory=list)
    #: Ids of the ``name`` nodes that only make up the clock edge: no reads.
    clock_sites: set[int] = field(default_factory=set)


@dataclass
class _Edge:
    clock: str
    edge: str | None
    sites: list[TSNode]
    #: The operands an ``and`` has to join for the edge to decide alone.
    operands: list[TSNode]


def _text(node: TSNode) -> str:
    return (node.text or b"").decode("utf-8", errors="replace")


def _named(node: TSNode) -> list[TSNode]:
    return [c for c in node.children if c.is_named]


def is_library_name(node: TSNode) -> bool:
    """Whether the grammar takes the word *node* for one of the standard
    libraries' (``error``, ``read``, ``rising_edge``). A design may declare a
    signal of that name (#624); a literal (``'0'``) is no such word."""
    return node.type.startswith("library_") and bool(_WORD_RE.fullmatch(_text(node)))


def _names(node: TSNode | None, objects: Collection[str]) -> Iterator[TSNode]:
    """The ``name`` nodes under *node* that start with an identifier, or with a
    library's word that is one of the design's *objects*, or stands alone: that
    is a net, or a constant without a driver (``now``), not a function's call."""
    if node is None:
        return
    if node.type == "name" and node.named_children[:1]:
        head = node.named_children[0]
        if head.type == "identifier" or (
            is_library_name(head) and (len(node.named_children) == 1 or _root(node) in objects)
        ):
            yield node
    for child in node.children:
        yield from _names(child, objects)


def _root(name: TSNode) -> str:
    return vhdl_name(_text(name.named_children[0]))


def _object(name: TSNode) -> str:
    """The text of *name* without its attribute: ``clk`` of ``clk'event``."""
    parts = [_text(c) for c in _named(name) if c.type != "attribute"]
    return "".join("".join(parts).split()).lower()


def _attribute(name: TSNode) -> str:
    last = _named(name)[-1]
    return _text(last).strip("' \t\r\n").lower() if last.type == "attribute" else ""


def _bare(node: TSNode) -> TSNode:
    """*node* without the parentheses and single-child wrappers around it."""
    while True:
        inner = _named(node)
        if node.type == "when_expression":
            inner = [c for c in inner if c.type != "when"]
        elif node.type not in (
            "guard_condition",
            "parenthesis_expression",
            "element_association_list",
            "element_association",
            "conditional_expression",
            "simple_expression",
        ):
            return node
        if len(inner) != 1:
            return node
        node = inner[0]


def edge_function(name: TSNode) -> str | None:
    """The edge function a ``name`` node calls, with or without its package."""
    head = [c for c in _named(name) if c.type != "parenthesis_group"]
    if not head or head[-1].type not in ("library_function", "selection"):
        return None
    return EDGE_FUNCTIONS.get(_text(head[-1]).strip(". \t\r\n").lower())


def _edges(cond: TSNode | None, objects: Collection[str]) -> list[_Edge]:
    """The clock edges *cond* tests: ``rising_edge(clk)``, and ``clk'event``
    or ``not clk'stable`` beside a comparison of ``clk``."""
    if cond is None:
        return []
    found: list[_Edge] = []
    levels: list[tuple[str, str | None, TSNode]] = []

    def walk(node: TSNode) -> None:
        if node.type == "name":
            edge = edge_function(node)
            groups = [c for c in _named(node) if c.type == "parenthesis_group"]
            args = [n for c in groups for n in _names(c, objects)]
            if edge is not None and args:
                found.append(_Edge(_root(args[0]), edge, [args[0]], [node]))
        elif node.type == "relational_expression":
            sides = [_bare(c) for c in _named(node) if c.type != "relational_operator"]
            for side, other in (sides, sides[::-1]) if len(sides) == 2 else ():
                if side.type == "name" and not _attribute(side):
                    levels.append((_object(side), _LITERAL_LEVEL.get(_text(other).strip()), node))
        for child in node.children:
            walk(child)

    walk(cond)
    names = list(_names(cond, objects))
    for name in names:
        attribute = _attribute(name)
        if attribute not in ("event", "stable"):
            continue
        event = name
        if attribute == "stable":
            negated = name.parent.parent if name.parent is not None else None
            if negated is None or not _text(negated).lower().startswith("not"):
                continue
            event = negated
        level = next((lv for lv in levels if lv[0] == _object(name)), None)
        if level is not None:
            sites = [n for n in names if _object(n) == _object(name)]
            found.append(_Edge(_root(name), level[1], sites, [event, level[2]]))
    return found


def _operands(cond: TSNode) -> list[TSNode]:
    """The operands of the outer ``and`` chain of *cond*."""
    cond = _bare(cond)
    if cond.type != "logical_expression":
        return [cond]
    parts = _named(cond)
    if any(p.type == "logical_operator" and _text(p).lower() != "and" for p in parts):
        return [cond]
    return [o for p in parts if p.type != "logical_operator" for o in _operands(p)]


def _decides(cond: TSNode, edges: list[_Edge]) -> bool:
    """Whether *cond* holds at one of its *edges* only."""
    spans = {(o.start_byte, o.end_byte) for o in _operands(cond)}
    return any(
        all((_bare(o).start_byte, _bare(o).end_byte) in spans for o in e.operands) for e in edges
    )


def _copied(value: TSNode, objects: Collection[str], inverted: bool = False) -> list[str] | None:
    """The nets *value* passes on unchanged (none for a literal), whole, by
    constant elements or concatenated; ``None`` if there is logic. *inverted*:
    a ``not``, which keeps the bits apart, is none (#606)."""
    if next(_names(value, objects), None) is None:
        return []
    if value.type in ("waveform", "waveform_element"):
        parts = _named(value)
        if value.type == "waveform" and len(parts) != 1:
            return None
        return _copied(parts[0], objects, inverted)
    value = _bare(value)
    if value.type == "name":
        selects = _named(value)[1:]
        plain = all(s.type == "parenthesis_group" and not list(_names(s, objects)) for s in selects)
        return [_root(value)] if plain else None
    parts = _named(value)
    if value.type == "simple_expression" and len(parts) == 3 and _text(parts[1]) == "&":
        left, right = (_copied(part, objects, inverted) for part in (parts[0], parts[2]))
        return None if left is None or right is None else [*left, *right]
    if inverted and len(parts) == 2 and _text(parts[0]).strip().lower() == "not":
        return _copied(parts[1], objects, inverted)
    return None


def _level_test(cond: TSNode) -> str | None:
    """The one net *cond* tests for a level, or ``None``."""
    match = _LEVEL_RE.fullmatch(_text(_bare(cond)).strip())
    return vhdl_name(match["a"] or match["b"]) if match else None


def read_register(
    branches: list[tuple[TSNode, TSNode | None]],
    guard: TSNode | None,
    target: str,
    objects: Collection[str] = (),
) -> ClockedAssignment | None:
    """The register an assignment to *target* makes, or ``None`` if it waits
    for no clock edge. *branches* are its values with their conditions, in
    order; *guard* is the condition of the block it is ``guarded`` by. *objects*:
    the nets named like a library's own (#624)."""
    tests = [_edges(cond, objects) for _value, cond in branches]
    gate = _edges(guard, objects)
    if not gate and not any(tests):
        return None
    out = ClockedAssignment()
    for edge in [*gate, *(e for es in tests for e in es)]:
        out.clocks[edge.clock] = out.clocks.get(edge.clock) or edge.edge
        out.clock_sites.update(n.id for n in edge.sites)
    # What stands before the first clock edge acts without the clock.
    first = 0 if gate else next(i for i, es in enumerate(tests) if es)
    template = len(out.clocks) == 1 and (guard is None or not gate or _decides(guard, gate))
    assigns: list[list[object]] = []
    sources: set[str] = set()
    tested: set[str] = set()
    shifts = False
    for i, ((value, cond), edges) in enumerate(zip(branches, tests, strict=True)):
        reads = {_root(n) for n in _names(cond, objects) if n.id not in out.clock_sites}
        copied = _copied(value, objects)
        if i >= first or cond is None:
            tested |= reads
        else:
            out.async_tests |= reads
            net = _level_test(cond)
            # By name, too, as in a process: a reset net passes no launch domain
            # on, so a data net taken for one would hide crossings.
            if net is not None and copied == [] and RESET_NAME_RE.search(net):
                out.resets.append(net)
        if edges and cond is not None and not _decides(cond, edges):
            template = False
        if copied == [target] or _text(value).strip().lower() == "unaffected":
            continue  # it holds its value, which is no further stage
        if i >= first and not gate and not edges:
            template = False  # loaded whenever there is no edge
        shifts = shifts or (copied is not None and target in copied)
        names = {_root(n) for n in _names(value, objects)}
        sources |= names
        op = "logic"
        if i >= first or not names:
            if copied is not None:
                op = "copy"
            elif _copied(value, objects, inverted=True) is not None:
                op = "invert"
        assigns.append([target, op, sorted(names), []])
    if gate:
        tested |= {_root(n) for n in _names(guard, objects) if n.id not in out.clock_sites}
    out.resets = sorted(set(out.resets) - out.clocks.keys())
    if not template:
        assigns = [[target, "logic", sorted(sources), []]]
    # A test before the edge is no capture enable, as a handshake has one.
    sources = {n for n in out.async_tests if not RESET_NAME_RE.search(n)}
    if sources:
        assigns.append([target, "logic", sorted(sources), []])
    if target and not (template and shifts):
        # Whether ``s <= s(0) & a`` shifts depends on the range of `s`: not judged.
        out.assigns = assigns
        out.cond_reads = sorted(n for n in tested if not RESET_NAME_RE.search(n))
    return out
