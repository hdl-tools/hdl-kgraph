"""Memory-bounded incremental Pass-2 link (#119, opt-in).

The default incremental linker (:func:`hdl_kgraph.graph.builder.link_incremental`)
loads the **whole** prior graph (`SqliteStore.load()`) to re-resolve the dirty
closure. This module does the same re-resolution **without** materialising the
prior graph: it reuses the *unchanged* :meth:`_Linker._resolve` but feeds its
indexes (`definitions`/`children`/`parent`/`node_obj`) lazily from SQLite
(`idx_nodes_kind_name` / `idx_edges_*`), and decides stub-GC over only the stub
neighbourhood. The feasibility + byte-identical parity of this approach was
proven by ``scripts/spike_m13_link.py`` (see ``docs/project/v2/m13_link_spike.md``); here
it is wired to produce the **partial graph** that
:func:`hdl_kgraph.storage.sqlite_store._apply_delta_scoped` consumes.

The returned graph is *not* the whole design — it carries exactly what the scoped
delta write reconciles: the dirty files' fresh nodes/edges, every re-resolved
ref's edges (dirty units + ``affected_srcs``), each affected clean src's retained
pass-1 edges, and the full surviving fileless-stub set with their kept edges.
Loading the resulting database back yields a graph byte-identical to a full
``build`` — the contract ``tests/test_incremental_equivalence.py`` pins (now
parametrized over both link paths).
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from collections.abc import Set as AbstractSet
from pathlib import Path
from typing import Any

import networkx as nx

from hdl_kgraph.graph import builder
from hdl_kgraph.graph.builder import (
    _PASS1_EDGE_KINDS,
    _PASS2_EDGE_KINDS,
    _SCOPED_REF_KINDS,
    Node,
    RefRecord,
    _gc_orphan_stubs,
    _Linker,
    _settle_implicit_nets,
)
from hdl_kgraph.graph.provenance import (
    EdgeKey,
    ProvenancePlan,
    best_producers,
    declaring_scope,
    node_unit,
    node_weakness,
    plan_provenance,
    superseded_refs,
)
from hdl_kgraph.ids import is_named, is_placeholder
from hdl_kgraph.names import vhdl_name
from hdl_kgraph.parser.base import FileIR
from hdl_kgraph.schema import EdgeKind, Language, NodeKind
from hdl_kgraph.storage.sqlite_store import NODE_COLUMNS, PARTIAL_GRAPH, UNIT_COLUMN

#: A node row with its producing unit appended (#446).
#: Whether a node is of an `ifdef branch that a compile without defines skips (#537).
_SKIPPED = "json_extract(attrs, '$.conditional')"
_NODE_UNIT_COLUMNS = f"{NODE_COLUMNS}, {UNIT_COLUMN}"


def plan_bounded(
    db_path: Any,
    file_irs: list[FileIR],
    dirty_files: set[str],
    order: Mapping[str, int],
    included: Mapping[str, Iterable[str]] | None,
    decode: Callable[[str], FileIR | None],
) -> tuple[ProvenancePlan, set[str]]:
    """The #446 provenance plan from SQLite, and the stored node ids a
    dirty/removed unit owned (by ``unit``; without one, by ``file``).

    *file_irs* holds every dirty unit's fresh IR and the filelist / library
    IRs (those not in *order*, the compile order of the units); *included*
    the headers each clean unit splices (None: any clean unit may produce an
    orphan); *decode* a clean unit's stored IR (the plan keeps what it
    decoded, so the caller decodes nothing twice)."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        sql, params = _dirty_node_sql(dirty_files)
        removed = {row[0] for row in conn.execute(sql, params)}
        contested_nodes: dict[str, tuple[str, float, str]] = {}
        contested_edges: dict[EdgeKey, tuple[str, float, str]] = {}
        if dirty_files:
            ph = ", ".join("?" for _ in dirty_files)
            for nid, unit, file, skipped in conn.execute(
                f"SELECT id, unit, file, {_SKIPPED} FROM nodes WHERE unit IN ({ph})",
                tuple(dirty_files),
            ):
                weak = node_weakness({"conditional": skipped})
                contested_nodes[nid] = (unit, weak, file)
            for src, dst, kind, unit, confidence, file in conn.execute(
                "SELECT e.src, e.dst, e.kind, e.unit, e.confidence, COALESCE(n.file, '') "
                "FROM edges e "
                f"LEFT JOIN nodes n ON n.id = e.src WHERE e.unit IN ({ph})",
                tuple(dirty_files),
            ):
                contested_edges[(src, dst, EdgeKind(kind))] = (unit, -confidence, file)

        def stored_owner(ids: set[str]) -> dict[str, tuple[str, float]]:
            owners: dict[str, tuple[str, float]] = {}
            for chunk in _chunks(ids):
                ph = ", ".join("?" for _ in chunk)
                for nid, unit, skipped in conn.execute(
                    f"SELECT id, unit, {_SKIPPED} FROM nodes WHERE id IN ({ph})", tuple(chunk)
                ):
                    owners[nid] = (unit, node_weakness({"conditional": skipped}))
            return owners

        def stored_edge_owner(keys: set[EdgeKey]) -> dict[EdgeKey, tuple[str, float]]:
            owners: dict[EdgeKey, tuple[str, float]] = {}
            for chunk in _chunks({src for src, _, _ in keys}):
                ph = ", ".join("?" for _ in chunk)
                for src, dst, kind, unit, confidence in conn.execute(
                    "SELECT src, dst, kind, unit, confidence FROM edges "
                    f"WHERE src IN ({ph}) AND unit != ''",
                    tuple(chunk),
                ):
                    key = (src, dst, EdgeKind(kind))
                    if key in keys:
                        owners.setdefault(key, (unit, -confidence))
            return owners

        by_path = {ir.path: ir for ir in file_irs}

        def clean_ir(unit: str) -> FileIR | None:
            return by_path[unit] if unit in by_path else decode(unit)

        plan = plan_provenance(
            [ir for ir in file_irs if ir.path in dirty_files],
            dirty_files,
            contested_nodes,
            contested_edges,
            stored_owner,
            stored_edge_owner,
            order,
            included,
            clean_ir,
            [ir for ir in file_irs if ir.path not in order],
        )
    finally:
        conn.close()
    return plan, removed


