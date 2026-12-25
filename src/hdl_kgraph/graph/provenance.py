"""Which compilation unit produced each node and pass-1 edge (#446).

A node's ``file`` is where its text is; its **unit** is the compilation unit
(the file preprocessed standalone, ``FileIR.path``) whose IR emitted it. They
differ for everything a header splices into its includer: ``top.u`` declared
in ``zbody.svh`` belongs to the unit ``guarded_late.sv``. A full link keeps
the best occurrence of an id across the IRs, the first in compile order of
several (:func:`best_producers`): one of selected code comes before one of a
branch that a compile without defines skips (#537). Pass 2's own nodes and
edges (stubs, resolved edges) have no unit (``''``).

An incremental ``update`` re-parses the dirty units and must leave exactly
what a full link of the new IR set would. :func:`plan_provenance` works out,
for every *contested* node id and pass-1 edge key, which unit produces it
now:

* the items a dirty unit produced before (their stored unit is dirty), and
* the items a dirty unit's fresh IR produces.

A clean unit's IR is unchanged, so an item it produced before it still
produces. The new owner is the best producer, which needs a look at the clean
IRs only when a dirty unit that owned an item no longer produces it, or a worse
copy (it dropped the `` `include``, or moved it into a branch): then a clean
unit that splices the same header may produce it, and only such units (by the
stored ``included`` lists) are decoded, in order, until no later one can be
better.
Both link paths share this plan; they differ only in where the stored side
and the clean IRs come from (the prior graph, or SQLite).
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from hdl_kgraph.parser.base import FileIR, UnresolvedRef
from hdl_kgraph.schema import CONFIDENCE_RESOLVED, Edge, EdgeKind, Node

#: A pass-1 edge's identity: the full link keeps one edge per key.
EdgeKey = tuple[str, str, EdgeKind]

#: How good a copy of an item is, the lowest best: its :func:`weakness`, then the place
#: of its unit in compile order.
Place = tuple[float, float]

#: The :func:`weakness` of a node, and of an edge, of selected code.
_BEST_NODE = 0.0
_BEST_EDGE = -CONFIDENCE_RESOLVED


def weakness(item: Node | Edge) -> float:
    """What makes a copy of *item* worse than another (#537): that it is of an
    `` `ifdef `` branch that a compile without defines skips."""
    return -item.confidence if isinstance(item, Edge) else node_weakness(item.attrs)


def node_weakness(attrs: Mapping[str, Any]) -> float:
    """The :func:`weakness` of a node with these *attrs*."""
    return 1.0 if attrs.get("conditional") else _BEST_NODE


def best_producers(file_irs: Iterable[FileIR]) -> dict[str, tuple[FileIR, Node]]:
    """id -> the unit, and the copy of the node, that a full link keeps."""
    best: dict[str, tuple[FileIR, Node]] = {}
    for ir in file_irs:
        for node in ir.nodes:
            held = best.setdefault(node.id, (ir, node))
            if held[1] is not node and weakness(node) < weakness(held[1]):
                best[node.id] = (ir, node)
    return best


def best_edges(file_irs: Iterable[FileIR]) -> dict[EdgeKey, tuple[FileIR, Edge]]:
    """The same for the pass-1 edges."""
    best: dict[EdgeKey, tuple[FileIR, Edge]] = {}
    for ir in file_irs:
        for edge in ir.local_edges:
            key = (edge.src, edge.dst, edge.kind)
            held = best.setdefault(key, (ir, edge))
            if held[1] is not edge and weakness(edge) < weakness(held[1]):
                best[key] = (ir, edge)
    return best


def node_unit(node: Node, unit: str) -> str:
    """The unit recorded for *node* when *unit*'s IR emits it first: none for
    a pass-1 stub (an unresolved macro or include), which every unit that
    names it emits alike and the link keeps by reference, like pass 2's."""
    return "" if node.attrs.get("unresolved") else unit


def declaring_scope(rows: Iterable[tuple[str, str]], order: Mapping[str, int] | None) -> str | None:
    """The scope a node's names resolve in, of the (scope, unit) of each
    DECLARES edge to it: the one whose unit compiles last, as a full link
    leaves it (#497). A header spliced into like-named modules of several
    files has its nodes once, and an edge from each module.

    *order* ranks the units; without it (a reader of a linked graph, which
    does not record it) their paths do, the order files are discovered in.
    A pass-2 edge has no unit: it comes first, so any pass-1 edge wins."""

    def rank(row: tuple[str, str]) -> tuple[float, str, str]:
        scope, unit = row
        if order is None or not unit:
            return (-1, unit, scope)
        return (order.get(unit, -1), unit, scope)

    last = max(rows, key=rank, default=None)
    return last[0] if last is not None else None


def superseded_refs(file_irs: Sequence[FileIR]) -> set[int]:
    """The ``id()`` of the references that a copy of selected code holds, too (#537).

    The references of every copy of a node are resolved, as another unit may set other
    macros. Of two that say the same, the one of a skipped branch gives way."""
    skipped = {n.id for ir in file_irs for n in ir.nodes if node_weakness(n.attrs)}
    if not skipped:
        return set()
    both = {
        n.id for ir in file_irs for n in ir.nodes if n.id in skipped and not node_weakness(n.attrs)
    }
    said: defaultdict[tuple[str, EdgeKind, str, str], list[UnresolvedRef]] = defaultdict(list)
    for ir in file_irs if both else ():
        for ref in ir.unresolved_refs:
            if ref.src_id in both:
                attrs = repr(sorted(ref.attrs.items(), key=lambda item: item[0]))
                said[ref.src_id, ref.edge_kind, ref.target_name, attrs].append(ref)
    out: set[int] = set()
    for refs in said.values():
        best = max(ref.confidence for ref in refs)
        out.update(id(ref) for ref in refs if ref.confidence < best)
    return out


@dataclass
class ProvenancePlan:
    """What an incremental link writes for the contested items."""

    #: id -> (unit, node): add, or rewrite with this unit's version.
    nodes: dict[str, tuple[str, Node]] = field(default_factory=dict)
    #: key -> (unit, edge): add, or rewrite with this unit's version.
    edges: dict[EdgeKey, tuple[str, Edge]] = field(default_factory=dict)
    #: Contested items no unit produces any more.
    dropped_nodes: set[str] = field(default_factory=set)
    dropped_edges: set[EdgeKey] = field(default_factory=set)
    #: Ids a dirty unit owned and a clean unit owns now (it still splices the
    #: header the dirty one dropped): their refs must be re-resolved.
    restored: set[str] = field(default_factory=set)
    #: id -> the clean unit that owned it before an earlier dirty unit took it.
    reowned: dict[str, str] = field(default_factory=dict)
    #: The clean IRs decoded for the search, by unit.
    decoded: dict[str, FileIR] = field(default_factory=dict)
    #: Every unit's place in compile order (the filelist / library IRs last).
    order: dict[str, int] = field(default_factory=dict)


def plan_provenance(
    dirty_irs: Sequence[FileIR],
    dirty: set[str],
    stored_nodes: Mapping[str, tuple[str, float, str]],
    stored_edges: Mapping[EdgeKey, tuple[str, float, str]],
    stored_owner: Callable[[set[str]], Mapping[str, tuple[str, float]]],
    stored_edge_owner: Callable[[set[EdgeKey]], Mapping[EdgeKey, tuple[str, float]]],
    order: Mapping[str, int],
    included: Mapping[str, Iterable[str]] | None,
    clean_ir: Callable[[str], FileIR | None],
    tail_irs: Sequence[FileIR] = (),
) -> ProvenancePlan:
    """Settle the owner of every contested node and pass-1 edge.

    *dirty_irs* are the dirty units' fresh IRs; *stored_nodes* /
    *stored_edges* the stored items a dirty unit owned, with that unit, the
    :func:`weakness` and the item's file (an edge's: its src's); *stored_owner* /
    *stored_edge_owner* give the stored unit and weakness of other items (absent:
    not stored, or no unit). *order* ranks the units (compile order); *included*
    lists the headers each clean unit splices (None: every unit in *order*
    may produce an orphan, for a caller with every IR at hand); *clean_ir* decodes a clean
    unit's IR; *tail_irs* (filelist / library IRs, always at hand) come after
    every unit."""
    tail_rank = {ir.path: len(order) + i for i, ir in enumerate(tail_irs)}
    plan = ProvenancePlan(order={**tail_rank, **order})

    def rank(unit: str) -> float:
        return plan.order.get(unit, math.inf)

    fresh_nodes = {
        key: (ir.path, node)
        for key, (ir, node) in best_producers(dirty_irs).items()
        if node_unit(node, ir.path)
    }
    fresh_edges = {key: (ir.path, edge) for key, (ir, edge) in best_edges(dirty_irs).items()}

    node_orphans = _settle(
        fresh_nodes, stored_nodes, stored_owner, dirty, rank, plan.nodes, plan.reowned
    )
    edge_orphans = _settle(fresh_edges, stored_edges, stored_edge_owner, dirty, rank, plan.edges)
    if node_orphans or edge_orphans:
        _search(plan, node_orphans, edge_orphans, dirty, rank, included, clean_ir, tail_irs, order)
    for key in node_orphans:
        if key in plan.nodes:
            continue
        if key in fresh_nodes:
            plan.nodes[key] = fresh_nodes[key]
        else:
            plan.dropped_nodes.add(key)
    for edge_key in edge_orphans:
        if edge_key in plan.edges:
            continue
        if edge_key in fresh_edges:
            plan.edges[edge_key] = fresh_edges[edge_key]
        else:
            plan.dropped_edges.add(edge_key)
    return plan


#: The place of an item that no dirty unit produces.
NOWHERE: Place = (math.inf, math.inf)


def _settle(
    fresh: Mapping,
    contested: Mapping,
    owner_of: Callable,
    dirty: set[str],
    rank: Callable[[str], float],
    out: dict,
    reowned: dict | None = None,
) -> dict:
    """Owners that need no clean IR; returns the orphans: key -> (bound, file),
    *bound* the place a clean producer must beat (the best dirty one's)."""
    stored = {key: (unit, weak) for key, (unit, weak, _) in contested.items()}
    stored.update(owner_of(set(fresh) - set(contested)))
    orphans: dict = {}
    # Fresh items in IR order, then the rest as stored: the plan's order is
    # the order the link adds them in, and must not vary run to run.
    for key in [*fresh, *(k for k in contested if k not in fresh)]:
        before, weak = stored.get(key, ("", 0.0))
        now = fresh.get(key)
        place = (weakness(now[1]), rank(now[0])) if now is not None else NOWHERE
        if before and before not in dirty:
            # A clean unit still produces it; a better or earlier dirty one takes it over.
            if now is not None and place < (weak, rank(before)):
                out[key] = now
                if reowned is not None:
                    reowned[key] = before
            continue
        if not before or (now is not None and now[0] == before and place[0] <= weak):
            # New, or its dirty owner still produces it, no worse than before (no
            # clean unit comes before: it would have been the owner already).
            if now is not None:
                out[key] = now
            continue
        file = contested[key][2] if key in contested else ""
        orphans[key] = (place, file)
    return orphans


def _search(
    plan: ProvenancePlan,
    node_orphans: dict[str, tuple[Place, str]],
    edge_orphans: dict[EdgeKey, tuple[Place, str]],
    dirty: set[str],
    rank: Callable[[str], float],
    included: Mapping[str, Iterable[str]] | None,
    clean_ir: Callable[[str], FileIR | None],
    tail_irs: Sequence[FileIR],
    order: Mapping[str, int],
) -> None:
    """Find the best clean producer of each orphan, before its bound.

    Only a unit that splices the orphan's file (or is that file) can produce
    it, so only those are decoded, in compile order."""
    files = {file for _, file in (*node_orphans.values(), *edge_orphans.values()) if file}
    # What each copy found so far has to beat; without those no later one can.
    node_bounds = {key: bound for key, (bound, _) in node_orphans.items()}
    edge_bounds = {key: bound for key, (bound, _) in edge_orphans.items()}
    if included is None:
        candidates = [unit for unit in order if unit not in dirty]
    else:
        candidates = [
            unit
            for unit, headers in included.items()
            if unit not in dirty and (unit in files or not files.isdisjoint(headers))
        ]
    sources: list[tuple[str, FileIR | None]] = [(u, None) for u in sorted(candidates, key=rank)]
    sources += [(ir.path, ir) for ir in tail_irs]
    for unit, ir in sources:
        if not node_bounds and not edge_bounds:
            break
        position = rank(unit)
        nodes = [k for k, bound in node_bounds.items() if (_BEST_NODE, position) < bound]
        edges = [k for k, bound in edge_bounds.items() if (_BEST_EDGE, position) < bound]
        if not nodes and not edges:
            continue
        if ir is None:
            ir = clean_ir(unit)
            if ir is None:
                continue
            plan.decoded[unit] = ir
        # Of several copies in a unit the first, as the full link: a file that defines
        # a macro has a second, minimal FILE node of its own (#484).
        own_nodes = best_producers([ir])
        own_edges = best_edges([ir])
        for key in nodes:
            node = own_nodes[key][1] if key in own_nodes else None
            if node is None or not node_unit(node, unit):
                continue
            place = (weakness(node), position)
            if place < node_bounds[key]:
                plan.nodes[key] = (unit, node)
                plan.restored.add(key)
                node_bounds[key] = place
                if place[0] == _BEST_NODE:
                    del node_bounds[key]
        for edge_key in edges:
            edge = own_edges[edge_key][1] if edge_key in own_edges else None
            if edge is None:
                continue
            place = (weakness(edge), position)
            if place < edge_bounds[edge_key]:
                plan.edges[edge_key] = (unit, edge)
                edge_bounds[edge_key] = place
                if place[0] == _BEST_EDGE:
                    del edge_bounds[edge_key]
