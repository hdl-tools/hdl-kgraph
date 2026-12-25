"""Instances that a ``bind`` adds to a unit (#578).

``bind core mon u (.c(clk));`` puts ``u`` into ``core``, which another file may hold.
Pass 1 makes the INSTANCE without saying what declares it. A BINDS ref of
``role="bind"`` has what the directive names. :func:`place_bound` looks that up once
every file is parsed and hands the link the IRs as if the instance stood in the body of
the unit, so that nothing behind it has to know of ``bind``. The stored IR stays as pass
1 made it, and a design with a ``bind`` is always linked as a whole.

A directive may name single instances of a unit (``bind top.i1 mon u();``). The graph
has the body of a unit once, so ``u`` is then in every instance of it, with a warning.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import replace
from typing import Any

from hdl_kgraph.ids import file_node_id
from hdl_kgraph.names import HierStep, hier_name, hier_steps, vhdl_name
from hdl_kgraph.parser.base import FileIR, UnresolvedRef
from hdl_kgraph.schema import (
    CONFIDENCE_AMBIGUOUS,
    CONFIDENCE_RESOLVED,
    Edge,
    EdgeKind,
    Language,
    Node,
    NodeKind,
)

_UNITS = (NodeKind.MODULE, NodeKind.INTERFACE, NodeKind.PROGRAM, NodeKind.ENTITY)

_CALL_RE = re.compile(r"([A-Za-z_]\w*)\s*\(")
#: How far the instances of a unit are counted.
MAX_COUNTED = 1 << 20


def is_bind(ref: UnresolvedRef) -> bool:
    """Whether *ref* says where the instance of a ``bind`` is."""
    return ref.edge_kind is EdgeKind.BINDS and ref.attrs.get("role") == "bind"


class _Units:
    """The design units of the parsed files, and the instances in each."""

    def __init__(self, file_irs: Iterable[FileIR]) -> None:
        self.nodes: dict[str, Node] = {}
        self._by_name: defaultdict[str, list[str]] = defaultdict(list)
        self._bodies: defaultdict[str, list[str]] = defaultdict(list)
        self._parent: dict[str, str] = {}
        #: Unit -> its instances, and name of a unit -> the instances of it.
        self._inside: defaultdict[str, list[Node]] = defaultdict(list)
        self._of: defaultdict[str, list[Node]] = defaultdict(list)
        self._totals: dict[str, int] = {}
        #: Unit -> the nets it declares outside its generate blocks, by name, and the
        #: names of all interfaces.
        self.nets: defaultdict[str, dict[str, Node]] = defaultdict(dict)
        self.interfaces = {"interface"}
        nets: dict[str, Node] = {}
        instances: dict[str, Node] = {}
        for ir in file_irs:
            for node in ir.nodes:
                if node.kind is NodeKind.INSTANCE:
                    instances.setdefault(node.id, node)
                elif node.kind in (NodeKind.SIGNAL, NodeKind.PORT) and "blocks" not in node.attrs:
                    nets.setdefault(node.id, node)
                elif node.id not in self.nodes and node.kind in (*_UNITS, NodeKind.ARCHITECTURE):
                    self.nodes[node.id] = node
                    if node.kind is NodeKind.ARCHITECTURE:
                        self._bodies[vhdl_name(str(node.attrs.get("of_entity")))].append(node.id)
                    else:
                        if node.kind is NodeKind.INTERFACE:
                            self.interfaces.add(node.name)
                        self._by_name[_key(node.name, node.language)].append(node.id)
            for edge in ir.local_edges:
                if edge.kind is EdgeKind.DECLARES:
                    self._parent.setdefault(edge.dst, edge.src)
                    if (net := nets.get(edge.dst)) is not None:
                        self.nets[edge.src].setdefault(net.name, net)
        for inst in instances.values():
            if (unit := self._parent.get(inst.id)) is not None:
                self._inside[unit].append(inst)
            self._of[_key(_target(inst), inst.language)].append(inst)

    def named(self, name: str, language: Language, file: str) -> list[str]:
        """The units that *name* can mean in *file*, by the rules for what an instance is
        of (``_Linker._score``), each architecture for an entity."""
        found = self._by_name.get(_key(name, language), [])
        if not found:
            other = Language.SYSTEMVERILOG if language is Language.VHDL else Language.VHDL
            found = [
                unit
                for key, units in self._by_name.items()
                if vhdl_name(key) == vhdl_name(name)
                for unit in units
                if (self.nodes[unit].language is Language.VHDL) == (other is Language.VHDL)
            ]
        local = [u for u in found if self.nodes[u].file == file]
        if len(local) == 1:
            found = local
        elif len(found) > 1:
            selected = [u for u in local or found if not self.nodes[u].attrs.get("conditional")]
            found = selected if len(selected) == 1 else found
        return [
            body
            for unit in found
            for body in (
                self._bodies.get(vhdl_name(self.nodes[unit].name), [])
                if self.nodes[unit].kind is NodeKind.ENTITY
                else ()
            )
            or [unit]
        ]

    def at(self, text: str, scope: str | None, file: str) -> tuple[list[str], bool]:
        """The units that *text* means, and whether it is the path of an instance: from the
        unit *scope* of the directive, or from the top level. An instance goes before a
        unit of the same name (LRM 23.11)."""
        steps = hier_steps(text.removeprefix("$root."))
        if not steps:
            return [], False
        if scope is not None and not text.startswith("$root."):
            found = self._down([scope], steps)
            if found:
                return found, True
        units = self.named(steps[0].name, Language.SYSTEMVERILOG, file)
        return self._down(units, steps[1:]), len(steps) > 1

    def settle(self, unit: str, name: str) -> tuple[str, str]:
        """What pass 1 would have made of *name* had it known *unit*: ``a_q`` of
        ``top.a_q`` in ``top``, and ``("s", ".a")`` of ``s.a`` for a variable ``s``. The
        rest is a hierarchical name, which the link looks up."""
        steps = hier_steps(name)
        nets = self.nets.get(unit, {})
        while len(steps) > 1 and steps[0].name not in nets:
            if steps[0].name != self.nodes[unit].name or steps[0].selects:
                break
            steps = steps[1:]
        if len(steps) < 2 or (net := nets.get(steps[0].name)) is None:
            return hier_name(steps) if steps else name, ""
        if net.kind is NodeKind.PORT:
            of = str(net.attrs.get("type_text") or "").partition(".")[0].strip()
            if of in self.interfaces:
                return hier_name(steps), ""
        rest = "".join(f".{step.name}{step.selects}" for step in steps[1:])
        return net.name, steps[0].selects + rest

    def _down(self, units: Sequence[str], steps: Sequence[HierStep]) -> list[str]:
        """What *steps* lead to from any of *units*."""
        if not steps:
            return list(units)
        found: dict[str, None] = {}
        for unit in units:
            for inst in self._inside.get(unit, ()):
                labels = _labels(inst)
                path = [*labels, inst.name]
                if [_plain(s.name, inst) for s in steps[: len(path)]] != path:
                    continue
                targets = self.named(_target(inst), inst.language, inst.file)
                found.update(dict.fromkeys(self._down(targets, steps[len(path) :])))
        return list(found)

    def total(self, unit: str, around: tuple[str, ...] = ()) -> int:
        """How many instances of *unit* the design has (at most :data:`MAX_COUNTED`)."""
        if unit in around:
            return 0
        if unit not in self._totals:
            count = 0
            node = self.nodes[unit]
            name = str(node.attrs.get("of_entity") or node.name)
            for inst in self._of.get(_key(name, node.language), ()):
                looped = any(str(s).endswith("[]") for s in inst.attrs.get("generate") or ())
                many = 2 if looped or inst.attrs.get("array") else 1
                holder = self._parent.get(inst.id)
                held = self.total(holder, (*around, unit)) if holder in self.nodes else 1
                count += many * (held if held or holder in around else 1)
            self._totals[unit] = min(count, MAX_COUNTED)
        return self._totals[unit]


def _key(name: str, language: Language) -> str:
    return vhdl_name(name) if language is Language.VHDL else name


def _plain(name: str, inst: Node) -> str:
    return _key(name, inst.language)


def _target(inst: Node) -> str:
    """The name of the unit that *inst* is of."""
    return str(inst.attrs.get("target") or "")


def _labels(inst: Node) -> list[str]:
    """The labels of the generate blocks around *inst*, outermost first."""
    implicit = list(inst.attrs.get("implicit_blocks") or ())
    return [
        str(scope).removesuffix("[]") or (str(implicit[at]) if at < len(implicit) else "")
        for at, scope in enumerate(inst.attrs.get("generate") or ())
    ]


def place_bound(file_irs: list[FileIR]) -> tuple[list[FileIR], list[str]]:
    """*file_irs* with each bound instance in the unit it is bound to, and the warnings:
    a target the build does not hold (the instance stays in the scope of the directive),
    and one that is a part of the instances of its unit.

    An instance bound to a name with several declarations is in each of them. No IR is
    changed in place."""
    if not any(is_bind(ref) for ir in file_irs for ref in ir.unresolved_refs):
        return file_irs, []
    units = _Units(file_irs)
    warnings: dict[str, None] = {}
    return [_placed(ir, units, warnings) for ir in file_irs], list(warnings)


def _placed(ir: FileIR, units: _Units, warnings: dict[str, None]) -> FileIR:
    binds = {ref.src_id: ref for ref in ir.unresolved_refs if is_bind(ref)}
    if not binds:
        return ir
    nodes: list[Node] = []
    edges = list(ir.local_edges)
    #: Bound instance -> the nodes that stand for it, each with the unit it is in.
    copies: dict[str, list[tuple[str, str]]] = {}
    for node in ir.nodes:
        if (bind := binds.get(node.id)) is None:
            nodes.append(node)
            continue
        placed = _homes(node, bind, units, warnings)
        sure = len(placed) == 1 and bind.confidence >= CONFIDENCE_RESOLVED
        for at, (home, path) in enumerate(placed):
            copy = replace(
                node,
                id=node.id if at == 0 else f"{node.id}@{home}",
                qualified_name=f"{path}.{node.name}" if path else node.name,
            )
            nodes.append(copy)
            edges.append(
                Edge(
                    src=home,
                    dst=copy.id,
                    kind=EdgeKind.DECLARES,
                    confidence=CONFIDENCE_RESOLVED if sure else CONFIDENCE_AMBIGUOUS,
                )
            )
            copies.setdefault(node.id, []).append((copy.id, home))
    refs: list[UnresolvedRef] = []
    for ref in ir.unresolved_refs:
        if is_bind(ref) or ref.src_id not in copies:
            refs.append(ref)
            continue
        for inst, home in copies[ref.src_id]:
            attrs = _read_in(home, ref.attrs, units) if home in units.nodes else ref.attrs
            refs.append(replace(ref, src_id=inst, attrs=attrs))
    return replace(ir, nodes=nodes, local_edges=edges, unresolved_refs=refs)


def _homes(
    inst: Node, bind: UnresolvedRef, units: _Units, warnings: dict[str, None]
) -> list[tuple[str, str]]:
    """What declares *inst*, each as ``(id, dotted path)``."""
    target, scope = str(bind.attrs["target"]), bind.attrs.get("scope")
    paths = [str(path) for path in bind.attrs.get("instances") or ()]
    where = f"{inst.file}:{inst.line_span[0]}"
    named, by_path = units.at(target, scope, inst.file)
    if paths:
        named = units.named(target, Language.SYSTEMVERILOG, inst.file)
    if not named:
        warnings[
            f"{where}: bind {target}: the build has no such module or instance; what "
            f"{inst.name} connects to is not followed"
        ] = None
        return [(str(scope or file_node_id(inst.file)), str(bind.attrs.get("scope_path") or ""))]
    lost = [path for path in paths if not units.at(path, scope, inst.file)[0]]
    if lost:
        warnings[f"{where}: bind {target}: no such instance: {', '.join(lost)}"] = None
    single = paths or [target]
    if (by_path or paths) and any(units.total(unit) > len(single) for unit in named):
        name = units.nodes[named[0]].name
        warnings[
            f"{where}: bind {', '.join(single)}: {inst.name} is taken to be in every "
            f"instance of {name}"
        ] = None
    return [(unit, units.nodes[unit].qualified_name) for unit in named]


def _read_in(unit: str, attrs: dict[str, Any], units: _Units) -> dict[str, Any]:
    """The *attrs* of a connection as pass 1 would have written them in the body of
    *unit*: the ``expr_facts`` name what *unit* declares."""
    if units.nodes[unit].language is Language.VHDL:
        attrs = {
            key: _folded(held) if key in ("expr_text", "expr_facts") else held
            for key, held in attrs.items()
        }
    facts = attrs.get("expr_facts")
    if not facts:
        return attrs
    facts = dict(facts)
    settled = {name: units.settle(unit, name) for name in {*facts["data"], *facts["index"]}}
    moved = {name for name, (net, _part) in settled.items() if net != name}
    called = _called(units.nodes[unit], str(attrs.get("expr_text") or ""))
    if called - set(facts["data"]):
        facts["op"] = "logic"
    if moved:
        cut = {name for name in moved if settled[name][1]}
        whole = {settled[name][0] for name in settled if name not in cut} - {""}
        parts: dict[str, set[str]] = {}
        held = (facts.get("parts") or {}).get("r") or {}
        for name in facts["data"]:
            net, part = settled[name]
            if name in held:
                parts.setdefault(net, set()).update(part + each for each in held[name])
            elif part:
                parts.setdefault(net, set()).add(part)
        plain = {settled[name][0] for name in facts["data"] if name not in held} & whole
        facts["parts"] = {
            "r": {net: sorted(each) for net, each in sorted(parts.items()) if net not in plain}
        }
        if "elements" in facts:
            facts["elements"] = {
                settled.get(name, (name, ""))[0]: each
                for name, each in facts["elements"].items()
                if name not in cut
            }
        if "select_drops" in facts:
            facts["select_drops"] = [
                [settled.get(name, (name, ""))[0], value, [settled.get(d, (d, ""))[0] for d in off]]
                for name, value, off in facts["select_drops"]
                if not cut.intersection((name, *off))
            ]
        for key in ("parts", "elements", "select_drops"):
            if key in facts and not (facts[key] if key != "parts" else facts[key]["r"]):
                del facts[key]
    for key in ("data", "index"):
        more = called if key == "data" else set()
        facts[key] = sorted({settled[name][0] for name in facts[key]} | more)
    return {**attrs, "expr_facts": facts}


def _called(unit: Node, text: str) -> set[str]:
    """The nets of *unit* that its functions called in *text* read."""
    reads = unit.attrs.get("unseen_reads") or {}
    return {net for name in _CALL_RE.findall(text) for net in reads.get(name, ())}


def _folded(held: Any) -> Any:
    """*held* with its names as VHDL has them, whose case says nothing."""
    if isinstance(held, str):
        return vhdl_name(held)
    if isinstance(held, dict):
        return {_folded(key): _folded(each) for key, each in held.items()}
    return [_folded(each) for each in held] if isinstance(held, list | tuple) else held