def link_incremental_bounded(
    db_path: Any,
    file_irs: list[FileIR],
    dirty_files: set[str],
    affected_srcs: set[str],
    warnings: list[str] | None = None,
    root: Path | None = None,
    hierarchy_separator: str = "/",
    *,
    plan: ProvenancePlan | None = None,
    removed: set[str] | None = None,
) -> tuple[nx.MultiDiGraph, list[RefRecord]]:
    """Re-resolve the dirty closure without loading the prior graph.

    Returns the partial graph for :func:`_apply_delta_scoped` plus the full
    per-unit ref records (mirroring :func:`builder.link_incremental`). *root*
    threads the build root for in-tree absolute file-ref canonicalization (#164).
    *plan* / *removed* come from :func:`plan_bounded` (#446); without them
    every IR must be in *file_irs* and the plan is made here, its restored and
    re-owned nodes joining *affected_srcs* (updated in place).
    """
    if plan is None or removed is None:
        order: dict[str, int] = {}
        for index, ir in enumerate(file_irs):
            order.setdefault(ir.path, index)
        by_path = {ir.path: ir for ir in file_irs}
        plan, removed = plan_bounded(
            db_path, file_irs, dirty_files, order, None, lambda unit: by_path.get(unit)
        )
        affected_srcs |= plan.restored | set(plan.reowned)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        linker = _Linker([], root, hierarchy_separator=hierarchy_separator)
        linker.graph = nx.MultiDiGraph()
        linker.graph.graph[PARTIAL_GRAPH] = True  # never saved as the whole design (#494)
        linker.node_obj = _LazyNodeObj(conn, dirty_files)
        linker.definitions = _LazyDefs(conn, dirty_files, ci=False)  # type: ignore[assignment]
        linker.definitions_ci = _LazyDefs(conn, dirty_files, ci=True)  # type: ignore[assignment]
        linker.children = _LazyChildren(conn, dirty_files, linker.node_obj)  # type: ignore[assignment]
        linker.parent = _LazyParent(conn, dirty_files, plan.order)  # type: ignore[assignment]

        # node_file maps a ref's src to its owning compilation unit (read by
        # _score/_referrer_library) — the best occurrence across the IR set, exactly
        # as _Linker.__init__/link_incremental do.
        for node_id, (ir, _node) in best_producers(file_irs).items():
            linker.node_file.setdefault(node_id, ir.path)
        linker.note_packages(file_irs)

        _splice_plan(linker, plan, file_irs, dirty_files)
        # Made again in ref order by the refs that still name them (#836).
        linker.children.dropped = _unbound_stub_children(  # type: ignore[attr-defined]
            conn, dirty_files, removed, affected_srcs
        )

        # Record every ref for the ref_index; re-resolve only the live ones
        # (dirty unit or affected src) — identical to link_incremental step 3.
        linker.note_positional(file_irs)
        superseded = superseded_refs(file_irs)
        for ir in file_irs:
            live_unit = ir.path in dirty_files
            for ref in ir.unresolved_refs:
                linker.ref_records.append(
                    RefRecord(
                        file=ir.path,
                        src_id=ref.src_id,
                        edge_kind=ref.edge_kind,
                        target_name=ref.target_name,
                        scoped=ref.edge_kind in _SCOPED_REF_KINDS,
                    )
                )
                if id(ref) in superseded:
                    continue
                if live_unit or ref.src_id in affected_srcs:
                    linker._resolve(ref)

        # Assemble the rest of what the scoped delta write reconciles: the whole
        # edge group of every src whose group it rewrites.
        group_srcs = (
            {n for n in removed if n in linker.graph}
            | set(plan.nodes)
            | affected_srcs
            | {src for src, _, _ in plan.edges}
            | _contested_edge_srcs(conn, dirty_files)
        )
        _hydrate_groups(conn, linker.graph, group_srcs, removed, dirty_files, affected_srcs)
        linker.warn_missing_packages()
        _merge_stub_neighbourhood(conn, linker.graph, removed, dirty_files, affected_srcs)
        _settle_implicit_nets(linker)
        # Resolution emits edges to clean targets without materialising them
        # (they live in the lazy node_obj, not the graph) — hydrate those bare
        # endpoints so no attribute-less node reaches _gc_orphan_stubs / the write.
        _hydrate_bare_endpoints(conn, linker.graph)
        # Sync pass-2 flat_ambiguous attrs on re-resolved TIMING_CONSTRAINT
        # (#372) and CLOCK (#392) nodes.
        prior_flat_srcs: set[str] = set()
        if affected_srcs:
            for (nid,) in conn.execute(
                "SELECT id FROM nodes WHERE kind IN (?, ?) "
                "AND json_extract(attrs, '$.flat_ambiguous') IS NOT NULL",
                (NodeKind.TIMING_CONSTRAINT.value, NodeKind.CLOCK.value),
            ):
                if nid in affected_srcs:
                    prior_flat_srcs.add(nid)
        for src in prior_flat_srcs | set(linker.flat_ambiguous):
            _ensure_node(conn, linker.graph, src, removed)
            if src in linker.graph:
                linker.graph.nodes[src]["attrs"].pop("flat_ambiguous", None)
                if src in linker.flat_ambiguous:
                    linker.graph.nodes[src]["attrs"]["flat_ambiguous"] = dict(
                        sorted(linker.flat_ambiguous[src].items())
                    )
        _gc_orphan_stubs(linker.graph)
    finally:
        conn.close()
    if warnings is not None:
        warnings.extend(linker.warnings)
    return linker.graph, linker.ref_records


