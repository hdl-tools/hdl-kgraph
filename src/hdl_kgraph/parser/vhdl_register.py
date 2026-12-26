"""Registers written as a concurrent VHDL assignment (#519).

``q <= '0' when rst = '1' else d when rising_edge(clk);`` is a flip-flop, like
the process with the ``if``. :func:`read_register` reads such a statement: its
clocks, its asynchronous resets and the register-transfer facts
:mod:`hdl_kgraph.graph.synchronizers` judges a synchronizer by. The facts claim
a plain copy only for the synthesis form; whatever else the statement holds is
recorded as logic, which no synchronizer has. :func:`process_clocks` reads the
edge a process tests for with ``clk'event`` or in a ``wait until`` (#646).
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
    r"(?:not\s+)?(?P<a>(?:work\.\w+\.)?\w+|\\[^\\]+\\)(?:\s*/?=\s*(?:'[01]'|true|false))?"
    r"|(?:'[01]'|true|false)\s*/?=\s*(?P<b>(?:work\.\w+\.)?\w+|\\[^\\]+\\)",
    re.IGNORECASE,
)
_WORD_RE = re.compile(r"(?!(?:true|false)$)[a-z]\w*", re.IGNORECASE)
#: The name of a clock: a whole ``_``-delimited token (#76).
CLOCK_NAME_RE = re.compile(r"(?:^|_)(?:clk|clock)(?:_?n|_?b)?$", re.IGNORECASE)
_LITERAL_LEVEL = {"'1'": "posedge", "'0'": "negedge"}


@dataclass
class ClockedAssignment:
    """What a clocked concurrent assignment does."""

    #: Clock net -> ``posedge`` / ``negedge`` (``None``: not known).
    clocks: dict[str, str | None] = field(default_factory=dict)
    #: Clock net -> how it is written where an edge is tested: ``ck(0)`` (#661).
    terms: dict[str, set[str]] = field(default_factory=dict)
    #: The reset-named nets whose level loads a constant without the clock.
    resets: list[str] = field(default_factory=list)
    #: The nets tested before the clock edge, *resets* included.
    async_tests: set[str] = field(default_factory=set)
    #: ``[target, op, sources, []]`` per value, as the SystemVerilog parser
    #: records them; ``None``: the facts cannot be told.
    assigns: list[list[object]] | None = None
    cond_reads: list[str] = field(default_factory=list)
    #: ``s <= s(0) & a``: what it loads is to be read with the range of `s` (#796).
    shifts: bool = False
    #: Ids of the ``name`` nodes that only make up the clock edge: no reads.
    clock_sites: set[int] = field(default_factory=set)


@dataclass
class _Edge:
    clock: str
    edge: str | None
    sites: list[TSNode]
    #: The operands an ``and`` has to join for the edge to decide alone.
    operands: list[TSNode]


def node_text(node: TSNode) -> str:
    return (node.text or b"").decode("utf-8", errors="replace")


def named_children(node: TSNode) -> list[TSNode]:
    return [c for c in node.children if c.is_named]


def is_library_name(node: TSNode) -> bool:
    """Whether the grammar takes the word *node* for one of the standard
    libraries' (``error``, ``read``, ``rising_edge``). A design may declare a
    signal of that name (#624); a literal (``'0'``) is no such word."""
    return node.type.startswith("library_") and bool(_WORD_RE.fullmatch(node_text(node)))


def _names(node: TSNode | None, objects: Collection[str]) -> Iterator[TSNode]:
    """The ``name`` nodes under *node* that start with an identifier, or with a
    library's word that is one of the design's *objects*, or stands alone: that
    is a net, or a constant without a driver (``now``), not a function's call."""
    if node is None:
        return
    if node.type == "name" and node.named_children[:1]:
        head = node.named_children[0]
        if head.type == "identifier" or (
            is_library_name(head) and (len(node.named_children) == 1 or net_root(node) in objects)
        ):
            yield node
    for child in node.children:
        yield from _names(child, objects)


def net_root(name: TSNode) -> str:
    """The net that the ``name`` node *name* is of: ``v`` of ``v(1)``, ``work.pk.v`` for a
    signal of a package (#573)."""
    first, *steps = named_children(name)
    root = vhdl_name(node_text(first))
    steps = [step for step in steps if step.type == "selection"]
    if root != "work" or len(steps) < 2:
        return root
    return ".".join([root, *(vhdl_name(node_text(step).lstrip(". ")) for step in steps[:2])])


def net_text(name: TSNode) -> str:
    """The text of *name* without its attribute: ``clk`` of ``clk'event``."""
    parts = [node_text(c) for c in named_children(name) if c.type != "attribute"]
    return "".join("".join(parts).split()).lower()


def _attribute(name: TSNode) -> str:
    last = named_children(name)[-1]
    return node_text(last).strip("' \t\r\n").lower() if last.type == "attribute" else ""


def bare(node: TSNode) -> TSNode:
    """*node* without the parentheses and single-child wrappers around it."""
    while True:
        inner = named_children(node)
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
    head = [c for c in named_children(name) if c.type != "parenthesis_group"]
    if not head or head[-1].type not in ("library_function", "selection"):
        return None
    return EDGE_FUNCTIONS.get(node_text(head[-1]).strip(". \t\r\n").lower())


def _negated(node: TSNode) -> TSNode | None:
    """The ``not`` around *node*, with or without parentheses."""
    while (parent := node.parent) is not None:
        parts = named_children(parent)
        if len(parts) == 2 and node_text(parts[0]).strip().lower() == "not":
            return parent
        if len(parts) != 1:
            return None
        node = parent
    return None


def _edges(cond: TSNode | None, objects: Collection[str], alone: bool = False) -> list[_Edge]:
    """The clock edges *cond* tests: ``rising_edge(clk)``, and ``clk'event``
    or ``not clk'stable`` beside a comparison of ``clk``. *alone*: also without
    one, where the edge is not known."""
    if cond is None:
        return []
    found: list[_Edge] = []
    levels: list[tuple[str, str | None, TSNode]] = []

    def walk(node: TSNode) -> None:
        if node.type == "name":
            edge = edge_function(node)
            groups = [c for c in named_children(node) if c.type == "parenthesis_group"]
            args = [n for c in groups for n in _names(c, objects)]
            if edge is not None and args:
                found.append(_Edge(net_root(args[0]), edge, [args[0]], [node]))
        elif node.type == "relational_expression":
            sides = [bare(c) for c in named_children(node) if c.type != "relational_operator"]
            equal = any(node_text(c).strip() == "=" for c in named_children(node))
            for side, other in (sides, sides[::-1]) if len(sides) == 2 else ():
                if side.type == "name" and not _attribute(side):
                    level = _LITERAL_LEVEL.get(node_text(other).strip()) if equal else None
                    levels.append((net_text(side), level, node))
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
            negated = _negated(name)
            if negated is None:
                continue
            event = negated
        level = next((lv for lv in levels if lv[0] == net_text(name)), None)
        if level is not None or alone:
            sites = [n for n in names if net_text(n) == net_text(name)]
            operands = [event] if level is None else [event, level[2]]
            found.append(_Edge(net_root(name), level[1] if level else None, sites, operands))
    return found


def clock_edges(cond: TSNode, objects: Collection[str]) -> list[_Edge]:
    """:func:`_edges`, but beside a call of an edge function an attribute tests
    data."""
    edges = _edges(cond, objects)
    return [e for e in edges if len(e.operands) == 1] or edges


#: ``(name, edge, site)`` of a clock.
_Clock = tuple[str, str | None, TSNode]
_BODY = "if_statement_body"


def process_clocks(
    body: TSNode, targets: Collection[TSNode], objects: Collection[str]
) -> tuple[list[_Clock], set[str]]:
    """The clocks the process *body* waits for without an edge function (#646).
    If there are none, the nets whose event it tests or waits for: which of them
    is the clock is not clear. *targets*: those of its signal assignments.

    An edge counts as in a concurrent assignment (:func:`_edges`), but not one
    tested behind another edge: that is a test of data. ``clk'event`` alone and
    ``wait until clk = '1'`` count where the process waits for nothing else."""
    ifs: list[tuple[TSNode, TSNode]] = []  # the statement, its condition
    others: list[TSNode] = []
    until: list[TSNode] = []
    waits: list[TSNode] = []

    def walk(node: TSNode, gated: bool) -> None:
        edge = False
        if node.type == "wait_statement":
            waits.append(node)
        elif node.type == "condition_clause":
            until.append(next(c for c in reversed(named_children(node)) if c.type != "until"))
        elif node.type == "when_expression" and not gated:
            others.append(node)
        elif node.type in ("if_statement", "elsif_statement"):
            cond = next(c for c in named_children(node) if c.type not in ("if", "elsif"))
            edge = bool(_edges(cond, objects, alone=True))
            if not gated:
                ifs.append((node, cond))
        for child in node.children:
            walk(child, gated or (edge and child.type == _BODY))

    walk(body, False)
    # Behind a wait for an edge, the process goes on at that edge only.
    tested = [e for cond in until for e in clock_edges(cond, objects)] or [
        e for cond in [*(c for _n, c in ifs), *others] for e in clock_edges(cond, objects)
    ]
    if tested:
        return [(e.clock, e.edge, e.sites[0]) for e in tested], set()
    if not targets:
        return [], set()  # a check, no register
    events = {net_root(n) for n in _names(body, objects) if _attribute(n) in ("event", "stable")}
    if len(waits) == len(until) == 1 and len(named_children(waits[0])) == 1:
        return _awaited(until[0], objects)
    single = [(n, cond, e) for n, cond in ifs for e in _edges(cond, objects, alone=True)]
    if len(events) == len(single) == 1 and not waits:
        node, cond, edge = single[0]
        if decides(cond, [edge]) and all(_only_behind(node, target) for target in targets):
            return [(edge.clock, None, edge.sites[0])], set()
    return [], events


def _awaited(cond: TSNode, objects: Collection[str]) -> tuple[list[_Clock], set[str]]:
    """:func:`process_clocks` for ``wait until`` *cond*, the only wait: the one
    net *cond* reads, if it waits for its event or level, or of several the one
    with the name of a clock."""
    names = {net_root(name): name for name in _names(cond, objects)}
    found: dict[str, str | None] = {
        e.clock: None for e in _edges(cond, objects, alone=True) if e.clock in names
    }
    for operand in _operands(cond):
        net = level_test(operand)
        if net in names and net is not None:
            text = node_text(bare(operand)).lower()
            low = sum((text.startswith("not"), "/=" in text, "'0'" in text or "false" in text))
            found[net] = "negedge" if low % 2 else "posedge"
    if len(names) > 1:
        named = [net for net in found if CLOCK_NAME_RE.search(net)]
        found = {net: found[net] for net in named} if len(named) == 1 else {}
    return [(net, edge, names[net]) for net, edge in found.items()], set() if found else set(names)


def _only_behind(node: TSNode, target: TSNode) -> bool:
    """Whether *target* is assigned in the last branch of an ``if``, which is
    that of *node*, or in one before it."""
    if any(c.type in ("elsif_statement", "else_statement") for c in node.children):
        return False
    first = node
    while first.type == "elsif_statement" and first.parent is not None:
        first = first.parent
    return first.start_byte <= target.start_byte and target.end_byte <= node.end_byte


def _operands(cond: TSNode) -> list[TSNode]:
    """The operands of the outer ``and`` chain of *cond*."""
    cond = bare(cond)
    if cond.type != "logical_expression":
        return [cond]
    parts = named_children(cond)
    if any(p.type == "logical_operator" and node_text(p).lower() != "and" for p in parts):
        return [cond]
    return [o for p in parts if p.type != "logical_operator" for o in _operands(p)]


def decides(cond: TSNode, edges: list[_Edge]) -> bool:
    """Whether *cond* holds at one of its *edges* only."""
    spans = {(o.start_byte, o.end_byte) for o in _operands(cond)}
    return any(
        all((bare(o).start_byte, bare(o).end_byte) in spans for o in e.operands) for e in edges
    )


def _copied(value: TSNode, objects: Collection[str], inverted: bool = False) -> list[str] | None:
    """The nets *value* passes on unchanged (none for a literal), whole, by
    constant elements or concatenated; ``None`` if there is logic. *inverted*:
    a ``not``, which keeps the bits apart, is none (#606)."""
    if next(_names(value, objects), None) is None:
        return []
    if value.type in ("waveform", "waveform_element"):
        parts = named_children(value)
        if value.type == "waveform" and len(parts) != 1:
            return None
        return _copied(parts[0], objects, inverted)
    value = bare(value)
    if value.type == "name":
        selects = named_children(value)[1:]
        plain = all(s.type == "parenthesis_group" and not list(_names(s, objects)) for s in selects)
        return [net_root(value)] if plain else None
    parts = named_children(value)
    if value.type == "simple_expression" and len(parts) == 3 and node_text(parts[1]) == "&":
        left, right = (_copied(part, objects, inverted) for part in (parts[0], parts[2]))
        return None if left is None or right is None else [*left, *right]
    if inverted and len(parts) == 2 and node_text(parts[0]).strip().lower() == "not":
        return _copied(parts[1], objects, inverted)
    return None


def level_test(cond: TSNode) -> str | None:
    """The one net *cond* tests for a level, or ``None``."""
    match = _LEVEL_RE.fullmatch(node_text(bare(cond)).strip())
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
        # ``q <= d when clk'event;``: no other value is loaded (#646).
        tests = [_edges(cond, objects, alone=True) for _value, cond in branches]
        cond = branches[-1][1] if branches else None
        if cond is None or not tests[-1] or sum(map(len, tests)) != 1:
            return None
        if not decides(cond, tests[-1]):
            return None
    out = ClockedAssignment()
    for edge in [*gate, *(e for es in tests for e in es)]:
        out.clocks[edge.clock] = out.clocks.get(edge.clock) or edge.edge
        out.terms.setdefault(edge.clock, set()).add(net_text(edge.sites[0]))
        out.clock_sites.update(n.id for n in edge.sites)
    # What stands before the first clock edge acts without the clock.
    first = 0 if gate else next(i for i, es in enumerate(tests) if es)
    template = len(out.clocks) == 1 and (guard is None or not gate or decides(guard, gate))
    assigns: list[list[object]] = []
    sources: set[str] = set()
    tested: set[str] = set()
    shifts = loaded = False
    for i, ((value, cond), edges) in enumerate(zip(branches, tests, strict=True)):
        reads = {net_root(n) for n in _names(cond, objects) if n.id not in out.clock_sites}
        copied = _copied(value, objects)
        if i >= first or cond is None:
            tested |= reads
        else:
            out.async_tests |= reads
            net = level_test(cond)
            # By name, too, as in a process: a reset net passes no launch domain
            # on, so a data net taken for one would hide crossings.
            if net is not None and copied == [] and RESET_NAME_RE.search(net):
                out.resets.append(net)
        if edges and cond is not None and not decides(cond, edges):
            template = False
        if copied == [target] or node_text(value).strip().lower() == "unaffected":
            continue  # it holds its value, which is no further stage
        if i >= first and not gate and not edges:
            template = False  # loaded whenever there is no edge
        if i < first and copied != []:
            loaded = True
        shifts = shifts or (copied is not None and target in copied)
        names = {net_root(n) for n in _names(value, objects)}
        sources |= names
        op = "logic"
        if i >= first or not names:
            if copied is not None:
                op = "copy"
            elif _copied(value, objects, inverted=True) is not None:
                op = "invert"
        assigns.append([target, op, sorted(names), []])
    if gate:
        tested |= {net_root(n) for n in _names(guard, objects) if n.id not in out.clock_sites}
    out.resets = sorted(set(out.resets) - out.clocks.keys())
    if not template:
        assigns = [[target, "logic", sorted(sources), []]]
    # A test before the edge is no capture enable, as a handshake has one.
    sources = {n for n in out.async_tests if not RESET_NAME_RE.search(n)}
    if sources:
        assigns.append([target, "logic", sorted(sources), []])
    out.cond_reads = sorted(n for n in tested if not RESET_NAME_RE.search(n))
    out.shifts = template and shifts and not sources and not loaded
    if target and not (template and shifts):
        out.assigns = assigns
    return out
