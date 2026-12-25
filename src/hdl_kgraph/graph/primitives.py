"""Instances of user-defined primitives, followed as gates, flops and latches (#629).

Whether ``mx u (w, a, b);`` is an instance of a primitive or of a module is known
only once every file is parsed. :func:`expand` then gives each instance of a
primitive a PROCESS, as pass 1 gives one to a built-in gate (#239), with the
facts of the ``assign`` or ``always`` that the primitive's table comes to
(:mod:`hdl_kgraph.parser.primitives`). It works on the pass-1 IR of one unit,
before any link sees it, so that both link paths and ``update`` get the same; the
stored IR stays as pass 1 made it.

The INSTANCE keeps its edge to the PRIMITIVE. It gets no CONNECTS edges: a port
all instances share would make one net of what they connect.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from hdl_kgraph.graph.selects import SOME_BIT
from hdl_kgraph.parser.base import FileIR, UnresolvedRef
from hdl_kgraph.parser.positional import Copy, bind_positional, read_branches
from hdl_kgraph.parser.primitives import (
    COMBINATIONAL,
    FLOP,
    LATCH,
    UNKNOWN,
    Behaviour,
    merged_behaviour,
)
from hdl_kgraph.schema import CONFIDENCE_AMBIGUOUS, EdgeKind, Node, NodeKind

#: What an instance can be of, besides a primitive.
MODULE_KINDS = frozenset({NodeKind.MODULE, NodeKind.INTERFACE, NodeKind.PROGRAM})

_NAME_RE = re.compile(r"[A-Za-z_][\w$]*|\\\S+")
_MOVES = ("copy", "invert", "not")
_OTHER_EDGE = {"posedge": "negedge", "negedge": "posedge"}


@dataclass(frozen=True, order=True)
class Declared:
    """One declaration of a name that a primitive has."""

    file: str
    conditional: bool  # in a skipped `ifdef branch
    #: The ``ports`` and ``behaviour`` attrs of a primitive as JSON, ``""`` for a
    #: module.
    table: str

    @classmethod
    def of(cls, kind: NodeKind, file: str, attrs: Mapping[str, Any]) -> Declared:
        table = ""
        if kind is NodeKind.PRIMITIVE:
            ports = [port["name"] for port in attrs["ports"]]
            table = json.dumps([ports, attrs["behaviour"]], sort_keys=True)
        return cls(file, bool(attrs.get("conditional")), table)


#: The declarations of each name that a primitive has, those of modules too.
Primitives = Mapping[str, frozenset[Declared]]


def declared_in(irs: Iterable[FileIR]) -> dict[str, tuple[str, Declared]]:
    """``{node id: (name, declaration)}`` of the primitives and modules of *irs*."""
    return {
        node.id: (node.name, Declared.of(node.kind, node.file, node.attrs))
        for ir in irs
        for node in ir.nodes
        if (node.kind is NodeKind.PRIMITIVE or node.kind in MODULE_KINDS)
        and not node.attrs.get("unresolved")
    }


def primitives_of(entries: Iterable[tuple[str, Declared]]) -> dict[str, frozenset[Declared]]:
    """The :data:`Primitives` among *entries*, ``(name, declaration)`` pairs."""
    found: dict[str, set[Declared]] = {}
    for name, declared in entries:
        found.setdefault(name, set()).add(declared)
    return {
        name: frozenset(all_of) for name, all_of in found.items() if any(d.table for d in all_of)
    }


def differing(primitives: Primitives) -> list[str]:
    """A warning for each primitive that is not declared alike everywhere."""
    out: list[str] = []
    for name, declarations in sorted(primitives.items()):
        tables = {d.table for d in declarations if d.table}
        if len(tables) > 1:
            files = ", ".join(sorted({d.file for d in declarations if d.table}))
            out.append(
                f"primitive {name} is not declared alike everywhere ({files}); an instance that "
                "may be of either is followed as logic of all its inputs"
            )
    return out


def chosen(primitives: Primitives, name: str, file: str) -> list[Declared]:
    """Which of its declarations an instance of *name* in *file* is of, as the
    linker's candidates are chosen (``_Linker._score``)."""
    every = sorted(primitives.get(name, ()))
    local = [d for d in every if d.file == file]
    if len(local) == 1:
        return local
    selected = [d for d in local or every if not d.conditional]
    return selected if len(selected) == 1 else every