def changed_target_names_bounded(
    db_path: Any, file_irs: list[FileIR], dirty_files: set[str]
) -> set[tuple[NodeKind, str]]:
    """``(kind, name)`` definitions touched by a dirty/removed file, from the DB.

    The bounded counterpart of :func:`hdl_kgraph.incremental.changed_target_names`:
    the prior side comes from the ``nodes`` table (definitions a dirty unit
    produced or a dirty file holds) instead of a materialised graph; the new
    side from the fresh IRs.
    """
    from hdl_kgraph.graph.builder import DEFINITION_KINDS

    changed: set[tuple[NodeKind, str]] = set()
    if not dirty_files:
        # No dirty file, no prior definition to drop (#243); `file IN ('')`
        # would pick up fileless stubs as "changed" definitions.
        return changed
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        kind_ph = ", ".join("?" for _ in DEFINITION_KINDS)
        file_ph = ", ".join("?" for _ in dirty_files)
        rows = conn.execute(
            f"SELECT kind, name FROM nodes WHERE (file IN ({file_ph}) OR unit IN ({file_ph})) "
            f"AND kind IN ({kind_ph})",
            (*dirty_files, *dirty_files, *(k.value for k in DEFINITION_KINDS)),
        )
        for kind, name in rows:
            changed.add((NodeKind(kind), name))
    finally:
        conn.close()
    for ir in file_irs:
        # #446: a dirty unit's spliced header definitions too.
        dirty_unit = ir.path in dirty_files
        for node in ir.nodes:
            if node.kind in DEFINITION_KINDS and (dirty_unit or node.file in dirty_files):
                changed.add((node.kind, node.name))
    return changed


