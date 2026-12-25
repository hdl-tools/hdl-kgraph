"""Subsystems: the design's "Organize/Abstract" layer, derived from the hierarchy (#171).

A *subsystem* is a direct child instance of a top-level unit — ``soc_top/u_cpu``,
``soc_top/u_dma`` — with the size of the design sub-tree below it. *Relations*
between sibling subsystems (the issue's ``RELATES_TO``) are derived from facts
already in the graph:

``connected``
    the two instances' port bindings reference the same net in the parent
    (a data net: one that is neither a clock nor a reset).
``shared_clock`` / ``shared_reset``
    they are bound to the same parent net, and that net is a clock (resp. reset)
    domain net — its alias root in the clock (resp. reset) report's resolved
    aliasing (:func:`hdl_kgraph.graph.clocks.clock_view` / ``reset_view``:
    per instance, copies followed, #201) is the root of a ``CLOCKED_BY``
    (resp. ``RESETS``) target somewhere below.
``shared_protocol``
    both instantiated units speak a protocol of the same family
    (``SPEAKS_PROTOCOL`` → ``PROTOCOL.family``, #170).

**Confidence.** Each piece of evidence takes the *minimum* confidence of the
edges it is derived from: for a shared net, the two bindings' derived
``READS``/``DRIVES`` edges (1.0 for a named/positional binding of a resolved
port; a binding made by an implicit SV ``.*`` is capped at 0.8, the
unique-name-match tier, because the parent net is matched by name only); for a shared protocol
family, the two ``SPEAKS_PROTOCOL`` edges (0.4 / 0.6 / 0.8). A relation holds
if *any* of its evidence holds, so its ``confidence`` is the strongest
(maximum) evidence confidence and its ``weight`` is the number of distinct
shared nets (or protocol families).

**Why the hierarchy, not Louvain.** :func:`hdl_kgraph.graph.metrics.communities`
is order-sensitive across NetworkX versions and is documented as a *suggestion*;
a persisted, byte-identical summary (build == update, NetworkX path == SQL
path) needs a deterministic derivation, and the designer's own hierarchy is
both deterministic and the abstraction an engineer reasons in. No ``community``
hint is attached for the same reason.

**Bounded.** The computation needs only structural facts — tops, their direct
instances, a *unit-level* instantiation DAG (``parent unit → child unit:
count``, aggregated), the bindings of the tops' direct instances, the net-alias
pairs the clock report already scans, and the subsystem units' protocol edges —
never the dataflow bulk. :class:`SubsystemFacts` is that input; it is filled
from a NetworkX graph here (the build path) or straight from SQLite by
``storage.subsystems_sql.subsystem_summary_sql`` (the fallback / bounded ``update``
path), and both feed the one :func:`summarize`, so the two payloads cannot
drift. Subsystems and relations are listed up to a cap; counts stay exact.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import networkx as nx

from hdl_kgraph.graph import clocks
from hdl_kgraph.graph.branch_compiles import Compiles
from hdl_kgraph.schema import CONFIDENCE_UNIQUE_MATCH, EdgeKind, NodeKind

#: Instantiated unit kinds that make a subsystem (interfaces, programs and
#: primitives are plumbing, not blocks an engineer navigates by).
SUBSYSTEM_UNIT_KINDS = frozenset({NodeKind.MODULE.value, NodeKind.ENTITY.value})

#: Relation kinds, in reporting order.
RELATION_KINDS = ("connected", "shared_clock", "shared_reset", "shared_protocol")

#: Confidence cap for evidence from an implicit ``.*`` binding: the parent net
#: is matched by name only (the unique-name-match tier of ``schema.py``).
WILDCARD_CONFIDENCE = CONFIDENCE_UNIQUE_MATCH

#: Sub-tree walks stop here (mirrors ``analysis.hierarchy_tree``'s default).
MAX_DEPTH = 64

#: A net (or protocol family) shared by more sibling subsystems than this is
#: global plumbing; expanding it pairwise would be quadratic, so it is counted
#: in ``high_fanout_skipped`` instead of producing relations.
MAX_FANOUT = 64

#: Caps on the persisted lists (counts stay exact; ``truncated`` says so).
MAX_SUBSYSTEMS = 2_000
MAX_RELATIONS = 2_000

#: Evidence names listed per relation (``via``); ``weight`` stays exact.
MAX_VIA = 5


@dataclass
class SubsystemFacts:
    """The bounded structural input of :func:`summarize`.

    Every field is plain data so the NetworkX and SQL extractors can fill it
    identically; order is irrelevant (``summarize`` sorts everything).
    """

    #: ``(top_id, name, file)`` for every top-level MODULE/ENTITY.
    tops: list[tuple[str, str, str]] = field(default_factory=list)
    #: ``(top_id, instance_id, instance_name, target_id, confidence)``, one row
    #: per INSTANTIATES edge of an instance declared by the top (or its
    #: architectures).
    children: list[tuple[str, str, str, str, float]] = field(default_factory=list)
    #: ``unit_id -> (name, kind, file, line, unresolved)`` for every
    #: instantiation target among :attr:`children`.
    units: dict[str, tuple[str, str, str, int, bool]] = field(default_factory=dict)
    #: Unit-level instantiation DAG: ``parent unit -> {child unit: instance edges}``.
    dag: dict[str, dict[str, int]] = field(default_factory=dict)
    #: Unresolved-stub ids among the DAG's child units (not counted as units).
    stubs: set[str] = field(default_factory=set)
    #: ``(instance_id, net_id, net_name, confidence, wildcard)`` port bindings
    #: of the tops' direct instances to nets of the top.
    bindings: list[tuple[str, str, str, float, bool]] = field(default_factory=list)
    #: ``net_id -> "clock" | "reset"`` for bound nets in a clock/reset domain.
    net_class: dict[str, str] = field(default_factory=dict)
    #: ``unit_id -> {protocol family: best SPEAKS_PROTOCOL confidence}``.
    speaks: dict[str, dict[str, float]] = field(default_factory=dict)


# --------------------------------------------------------------------------- #
# The one shared computation
# --------------------------------------------------------------------------- #
def summarize(facts: SubsystemFacts) -> dict[str, Any]:
    """The ``subsystems`` payload from *facts* (deterministic, JSON-native)."""
    name_count: dict[str, int] = defaultdict(int)
    for _tid, name, _file in facts.tops:
        name_count[name] += 1
    top_label = {
        tid: (name if name_count[name] == 1 else f"{name}@{file}") for tid, name, file in facts.tops
    }

    # One subsystem per direct instance; an ambiguous instance (several
    # INSTANTIATES candidates) takes its most confident, then smallest-id target.
    by_instance: dict[tuple[str, str], list[tuple[float, str, str]]] = defaultdict(list)
    for tid, inst_id, inst_name, target, conf in facts.children:
        if tid in top_label:
            by_instance[(tid, inst_id)].append((conf, target, inst_name))
    walker = _SubtreeWalker(facts.dag, facts.stubs)
    subsystems: list[dict[str, Any]] = []
    # Instance id -> its subsystem ids: one per top that declares it. Several, if
    # it is written in a header that several tops of one name include (#557).
    subs_of: dict[str, list[str]] = defaultdict(list)
    top_of: dict[str, str] = {}  # subsystem id -> top label
    unit_of: dict[str, str] = {}  # subsystem id -> instantiated unit id
    # Sorted: of same-named instances of one top the first keeps the plain id, and
    # the order they were read in is another after an `update` (#557).
    for (tid, inst_id), cands in sorted(by_instance.items()):
        conf, target, inst_name = sorted(cands, key=lambda c: (-c[0], c[1]))[0]
        unit = facts.units.get(target)
        if unit is None:
            continue
        name, kind, file, line, unresolved = unit
        if kind not in SUBSYSTEM_UNIT_KINDS:
            continue
        sid = f"{top_label[tid]}/{inst_name}"
        if sid in top_of:  # same-named instances (e.g. in two generate arms)
            sid = f"{sid}#{inst_id}"
        subs_of[inst_id].append(sid)
        top_of[sid] = top_label[tid]
        unit_of[sid] = target
        unit_count, instance_count, depth = walker.stats(target)
        subsystems.append(
            {
                "id": sid,
                "top": top_label[tid],
                "instance": inst_name,
                "unit": name,
                "kind": kind,
                "file": file,
                "line": line,
                "confidence": conf,
                "unresolved": unresolved,
                "unit_count": unit_count,
                "instance_count": instance_count,
                "depth": depth,
            }
        )

    relations, skipped = _relations(facts, subs_of, top_of, unit_of)
    degree: dict[str, int] = defaultdict(int)
    by_kind = dict.fromkeys(RELATION_KINDS, 0)
    for rel in relations:
        degree[rel["a"]] += 1
        degree[rel["b"]] += 1
        by_kind[rel["kind"]] += 1
    for sub in subsystems:
        sub["relation_count"] = degree[sub["id"]]
    subsystems.sort(key=lambda s: (s["top"], s["instance"], s["id"]))
    rank = {kind: i for i, kind in enumerate(RELATION_KINDS)}
    relations.sort(key=lambda r: (-r["weight"], -r["confidence"], rank[r["kind"]], r["a"], r["b"]))
    return {
        "method": "hierarchy",
        "top_count": len({s["top"] for s in subsystems}),
        "subsystem_count": len(subsystems),
        "relation_count": len(relations),
        "by_kind": by_kind,
        "high_fanout_skipped": skipped,
        "truncated": len(subsystems) > MAX_SUBSYSTEMS or len(relations) > MAX_RELATIONS,
        "subsystems": subsystems[:MAX_SUBSYSTEMS],
        "relations": relations[:MAX_RELATIONS],
    }


class _SubtreeWalker:
    """Sub-tree size over the unit-level DAG.

    ``instance_count`` is elaborated (a unit instantiated twice counts its
    contents twice) and ``depth`` is the deepest instantiation chain below the
    unit; both are memoised per unit whenever the walk below it was not cut, so
    a memoised value never depends on the order units are visited in.
    ``unit_count`` (distinct resolved units, the unit itself included) is a
    reachability set per subsystem. An instantiation cycle contributes nothing
    past the back edge; the walk stops at :data:`MAX_DEPTH`.
    """

    def __init__(self, dag: dict[str, dict[str, int]], stubs: set[str]) -> None:
        self._dag = {u: sorted(children.items()) for u, children in dag.items()}
        self._stubs = stubs
        self._memo: dict[str, tuple[int, int]] = {}

    def stats(self, unit: str) -> tuple[int, int, int]:
        seen = {unit}
        frontier = [unit]
        while frontier:
            nxt: list[str] = []
            for u in frontier:
                for child, _n in self._dag.get(u, ()):
                    if child not in seen:
                        seen.add(child)
                        nxt.append(child)
            frontier = nxt
        units = sum(1 for u in seen if u not in self._stubs)
        instances, depth, _cut = self._count(unit, frozenset())
        return units, instances, depth

    def _count(self, unit: str, stack: frozenset[str]) -> tuple[int, int, bool]:
        """``(instances, depth, cut)``; *cut* when a cycle or the depth cap
        truncated the walk below *unit* (such results are not memoised)."""
        memo = self._memo.get(unit)
        if memo is not None:
            return memo[0], memo[1], False
        if unit in stack or len(stack) >= MAX_DEPTH:
            return 0, 0, True
        inner = stack | {unit}
        instances = 0
        depth = 0
        cut = False
        for child, n in self._dag.get(unit, ()):
            c_inst, c_depth, c_cut = self._count(child, inner)
            instances += n * (1 + c_inst)
            depth = max(depth, 1 + c_depth)
            cut = cut or c_cut
        if not cut:
            self._memo[unit] = (instances, depth)
        return instances, depth, cut


def _relations(
    facts: SubsystemFacts,
    subs_of: dict[str, list[str]],
    top_of: dict[str, str],
    unit_of: dict[str, str],
) -> tuple[list[dict[str, Any]], int]:
    """Pairwise sibling relations plus the number of high-fanout groups skipped."""
    # (top, kind, group key) -> {subsystem: best evidence confidence}, with the
    # group's display name; a group is one shared net or one protocol family.
    groups: dict[tuple[str, str, str], dict[str, float]] = defaultdict(dict)
    label: dict[tuple[str, str, str], str] = {}
    for inst_id, net_id, net_name, conf, wildcard in facts.bindings:
        if wildcard:
            conf = min(conf, WILDCARD_CONFIDENCE)
        net_kind = facts.net_class.get(net_id)
        kind = {"clock": "shared_clock", "reset": "shared_reset"}.get(net_kind or "", "connected")
        for sid in subs_of.get(inst_id, ()):
            key = (top_of[sid], kind, net_id)
            held = groups[key].get(sid)
            groups[key][sid] = conf if held is None else max(held, conf)
            label[key] = net_name
    for sid, unit in unit_of.items():
        for family, conf in facts.speaks.get(unit, {}).items():
            key = (top_of[sid], "shared_protocol", family)
            groups[key][sid] = conf
            label[key] = family

    evidence: dict[tuple[str, str, str], list[tuple[str, float]]] = defaultdict(list)
    skipped = 0
    for key in sorted(groups):
        members = sorted(groups[key].items())
        if len(members) < 2:
            continue
        if len(members) > MAX_FANOUT:
            skipped += 1
            continue
        for i, (a, ca) in enumerate(members):
            for b, cb in members[i + 1 :]:
                evidence[(a, b, key[1])].append((label[key], min(ca, cb)))
    relations = [
        {
            "a": a,
            "b": b,
            "kind": kind,
            "weight": len(items),
            "confidence": max(c for _n, c in items),
            "via": sorted({n for n, _c in items})[:MAX_VIA],
        }
        for (a, b, kind), items in evidence.items()
    ]
    return relations, skipped


# --------------------------------------------------------------------------- #
# NetworkX extractor (the build path)
# --------------------------------------------------------------------------- #
def _is_stub(g: nx.MultiDiGraph, node_id: str) -> bool:
    return bool(g.nodes[node_id].get("attrs", {}).get("unresolved"))


def _kind(g: nx.MultiDiGraph, node_id: str) -> str:
    kind = g.nodes[node_id].get("kind")
    return str(kind.value) if isinstance(kind, NodeKind) else str(kind)


def _out(g: nx.MultiDiGraph, node_id: str, kind: EdgeKind) -> Iterable[tuple[str, dict[str, Any]]]:
    return ((v, d) for _u, v, d in g.out_edges(node_id, data=True) if d["kind"] is kind)


def facts_from_graph(g: nx.MultiDiGraph, compiles: Compiles | None = None) -> SubsystemFacts:
    """Fill :class:`SubsystemFacts` from an in-memory graph (the build path). *compiles*
    are those of the design, if they are known."""
    taken = (compiles or clocks.graph_compiles(g)).default
    facts = SubsystemFacts()
    implements: dict[str, list[str]] = defaultdict(list)  # entity -> architectures
    arch_entities: dict[str, list[str]] = defaultdict(list)  # architecture -> entities
    for u, v, d in g.edges(data=True):
        if d["kind"] is EdgeKind.IMPLEMENTS:
            implements[v].append(u)
            arch_entities[u].append(v)

    instantiated = {v for _u, v, d in g.edges(data=True) if d["kind"] is EdgeKind.INSTANTIATES}
    for node_id, data in g.nodes(data=True):
        if (
            _kind(g, node_id) in SUBSYSTEM_UNIT_KINDS
            and not _is_stub(g, node_id)
            and node_id not in instantiated
        ):
            facts.tops.append((node_id, str(data["name"]), str(data.get("file", ""))))

    # Unit-level DAG: every DECLARES(holder -> INSTANCE) x INSTANTIATES(instance -> unit).
    for holder, inst_id, d in g.edges(data=True):
        if d["kind"] is not EdgeKind.DECLARES or _kind(g, inst_id) != NodeKind.INSTANCE.value:
            continue
        parents = arch_entities.get(holder) or [holder]
        for target, _e in _out(g, inst_id, EdgeKind.INSTANTIATES):
            if _is_stub(g, target):
                facts.stubs.add(target)
            for parent in parents:
                children = facts.dag.setdefault(parent, {})
                children[target] = children.get(target, 0) + 1

    top_ids = {t[0] for t in facts.tops}
    holder_top: dict[str, str] = {}
    for tid in top_ids:
        holder_top[tid] = tid
        for arch in implements.get(tid, ()):
            holder_top[arch] = tid
    inst_top: dict[str, str] = {}
    for holder, tid in holder_top.items():
        for inst_id, _d in _out(g, holder, EdgeKind.DECLARES):
            if _kind(g, inst_id) != NodeKind.INSTANCE.value:
                continue
            inst_top[inst_id] = tid
            for target, e in _out(g, inst_id, EdgeKind.INSTANTIATES):
                facts.children.append(
                    (tid, inst_id, str(g.nodes[inst_id]["name"]), target, float(e["confidence"]))
                )
                t = g.nodes[target]
                span = t.get("line_span") or (0, 0)
                facts.units[target] = (
                    str(t["name"]),
                    _kind(g, target),
                    str(t.get("file", "")),
                    int(span[0]),
                    _is_stub(g, target),
                )

    # Port bindings of the tops' direct instances: the linker's derived
    # READS/DRIVES (it expands ``.*`` too), flagged when the port was bound by
    # an implicit ``.*`` (a wildcard CONNECTS on the same port).
    raw: list[tuple[str, str, str, float, str]] = []
    wildcard_ports: set[tuple[str, str]] = set()
    for inst_id in inst_top:
        for _u, net, e in g.out_edges(inst_id, data=True):
            attrs = e.get("attrs") or {}
            if e["kind"] is EdgeKind.CONNECTS and attrs.get("wildcard"):
                wildcard_ports.add((inst_id, str(attrs.get("port_name"))))
            elif (
                e["kind"] in (EdgeKind.READS, EdgeKind.DRIVES)
                and attrs.get("derived") == "connects"
            ):
                name = str(g.nodes[net]["name"])
                port = str(attrs.get("via_port"))
                raw.append((inst_id, net, name, float(e["confidence"]), port))
    facts.bindings = [
        (inst, net, name, conf, (inst, port) in wildcard_ports)
        for inst, net, name, conf, port in raw
    ]

    facts.net_class = classify_nets(
        {b[1] for b in facts.bindings},
        clocks.clock_view(g, taken=taken),
        clocks.reset_view(g, taken),
    )

    for unit in {c[3] for c in facts.children}:
        for proto, e in _out(g, unit, EdgeKind.SPEAKS_PROTOCOL):
            family = (g.nodes[proto].get("attrs") or {}).get("family")
            if family:
                add_speaks(facts.speaks, unit, str(family), float(e["confidence"]))
    return facts


def classify_nets(
    nets: Iterable[str], clock_view: clocks.AliasView, reset_view: clocks.AliasView
) -> dict[str, str]:
    """``net -> "clock"/"reset"`` by resolved alias root (clock wins); shared by both paths.

    Each view is the analysis' own (#201): a net is a clock net when, in the
    clock aliasing resolved per instance with clock-path copies followed, its
    root is a CLOCKED_BY target's; likewise for resets. The plain name-level
    union-find merged nets through shared formal ports (#176), so a reset
    bound to a formal some other instance binds to a clock read as a clock.
    """
    out: dict[str, str] = {}
    for net in nets:
        if clock_view.find(net) in clock_view.target_roots:
            out[net] = "clock"
        elif reset_view.find(net) in reset_view.target_roots:
            out[net] = "reset"
    return out


def add_speaks(speaks: dict[str, dict[str, float]], unit: str, family: str, conf: float) -> None:
    """Record *unit* speaking *family*, keeping the best confidence."""
    families = speaks.setdefault(unit, {})
    families[family] = max(conf, families.get(family, 0.0))


def subsystem_summary(g: nx.MultiDiGraph, compiles: Compiles | None = None) -> dict[str, Any]:
    """The ``subsystems`` payload from an in-memory graph (the build path)."""
    return summarize(facts_from_graph(g, compiles))