def expand(ir: FileIR, primitives: Primitives) -> FileIR:
    """*ir* with a PROCESS for each instance of one of *primitives*."""
    found: dict[str, list[Declared]] = {}
    for node in ir.nodes:
        if node.kind is NodeKind.INSTANCE:
            of = chosen(primitives, str(node.attrs.get("target")), node.file)
            if any(d.table for d in of):
                found[node.id] = of
    if not found:
        return ir
    refs: dict[str, list[UnresolvedRef]] = {inst: [] for inst in found}
    others: list[UnresolvedRef] = []
    for ref in ir.unresolved_refs:
        of = found.get(ref.src_id, [])
        if of and ref.edge_kind is EdgeKind.CONNECTS:
            refs[ref.src_id].append(ref)
        bound = ref.edge_kind in (EdgeKind.CONNECTS, EdgeKind.PARAMETERIZES)
        if not (bound and of and all(d.table for d in of)):  # a delay `#1` is no parameter
            others.append(ref)
    nodes: list[Node] = []
    edges = list(ir.local_edges)
    parents = {e.dst: e for e in ir.local_edges if e.kind is EdgeKind.DECLARES}
    for node in ir.nodes:
        nodes.append(node)
        if node.id not in found:
            continue
        of = found[node.id]
        if all(d.table for d in of) and "param_overrides" in node.attrs:
            attrs = {k: v for k, v in node.attrs.items() if k != "param_overrides"}
            nodes[-1] = replace(node, attrs=attrs)
        maker = _Maker(node, of, refs[node.id])
        # A clock per `ifdef branch: a flop per branch, as two `always` would be.
        makers = [maker] + [
            _Maker(node, of, refs[node.id], branch) for branch in range(1, len(maker.clocks))
        ]
        for maker in makers:
            nodes.append(maker.process)
            others += maker.refs
            if (declares := parents.get(node.id)) is not None:
                edges.append(replace(declares, dst=maker.process.id))
    return replace(ir, nodes=nodes, local_edges=edges, unresolved_refs=others)


@dataclass(frozen=True)
class _Actual:
    """What one port of an instance is connected to."""

    port: int
    ref: UnresolvedRef
    op: str = "copy"
    names: tuple[str, ...] = ()
    index: tuple[str, ...] = ()
    elements: Mapping[str, list[str]] | None = None
    drops: tuple[list[Any], ...] = ()
    parts: Mapping[str, list[str]] = field(default_factory=dict)
    bare: bool = False  # a plain name


def _actual(port: int, ref: UnresolvedRef) -> _Actual:
    text = str(ref.attrs.get("expr_text") or "").strip()
    facts = ref.attrs.get("expr_facts")
    if facts:
        return _Actual(
            port,
            ref,
            facts["op"],
            tuple(facts["data"]),
            tuple(facts["index"]),
            facts.get("elements"),
            tuple(facts.get("select_drops") or ()),
            (facts.get("parts") or {}).get("r") or {},
        )
    if _NAME_RE.fullmatch(text):
        return _Actual(port, ref, names=(text,), bare=True)
    return _Actual(port, ref)  # open, or a constant