def _splice_plan(
    linker: _Linker, plan: ProvenancePlan, file_irs: list[FileIR], dirty_files: set[str]
) -> None:
    """Add the planned nodes / pass-1 edges (#446; link_incremental step 2b) and
    the dirty units' pass-1 stubs. A planned node or edge another unit owned
    before (re-owned) replaces its stored copy, which the lazy indexes still
    return: the definitions keep one id, the children one child."""
    for node_id, (unit, node) in plan.nodes.items():
        known = node_id in linker.node_obj  # a clean unit's stored copy
        builder._add_node(linker.graph, node, unit)
        linker.node_obj[node_id] = node
        if not known and is_named(node.attrs):
            linker.definitions[(node.kind, node.name)].append(node_id)
            linker.definitions_ci[(node.kind, vhdl_name(node.name))].append(node_id)
    for ir in file_irs:
        if ir.path not in dirty_files:
            continue
        for node in ir.nodes:
            if node_unit(node, ir.path) or node.id in linker.node_obj:
                continue
            builder._add_node(linker.graph, node)
            linker.node_obj[node.id] = node
            linker.definitions[(node.kind, node.name)].append(node.id)
            linker.definitions_ci[(node.kind, vhdl_name(node.name))].append(node.id)
    for (src, dst, kind), (unit, edge) in plan.edges.items():
        linker._ensure_endpoint(src, kind, dst, unit)
        linker._ensure_endpoint(dst, kind, src, unit)
        builder._add_edge(linker.graph, edge, unit)
        if kind is EdgeKind.DECLARES:
            linker.children[src].append(linker.node_obj[dst])
            linker.parent.declare(dst, src, unit)  # type: ignore[attr-defined]


def _contested_edge_srcs(conn: sqlite3.Connection, dirty: set[str]) -> set[str]:
    """Srcs of the stored pass-1 edges a dirty unit produced (#446)."""
    if not dirty:
        return set()
    ph = ", ".join("?" for _ in dirty)
    return {
        row[0]
        for row in conn.execute(
            f"SELECT DISTINCT src FROM edges WHERE unit IN ({ph})", tuple(dirty)
        )
    }


def _hydrate_groups(
    conn: sqlite3.Connection,
    graph: nx.MultiDiGraph,
    srcs: set[str],
    removed: set[str],
    dirty: set[str],
    affected_srcs: set[str],
) -> None:
    """Complete the edge group of each src the scoped write rewrites (#446).

    The write replaces a src's whole edge group, so the partial graph must
    hold every edge of it that survives, read back from the database:

    * never a TEST_COVERS edge (re-derived whole-design after the write), a
      pass-1 edge a dirty unit produced (the plan re-adds what still is), one
      the plan rewrote, or one to a removed node that is not back;
    * of a removed node that is back, only clean units' pass-1 edges: its
      resolved edges are re-resolved;
    * of an affected src, its pass-1 edges (``link_incremental`` drops only
      the pass-2 ones): every other kind is re-resolved;
    * of any other src, all of them (a GENERATED_FROM into an affected
      script excepted: it is emitted reversed and re-resolved, #90).
    """
    pass1 = _PASS1_EDGE_KINDS
    for src in srcs:
        _ensure_node(conn, graph, src, removed)  # an affected clean src not re-resolved
    for chunk in _chunks({s for s in srcs if s in graph and not _is_stub(graph, s)}):
        ph = ", ".join("?" for _ in chunk)
        for s, d, kind, conf, attrs, unit in conn.execute(
            f"SELECT src, dst, kind, confidence, attrs, unit FROM edges WHERE src IN ({ph})",
            tuple(chunk),
        ):
            ek = EdgeKind(kind)
            if ek is EdgeKind.TEST_COVERS or unit in dirty:
                continue
            if unit and _has_unit_edge(graph, s, d, ek):
                continue
            if s in removed and not unit:
                continue
            if s in affected_srcs and not unit and ek not in pass1:
                continue
            if ek is EdgeKind.GENERATED_FROM and d in affected_srcs:
                continue
            if d in removed and d not in graph:
                continue
            _ensure_node(conn, graph, d, removed)
            if d not in graph:
                continue
            data = json.loads(attrs)
            if not _has_exact_edge(graph, s, d, ek, conf, data, unit):
                _add_row_edge(graph, s, d, ek, conf, data, unit)


def _is_stub(graph: nx.MultiDiGraph, node_id: str) -> bool:
    return is_placeholder(graph.nodes[node_id].get("attrs", {}))


def _has_unit_edge(graph: nx.MultiDiGraph, s: str, d: str, kind: EdgeKind) -> bool:
    """Whether *graph* holds a pass-1 edge ``(s, d, kind)`` already (#446)."""
    if not graph.has_edge(s, d):
        return False
    return any(data["kind"] is kind and data.get("unit") for data in graph[s][d].values())


def _add_row_edge(
    graph: nx.MultiDiGraph,
    s: str,
    d: str,
    kind: EdgeKind,
    conf: float,
    attrs: dict[str, Any],
    unit: str,
) -> None:
    if unit:
        graph.add_edge(s, d, kind=kind, confidence=conf, attrs=attrs, unit=unit)
    else:
        graph.add_edge(s, d, kind=kind, confidence=conf, attrs=attrs)


def _chunks(items: set[str]) -> list[list[str]]:
    seq = sorted(items)
    return [seq[i : i + 900] for i in range(0, len(seq), 900)]


def _merge_stub_neighbourhood(
    conn: sqlite3.Connection,
    graph: nx.MultiDiGraph,
    removed: set[str],
    dirty_files: set[str],
    affected_srcs: set[str],
) -> None:
    """Add every prior unresolved stub, and net that stands for ``pk::v`` in a unit
    (#573), and their **surviving** incident edges.

    Surviving = not a TEST_COVERS edge, not an affected src's pass-2 edge, and not
    incident to a dirty/removed node. TEST_COVERS is dropped here and re-derived
    whole-design after the scoped write (``pipeline._refresh_test_covers_from_db``
    via ``summaries.test_covers_sql``); affected pass-2 edges are re-resolved.
    Gives ``_gc_orphan_stubs`` the full anchoring picture and ensures the partial
    graph holds the complete surviving fileless-stub set (so the scoped write
    keeps them) bounded by the stub count, not the design. A node a dirty unit
    owned (*removed*) counts as removed unless the plan put it back (#446),
    and a pass-1 edge a dirty unit produced as gone (the plan re-adds what
    still is)."""
    stub_ids: list[str] = []
    for row in conn.execute(
        f"SELECT {_NODE_UNIT_COLUMNS} FROM nodes WHERE json_extract(attrs, '$.unresolved') = 1 "
        "OR json_extract(attrs, '$.refers_to') IS NOT NULL"
    ):
        if row[0] in removed:
            continue  # a dirty-file stub was removed with its file
        if row[0] not in graph:
            _add_row_node(graph, row)
        stub_ids.append(row[0])
    for stub in stub_ids:
        for s, d, kind, conf, attrs, unit in conn.execute(
            "SELECT src, dst, kind, confidence, attrs, unit FROM edges WHERE src = ? OR dst = ?",
            (stub, stub),
        ):
            ek = EdgeKind(kind)
            if ek is EdgeKind.TEST_COVERS or unit in dirty_files:
                continue
            if (s in removed and (s not in graph or not unit)) or (d in removed and d not in graph):
                continue
            if unit and _has_unit_edge(graph, s, d, ek):
                continue
            if ek in _PASS2_EDGE_KINDS and s in affected_srcs:
                continue  # re-resolved into the graph already
            if ek is EdgeKind.GENERATED_FROM and d in affected_srcs:
                continue  # reversed script edge (stub -> script): re-resolved too (#90)
            _ensure_node(conn, graph, s, removed)
            _ensure_node(conn, graph, d, removed)
            if s not in graph or d not in graph:
                continue
            data = json.loads(attrs)
            if not _has_exact_edge(graph, s, d, ek, conf, data, unit):
                _add_row_edge(graph, s, d, ek, conf, data, unit)


def _has_exact_edge(
    graph: nx.MultiDiGraph,
    s: str,
    d: str,
    kind: EdgeKind,
    conf: float,
    attrs: dict[str, Any],
    unit: str = "",
) -> bool:
    """Whether *graph* already holds this exact parallel edge (avoids a dup when a
    stub's incident edge was also produced by the dirty splice / re-resolution)."""
    if not graph.has_edge(s, d):
        return False
    return any(
        data["kind"] is kind
        and data["confidence"] == conf
        and data["attrs"] == attrs
        and data.get("unit", "") == unit
        for data in graph[s][d].values()
    )


def _hydrate_bare_endpoints(conn: sqlite3.Connection, graph: nx.MultiDiGraph) -> None:
    """Fill in any node present only as a bare edge endpoint (no ``attrs``) — the
    clean resolution targets ``_emit`` linked to via the lazy ``node_obj``."""
    for nid in [n for n in list(graph.nodes) if "attrs" not in graph.nodes[n]]:
        row = conn.execute(
            f"SELECT {_NODE_UNIT_COLUMNS} FROM nodes WHERE id = ?", (nid,)
        ).fetchone()
        if row is not None:
            _add_row_node(graph, row)