class _Maker:
    """The PROCESS of the instance *inst* of a primitive and its refs. A flop has
    the clock number *branch* of :attr:`clocks`, those of its `` `ifdef `` branches."""

    def __init__(
        self,
        inst: Node,
        of: Sequence[Declared],
        connects: Sequence[UnresolvedRef],
        branch: int = 0,
    ) -> None:
        tables = [json.loads(d.table) for d in of if d.table]
        ports: list[str] = max((names for names, _behaviour in tables), key=len)
        self.behaviour = merged_behaviour(
            {Behaviour.read(behaviour) for _names, behaviour in tables}, len(ports) - 1
        )
        target = str(inst.attrs["target"])
        name = f"{target}@{inst.line_span[0]}"
        named = inst.name != name
        self.process = Node(
            id=inst.id.replace(f"::{NodeKind.INSTANCE.value}:", f"::{NodeKind.PROCESS.value}:", 1),
            kind=NodeKind.PROCESS,
            name=name,
            qualified_name=inst.qualified_name.removesuffix(inst.name) + name,
            file=inst.file,
            line_span=inst.line_span,
            language=inst.language,
            attrs={"style": "primitive", "primitive": target},
        )
        if branch:
            self.process.id += f"#{branch + 1}"
        for key, value in (
            ("instance", inst.name if named else None),
            ("conditional", inst.attrs.get("conditional")),
            ("cut", inst.attrs.get("cut")),
            ("generate", inst.attrs.get("generate")),
            ("implicit_blocks", inst.attrs.get("implicit_blocks")),
            ("blocks", inst.attrs.get("blocks")),
        ):
            if value is not None:
                self.process.attrs[key] = value
        self.refs: list[UnresolvedRef] = []
        self._emitted: dict[tuple[EdgeKind, str, str], UnresolvedRef] = {}
        # A module may be meant as well.
        self._cap = 1.0 if all(d.table for d in of) else CONFIDENCE_AMBIGUOUS
        self._cond_generate = inst.attrs.get("cond_generate")
        actuals = self._bind(connects, ports)
        self.outs = [a for a in actuals if a.port == 0]
        self.ins = [a for a in actuals if a.port > 0]
        clock = self.behaviour.clock
        clocks = [a for a in self.ins if clock is not None and a.port == clock[0] and a.names]
        self.clocks = clocks if self.behaviour.kind == FLOP else []
        self._follow(clocks[branch : branch + 1] if self.clocks else clocks)

    @staticmethod
    def _bind(connects: Sequence[UnresolvedRef], ports: Sequence[str]) -> list[_Actual]:
        ordered = [r for r in connects if r.attrs.get("position") is not None]
        at: Iterable[int | None] = (int(r.attrs["position"]) for r in ordered)
        if any("branches" in r.attrs for r in ordered):
            listed = [
                (read_branches(r.attrs.get("branches")), str(r.attrs.get("expr_text") or ""))
                for r in ordered
            ]
            at = bind_positional(
                listed,
                [[Copy((), (port, 1))] for port in range(len(ports))],
                {
                    here: r.attrs["compile"]
                    for (here, _text), r in zip(listed, ordered, strict=True)
                    if "compile" in r.attrs
                },
            )
        bound = [
            _actual(port, ref) for port, ref in zip(at, ordered, strict=True) if port is not None
        ]
        bound += [
            _actual(ports.index(name), ref)
            for ref in connects
            if (name := ref.attrs.get("port_name")) in ports
        ]
        return bound

    def _follow(self, clocks: Sequence[_Actual]) -> None:
        does = self.behaviour
        if does.clock is not None and not clocks:  # open, or a constant
            does = Behaviour(UNKNOWN, data=tuple(a.port for a in self.ins))
        resets = [(a, edge) for port, edge in does.resets for a in self.ins if a.port == port]
        attrs = self.process.attrs
        if does.kind == FLOP:
            assert does.clock is not None
            attrs["sensitivity"] = [
                {"edge": _edge(a, edge), "name": name}
                for a, edge in [*((a, does.clock[1]) for a in clocks), *resets]
                for name in ([_first(a)] if a in clocks else a.names)
            ]
            for a in clocks:
                edge = _edge(a, does.clock[1])
                self._ref(EdgeKind.CLOCKED_BY, _first(a), a, evidence="sensitivity", edge=edge)
            for a, edge in resets:
                for name in a.names:
                    self._ref(
                        EdgeKind.RESETS,
                        name,
                        a,
                        evidence="reset_test",
                        edge=_edge(a, edge),
                        is_async=True,
                    )
        elif does.kind == LATCH:
            attrs["combinational"] = True  # as `always_latch` has
        for a in self.outs:
            for name in a.names:
                self._ref(EdgeKind.DRIVES, name, a, role="lhs")
        for a in self.ins:
            if a in self.clocks and a not in clocks and does.kind == FLOP:
                continue  # the clock of another branch
            for name in a.names:
                if does.kind != FLOP or a not in clocks or name != _first(a):
                    self._ref(EdgeKind.READS, name, a, role="rhs")
        for a in [*self.outs, *self.ins]:
            for name in a.index:
                self._ref(EdgeKind.READS, name, a, role="rhs")
        data = [a for a in self.ins if a.port in does.data]
        moves = does.op in ("copy", "invert")
        taken = [[a] for a in data] if moves and data else [data]
        assigns: set[tuple[str, str, tuple[str, ...], tuple[str, ...]]] = set()
        for out in self.outs:
            for name in out.names:
                own = set() if does.kind in (FLOP, LATCH) else {name}
                if resets:
                    assigns.add((name, "copy", (), ()))
                for group in taken:
                    assigns.add(
                        (
                            name,
                            _op(does.op, group),
                            tuple(sorted({n for a in group for n in a.names} - own)),
                            tuple(sorted({n for a in [out, *group] for n in a.index})),
                        )
                    )
        attrs["assigns"] = [[n, op, list(d), list(i)] for n, op, d, i in sorted(assigns)]
        conds = [*clocks, *(a for a, _edge_ in resets)] if does.kind == LATCH else []
        attrs["cond_reads"] = sorted({n for a in conds for n in a.names})
        self._selects()
        self._parts()
        if does.kind == COMBINATIONAL and moves:
            self._whole_nets(does.op)

    def _whole_nets(self, op: str) -> None:
        """The facts of a copy (#198) or an inverted net (#216), of plain names."""
        if len(self.ins) != 1 or not all(a.bare for a in [*self.ins, *self.outs]):
            return
        source = self.ins[0].names[0]
        nets = [a.names[0] for a in self.outs if a.names[0] != source]
        if not nets:
            return
        if op == "invert":
            self.process.attrs["gate_terms"] = [[net, [source]] for net in nets]
            if not self._cond_generate:
                self.process.attrs["moves"] = [[net, source, True] for net in nets]  # #428
            return
        self.process.attrs["net_aliases"] = [[net, source] for net in nets]
        if self._cond_generate:
            self.process.attrs["cond_generate"] = True

    def _parts(self) -> None:
        """The ``parts`` of the nets that all connections name in parts (#632)."""
        clocks = self.clocks if self.behaviour.kind == FLOP else []
        read = [(a, n) for a in [*self.ins, *self.outs] for n in a.index]
        read += [(a, n) for a in self.ins for n in a.names if a not in clocks or n != _first(a)]
        parts: dict[str, Any] = {}
        for key, named in (("r", read), ("w", [(a, n) for a in self.outs for n in a.names])):
            found: dict[str, set[str]] = {}
            for a, name in named:
                found.setdefault(name, set()).update(a.parts.get(name, [""]))
            if held := {n: sorted(found[n]) for n in sorted(found) if "" not in found[n]}:
                parts[key] = held
        if parts:
            self.process.attrs["parts"] = parts

    def _selects(self) -> None:
        """``elements`` and ``select_drops`` of all inputs together: what holds of
        each connection that reads the name."""
        reads = [(a, {*a.names, *a.index}) for a in [*self.ins, *self.outs]]
        elements: dict[str, set[str]] = {}
        whole = {n for a, names in reads for n in names if n not in (a.elements or {})}
        for a in self.ins:
            for name, picked in (a.elements or {}).items():
                if name not in whole:
                    elements.setdefault(name, set()).update(picked)
        if elements:
            self.process.attrs["elements"] = {n: sorted(elements[n]) for n in sorted(elements)}
        drops: list[list[Any]] = []
        for a in self.ins:
            others = {n for b, names in reads if b is not a for n in names}
            for select, value, names in a.drops:
                if (left := sorted(set(names) - others)) or value == SOME_BIT:
                    drops.append([select, value, left])
        if drops:
            self.process.attrs["select_drops"] = drops

    def _ref(self, kind: EdgeKind, name: str, a: _Actual, **attrs: Any) -> None:
        confidence = min(a.ref.confidence, self._cap)
        # Where a function called in the connection reads the name (#476).
        lookups = (a.ref.attrs.get("call_blocks") or {}).get(name, [None])
        for blocks in lookups:
            known = self._emitted.get((kind, name, str(blocks)))
            if known is not None:
                known.confidence = max(known.confidence, confidence)
                continue
            ref = UnresolvedRef(
                edge_kind=kind,
                src_id=self.process.id,
                target_name=name,
                line_span=a.ref.line_span,
                attrs=attrs if blocks is None else {**attrs, "blocks": blocks},
                confidence=confidence,
            )
            self._emitted[kind, name, str(blocks)] = ref
            self.refs.append(ref)


def _first(a: _Actual) -> str:
    """The clock among the nets of *a*: the first one, as in an event control."""
    text = str(a.ref.attrs.get("expr_text") or "")
    return next((n for n in _NAME_RE.findall(text) if n in a.names), a.names[0])


def _edge(a: _Actual, edge: str) -> str:
    return _OTHER_EDGE[edge] if a.op in ("invert", "not") else edge


def _op(op: str, group: Sequence[_Actual]) -> str:
    """What the output is of the connections *group*, of which the table is *op*."""
    if op == "logic":
        return op
    ops = [a.op for a in group]
    if any(o not in _MOVES for o in ops):
        return "logic"
    moved = max(ops, key=_MOVES.index, default="copy")
    return "invert" if op == "invert" and moved == "copy" else moved