def _ensure_node(
    conn: sqlite3.Connection,
    graph: nx.MultiDiGraph,
    nid: str,
    removed: AbstractSet[str] = frozenset(),
) -> None:
    """Hydrate *nid* from its stored row, unless present or *removed* (#446)."""
    if nid in graph or nid in removed:
        return
    row = conn.execute(f"SELECT {_NODE_UNIT_COLUMNS} FROM nodes WHERE id = ?", (nid,)).fetchone()
    if row is not None:
        _add_row_node(graph, row)


def _add_row_node(graph: nx.MultiDiGraph, row: tuple[Any, ...]) -> None:
    """Add a stored node row (with its unit, #446) to the partial graph."""
    builder._add_node(graph, _row_to_node(row[:-1]), row[-1])


def _dirty_node_sql(dirty: set[str]) -> tuple[str, tuple[str, ...]]:
    """The stored nodes a dirty/removed unit owned: by ``unit`` (#446: a
    header's nodes spliced into it included), or by ``file`` for a node
    without a unit (a pass-1 stub or an older row). Returns (sql, params)."""
    if not dirty:
        # An empty dirty set selects no node (#243). `file IN ('')` would match
        # every fileless node, i.e. every unresolved stub, and the stub merge
        # would drop them all while clean files' edges still point at them.
        return "SELECT id FROM nodes WHERE 0", ()
    ph = ", ".join("?" for _ in dirty)
    return (
        f"SELECT id FROM nodes WHERE unit IN ({ph}) OR (unit = '' AND file IN ({ph}))",
        (*dirty, *dirty),
    )


def _owned(unit: str, file: str, dirty: set[str]) -> bool:
    """Whether a stored row belongs to a dirty/removed unit (see :func:`_dirty_node_sql`)."""
    return unit in dirty or (not unit and file in dirty)


def _owned_clause(alias: str, dirty: set[str]) -> tuple[str, tuple[str, ...]]:
    """``AND NOT <owned>`` for the node table alias *alias* (#446)."""
    if not dirty:
        return "", ()
    ph = ", ".join("?" for _ in dirty)
    return (
        f" AND NOT ({alias}.unit IN ({ph}) OR ({alias}.unit = '' AND {alias}.file IN ({ph})))",
        (*dirty, *dirty),
    )


def _row_to_node(row: tuple[Any, ...]) -> Node:
    nid, kind, name, qualified, file, ls, le, lang, attrs = row
    return Node(
        id=nid,
        kind=NodeKind(kind),
        name=name,
        qualified_name=qualified,
        file=file,
        line_span=(ls, le),
        language=Language(lang),
        attrs=json.loads(attrs),
    )


# --------------------------------------------------------------------------- #
# Lazy SQL-backed indexes (productionised from scripts/spike_m13_link.py).
# Dirty-file nodes are excluded at the SQL level, mirroring link_incremental
# step 1 (which removes dirty/removed-file nodes and their edges before seeding).
# --------------------------------------------------------------------------- #
def _unbound_stub_children(
    conn: sqlite3.Connection, dirty_files: set[str], removed: set[str], affected_srcs: set[str]
) -> set[str]:
    """The stored stub children (ports, parameters) of stub modules that no
    surviving ref binds (#836), as :func:`builder._drop_unbound_stub_children`
    reads the prior graph: none of their edges but ``DECLARES`` / ``REFERS_TO``
    survives, as :func:`_merge_stub_neighbourhood` keeps them."""
    out: set[str] = set()
    for (child,) in conn.execute(
        "SELECT DISTINCT e.dst FROM edges e "
        "JOIN nodes p ON p.id = e.src JOIN nodes c ON c.id = e.dst "
        "WHERE e.kind = ? AND json_extract(p.attrs, '$.unresolved') = 1 "
        "AND json_extract(c.attrs, '$.unresolved') = 1",
        (EdgeKind.DECLARES.value,),
    ):
        if child in removed:
            continue
        bound = False
        for src, dst, kind, unit in conn.execute(
            "SELECT src, dst, kind, unit FROM edges WHERE src = ? OR dst = ?", (child, child)
        ):
            ek = EdgeKind(kind)
            if ek in (EdgeKind.DECLARES, EdgeKind.REFERS_TO) or unit in dirty_files:
                continue
            if not unit and (src in removed or dst in removed):
                continue
            if ek in _PASS2_EDGE_KINDS and src in affected_srcs:
                continue
            bound = True
            break
        if not bound:
            out.add(child)
    return out


def _surviving_edge_clause(dirty: set[str]) -> tuple[str, tuple[str, ...]]:
    """``AND <survives>`` for a DECLARES edge ``e`` from node ``ns`` to ``nd``.

    A pass-1 edge survives when its own unit is clean, also between nodes a
    dirty unit owned: the clean unit declares them too (#497). A pass-2 edge
    (a stub's) goes with either end."""
    if not dirty:
        return "", ()
    unit_clause, unit_params = _not_in_dirty("e.unit", dirty)
    src_clause, src_params = _owned_clause("ns", dirty)
    dst_clause, dst_params = _owned_clause("nd", dirty)
    return (
        f"{unit_clause} AND (e.unit != '' OR (1{src_clause}{dst_clause}))",
        (*unit_params, *src_params, *dst_params),
    )


def _not_in_dirty(col: str, dirty: set[str]) -> tuple[str, tuple[str, ...]]:
    if not dirty:
        return "", ()
    placeholders = ", ".join("?" for _ in dirty)
    return f" AND {col} NOT IN ({placeholders})", tuple(dirty)


class _LazyNodeObj(dict):
    """``id -> Node``; misses fetch the row unless it belongs to a dirty file."""

    def __init__(self, conn: sqlite3.Connection, dirty: set[str]) -> None:
        super().__init__()
        self._conn, self._dirty = conn, dirty
        self._absent: set[str] = set()

    def _fetch(self, key: str) -> Node | None:
        if key in self._absent:
            return None
        row = self._conn.execute(
            f"SELECT {_NODE_UNIT_COLUMNS} FROM nodes WHERE id = ?", (key,)
        ).fetchone()
        # A dirty/removed unit's node is gone (#446: by unit; row[4] = file).
        if row is None or _owned(row[-1], row[4], self._dirty):
            self._absent.add(key)
            return None
        node = _row_to_node(row[:-1])
        super().__setitem__(key, node)
        return node

    def get(self, key: str, default: Any = None) -> Any:
        if super().__contains__(key):
            return super().__getitem__(key)
        node = self._fetch(key)
        return node if node is not None else default

    def __getitem__(self, key: str) -> Node:
        if super().__contains__(key):
            return super().__getitem__(key)
        node = self._fetch(key)
        if node is None:
            raise KeyError(key)
        return node

    def __contains__(self, key: object) -> bool:
        return super().__contains__(key) or (isinstance(key, str) and self._fetch(key) is not None)


class _LazyDefs:
    """``(kind, name) -> [resolved ids]`` over ``idx_nodes_kind_name`` (+ overlay)."""

    def __init__(self, conn: sqlite3.Connection, dirty: set[str], *, ci: bool) -> None:
        self._conn, self._dirty, self._ci = conn, dirty, ci
        self._overlay: dict[tuple[NodeKind, str], list[str]] = defaultdict(list)
        self._cache: dict[tuple[NodeKind, str], list[str]] = {}
        self._kind_cache: dict[
            frozenset[NodeKind], defaultdict[tuple[NodeKind, str], list[str]]
        ] = {}

    def _sql(self, key: tuple[NodeKind, str]) -> list[str]:
        if key in self._cache:
            return self._cache[key]
        kind, name = key
        where = "lower(name) = lower(?)" if self._ci else "name = ?"
        rows = self._conn.execute(
            f"SELECT id, name, file, attrs, unit FROM nodes WHERE kind = ? AND {where}",
            (kind.value, name),
        )
        ids: list[str] = []
        for nid, stored, file, attrs, unit in rows:
            if self._ci and "\\" in stored and vhdl_name(stored) != name:
                continue  # a VHDL extended name in another case (#436)
            if _owned(unit, file, self._dirty):
                continue
            if not is_named(json.loads(attrs)):
                continue  # definitions are parsed nodes only, never stubs
            ids.append(nid)
        self._cache[key] = ids
        return ids

    def get(self, key: tuple[NodeKind, str], default: Any = ()) -> Any:
        merged = [*self._sql(key), *self._overlay.get(key, [])]
        return merged if merged else default

    def items_for_kinds(self, kinds: set[NodeKind]) -> list[tuple[tuple[NodeKind, str], list[str]]]:
        """Every ``((kind, name), ids)`` of *kinds* — the SDC glob scan (#90).

        One ``idx_nodes_kind_name`` range scan per kind set (cached), merged with
        the spliced dirty overlay, mirroring what :meth:`get` returns per key."""
        cache_key = frozenset(kinds)
        base = self._kind_cache.get(cache_key)
        if base is None:
            base = defaultdict(list)
            placeholders = ", ".join("?" for _ in kinds)
            for nid, kind, name, file, attrs, unit in self._conn.execute(
                "SELECT id, kind, name, file, attrs, unit FROM nodes "
                f"WHERE kind IN ({placeholders})",
                tuple(k.value for k in kinds),
            ):
                if _owned(unit, file, self._dirty) or not is_named(json.loads(attrs)):
                    continue
                base[(NodeKind(kind), vhdl_name(name) if self._ci else name)].append(nid)
            self._kind_cache[cache_key] = base
        merged: dict[tuple[NodeKind, str], list[str]] = {k: list(v) for k, v in base.items()}
        for key, ids in self._overlay.items():
            if key[0] in kinds and ids:
                merged.setdefault(key, []).extend(ids)
        return list(merged.items())

    def in_blocks(self) -> set[str]:
        """The SIGNAL nodes that may be in a generate block (#476): the stored ones
        that are, and all of the spliced dirty overlay."""
        rows = self._conn.execute(
            "SELECT id, file, unit FROM nodes WHERE kind = ? AND attrs LIKE '%\"blocks\"%'",
            (NodeKind.SIGNAL.value,),
        )
        found = {str(nid) for nid, file, unit in rows if not _owned(unit, file, self._dirty)}
        for (kind, _name), ids in self._overlay.items():
            if kind is NodeKind.SIGNAL:
                found.update(ids)
        return found

    def __getitem__(self, key: tuple[NodeKind, str]) -> list[str]:
        return self._overlay[key]  # append target for spliced dirty defs


class _LazyChildren:
    """``parent_id -> [child Node]`` over ``idx_edges_src`` DECLARES (+ overlay).

    Edges a dirty unit produced are excluded at the SQL level so a dirty
    parent's stale prior children never leak in (fresh ones arrive via overlay)."""

    def __init__(self, conn: sqlite3.Connection, dirty: set[str], node_obj: _LazyNodeObj) -> None:
        self._conn, self._dirty, self._nodes = conn, dirty, node_obj
        self._overlay: dict[str, list[Node]] = defaultdict(list)
        self._cache: dict[str, list[Node]] = {}
        #: Stored stub children no surviving ref binds (#836, :func:`_unbound_stub_children`).
        self.dropped: set[str] = set()

    def _sql(self, parent: str) -> list[Node]:
        if parent in self._cache:
            return self._cache[parent]
        clause, params = _surviving_edge_clause(self._dirty)
        kids: list[Node] = []
        for (dst,) in self._conn.execute(
            "SELECT e.dst FROM edges e "
            "JOIN nodes ns ON ns.id = e.src JOIN nodes nd ON nd.id = e.dst "
            f"WHERE e.src = ? AND e.kind = ?{clause}",
            (parent, EdgeKind.DECLARES.value, *params),
        ):
            if dst in self.dropped:
                continue
            child = self._nodes.get(dst)
            if child is not None:
                kids.append(child)
        self._cache[parent] = kids
        return kids

    def get(self, key: str, default: Any = None) -> Any:
        overlay = self._overlay.get(key, [])
        # A re-owned child (#446) is both stored and spliced: keep the fresh one.
        fresh = {child.id for child in overlay}
        return [*(c for c in self._sql(key) if c.id not in fresh), *overlay]

    def __getitem__(self, key: str) -> list[Node]:
        return self._overlay[key]


class _LazyParent:
    """``child_id -> declaring scope id`` over ``idx_edges_dst`` DECLARES (+ overlay).

    Of several declaring scopes, :func:`declaring_scope` picks one by *order*,
    the units' compile order."""

    def __init__(
        self, conn: sqlite3.Connection, dirty: set[str], order: Mapping[str, int] | None = None
    ) -> None:
        self._conn, self._dirty, self._order = conn, dirty, order
        self._overlay: dict[str, dict[str, str]] = defaultdict(dict)  # child -> scope -> unit

    def get(self, key: str, default: Any = None) -> Any:
        clause, params = _surviving_edge_clause(self._dirty)
        scopes = dict(
            self._conn.execute(
                "SELECT e.src, e.unit FROM edges e "
                "JOIN nodes ns ON ns.id = e.src JOIN nodes nd ON nd.id = e.dst "
                f"WHERE e.dst = ? AND e.kind = ?{clause}",
                (key, EdgeKind.DECLARES.value, *params),
            ).fetchall()
        )
        scopes.update(self._overlay.get(key, {}))  # an edge another unit now produces
        scope = declaring_scope(scopes.items(), self._order)
        return default if scope is None else scope

    def declare(self, child: str, scope: str, unit: str) -> None:
        """A planned edge: *unit*, being linked, declares *child* in *scope*."""
        self._overlay[child][scope] = unit
