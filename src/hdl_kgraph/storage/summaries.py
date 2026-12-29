"""Bounded, SQL-native whole-design summaries (scalability).

The whole-design reports (clock-domain/CDC and UVM topology) scan global relations,
so the build precomputes them once and persists the result
(:mod:`hdl_kgraph.graph.summary`), which the reader serves in well under a millisecond.
This module is the **fallback** for when that persisted summary is absent (a database
migrated from a pre-v8 schema, or any build that could not materialise the whole graph):
it computes the *same* report directly from SQLite, without ever loading the whole graph
into NetworkX.

* :func:`clock_summary_sql` reduces the clock/CDC scan to SQL aggregation (see below).
* :func:`uvm_summary_sql` hydrates only the bounded *class* subgraph (CLASS nodes +
  EXTENDS/TEST_COVERS edges) and reuses the proven :mod:`hdl_kgraph.graph.uvm` functions.

The result is byte-identical to :func:`hdl_kgraph.graph.summary.clock_summary`
— ``tests/test_summaries_sql.py`` pins that parity against the NetworkX oracle.
The key reformulation that makes it possible (validated on a real design in
``scripts/spike_m12_clocks.py``, see ``docs/project/v2/m12_real_design.md``) is that the
union-find over net aliases assigns each node the lexicographically-smallest id
in its connected component — so reusing :class:`hdl_kgraph.graph.clocks._UnionFind`
over the SQL-derived alias pairs reproduces the oracle's roots exactly, with no
recursive CTE and no write to the read-only connection.

Bounded by design: the ``kind='process'`` filters are pushed into SQL via joins,
and node ``name``/``file``/``line_start`` are fetched only for the small set of
ids actually emitted (suspect signals + domain roots), chunked under the host-var
cap — so RAM tracks the *answer*, not the design.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Container, Hashable, Iterable, Iterator, Mapping, Sequence
from typing import Any

import networkx as nx

from hdl_kgraph.graph import clocks, rdc, shared_cells, summary, synchronizers, ties, uvm
from hdl_kgraph.graph.bit_reach import BitReach
from hdl_kgraph.graph.bits import (
    COPY_ATTRS,
    ClockBits,
    PortRow,
    Refs,
    clock_bits,
    shape_undecided,
)
from hdl_kgraph.graph.branch_compiles import (
    Compile,
    Compiles,
    Connection,
    NetFlow,
    OtherRows,
    added_rows,
    branch_compiles,
    driver_branches,
    shape_compiles,
)
from hdl_kgraph.graph.branch_drivers import Writer, is_target
from hdl_kgraph.graph.cell_paths import sql_cell_paths
from hdl_kgraph.graph.elements import (
    UNSEEN_ATTRS,
    Decl,
    PortRead,
    decl_from,
    decl_scope,
    odd_connection,
    overrides_of,
    port_read_from,
)
from hdl_kgraph.graph.path_bits import ObjectBits
from hdl_kgraph.graph.pin_flops import pin_direction_notes
from hdl_kgraph.graph.port_expressions import (
    ExpressionRow,
    PortExpression,
    is_expression,
    port_expressions,
)
from hdl_kgraph.graph.shapes import Shapes
from hdl_kgraph.graph.tie_bits import tie_bits
from hdl_kgraph.graph.tie_copies import OpenNets, shape_derived
from hdl_kgraph.names import vhdl_name
from hdl_kgraph.parser import clock_macros, dropped_statements
from hdl_kgraph.parser.positional import Branches, read_branches
from hdl_kgraph.schema import CONFIDENCE_RESOLVED, Edge, EdgeKind, Language, NodeKind
from hdl_kgraph.storage.sqlite_store import (
    EDGE_COLUMNS,
    NODE_COLUMNS,
    add_edge_row,
    add_node_row,
    sdc_upgraded_attrs,
)

#: SQLite caps host parameters per statement; chunk ``IN (...)`` lists under it
#: (mirrors :data:`hdl_kgraph.storage.query._IN_CHUNK`).
_IN_CHUNK = 800
#: How many entries of :func:`unread_statements` the clock report lists.
MAX_UNREAD_STATEMENTS = 5
#: How many entries of :func:`macro_clocks` it lists.
MAX_MACRO_CLOCKS = 5


def unread_statements(conn: sqlite3.Connection) -> list[str]:
    """What the build says of nets whose crossings are missing because of a syntax error,
    per file (:mod:`~hdl_kgraph.parser.dropped_statements`, #774)."""
    rows = conn.execute(
        "SELECT warnings FROM files WHERE instr(warnings, ?) ORDER BY path",
        (dropped_statements.NOTE,),
    )
    held = (text for (warnings,) in rows for text in json.loads(warnings))
    return list(dict.fromkeys(text for text in held if dropped_statements.NOTE in text))


def macro_clocks(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Where a macro picks the clock, and another build has another text of it
    (:mod:`~hdl_kgraph.parser.clock_macros`): ``{file, line, macro, clock, other,
    compiles}``. Crossings that only the other build has are not listed."""
    rows = conn.execute(
        "SELECT id, kind, file, json_extract(attrs, ?) FROM nodes "
        "WHERE json_extract(attrs, ?) IS NOT NULL",
        (f"$.{clock_macros.ATTR}",) * 2,
    ).fetchall()
    found: dict[tuple[str, int, str, str, str, str], None] = {}
    carries = _ClockCarriers(conn)
    for node, kind, file, held in rows:
        for what, macro, line, clock, other, compiles in json.loads(held):
            inside = (node,) if kind == NodeKind.INSTANCE.value else ()
            if inside:
                nets = carries.formals(node, *what)
            else:
                nets = carries.driven(node, what) if what else []
            if not what or any(carries.is_clock(net, inside) for net in nets):
                found[file, line, macro, clock, other, compiles] = None
    keys = ("file", "line", "macro", "clock", "other", "compiles")
    return [dict(zip(keys, entry, strict=True)) for entry in sorted(found)]


#: Instances one in the other that :class:`_ClockCarriers` follows.
_MAX_LEVELS = 20


class _ClockCarriers:
    """Whether a net leads to a clock pin: through ports, and processes without a clock."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def _all(self, sql: str, *args: Any) -> list[Any]:
        return self._conn.execute(sql, args).fetchall()

    def formals(self, inst: str, port: str, position: int | None) -> list[str]:
        """The ports of the units behind *inst* that a connection is to."""
        return [
            formal
            for formal, name, at in self._all(
                "SELECT dst, json_extract(attrs, '$.port_name'), json_extract(attrs, '$.position') "
                "FROM edges WHERE src = ? AND kind = ?",
                inst,
                EdgeKind.CONNECTS.value,
            )
            if (name or "", at) == (port, position)
        ]

    def driven(self, process: str, name: str | None = None) -> list[str]:
        """The nets that *process* drives, those called *name* if it is given."""
        return [
            net
            for net, called in self._all(
                "SELECT e.dst, n.name FROM edges e JOIN nodes n ON n.id = e.dst "
                "WHERE e.src = ? AND e.kind = ?",
                process,
                EdgeKind.DRIVES.value,
            )
            if name is None or called == name
        ]

    def is_clock(self, net: str, inside: tuple[str, ...] = ()) -> bool:
        """*inside*: the instances around *net*, the innermost last; empty for any."""
        seen, pending = {(net, inside)}, [(net, inside)]
        while pending:
            at, path = pending.pop()
            readers = self._all(
                "SELECT e.src, e.kind, n.kind, json_extract(e.attrs, '$.via_port') FROM edges e "
                "JOIN nodes n ON n.id = e.src WHERE e.dst = ? AND e.kind IN (?, ?)",
                at,
                EdgeKind.CLOCKED_BY.value,
                EdgeKind.READS.value,
            )
            if any(edge == EdgeKind.CLOCKED_BY.value for _src, edge, _kind, _port in readers):
                return True
            behind: list[tuple[str, tuple[str, ...]]] = []
            for src, _edge, kind, port in readers:
                if kind == NodeKind.INSTANCE.value:
                    if len(path) < _MAX_LEVELS:
                        behind += [(formal, (*path, src)) for formal in self._ports(src, port)]
                elif kind == NodeKind.PROCESS.value and not self._is_clocked(src):
                    behind += [(driven, path) for driven in self.driven(src)]
            behind += [(actual, path[:-1]) for actual in self._outward(at, path[-1:])]
            pending += [step for step in dict.fromkeys(behind) if step not in seen]
            seen.update(behind)
        return False

    def _ports(self, inst: str, name: str | None) -> list[str]:
        """The ports called *name* of the units behind *inst*."""
        return [
            port
            for (port,) in self._all(
                "SELECT e.dst FROM edges e JOIN nodes n ON n.id = e.dst "
                "WHERE e.src = ? AND e.kind = ? AND n.name = ?",
                inst,
                EdgeKind.CONNECTS.value,
                name,
            )
        ]

    def _outward(self, port: str, instances: tuple[str, ...]) -> list[str]:
        """The nets that the output *port* drives around *instances*, or around all of its
        unit if there is none."""
        return [
            net
            for net, inst in self._all(
                "SELECT d.dst, d.src FROM edges c JOIN nodes n ON n.id = c.dst "
                "JOIN edges d ON d.src = c.src AND d.kind = ? "
                "AND json_extract(d.attrs, '$.via_port') = n.name "
                "WHERE c.dst = ? AND c.kind = ?",
                EdgeKind.DRIVES.value,
                port,
                EdgeKind.CONNECTS.value,
            )
            if not instances or inst in instances
        ]

    def _is_clocked(self, process: str) -> bool:
        return bool(
            self._all(
                "SELECT 1 FROM edges WHERE src = ? AND kind = ? LIMIT 1",
                process,
                EdgeKind.CLOCKED_BY.value,
            )
        )


def clock_summary_sql(
    conn: sqlite3.Connection,
    tops: Iterable[str] | None = None,
    static: Iterable[str] | None = None,
    same_clock: Iterable[Iterable[str]] | None = None,
    async_groups: str | None = None,
    views: SharedViews | None = None,
    capped: bool = True,
    reset_reads: str | None = None,
    quasi_static: Iterable[str] | None = None,
    clock_cells: Sequence[clocks.ClockCell] | None = None,
    implies: Sequence[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """The ``clock_domains`` tool payload (domains + CDC suspects) from SQLite.

    Byte-identical to :func:`hdl_kgraph.graph.summary.clock_summary`, but reads
    directly from *conn* (a read-only connection) instead of a materialised
    graph. See the module docstring for the bounded-RAM contract. The
    per-instance expansion (#180) runs through the same
    :func:`hdl_kgraph.graph.clocks.alias_view`; its hierarchy lookups are
    issued only when a collapse exists, and only for the modules behind it.

    *tops* are the configured top modules (#197); ``None`` reads the ones the
    database was built with (the ``top`` meta key). *static* is the
    ``[cdc] static`` list (#237); ``None`` reads the one the database was
    built with (the ``cdc_static`` meta key). *same_clock* is the ``[cdc]
    same_clock`` list (#248); ``None`` reads the ``cdc_same_clock`` meta key.
    *async_groups* is the ``[cdc] async_groups`` mode (#276); ``None`` reads
    the ``cdc_async_groups`` meta key. *views* are shared with the other
    summaries of one refresh (#454). *capped* false lists every CDC entry
    (``query cdc --all``, #825); the stored summary is always capped.
    *reset_reads* is the ``[cdc] reset_reads`` mode (#820); ``None`` reads
    the ``cdc_reset_reads`` meta key.
    *quasi_static* is the ``[cdc] quasi_static`` list (#827); ``None`` reads the
    ``cdc_quasi_static`` meta key. *clock_cells* is the ``[cdc] clock_cells``
    list (#819); ``None`` reads the ``cdc_clock_cells`` meta key. *implies* is
    the ``[rdc] implies`` list (#823); ``None`` reads the ``rdc_implies`` meta key.
    """
    views = views or SharedViews(conn)
    quasi = list(configured_quasi_static(conn) if quasi_static is None else quasi_static)
    if tops is None:
        tops = configured_tops(conn)
    if static is None:
        static = configured_static(conn)
    groups = clocks.same_clock_groups(
        configured_same_clock(conn) if same_clock is None else same_clock
    )
    if async_groups is None:
        async_groups = configured_async_groups(conn)
    if reset_reads is None:
        reset_reads = configured_reset_reads(conn)
    cells = configured_clock_cells(conn) if clock_cells is None else list(clock_cells)
    pairs = configured_implies(conn) if implies is None else list(implies)
    clocked = conn.execute(
        "SELECT e.src, e.dst, e.confidence, n.name FROM edges e "
        "JOIN nodes n ON n.id = e.dst WHERE e.kind = ?",
        (EdgeKind.CLOCKED_BY.value,),
    ).fetchall()
    tops = list(tops)
    # The SDC facts whose guard fails (#283) are not read; nor do their
    # objects expand a module per instance (#296).
    inactive = _sql_sdc_inactive(conn, tops)
    compiles = views.compiles  # #639
    view = views.clock_view(inactive)
    others = compiles.beside(view)
    names = _Names(conn)
    names.seed({dst: name for _s, dst, _c, name in clocked})
    suspects, index = _cdc_suspects(
        conn,
        view,
        views,
        names,
        tops,
        list(static),
        groups,
        async_groups,
        inactive,
        reset_reads=reset_reads,
        quasi_static=quasi,
        clock_cells=cells,
        implies=pairs,
    )
    view = index.view or view  # with the shared cells apart (#656)
    domain_objs = _clock_domain_objs(conn, view, clocked, names)
    labels = clocks.path_labels(view)
    label = _labels_of(
        conn,
        {
            node_id
            for d in domain_objs
            for site in d.collapse_sites
            for node_id in (site.formal_id, *site.net_ids)
        },
        names,
        labels,
    )
    flow = NetFlow()
    other_rows: list[OtherRows] = []
    other_resets: list[rdc.Found] = []
    other_indexes: list[clocks.CdcIndex] = []
    collapsed = bool(view.collapses)
    if compiles.others:
        flow = clocks.net_flow(
            compiles,
            views.bindings,
            views.selects,
            views.expressions,
            compiles.copies(views.copies, views.skipped_copies),
            views.gates,
            views.directions,
            _SqlHierarchy(conn),
        )
    analyses = [view.bits]
    for taken in others:
        other_view = views.clock_view(inactive, taken)
        if other_view.contexts is not None:
            names.prefetch(other_view.contexts.instance_ids() | set(other_view.contexts.roots))
        rows, other = _cdc_suspects(
            conn,
            other_view,
            views,
            names,
            tops,
            list(static),
            groups,
            async_groups,
            inactive,
            taken,
            index.apart,
            reset_reads=reset_reads,
            quasi_static=quasi,
            clock_cells=cells,
            implies=pairs,
        )
        other_view = other.view or other_view
        nets = other_view.sources(flow)
        analyses.append(other_view.bits)
        other_rows.append((taken, nets, rows, clocks.row_launchers(other)))
        collapsed = collapsed or bool(other_view.collapses)
        found: list[tuple[clocks.AliasView, list[rdc.RdcCrossing]]] = []
        undecided = clocks.UnsettledPaths()
        passed: set[tuple[str, str]] = set()
        fed: dict[clocks.FedPin, set[str]] = {}
        _rdc_keys(
            conn,
            clocked,
            names,
            other.static_values,
            other.same_clock_nets,
            async_groups,
            other.sdc_inactive,
            undecided,
            other.generated_sources,
            passed,
            other.sdc_top_ports,
            views,
            fed,
            taken,
            found,
            implies_nets=other.implies_nets,
        )
        clocks.note_undecided(other, undecided)
        clocks.note_through_passed(other, passed)
        clocks.note_fed_through(other, fed)
        other_indexes.append(other)
        other_resets += [(taken.label, *each) for each in found]
    rdc_undecided = clocks.UnsettledPaths()
    rdc_passed: set[tuple[str, str]] = set()
    rdc_fed: dict[clocks.FedPin, set[str]] = {}
    rdc_keys = _rdc_keys(
        conn,
        clocked,
        names,
        index.static_values,
        index.same_clock_nets,
        async_groups,
        index.sdc_inactive,
        rdc_undecided,
        index.generated_sources,
        rdc_passed,
        index.sdc_top_ports,
        views,
        rdc_fed,
        others=other_resets,
        flow=flow,
        implies_nets=index.implies_nets,
    )
    clocks.note_undecided(index, rdc_undecided)  # #314
    clocks.note_through_passed(index, rdc_passed)  # #340
    clocks.note_fed_through(index, rdc_fed)  # #518
    clocks.join_compiles(index, other_indexes, compiles.others)  # #639
    names.prefetch(
        {clocks.base_id(n) for p, roots in index.ambiguous_roots.items() for n in (p, *roots)}
    )
    ambiguous = clocks.shape_ambiguous(index, names.qual, names.name)
    names.prefetch({clocks.base_id(n) for roots in index.same_clock_roots for n in roots})
    return summary.assemble_clock_payload(
        summary.analysis_status(collapsed, ambiguous[0]),
        _clock_domains(conn, view, domain_objs, names),
        added_rows(suspects, view.sources(flow), other_rows, names.name, labels),
        summary.shape_alias_collapses(domain_objs, label),
        clocks.shape_instance_contexts(view, names.qual, names.name),
        ambiguous,
        clocks.capped_count(index),
        clocks.shape_static(index, names.qual, names.name, labels),
        rdc_keys,
        clocks.shape_same_clock(
            index, groups, names.name, rdc_keys.pop("rdc_same_clock_suppressed_count", 0), labels
        ),
        clocks.shape_unmatched(index),
        {
            **shape_compiles(compiles, names.qual),
            **shape_undecided(analyses, names.qual),
            **shape_derived(index, names.qual, names.name, labels),
        },
        capped,
    )


def _meta_value(conn: sqlite3.Connection, key: str) -> str | None:
    """The raw value stored under meta *key*, else ``None`` (also without a meta table)."""
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return None if row is None else str(row[0])


def _parse_str_list(raw: str | None) -> list[str]:
    """A JSON string list meta value, else ``[]``."""
    if raw is None:
        return []
    value = json.loads(raw)
    return [str(t) for t in value] if isinstance(value, list) else []


def _parse_same_clock(raw: str | None) -> list[list[str]]:
    """A JSON list-of-string-lists meta value (``cdc_same_clock``), else ``[]``."""
    if raw is None:
        return []
    value = json.loads(raw)
    if not isinstance(value, list):
        return []
    return [[str(p) for p in group] for group in value if isinstance(group, list)]


def _parse_async_groups(raw: str | None) -> str:
    """A JSON string meta value (``cdc_async_groups``); a missing or unknown one
    is the default, ``"synchronized"``."""
    if raw is None:
        return clocks.DEFAULT_ASYNC_GROUPS
    try:
        value = json.loads(raw)
    except ValueError:
        return clocks.DEFAULT_ASYNC_GROUPS
    return value if value in clocks.ASYNC_GROUPS_MODES else clocks.DEFAULT_ASYNC_GROUPS


def configured_tops(conn: sqlite3.Connection) -> list[str]:
    """The configured top modules (``[build].top``) a database was built with.

    Stored in the ``top`` meta key since #197; a database without it (older,
    or merged) has none."""
    return _parse_str_list(_meta_value(conn, "top"))


def configured_same_clock(conn: sqlite3.Connection) -> list[list[str]]:
    """The ``[cdc] same_clock`` groups (#248) a database was built with.

    Stored in the ``cdc_same_clock`` meta key (a JSON list of string lists,
    canonical); a database without it (older, or merged) has none."""
    return _parse_same_clock(_meta_value(conn, "cdc_same_clock"))


def configured_async_groups(conn: sqlite3.Connection) -> str:
    """The ``[cdc] async_groups`` mode (#276) a database was built with.

    Stored in the ``cdc_async_groups`` meta key (a JSON string); a database
    without it (older, or a value this version does not know) uses the
    default, ``"synchronized"``."""
    return _parse_async_groups(_meta_value(conn, "cdc_async_groups"))


def _parse_reset_reads(raw: str | None) -> str:
    """A JSON string meta value (``cdc_reset_reads``, #820); a missing or
    unknown one is the default, ``"cdc"``."""
    if raw is None:
        return clocks.DEFAULT_RESET_READS
    try:
        value = json.loads(raw)
    except ValueError:
        return clocks.DEFAULT_RESET_READS
    return value if value in clocks.RESET_READS_MODES else clocks.DEFAULT_RESET_READS


def configured_reset_reads(conn: sqlite3.Connection) -> str:
    """The ``[cdc] reset_reads`` mode (#820) a database was built with, from
    the ``cdc_reset_reads`` meta key; a database without it uses ``"cdc"``."""
    return _parse_reset_reads(_meta_value(conn, "cdc_reset_reads"))


def configured_clock_cells(conn: sqlite3.Connection) -> list[clocks.ClockCell]:
    """The ``[cdc] clock_cells`` list (#819) a database was built with, from the
    ``cdc_clock_cells`` meta key; a database without it has none."""
    return clock_cells_from_meta(_meta_value(conn, "cdc_clock_cells"))


def clock_cells_from_meta(raw: str | None) -> list[clocks.ClockCell]:
    """The ``cdc_clock_cells`` meta value (#819, JSON ``[[cell, clock_in,
    clock_out], ...]``) as its entries; a value that is not such a list is none."""
    try:
        value = json.loads(raw) if raw else []
    except ValueError:
        return []
    if not isinstance(value, list):
        return []
    return [
        (str(e[0]), str(e[1]), str(e[2]))
        for e in value
        if isinstance(e, list) and len(e) == 3 and all(isinstance(x, str) for x in e)
    ]


def configured_implies(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """The ``[rdc] implies`` pairs (#823) a database was built with, from the
    ``rdc_implies`` meta key; a database without it has none."""
    return implies_from_meta(_meta_value(conn, "rdc_implies"))


def implies_from_meta(raw: str | None) -> list[tuple[str, str]]:
    """The ``rdc_implies`` meta value (#823, JSON ``[[reset, implied reset],
    ...]``) as its pairs; a value that is not such a list is none."""
    try:
        value = json.loads(raw) if raw else []
    except ValueError:
        return []
    if not isinstance(value, list):
        return []
    return [
        (str(e[0]), str(e[1]))
        for e in value
        if isinstance(e, list) and len(e) == 2 and all(isinstance(x, str) for x in e)
    ]


def configured_static(conn: sqlite3.Connection) -> list[str]:
    """The ``[cdc] static`` list (#237) a database was built with.

    Stored in the ``cdc_static`` meta key; a database without it (older, or
    merged) has none."""
    return _parse_str_list(_meta_value(conn, "cdc_static"))


def configured_quasi_static(conn: sqlite3.Connection) -> list[str]:
    """The ``[cdc] quasi_static`` list (#827) a database was built with, from the
    ``cdc_quasi_static`` meta key; a database without it has none."""
    return _parse_str_list(_meta_value(conn, "cdc_quasi_static"))


def quasi_static_from_meta(meta: Mapping[str, str]) -> list[str]:
    """The ``[cdc] quasi_static`` list (#827) from an already-loaded meta mapping,
    as :func:`configured_quasi_static` reads it: pass it to
    :func:`hdl_kgraph.graph.summary.clock_summary` beside
    :func:`clock_settings_from_meta`."""
    return _parse_str_list(meta.get("cdc_quasi_static"))


def clock_settings_from_meta(
    meta: Mapping[str, str],
) -> tuple[list[str], list[str], list[list[str]], str]:
    """``(tops, static, same_clock, async_groups)`` from an already-loaded meta
    mapping — the settings the ``configured_*`` readers return, for callers
    that hold the meta table rather than a connection (#285). Pass them to
    :func:`hdl_kgraph.graph.summary.clock_summary` so a graph-side recompute
    honours the build's ``[build].top`` and ``[cdc]`` config."""
    return (
        _parse_str_list(meta.get("top")),
        _parse_str_list(meta.get("cdc_static")),
        _parse_same_clock(meta.get("cdc_same_clock")),
        _parse_async_groups(meta.get("cdc_async_groups")),
    )


def reset_reads_from_meta(meta: Mapping[str, str]) -> str:
    """The ``[cdc] reset_reads`` mode (#820) from an already-loaded meta
    mapping, as :func:`configured_reset_reads` reads it: pass it to
    :func:`hdl_kgraph.graph.summary.clock_summary` with
    :func:`clock_settings_from_meta`."""
    return _parse_reset_reads(meta.get("cdc_reset_reads"))


def uvm_summary_sql(conn: sqlite3.Connection) -> dict[str, Any]:
    """The ``uvm_topology`` tool payload (components + TEST_COVERS) from SQLite.

    Byte-identical to :func:`hdl_kgraph.graph.summary.uvm_summary`, but bounded:
    the report only touches CLASS nodes and their EXTENDS chains plus the
    already-persisted TEST_COVERS edges, so it hydrates just that small subgraph
    and runs the *same* :mod:`hdl_kgraph.graph.uvm` functions on it (the
    select-a-bounded-subgraph-then-reuse-the-analysis idiom of
    :mod:`hdl_kgraph.storage.query`), never the whole graph. ``derive_test_covers``
    (the O(design) build-time derivation) is not re-run — its edges are read back.
    """
    graph = nx.MultiDiGraph()
    # Every CLASS node, including the unresolved uvm_* stubs the chain walk reads.
    for row in conn.execute(
        f"SELECT {NODE_COLUMNS} FROM nodes WHERE kind = ?", (NodeKind.CLASS.value,)
    ):
        add_node_row(graph, row)
    # The inheritance + coverage edges, then any endpoint (e.g. a TEST_COVERS tb/
    # DUT module) not already present as a full row — mirrors _ensure_endpoints.
    for row in conn.execute(
        f"SELECT {EDGE_COLUMNS} FROM edges WHERE kind IN (?, ?)",
        (EdgeKind.EXTENDS.value, EdgeKind.TEST_COVERS.value),
    ):
        add_edge_row(graph, row)
    missing = {n for n in graph.nodes if "kind" not in graph.nodes[n]}
    for chunk in _chunks(missing):
        placeholders = ", ".join("?" for _ in chunk)
        for row in conn.execute(
            f"SELECT {NODE_COLUMNS} FROM nodes WHERE id IN ({placeholders})", chunk
        ):
            add_node_row(graph, row)
    return {
        "components": summary.jsonable(uvm.uvm_topology(graph)),
        "test_covers": summary.jsonable(uvm.test_covers(graph)),
    }


def power_summary_sql(conn: sqlite3.Connection) -> dict[str, Any]:
    """The ``power_domains`` tool payload (UPF domains) from SQLite.

    Byte-identical to :func:`hdl_kgraph.graph.summary.power_summary`, but bounded:
    the report only touches POWER_DOMAIN nodes and the CONSTRAINS edges binding
    them to their element instances, so it hydrates just that small subgraph and
    runs the *same* :func:`hdl_kgraph.graph.power.power_domains` on it (via
    ``summary.power_summary``), never the whole graph.
    """
    graph = nx.MultiDiGraph()
    for row in conn.execute(
        f"SELECT {NODE_COLUMNS} FROM nodes WHERE kind = ?", (NodeKind.POWER_DOMAIN.value,)
    ):
        add_node_row(graph, row)
    # Only CONSTRAINS edges out of a power domain (SDC clock/timing constraints
    # share the edge kind) plus their instance endpoints.
    for row in conn.execute(
        f"SELECT {EDGE_COLUMNS} FROM edges WHERE kind = ? "
        "AND src IN (SELECT id FROM nodes WHERE kind = ?)",
        (EdgeKind.CONSTRAINS.value, NodeKind.POWER_DOMAIN.value),
    ):
        add_edge_row(graph, row)
    missing = {n for n in graph.nodes if "kind" not in graph.nodes[n]}
    for chunk in _chunks(missing):
        placeholders = ", ".join("?" for _ in chunk)
        for row in conn.execute(
            f"SELECT {NODE_COLUMNS} FROM nodes WHERE id IN ({placeholders})", chunk
        ):
            add_node_row(graph, row)
    return summary.power_summary(graph)


def protocol_summary_sql(conn: sqlite3.Connection) -> dict[str, Any]:
    """The ``protocols`` tool payload (#170) from SQLite.

    Byte-identical to :func:`hdl_kgraph.graph.summary.protocol_summary`, but
    bounded: it hydrates only PROTOCOL nodes, their SPEAKS_PROTOCOL edges and
    the speaking units, then runs the same report function on that subgraph.
    """
    graph = nx.MultiDiGraph()
    for row in conn.execute(
        f"SELECT {NODE_COLUMNS} FROM nodes WHERE kind = ?", (NodeKind.PROTOCOL.value,)
    ):
        add_node_row(graph, row)
    for row in conn.execute(
        f"SELECT {EDGE_COLUMNS} FROM edges WHERE kind = ?", (EdgeKind.SPEAKS_PROTOCOL.value,)
    ):
        add_edge_row(graph, row)
    missing = {n for n in graph.nodes if "kind" not in graph.nodes[n]}
    for chunk in _chunks(missing):
        placeholders = ", ".join("?" for _ in chunk)
        for row in conn.execute(
            f"SELECT {NODE_COLUMNS} FROM nodes WHERE id IN ({placeholders})", chunk
        ):
            add_node_row(graph, row)
    return summary.protocol_summary(graph)


def test_covers_sql(conn: sqlite3.Connection) -> list[Edge]:
    """Re-derive the whole TEST_COVERS edge set out-of-core, byte-identically.

    The bounded incremental re-link produces only a src-scoped partial graph, so
    it cannot run :func:`hdl_kgraph.graph.uvm.derive_test_covers` (which reads
    every ``tb_*`` top and ``uvm_test`` class). This recomputes the full set after
    the scoped write by hydrating *only* the structural subgraph that
    ``derive_test_covers``/``uvm_topology`` read — MODULE/ENTITY/INSTANCE/CLASS
    nodes plus DECLARES/INSTANTIATES/EXTENDS edges, never the dataflow bulk — and
    running the *same* function on it. Because that function never touches
    dataflow, its output is identical to running it on the full graph. Bounded by
    the structural subgraph (the same notion of "bounded" as the SQL summaries).
    """
    graph = nx.MultiDiGraph()
    for row in conn.execute(
        f"SELECT {NODE_COLUMNS} FROM nodes WHERE kind IN (?, ?, ?, ?)",
        (
            NodeKind.MODULE.value,
            NodeKind.ENTITY.value,
            NodeKind.INSTANCE.value,
            NodeKind.CLASS.value,
        ),
    ):
        add_node_row(graph, row)
    for row in conn.execute(
        f"SELECT {EDGE_COLUMNS} FROM edges WHERE kind IN (?, ?, ?)",
        (EdgeKind.DECLARES.value, EdgeKind.INSTANTIATES.value, EdgeKind.EXTENDS.value),
    ):
        add_edge_row(graph, row)
    # Any edge endpoint not already a full row (defensive — mirrors uvm_summary_sql).
    missing = {n for n in graph.nodes if "kind" not in graph.nodes[n]}
    for chunk in _chunks(missing):
        placeholders = ", ".join("?" for _ in chunk)
        for row in conn.execute(
            f"SELECT {NODE_COLUMNS} FROM nodes WHERE id IN ({placeholders})", chunk
        ):
            add_node_row(graph, row)
    return uvm.derive_test_covers(graph)


def sdc_clock_evidence_sql(
    conn: sqlite3.Connection, tops: Iterable[str] = ()
) -> list[tuple[int, float, str]]:
    """``(edge rowid, confidence, attrs JSON)`` updates that apply the SDC
    ``create_clock`` CLOCKED_BY upgrade out-of-core (#90).

    The SQL twin of :func:`hdl_kgraph.graph.clocks.apply_sdc_clock_evidence`, for
    the bounded incremental re-link, whose partial graph cannot run the
    whole-design alias analysis. The incremental linker re-resolves every
    previously upgraded CLOCKED_BY src, so after the scoped write each stored
    CLOCKED_BY edge holds its un-upgraded confidence or is already at 1.0;
    applying this to the DB therefore yields exactly what a full build stores.
    Resolved per instance path like the full build (:func:`clocks.sdc_backed_clocks`,
    #223). Returns nothing (and runs no alias scan) when no ``create_clock``
    constrains a port/signal. *tops* (the configured tops) decide the SDC
    guards (#295).
    """
    clocked = conn.execute(
        "SELECT rowid, src, dst, confidence, attrs FROM edges WHERE kind = ?",
        (EdgeKind.CLOCKED_BY.value,),
    ).fetchall()
    backed = sdc_backed_clocks_sql(conn, [(src, dst) for _r, src, dst, _c, _a in clocked], tops)
    if not backed:
        return []
    updates: list[tuple[int, float, str]] = []
    for rowid, src, dst, conf, attrs in clocked:
        if (src, dst) in backed and conf < CONFIDENCE_RESOLVED:
            updates.append((rowid, CONFIDENCE_RESOLVED, sdc_upgraded_attrs(attrs)))
    return updates


def sdc_backed_clocks_sql(
    conn: sqlite3.Connection,
    clocked: list[tuple[str, str]] | None = None,
    tops: Iterable[str] = (),
) -> set[tuple[str, str]]:
    """SQL twin of :func:`hdl_kgraph.graph.clocks.sdc_backed_clocks` over the
    stored design: the CLOCKED_BY ``(src, clock)`` pairs an SDC clock backs.
    *clocked* defaults to every stored CLOCKED_BY pair."""
    # A clock whose guard fails (#283) backs nothing; as for the NetworkX
    # twin, the guard is decided with the configured tops (#295).
    inactive = _sql_sdc_inactive(conn, tops)
    skip = inactive.nodes
    objects: set[clocks.ClockObject] = set()
    elements: list[clocks.ElementSelect] = []
    for ref, src, dst, query, pattern, via, selects in conn.execute(
        "SELECT e.rowid, e.src, e.dst, json_extract(e.attrs, '$.query'), "
        "json_extract(e.attrs, '$.pattern'), json_extract(e.attrs, '$.via'), "
        "json_extract(e.attrs, '$.selects') FROM edges e "
        "JOIN nodes sn ON sn.id = e.src JOIN nodes dn ON dn.id = e.dst "
        f"WHERE e.kind = ? AND sn.kind = ? AND dn.kind IN (?, ?) AND {_OWN_OBJECT}",
        (
            EdgeKind.CONSTRAINS.value,
            NodeKind.CLOCK.value,
            NodeKind.PORT.value,
            NodeKind.SIGNAL.value,
        ),
    ):
        if src in skip or ref in inactive.edges:
            continue
        for reg_via in inactive.vias(ref, _register_via(query, via, selects)):  # #402
            objects.add(clocks.ClockObject(str(dst), str(query or ""), str(pattern or ""), reg_via))
        elements += clocks.via_elements({"via": _json(via), "selects": _json(selects)})
    black_box = _sql_black_box_nets(conn, inactive)
    for _clock, box_pattern, box in _sql_black_box_objects(conn, black_box, skip):
        objects.add(clocks.ClockObject(box.net, box.query, box_pattern, box.via))
        elements += box.elements
    if not objects:
        return set()
    if clocked is None:
        clocked = conn.execute(
            "SELECT src, dst FROM edges WHERE kind = ?", (EdgeKind.CLOCKED_BY.value,)
        ).fetchall()
    return clocks.sdc_backed_clocks(
        _alias_bindings(conn),
        clocked,
        lambda: _SqlHierarchy(conn),
        _assign_copies(conn)[0],
        *clocks.clock_object_split(sorted(objects), _Names(conn).name, elements),
        black_box=black_box,
    )


# --------------------------------------------------------------------------- #
# Alias components (union-find ≡ transitive closure + MIN reachable id)
# --------------------------------------------------------------------------- #
def _alias_pairs(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """(formal_port_id, actual_id) pairs, mirroring ``clocks.net_aliases`` exactly.

    A formal port and its actual signal are the same net when a derived
    READS/DRIVES connection's actual is a single identifier equal to the actual
    node's name (as VHDL stores it, ``vhdl_name``, included). The join walks INSTANTIATES → DECLARES
    to the formal PORT named by ``via_port``.
    """
    return [(formal, actual) for _inst, formal, actual, _conf in _alias_bindings(conn)]


def _alias_bindings(conn: sqlite3.Connection) -> list[clocks.Binding]:
    """``(instance, formal, actual, confidence)``: SQL twin of ``clocks.alias_bindings``."""
    conn.create_function("strip", 1, lambda s: s.strip() if s else None)
    conn.create_function("vhdl_name", 1, lambda s: vhdl_name(s) if s else None)
    names = [
        clocks.name_binding(net, target, json.loads(attrs), conf)
        for net, target, attrs, conf in conn.execute(
            "SELECT src, dst, attrs, confidence FROM edges WHERE kind = ?",
            (EdgeKind.REFERS_TO.value,),
        )
        if not json.loads(attrs).get("apart")
    ]
    return (
        names
        + conn.execute(
            """
        WITH a AS (
          SELECT e.src inst, e.dst actual, e.confidence conf,
                 json_extract(e.attrs,'$.expr_text') expr,
                 json_extract(e.attrs,'$.via_port')  via
          FROM edges e
          WHERE e.kind IN (?, ?) AND json_extract(e.attrs,'$.derived')='connects'
            AND COALESCE(json_extract(e.attrs,'$.select'), '') != 'static'
        ),
        matched AS (
          SELECT a.inst, a.actual, a.via, a.conf, na.name actual_name
          FROM a JOIN nodes na ON na.id=a.actual
          WHERE a.expr IS NOT NULL AND (strip(a.expr)=na.name OR vhdl_name(strip(a.expr))=na.name)
        )
        SELECT m.inst, p.id formal, m.actual, m.conf
        FROM matched m
        JOIN edges i ON i.src=m.inst AND i.kind=?
        JOIN edges d ON d.src=i.dst AND d.kind=?
        JOIN nodes p ON p.id=d.dst AND p.kind=? AND p.name=m.via
        """,
            (
                EdgeKind.READS.value,
                EdgeKind.DRIVES.value,
                EdgeKind.INSTANTIATES.value,
                EdgeKind.DECLARES.value,
                NodeKind.PORT.value,
            ),
        ).fetchall()
    )


def _select_bindings(conn: sqlite3.Connection) -> list[clocks.SelectBinding]:
    """SQL twin of ``clocks.select_bindings``: derived connections the linker
    stamped ``select: "static"`` (``.q_o(x[s])``, #224), joined to the formal
    PORT exactly as :func:`_alias_bindings` does."""
    rows = conn.execute(
        """
        SELECT e.src, p.id formal, e.dst, e.confidence, e.kind
        FROM edges e
        JOIN edges i ON i.src=e.src AND i.kind=?
        JOIN edges d ON d.src=i.dst AND d.kind=?
        JOIN nodes p ON p.id=d.dst AND p.kind=?
                    AND p.name=json_extract(e.attrs,'$.via_port')
        WHERE e.kind IN (?, ?) AND json_extract(e.attrs,'$.derived')='connects'
          AND json_extract(e.attrs,'$.select')='static'
        """,
        (
            EdgeKind.INSTANTIATES.value,
            EdgeKind.DECLARES.value,
            NodeKind.PORT.value,
            EdgeKind.READS.value,
            EdgeKind.DRIVES.value,
        ),
    ).fetchall()
    return [
        (inst, formal, actual, conf, kind == EdgeKind.DRIVES.value)
        for inst, formal, actual, conf, kind in rows
    ]


def _expression_bindings(conn: sqlite3.Connection) -> list[PortExpression]:
    """SQL twin of ``clocks.expression_bindings`` (#520): the derived
    connections neither :func:`_alias_bindings` nor :func:`_select_bindings`
    takes, joined to the formal PORT as they are."""
    rows = conn.execute(
        """
        SELECT e.src, p.id, p.name, e.dst, n.name, e.confidence, e.kind,
               json_extract(e.attrs,'$.expr_text')
        FROM edges e
        JOIN nodes n ON n.id=e.dst
        JOIN edges i ON i.src=e.src AND i.kind=?
        JOIN edges d ON d.src=i.dst AND d.kind=?
        JOIN nodes p ON p.id=d.dst AND p.kind=?
                    AND p.name=json_extract(e.attrs,'$.via_port')
        WHERE e.kind IN (?, ?) AND json_extract(e.attrs,'$.derived')='connects'
          AND COALESCE(json_extract(e.attrs,'$.select'), '') != 'static'
        """,
        (
            EdgeKind.INSTANTIATES.value,
            EdgeKind.DECLARES.value,
            NodeKind.PORT.value,
            EdgeKind.READS.value,
            EdgeKind.DRIVES.value,
        ),
    )
    found: list[ExpressionRow] = []
    for inst, formal, port, actual, name, conf, kind, text in rows:
        expr = str(text or "").strip()
        if is_expression(expr, name, vhdl_name(expr)):
            outward = kind == EdgeKind.DRIVES.value
            found.append((inst, formal, port, actual, name, conf, outward, expr))
    recorded = {
        (inst, str(text or "").strip()): {**json.loads(facts), "cut": cut}
        for inst, text, facts, cut in conn.execute(
            "SELECT e.src, json_extract(e.attrs, '$.expr_text'), "
            "json_extract(e.attrs, '$.expr_facts'), json_extract(n.attrs, '$.cut') "
            "FROM edges e JOIN nodes n ON n.id=e.src "
            "WHERE e.kind = ? AND json_extract(e.attrs, '$.expr_facts') IS NOT NULL",
            (EdgeKind.CONNECTS.value,),
        )
    }
    return port_expressions(found, recorded)


def _edge_pairs(conn: sqlite3.Connection, kind: EdgeKind) -> list[tuple[str, str]]:
    """Every ``(src, dst)`` of *kind*."""
    return conn.execute("SELECT src, dst FROM edges WHERE kind = ?", (kind.value,)).fetchall()


def _alias_uf(conn: sqlite3.Connection) -> clocks._UnionFind:
    """Union-find over the alias pairs; reuses the oracle's lex-min root choice."""
    uf = clocks._UnionFind()
    for formal, actual in _alias_pairs(conn):
        uf.union(formal, actual)
    return uf


def _assign_copies(conn: sqlite3.Connection) -> tuple[list[clocks.Copy], list[clocks.Copy]]:
    """SQL twin of ``clocks.assign_copies``: whole-net continuous assigns (#198),
    and those in skipped `` `ifdef `` branches (#689), in one read.

    Bounded: only PROCESS rows carrying ``net_aliases`` and their own
    DRIVES / READS edges are read.
    """
    procs, refs = _fact_processes(conn, "net_aliases")
    out: list[clocks.Copy] = []
    skipped: list[clocks.Copy] = []
    for pid, attrs in procs.items():
        out.extend(clocks.copies_of(pid, attrs, refs.get(pid, [])))
        skipped.extend(clocks.copies_of(pid, attrs, refs.get(pid, []), True))
    return sorted(out), sorted(skipped)


def _assign_gates(conn: sqlite3.Connection) -> list[clocks.Gate]:
    """SQL twin of ``clocks.assign_gates``: AND/OR/NOT gates (#216). Bounded
    like :func:`_assign_copies`: only PROCESS rows carrying ``gate_terms``."""
    procs, refs = _fact_processes(conn, "gate_terms")
    out: list[clocks.Gate] = []
    for pid, attrs in procs.items():
        out.extend(clocks.gates_of(pid, attrs, refs.get(pid, [])))
    return sorted(out)


def _assign_muxes(conn: sqlite3.Connection) -> list[clocks.Mux]:
    """SQL twin of ``clocks.assign_muxes`` (#819): only PROCESS rows carrying
    ``mux_terms``."""
    procs, refs = _fact_processes(conn, "mux_terms")
    out: list[clocks.Mux] = []
    for pid, attrs in procs.items():
        out.extend(clocks.muxes_of(pid, attrs, refs.get(pid, [])))
    return sorted(out)


def _cell_pins(conn: sqlite3.Connection, cells: Sequence[clocks.ClockCell]) -> list[clocks.CellPin]:
    """SQL twin of ``clocks.cell_pins`` (#819): only the instances of a cell some
    ``[cdc] clock_cells`` entry matches."""
    if not cells:
        return []
    insts = {
        inst: str(cell or "")
        for inst, cell in conn.execute(
            "SELECT id, json_extract(attrs,'$.target') FROM nodes WHERE kind=?",
            (NodeKind.INSTANCE.value,),
        )
        if any(clocks.cell_matches(str(cell or ""), c[0]) for c in cells)
    }
    if not insts:
        return []
    scope_of: dict[str, list[str]] = defaultdict(list)
    for scope, inst in conn.execute(
        "SELECT e.src, e.dst FROM edges e JOIN nodes n ON n.id = e.dst "
        "WHERE e.kind = ? AND n.kind = ?",
        (EdgeKind.DECLARES.value, NodeKind.INSTANCE.value),
    ):
        if inst in insts:
            scope_of[inst].append(scope)
    scopes = {scope for found in scope_of.values() for scope in found}
    declared: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for scope, name, net in conn.execute(
        "SELECT e.src, n.name, n.id FROM edges e JOIN nodes n ON n.id = e.dst "
        "WHERE e.kind = ? AND n.kind IN (?, ?)",
        (EdgeKind.DECLARES.value, NodeKind.SIGNAL.value, NodeKind.PORT.value),
    ):
        if scope in scopes:
            declared[scope][name].append(net)
    nets: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for inst, found in scope_of.items():
        for scope in found:
            for name, ids in declared[scope].items():
                nets[inst][name].extend(ids)
    out: list[clocks.CellPin] = [(inst, cell, "", "", 1.0) for inst, cell in insts.items()]
    for inst, pin, unresolved, formal, text, conf in conn.execute(
        "SELECT e.src, json_extract(e.attrs,'$.port_name'), "
        "json_extract(p.attrs,'$.unresolved'), p.name, json_extract(e.attrs,'$.expr_text'), "
        "e.confidence FROM edges e JOIN nodes p ON p.id = e.dst WHERE e.kind = ?",
        (EdgeKind.CONNECTS.value,),
    ):
        if inst not in insts:
            continue
        pin = pin or ("" if unresolved else formal)
        found = nets[inst].get(str(text or "").strip(), [])
        if pin:
            out.append((inst, insts[inst], str(pin), found[0] if len(found) == 1 else "", conf))
    return sorted(out)


def _process_branches(conn: sqlite3.Connection) -> dict[str, Branches]:
    """SQL twin of ``clocks._process_branches`` (#737)."""
    rows = conn.execute(
        "SELECT id, json_extract(attrs,'$.in_branches') FROM nodes "
        "WHERE kind=? AND json_extract(attrs,'$.in_branches') IS NOT NULL",
        (NodeKind.PROCESS.value,),
    )
    return {node: read_branches(json.loads(branches)) for node, branches in rows}


def _changed_macros(conn: sqlite3.Connection) -> tuple[set[str], set[str]]:
    """SQL twin of ``clocks._changed_macros`` (#737)."""
    found: set[str] = set()
    behind: set[str] = set()
    for kind, name, unresolved, undefines, retested in conn.execute(
        "SELECT kind, name, json_extract(attrs,'$.unresolved'), "
        "json_extract(attrs,'$.undefines'), json_extract(attrs,'$.retested') "
        "FROM nodes WHERE kind IN (?, ?, ?)",
        (NodeKind.MACRO.value, NodeKind.INCLUDE_FILE.value, NodeKind.FILE.value),
    ):
        if kind == NodeKind.MACRO.value:
            found |= set() if unresolved else {name}
        elif kind == NodeKind.INCLUDE_FILE.value:
            found |= {"*"} if unresolved else set()
        else:
            found.update(json.loads(undefines or "[]"))
            behind.update(json.loads(retested or "[]"))
    return found, behind


def _apart_branches(conn: sqlite3.Connection) -> clocks.ApartBranches:
    """SQL twin of ``clocks.apart_branches`` (#737)."""
    return clocks.ApartBranches(_process_branches(conn), lambda: _changed_macros(conn))


def _branch_drivers(
    conn: sqlite3.Connection,
) -> list[tuple[Connection, list[Branches]]]:
    """SQL twin of ``clocks._branch_drivers`` (#689)."""
    process, instance = NodeKind.PROCESS.value, NodeKind.INSTANCE.value
    drives = conn.execute(
        """
        WITH nets AS MATERIALIZED (
          SELECT DISTINCT e.dst FROM nodes n CROSS JOIN edges e ON e.src=n.id AND e.kind=?
          WHERE n.kind IN (?, ?) AND json_extract(n.attrs,'$.in_branches') IS NOT NULL
        )
        SELECT n.id, n.kind, json_extract(n.attrs,'$.in_branches'), e.dst,
               COALESCE(json_extract(e.attrs,'$.via_port'), ''),
               json_extract(e.attrs,'$.branches'), m.name, json_extract(e.attrs,'$.expr_text')
        FROM nets
        JOIN nodes m ON m.id=nets.dst
        JOIN edges e ON e.dst=nets.dst AND e.kind=?
        JOIN nodes n ON n.id=e.src AND n.kind IN (?, ?)
        """,
        (EdgeKind.DRIVES.value, process, instance, EdgeKind.DRIVES.value, process, instance),
    ).fetchall()
    drives = [row[:6] for row in drives if is_target(str(row[6]), row[7])]
    formals: dict[tuple[str, str], list[str]] = {}
    for inst, port in sorted(
        {(node, via) for node, kind, _b, _n, via, _w in drives if kind == instance}
    ):
        formals[inst, port] = [
            formal
            for (formal,) in conn.execute(
                """
                SELECT p.id FROM edges i
                JOIN edges d ON d.src=i.dst AND d.kind=?
                JOIN nodes p ON p.id=d.dst AND p.kind=? AND p.name=?
                WHERE i.src=? AND i.kind=?
                """,
                (
                    EdgeKind.DECLARES.value,
                    NodeKind.PORT.value,
                    port,
                    inst,
                    EdgeKind.INSTANTIATES.value,
                ),
            )
        ] or [port]
    return [
        (
            (node, formal, net),
            driver_branches(
                json.loads(around) if around else None, json.loads(ways) if ways else None
            ),
        )
        for node, kind, around, net, via, ways in drives
        for formal in (formals[node, via] if kind == instance else [""])
    ]


def _net_writers(conn: sqlite3.Connection, net: str) -> list[Writer]:
    """SQL twin of ``clocks._net_writers`` (#689)."""
    drives, reads = EdgeKind.DRIVES.value, EdgeKind.READS.value
    procs = conn.execute(
        "SELECT DISTINCT n.id, n.attrs FROM edges e JOIN nodes n ON n.id = e.src "
        "WHERE e.dst = ? AND e.kind = ? AND n.kind = ? ORDER BY n.id",
        (net, drives, NodeKind.PROCESS.value),
    ).fetchall()
    return [
        (
            proc,
            json.loads(attrs),
            [
                (EdgeKind(kind), dst, name, conf)
                for kind, dst, name, conf in conn.execute(
                    "SELECT e.kind, e.dst, n.name, e.confidence FROM edges e "
                    "JOIN nodes n ON n.id = e.dst WHERE e.src = ? AND e.kind IN (?, ?)",
                    (proc, drives, reads),
                )
            ],
        )
        for proc, attrs in procs
    ]


def _fact_processes(
    conn: sqlite3.Connection, key: str
) -> tuple[dict[str, dict[str, Any]], dict[str, list[tuple[EdgeKind, str, str, float]]]]:
    """The PROCESS rows whose attrs carry *key*, and their DRIVES / READS refs."""
    procs = {
        pid: json.loads(attrs)
        for pid, attrs in conn.execute(
            "SELECT id, attrs FROM nodes WHERE kind = ? "
            f"AND json_extract(attrs, '$.{key}') IS NOT NULL",
            (NodeKind.PROCESS.value,),
        )
    }
    refs: dict[str, list[tuple[EdgeKind, str, str, float]]] = defaultdict(list)
    for chunk in _chunks(set(procs)):
        marks = ",".join("?" * len(chunk))
        for src, kind, dst, name, conf in conn.execute(
            "SELECT e.src, e.kind, e.dst, n.name, e.confidence FROM edges e "
            f"JOIN nodes n ON n.id = e.dst WHERE e.src IN ({marks}) AND e.kind IN (?, ?)",
            (*chunk, EdgeKind.DRIVES.value, EdgeKind.READS.value),
        ):
            refs[src].append((EdgeKind(kind), dst, name, conf))
    return procs, refs


def _sql_instance_arrays(conn: sqlite3.Connection) -> clocks.IndexedNames:
    """:func:`hdl_kgraph.graph.clocks.graph_instance_arrays` over SQLite:
    the instance arrays, generate loops and instance names (#427)."""
    out = clocks.IndexedNames()
    for name, language, attrs_text in conn.execute(
        "SELECT name, language, attrs FROM nodes WHERE kind = ?",
        (NodeKind.INSTANCE.value,),
    ):
        attrs = json.loads(attrs_text or "{}")
        vhdl = language == Language.VHDL.value
        clocks.add_indexed_names(out, str(name or ""), attrs, vhdl)
    return out


def _sql_block_nets(
    conn: sqlite3.Connection, name_of: Callable[[str], str], tops: Iterable[str]
) -> clocks.BlockNets:
    """:func:`hdl_kgraph.graph.clocks.graph_block_nets` over SQLite (#476)."""
    return clocks.block_nets(
        conn.execute(
            "SELECT id, name FROM nodes WHERE kind = ? "
            "AND json_array_length(attrs, '$.generate') > 0",
            (NodeKind.SIGNAL.value,),
        ),
        conn.execute(
            "SELECT name, COALESCE(json_extract(attrs, '$.target'), '') FROM nodes WHERE kind = ? "
            "UNION SELECT i.name, u.name FROM edges e JOIN nodes i ON i.id = e.src "
            "JOIN nodes u ON u.id = e.dst "
            "WHERE e.kind = ? AND json_extract(e.attrs, '$.bound_by') IS NOT NULL",
            (NodeKind.INSTANCE.value, EdgeKind.INSTANTIATES.value),
        ),
        _SqlHierarchy(conn),
        name_of,
        tops,
    )


class _SqlHierarchy:
    """:class:`hdl_kgraph.graph.clocks.Hierarchy` over SQLite, chunked lookups.

    Only constructed when a collapse exists (#180), and only asked about the
    modules behind it and the nodes they declare; or when a whole-net copy lies
    on a clock path (#198), and then only about the modules above that copy.
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        inactive: clocks.SdcInactive = clocks.NO_INACTIVE,
        present: Container[str] = (),
    ) -> None:
        self._conn = conn
        #: Instances in `` `ifdef `` branches that the compile analysed has (#689).
        self._present = present
        #: The SDC objects are read without these facts and edges.
        self._inactive = inactive

    def _collect(self, ids: Iterable[str], kind: EdgeKind, outgoing: bool) -> dict[str, list[str]]:
        key, other = ("src", "dst") if outgoing else ("dst", "src")
        out: dict[str, set[str]] = defaultdict(set)
        for chunk in _chunks(set(ids)):
            placeholders = ", ".join("?" for _ in chunk)
            for node, peer in self._conn.execute(
                f"SELECT {key}, {other} FROM edges WHERE kind = ? AND {key} IN ({placeholders})",
                (kind.value, *chunk),
            ):
                out[node].add(peer)
        return {k: sorted(v) for k, v in out.items()}

    def declarers(self, ids: Iterable[str]) -> dict[str, list[str]]:
        return self._collect(ids, EdgeKind.DECLARES, outgoing=False)

    def children(self, ids: Iterable[str]) -> dict[str, list[str]]:
        return self._collect(ids, EdgeKind.DECLARES, outgoing=True)

    def implementers(self, ids: Iterable[str]) -> dict[str, list[str]]:
        return self._collect(ids, EdgeKind.IMPLEMENTS, outgoing=False)

    def instances_of(self, ids: Iterable[str]) -> dict[str, list[str]]:
        return self._collect(ids, EdgeKind.INSTANTIATES, outgoing=False)

    def targets(self, ids: Iterable[str]) -> dict[str, list[str]]:
        return self._collect(ids, EdgeKind.INSTANTIATES, outgoing=True)

    def implemented(self, ids: Iterable[str]) -> dict[str, list[str]]:
        return self._collect(ids, EdgeKind.IMPLEMENTS, outgoing=True)

    def shared_nets(self) -> set[str]:
        marks = ", ".join("?" for _ in clocks.SHARED_SCOPES)
        return {
            net
            for (net,) in self._conn.execute(
                "SELECT n.id FROM nodes s JOIN edges e ON e.src = s.id AND e.kind = ? "
                f"JOIN nodes n ON n.id = e.dst AND n.kind = ? WHERE s.kind IN ({marks})",
                (
                    EdgeKind.DECLARES.value,
                    NodeKind.SIGNAL.value,
                    *(kind.value for kind in clocks.SHARED_SCOPES),
                ),
            )
        }

    def kinds(self, ids: Iterable[str]) -> dict[str, str]:
        return _kinds_of(self._conn, set(ids))

    def conditional(self, ids: Iterable[str]) -> set[str]:
        out: set[str] = set()
        for chunk in _chunks(set(ids)):
            placeholders = ", ".join("?" for _ in chunk)
            out.update(
                node
                for node, generate in self._conn.execute(
                    "SELECT id, json_extract(attrs, '$.cond_generate') FROM nodes "
                    f"WHERE id IN ({placeholders}) AND (json_extract(attrs, '$.cond_generate') "
                    "OR json_extract(attrs, '$.conditional'))",
                    chunk,
                )
                if generate or node not in self._present
            )
        return out

    def scoped(self, ids: Iterable[str]) -> set[str]:
        out: set[str] = set()
        for chunk in _chunks(set(ids)):
            placeholders = ", ".join("?" for _ in chunk)
            out.update(
                node
                for (node,) in self._conn.execute(
                    f"SELECT id FROM nodes WHERE id IN ({placeholders}) "
                    "AND json_array_length(attrs, '$.generate') > 0",
                    chunk,
                )
            )
        return out

    def arrayed(self, ids: Iterable[str]) -> dict[str, int]:
        out: dict[str, int] = {}
        for chunk in _chunks(set(ids)):
            placeholders = ", ".join("?" for _ in chunk)
            out.update(
                (node, clocks.array_dims(dims))
                for node, dims in self._conn.execute(
                    "SELECT id, json_extract(attrs, '$.array') FROM nodes "
                    f"WHERE id IN ({placeholders}) "
                    "AND COALESCE(json_extract(attrs, '$.array'), '') != ''",
                    chunk,
                )
            )
        return out

    def vhdl(self, ids: Iterable[str]) -> set[str]:
        out: set[str] = set()
        for chunk in _chunks(set(ids)):
            placeholders = ", ".join("?" for _ in chunk)
            out.update(
                node
                for (node,) in self._conn.execute(
                    f"SELECT id FROM nodes WHERE id IN ({placeholders}) AND language = ?",
                    (*chunk, Language.VHDL.value),
                )
            )
        return out

    def step_infos(self, ids: Iterable[str]) -> dict[str, clocks.StepInfo]:
        out: dict[str, clocks.StepInfo] = {}
        for chunk in _chunks(set(ids)):
            placeholders = ", ".join("?" for _ in chunk)
            for node, name, qual, file, line, generate, implicit in self._conn.execute(
                f"SELECT id, name, qualified_name, file, line_start, "
                f"json_extract(attrs, '$.generate'), json_extract(attrs, '$.implicit_blocks') "
                f"FROM nodes WHERE id IN ({placeholders})",
                chunk,
            ):
                shown = str(name or node)
                out[node] = (
                    shown,
                    str(qual or shown),
                    str(file or ""),
                    int(line),
                    tuple(clocks.generate_scope_names(_json(generate), _json(implicit))),
                )
        return out

    def bound_chains(self, target: str) -> clocks.BoundChains:
        return clocks.bound_chains(
            read
            for ref, src, query, pattern, via, selects, leaf_glob in self._conn.execute(
                "SELECT rowid, src, json_extract(attrs, '$.query'), "
                "json_extract(attrs, '$.pattern'), json_extract(attrs, '$.via'), "
                "json_extract(attrs, '$.selects'), json_extract(attrs, '$.leaf_glob') "
                "FROM edges WHERE kind = ? AND dst = ?",
                (EdgeKind.CONSTRAINS.value, target),
            )
            if self._read(ref, src)
            for read in self._inactive.attrs(
                ref,
                {
                    "query": query,
                    "pattern": pattern,
                    "via": _json(via),
                    "selects": _json(selects),
                    "leaf_glob": leaf_glob,
                },
            )
        )

    def _read(self, ref: int, src: str) -> bool:
        """Whether the CONSTRAINS edge *ref* of the SDC node *src* is read."""
        return ref not in self._inactive.edges and src not in self._inactive.nodes

    def object_nets(self) -> clocks.ObjectNets:
        return clocks.object_nets(
            (str(net), read)
            for ref, src, net, query, pattern, via, selects, leaf_glob in self._conn.execute(
                "SELECT e.rowid, e.src, e.dst, json_extract(e.attrs, '$.query'), "
                "json_extract(e.attrs, '$.pattern'), json_extract(e.attrs, '$.via'), "
                "json_extract(e.attrs, '$.selects'), json_extract(e.attrs, '$.leaf_glob') "
                "FROM edges e JOIN nodes n ON n.id = e.dst WHERE e.kind = ? AND n.kind IN (?, ?)",
                (EdgeKind.CONSTRAINS.value, NodeKind.PORT.value, NodeKind.SIGNAL.value),
            )
            if self._read(ref, src)
            for read in self._inactive.attrs(
                ref,
                {
                    "query": query,
                    "pattern": pattern,
                    "via": _json(via),
                    "selects": _json(selects),
                    "leaf_glob": leaf_glob,
                },
            )
        )

    def every_level(self) -> frozenset[tuple[str, str]]:
        return frozenset(
            (str(query or ""), str(pattern or ""))
            for ref, src, query, pattern in self._conn.execute(
                "SELECT rowid, src, json_extract(attrs, '$.query'), "
                "json_extract(attrs, '$.pattern') "
                "FROM edges WHERE kind = ? AND json_extract(attrs, '$.hierarchical')",
                (EdgeKind.CONSTRAINS.value,),
            )
            if self._read(ref, src)
        )

    def clocks_of(self, net: str) -> list[tuple[str, str]]:
        return [
            (str(proc), str(clock))
            for proc, clock in self._conn.execute(
                "SELECT DISTINCT c.src, c.dst FROM edges d JOIN edges c ON c.src = d.src "
                "WHERE d.dst = ? AND d.kind = ? AND c.kind = ? ORDER BY c.src, c.dst",
                (net, EdgeKind.DRIVES.value, EdgeKind.CLOCKED_BY.value),
            )
        ]


def _json(text: object) -> Any:
    """A JSON value an SQL ``json_extract`` read as text, or ``None``."""
    return json.loads(str(text)) if text else None


def _register_via(query: object, via: object, selects: object = None) -> tuple[str, ...]:
    """:func:`hdl_kgraph.graph.clocks.register_via` from the ``query``,
    ``via`` and ``selects`` (JSON text) an SQL ``json_extract`` read (#350,
    #349)."""
    return clocks.register_via({"query": query, "via": _json(via), "selects": _json(selects)})


def _cell_object(dst: str, via: object, element: object, selects: object) -> clocks.CellObject:
    """:func:`hdl_kgraph.graph.clocks.cell_object` from the ``via``,
    ``element`` and ``selects`` (JSON text) an SQL ``json_extract`` read
    (#343, #349)."""
    attrs = {"via": _json(via), "element": bool(element), "selects": _json(selects)}
    return clocks.cell_object(dst, attrs)


class _Names:
    """Bounded, cached ``id -> name`` / ``id -> qualified label`` lookups.

    Mirrors the oracle's ``g.nodes[id]["name"]`` and ``summary._node_label``
    (``qualified_name or name or id``) for exactly the ids a payload emits.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._name: dict[str, str] = {}
        self._qual: dict[str, str] = {}

    def seed(self, names: dict[str, str]) -> None:
        self._name.update(names)

    def prefetch(self, ids: Iterable[str]) -> None:
        missing = {i for i in ids if i not in self._qual}
        for chunk in _chunks(missing):
            placeholders = ", ".join("?" for _ in chunk)
            for node_id, name, qual in self._conn.execute(
                f"SELECT id, name, COALESCE(NULLIF(qualified_name, ''), name) FROM nodes "
                f"WHERE id IN ({placeholders})",
                tuple(chunk),
            ):
                self._name[node_id] = name or node_id
                self._qual[node_id] = qual or node_id

    def name(self, node_id: str) -> str:
        if node_id not in self._name:
            self.prefetch([node_id])
        return self._name.get(node_id, node_id)

    def qual(self, node_id: str) -> str:
        if node_id not in self._qual:
            self.prefetch([node_id])
        return self._qual.get(node_id, node_id)


# --------------------------------------------------------------------------- #
# clock_domains
# --------------------------------------------------------------------------- #
def _scopes_of(conn: sqlite3.Connection, node_ids: set[str]) -> dict[str, dict[str, Any]]:
    """``id -> {qualified_name, file, line}`` for the given nodes.

    Mirrors :func:`hdl_kgraph.graph.summary._domain_scope`; the oracle-parity
    test pins the two against each other.
    """
    out: dict[str, dict[str, Any]] = {}
    for chunk in _chunks(node_ids):
        placeholders = ", ".join("?" for _ in chunk)
        for node_id, qualified, file, line in conn.execute(
            f"SELECT id, qualified_name, file, line_start FROM nodes WHERE id IN ({placeholders})",
            tuple(chunk),
        ):
            out[node_id] = {
                "qualified_name": qualified or None,
                "file": file or None,
                "line": line,
            }
    return out


def _labels_of(
    conn: sqlite3.Connection, node_ids: set[str], names: _Names, labels: Mapping[str, str]
) -> dict[str, str]:
    """``id -> qualified_name or name``, for the alias-collapse evidence (#176).

    ``COALESCE(NULLIF(qualified_name, ''), name)`` matches the oracle's
    ``qualified_name or name`` on the empty string, which the parity test pins.
    A per-instance copy (#180) is labelled through its instance path, with *labels*.
    """
    out: dict[str, str] = {
        n: clocks.qualified_label(n, names.qual, names.name, labels)
        for n in node_ids
        if clocks.base_id(n) != n
    }
    node_ids = {n for n in node_ids if n not in out}
    for chunk in _chunks(node_ids):
        placeholders = ", ".join("?" for _ in chunk)
        for node_id, label in conn.execute(
            "SELECT id, COALESCE(NULLIF(qualified_name, ''), name) "
            f"FROM nodes WHERE id IN ({placeholders})",
            tuple(chunk),
        ):
            out[node_id] = label or node_id
    return out


def _clock_domain_objs(
    conn: sqlite3.Connection,
    view: clocks.AliasView,
    clocked: list[tuple[str, str, float, str]],
    names: _Names,
) -> list[clocks.ClockDomain]:
    """``clocks.ClockDomain`` records from SQLite, through the oracle's own
    :func:`hdl_kgraph.graph.clocks.build_domains` (incl. #176/#180 marking)."""
    procs = {src for src, *_ in clocked}
    proc_kind = _kinds_of(conn, procs)
    driven_cache: dict[str, list[str]] = {}

    def driven_of(proc: str) -> list[str]:
        if proc not in driven_cache:
            driven_cache[proc] = [
                sig
                for (sig,) in conn.execute(
                    "SELECT dst FROM edges WHERE kind = ? AND src = ?",
                    (EdgeKind.DRIVES.value, proc),
                )
            ]
        return driven_cache[proc]

    return clocks.build_domains(
        view,
        [(src, dst, conf) for src, dst, conf, _name in clocked],
        names.name,
        lambda n: proc_kind.get(n) == NodeKind.PROCESS.value,
        driven_of,
    )


def _clock_domains(
    conn: sqlite3.Connection,
    view: clocks.AliasView,
    domain_objs: list[clocks.ClockDomain],
    names: _Names,
) -> list[dict[str, Any]]:
    """The ``domains`` payload entries, mirroring the ``summary.clock_summary``
    shaping (names stripped to counts upstream). A domain rooted at a
    per-instance copy (#180) is qualified by its declaration and grouped with
    the other copies of that net (:func:`hdl_kgraph.graph.summary.group_domains`, #193),
    and the per-top declarations of one clock are folded (#210)."""
    scopes = _scopes_of(conn, {d.clock_id for d in domain_objs})
    missing = {"qualified_name": None, "file": None, "line": None}

    def scope(d: clocks.ClockDomain) -> dict[str, Any]:
        held = scopes.get(d.clock_id, missing)
        return {**held, "qualified_name": clocks.bit_name(held["qualified_name"], d.root_id)}

    copies = clocks.copy_members(view)

    labels = clocks.path_labels(view)

    def instance(d: clocks.ClockDomain) -> str | None:
        path = clocks.ctx_path(d.root_id)
        return None if path is None else clocks.context_label(path, names.qual, names.name, labels)

    return summary.group_domains(
        (
            (
                {
                    "clock": d.clock_names[0],
                    "aliases": d.clock_names,
                    **scope(d),
                    "process_count": len(d.process_ids),
                    "signal_count": len(d.signal_ids),
                    "min_confidence": d.min_confidence,
                    "collapsed": d.collapsed,
                    "gated": summary.shape_gated(d, names.name, names.qual),
                },
                instance(d),
                summary.domain_evidence(d, copies),
            )
            for d in domain_objs
        ),
        # Hierarchy lookups only for the roots of fold candidates (#210).
        clocks.elaboration_tops(_SqlHierarchy(conn)),
    )


def _rdc_keys(
    conn: sqlite3.Connection,
    clocked: list[tuple[str, str, float, str]],
    names: _Names,
    static_nets: Mapping[str, str],
    same_clock_nets: list[list[clocks.SameClockNet]] | None = None,
    async_groups: str = clocks.DEFAULT_ASYNC_GROUPS,
    sdc_inactive: clocks.SdcInactive = clocks.NO_INACTIVE,
    undecided: set[str] | None = None,
    generated_sources: clocks.GeneratedSources | None = None,
    passed: set[tuple[str, str]] | None = None,
    top_ports: Container[tuple[str, str, str]] = (),
    views: SharedViews | None = None,
    fed: dict[clocks.FedPin, set[str]] | None = None,
    taken: Compile | None = None,
    found: list[tuple[clocks.AliasView, list[rdc.RdcCrossing]]] | None = None,
    others: Sequence[rdc.Found] = (),
    flow: NetFlow | None = None,
    implies_nets: Sequence[clocks.ImpliesNets] = (),
) -> dict[str, Any]:
    """The reset-domain-crossing keys (#225), mirroring
    :func:`hdl_kgraph.graph.rdc.graph_rdc_crossings` over SQLite;
    *sdc_inactive* are the SDC facts whose guard fails (#283); *undecided*
    collects the false paths it cannot match (#314); *generated_sources*
    are the generated clocks' source nets (#311); *passed* collects the
    ``-through`` instance objects some crossing passes through (#340);
    *top_ports* are the false paths' top-level ``get_ports`` matches
    (#347); *fed* collects the pins the listed crossings only pass (#518);
    *taken*, *found*, *others* and *flow* are of the other compiles (#639);
    *implies_nets* the ``[rdc] implies`` pairs' nets (#823)."""
    resets = conn.execute(
        "SELECT e.src, e.dst, e.confidence, json_extract(e.attrs, '$.is_async'), n.kind "
        "FROM edges e JOIN nodes n ON n.id = e.src WHERE e.kind = ?",
        (EdgeKind.RESETS.value,),
    ).fetchall()
    views = views or SharedViews(conn)
    taken = taken or views.compiles.default
    view = rdc.rdc_view(
        taken.bindings(views.bindings),
        [(src, dst) for src, dst, _c, _n in clocked],
        [(src, dst) for src, dst, *_rest in resets],
        lambda: _SqlHierarchy(conn, present=taken.present),
        taken.copies(views.copies, views.skipped_copies),
        taken.driving(views.gates),
        lambda: taken.driving(_process_edges(conn, EdgeKind.DRIVES)),
        taken.bindings(views.selects),
        views.sdc_paths(sdc_inactive),
        taken.expressions(views.expressions),
        lambda: _net_reads(conn),
        views.clock_bits(taken),
        [*ties.modules_of(static_nets), *taken.apart],
        views.looks,
    )
    view.has = taken.has
    index = rdc.rdc_index(
        view,
        list(_process_edges(conn, EdgeKind.CLOCKED_BY)),
        list(_process_edges(conn, EdgeKind.READS)),
        list(_process_edges(conn, EdgeKind.DRIVES)),
    )
    facts = _SqlSyncFacts(conn, index, [])
    process_resets = [
        (src, dst, conf, bool(flag))
        for src, dst, conf, flag, kind in resets
        if kind == NodeKind.PROCESS.value
    ]

    def label_prefetch(crossings: list[rdc.RdcCrossing]) -> None:
        if view.contexts is not None:
            names.prefetch(view.contexts.instance_ids() | set(view.contexts.roots))
        names.prefetch(
            {
                clocks.base_id(n)
                for c in crossings
                for n in (c.reset, c.launch_root, c.domain_root, c.launcher, c.via or c.launcher)
            }
        )

    design = _SqlBitFacts(conn)
    safe = _declared_safe_crossings(
        conn,
        view,
        names,
        sdc_inactive,
        sources=generated_sources or {},
        top=top_ports,
        shapes=functools.cache(lambda: Shapes(design.design, design.names)),
    )
    keys = rdc.finish_rdc(
        index,
        view,
        facts,
        process_resets,
        safe,
        names.qual,
        names.name,
        facts.prefetch,
        clocks.elaboration_tops(_SqlHierarchy(conn)),
        static_nets,
        label_prefetch,
        same_clock_nets or [],
        clocks.SdcObjects(view, lambda: _SqlHierarchy(conn), names.name, _sql_black_box_nets(conn)),
        async_groups,
        undecided,
        fed,
        found,
        others,
        flow,
        design,
        _apart_branches(conn),
        implies_nets,
    )
    if passed is not None:
        passed |= safe.paths.passed
    return keys


# --------------------------------------------------------------------------- #
# reset_tree
# --------------------------------------------------------------------------- #
def reset_summary_sql(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """The ``reset-tree`` payload from SQLite, byte-identical to
    :func:`hdl_kgraph.graph.summary.reset_summary`.

    Runs the same :func:`hdl_kgraph.graph.clocks.alias_view` as the clock
    report with the RESETS targets as roots (#201): collapse detection, the
    per-instance expansion and the reset-path whole-net copies. Bounded: scans
    the RESETS edges, the alias bindings and the copy processes; hierarchy
    lookups are issued only when a collapse or a reset-path copy exists."""
    view, rows = reset_view_sql(conn)
    names = _Names(conn)
    names.seed({dst: name for _s, dst, _c, _a, name in rows})
    if view.contexts is not None:
        names.prefetch(view.contexts.instance_ids() | set(view.contexts.roots))
    groups = clocks.build_reset_groups(
        view, [(src, dst, conf, bool(flag)) for src, dst, conf, flag, _n in rows], names.name
    )
    return summary.shape_reset_groups(groups, names.qual, names.name, clocks.path_labels(view))


def reset_view_sql(
    conn: sqlite3.Connection, views: SharedViews | None = None
) -> tuple[clocks.AliasView, list[tuple[str, str, float, Any, str]]]:
    """SQL twin of :func:`hdl_kgraph.graph.clocks.reset_view`, plus the RESETS
    rows ``(src, dst, confidence, is_async, dst name)`` it was built from."""
    rows = conn.execute(
        "SELECT e.src, e.dst, e.confidence, json_extract(e.attrs, '$.is_async'), n.name "
        "FROM edges e JOIN nodes n ON n.id = e.dst WHERE e.kind = ?",
        (EdgeKind.RESETS.value,),
    ).fetchall()
    views = views or SharedViews(conn)
    view = clocks.alias_view(
        views.compiles.default.bindings(views.bindings),
        [(src, dst) for src, dst, *_rest in rows],
        lambda: _SqlHierarchy(conn),
        views.copies,
    )
    return view, rows


def _sql_looks(conn: sqlite3.Connection) -> clocks.Looks:
    """SQL twin of :func:`hdl_kgraph.graph.clocks.graph_looks` (#571)."""
    held = dict(
        conn.execute(
            "SELECT id, json_extract(attrs, '$.outside') FROM nodes "
            "WHERE kind = ? AND json_extract(attrs, '$.peek')",
            (NodeKind.SIGNAL.value,),
        ).fetchall()
    )
    outside = {net: unit for net, unit in held.items() if unit}
    ports: set[tuple[str, str]] = set()
    for net in outside:
        ports.update(
            conn.execute(
                "SELECT src, dst FROM edges WHERE dst = ? AND kind = ? "
                "AND json_extract(attrs, '$.derived') = 'connects'",
                (net, EdgeKind.READS.value),
            )
        )
    buses = {
        unit
        for (units,) in conn.execute(
            "SELECT json_extract(attrs, '$.buses') FROM nodes "
            "WHERE kind = ? AND json_extract(attrs, '$.buses') IS NOT NULL",
            (NodeKind.SIGNAL.value,),
        )
        for unit in json.loads(units)
    }
    elements = clocks.named_elements(
        json.loads(found)
        for (found,) in conn.execute(
            "SELECT json_extract(attrs, '$.inst_elements') FROM nodes "
            "WHERE kind = ? AND json_extract(attrs, '$.hier') "
            "AND json_extract(attrs, '$.inst_elements') IS NOT NULL ORDER BY id",
            (NodeKind.SIGNAL.value,),
        )
    )
    return clocks.Looks(frozenset(held), outside, frozenset(ports), frozenset(buses), elements)


def clock_view_sql(
    conn: sqlite3.Connection, inactive: clocks.SdcInactive | None = None
) -> clocks.AliasView:
    """SQL twin of :func:`hdl_kgraph.graph.clocks.clock_view`."""
    return SharedViews(conn).clock_view(inactive)


class SharedViews:
    """The design-wide scans, and the clock view built on them, that the
    summaries of one refresh share, each computed once (#454).

    Only for summaries of one state of the database: make a new one after a
    write. The readers do not change what they get. The SDC facts not read
    depend on the tops (#295), which the clock summary has and the subsystem
    summary does not, so what they decide is kept per set of facts not read."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._sdc_paths: dict[Hashable, clocks.SdcPaths | None] = {}
        self._clock_views: dict[Hashable, clocks.AliasView] = {}
        self._clock_bits: dict[Compile, ClockBits | None] = {}

    @functools.cached_property
    def bit_facts(self) -> _SqlBitFacts:
        return _SqlBitFacts(self._conn)

    @functools.cached_property
    def bindings(self) -> list[clocks.Binding]:
        return _alias_bindings(self._conn)

    @functools.cached_property
    def copies(self) -> list[clocks.Copy]:
        return self._copies[0]

    @functools.cached_property
    def _copies(self) -> tuple[list[clocks.Copy], list[clocks.Copy]]:
        return _assign_copies(self._conn)

    @functools.cached_property
    def skipped_copies(self) -> list[clocks.Copy]:
        return self._copies[1]

    @functools.cached_property
    def gates(self) -> list[clocks.Gate]:
        return _assign_gates(self._conn)

    @functools.cached_property
    def muxes(self) -> list[clocks.Mux]:
        return _assign_muxes(self._conn)

    @functools.cached_property
    def selects(self) -> list[clocks.SelectBinding]:
        return _select_bindings(self._conn)

    @functools.cached_property
    def looks(self) -> clocks.Looks:
        return _sql_looks(self._conn)

    @functools.cached_property
    def expressions(self) -> list[PortExpression]:
        return _expression_bindings(self._conn)

    @functools.cached_property
    def compiles(self) -> Compiles:
        """SQL twin of :func:`hdl_kgraph.graph.clocks.graph_compiles` (#639)."""
        conn = self._conn
        rows = conn.execute(
            """
            WITH derived AS (
              SELECT src, dst, json_extract(attrs,'$.via_port') via,
                     json_extract(attrs,'$.branches') branches,
                     json_extract(attrs,'$.expr_text') expr
              FROM edges
              WHERE kind IN (?, ?) AND json_extract(attrs,'$.derived')='connects'
            )
            SELECT e.src, p.id, e.dst, e.branches, e.expr
            FROM derived e
            JOIN edges i ON i.src=e.src AND i.kind=?
            JOIN edges d ON d.src=i.dst AND d.kind=?
            JOIN nodes p ON p.id=d.dst AND p.kind=? AND p.name=e.via
            WHERE e.src IN (SELECT src FROM derived WHERE branches IS NOT NULL)
            """,
            (
                EdgeKind.READS.value,
                EdgeKind.DRIVES.value,
                EdgeKind.INSTANTIATES.value,
                EdgeKind.DECLARES.value,
                NodeKind.PORT.value,
            ),
        ).fetchall()
        return branch_compiles(
            [(i, f, a, json.loads(held) if held else None, text) for i, f, a, held, text in rows],
            lambda nets, behind=False: clocks.on_clock(
                nets,
                self.bindings,
                self.selects,
                self.expressions,
                _edge_pairs(conn, EdgeKind.CLOCKED_BY),
                _edge_pairs(conn, EdgeKind.RESETS),
                [(p, n) for p, n, _c in _process_edges(conn, EdgeKind.READS)],
                [(p, n) for p, n, _c in _process_edges(conn, EdgeKind.DRIVES)],
                behind,
            ),
            lambda: clocks.process_flows(
                self.bindings,
                self.selects,
                self.expressions,
                self.directions,
                _edge_pairs(conn, EdgeKind.CLOCKED_BY),
                [(p, n) for p, n, _c in _process_edges(conn, EdgeKind.READS)],
                [(p, n) for p, n, _c in _process_edges(conn, EdgeKind.DRIVES)],
            ),
            _branch_drivers(conn),
            lambda: clocks.net_drivers(
                self.bindings,
                self.selects,
                self.expressions,
                self.directions,
                functools.partial(_net_writers, conn),
                [(p, n) for p, n, _c in _process_edges(conn, EdgeKind.CLOCKED_BY)],
                [
                    *_edge_pairs(conn, EdgeKind.CLOCKED_BY),
                    *_edge_pairs(conn, EdgeKind.RESETS),
                ],
                [*self.copies, *self.skipped_copies],
            ),
        )

    @functools.cached_property
    def directions(self) -> dict[str, str]:
        """SQL twin of :func:`hdl_kgraph.graph.clocks.graph_port_directions`."""
        return dict(
            self._conn.execute(
                "SELECT id, COALESCE(json_extract(attrs,'$.direction'), '') FROM nodes "
                "WHERE kind=?",
                (NodeKind.PORT.value,),
            )
        )

    def sdc_paths(self, inactive: clocks.SdcInactive) -> clocks.SdcPaths | None:
        key = inactive.key
        if key not in self._sdc_paths:
            self._sdc_paths[key] = _sql_sdc_paths(self._conn, inactive)
        return self._sdc_paths[key]

    def clock_view(
        self,
        inactive: clocks.SdcInactive | None = None,
        taken: Compile | None = None,
        apart: Iterable[str] = (),
        muxed: tuple[clocks.Gate, ...] = (),
    ) -> clocks.AliasView:
        """:func:`clock_view_sql`; ``None`` decides the SDC guards without tops,
        and takes the compile without defines (#639). *muxed* are the tied muxes
        (#819, :func:`~hdl_kgraph.graph.clocks.tied_muxes`)."""
        conn = self._conn
        if inactive is None:
            inactive = _sql_sdc_inactive(conn)
        taken = taken or self.compiles.default
        key = (inactive.key, taken, tuple(sorted(apart)), muxed)
        if key not in self._clock_views:
            view = self._clock_views[key] = clocks.alias_view(
                taken.bindings(self.bindings),
                _edge_pairs(conn, EdgeKind.CLOCKED_BY),
                lambda: _SqlHierarchy(conn, present=taken.present),
                taken.copies(self.copies, self.skipped_copies),
                [*taken.driving(self.gates), *muxed],
                lambda: taken.driving(_process_edges(conn, EdgeKind.DRIVES)),
                taken.bindings(self.selects),
                self.sdc_paths(inactive),
                taken.expressions(self.expressions),
                reads=lambda: _net_reads(conn),
                bits=self.clock_bits(taken),
                resets=[
                    (src, dst) for src, dst, _c in _process_edges(conn, EdgeKind.RESETS, whole=True)
                ],
                apart=[*apart, *taken.apart],
                looks=self.looks,
            )
            view.join(taken.joined)
            view.has = taken.has
        return self._clock_views[key]

    def clock_bits(self, taken: Compile) -> ClockBits | None:
        """SQL twin of :func:`hdl_kgraph.graph.clocks.graph_clock_bits` (#661)."""
        if taken not in self._clock_bits:
            conn = self._conn
            self._clock_bits[taken] = clock_bits(
                self.bit_facts,
                _edge_pairs(conn, EdgeKind.CLOCKED_BY),
                [(f, a) for _i, f, a, _c in taken.bindings(self.bindings)],
                [
                    *((f, a) for _i, f, a, _c, _o in self.selects),
                    *((e.formal, net) for e in self.expressions for net, _c in e.nets),
                ],
                lambda: [net for _p, net, _c in _process_edges(conn, EdgeKind.DRIVES)],
                lambda row: taken.has(row.inst, row.formal, row.net, row.expr),
                taken.runs,
            )
        return self._clock_bits[taken]


class _SqlBitFacts:
    """SQL twin of :class:`hdl_kgraph.graph.clocks.GraphBitFacts` (#661)."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self.design = _SqlDesign(conn)
        self._ports: list[PortRow] | None = None

    def pinned(self) -> dict[str, dict[str, Any]]:
        return {
            node: json.loads(attrs)
            for node, attrs in self._conn.execute(
                "SELECT id, attrs FROM nodes WHERE json_extract(attrs, '$.parts.c') IS NOT NULL"
            )
        }

    def assigns(self) -> dict[str, tuple[dict[str, Any], Refs]]:
        found: dict[str, tuple[dict[str, Any], Refs]] = {}
        for key in COPY_ATTRS:
            procs, refs = _fact_processes(self._conn, key)
            found.update({p: (attrs, refs.get(p, [])) for p, attrs in procs.items()})
        return found

    def ports(self) -> list[PortRow]:
        if self._ports is None:
            self._ports = self._read_ports()
        return self._ports

    def _read_ports(self) -> list[PortRow]:
        rows = self._conn.execute(
            """
            SELECT e.src, p.id, e.dst, n.name, e.confidence, e.kind,
                   json_extract(e.attrs,'$.expr_text')
            FROM edges e
            JOIN nodes n ON n.id=e.dst
            JOIN edges i ON i.src=e.src AND i.kind=?
            JOIN edges d ON d.src=i.dst AND d.kind=?
            JOIN nodes p ON p.id=d.dst AND p.kind=?
                        AND p.name=json_extract(e.attrs,'$.via_port')
            WHERE e.kind IN (?, ?) AND json_extract(e.attrs,'$.derived')='connects'
            """,
            (
                EdgeKind.INSTANTIATES.value,
                EdgeKind.DECLARES.value,
                NodeKind.PORT.value,
                EdgeKind.READS.value,
                EdgeKind.DRIVES.value,
            ),
        )
        return [
            PortRow(i, f, net, name, conf, kind == EdgeKind.DRIVES.value, str(text or "").strip())
            for i, f, net, name, conf, kind, text in rows
        ]

    def attrs(self, nodes: Iterable[str]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for chunk in _chunks(set(nodes)):
            marks = ", ".join("?" for _ in chunk)
            for node, attrs in self._conn.execute(
                f"SELECT id, attrs FROM nodes WHERE id IN ({marks})", chunk
            ):
                out[node] = json.loads(attrs)
        return out

    def names(self, nodes: Iterable[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for chunk in _chunks(set(nodes)):
            marks = ", ".join("?" for _ in chunk)
            out.update(
                self._conn.execute(f"SELECT id, name FROM nodes WHERE id IN ({marks})", chunk)
            )
        return out


# --------------------------------------------------------------------------- #
# cdc_suspects (the combinational-bridge logic, mirroring clocks.cdc_suspects)
# --------------------------------------------------------------------------- #
#: Of a CONSTRAINS edge ``e``: not a generated clock's ``-source`` object
#: (:func:`hdl_kgraph.graph.clocks.is_own_object`, #413).
_OWN_OBJECT = f"COALESCE(json_extract(e.attrs, '$.role'), '') != '{clocks.MASTER_SOURCE_ROLE}'"


def _sdc_clock_roots(
    conn: sqlite3.Connection, objects: clocks.SdcObjects, inactive: clocks.SdcInactive
) -> tuple[dict[str, set[str]], dict[str, str]]:
    """``(clock_id -> net alias-roots, clock_id -> name)`` from CLOCK CONSTRAINS edges
    (M10), mirroring :func:`hdl_kgraph.graph.clocks._clock_net_roots`; the
    facts in *inactive* are not read."""
    skip = inactive.nodes
    id_roots: dict[str, set[str]] = defaultdict(set)
    id_name: dict[str, str] = {}
    for ref, cid, name, dst, dkind, query, pattern, via, selects in conn.execute(
        "SELECT e.rowid, e.src, sn.name, e.dst, dn.kind, json_extract(e.attrs, '$.query'), "
        "json_extract(e.attrs, '$.pattern'), json_extract(e.attrs, '$.via'), "
        "json_extract(e.attrs, '$.selects') FROM edges e "
        "JOIN nodes sn ON sn.id = e.src JOIN nodes dn ON dn.id = e.dst "
        f"WHERE e.kind = ? AND sn.kind = ? AND {_OWN_OBJECT}",
        (EdgeKind.CONSTRAINS.value, NodeKind.CLOCK.value),
    ):
        if dkind in (NodeKind.PORT.value, NodeKind.SIGNAL.value) and cid not in skip:
            for reg_via in inactive.vias(ref, _register_via(query, via, selects)):  # #387
                id_roots[cid] |= objects.roots(
                    dst, str(query or ""), str(pattern or ""), reg_via, strict=True
                )
            id_name[cid] = name
    bb = _sql_black_box_objects(conn, _sql_black_box_nets(conn, inactive), skip)
    if bb:
        clock_names = dict(
            conn.execute("SELECT id, name FROM nodes WHERE kind = ?", (NodeKind.CLOCK.value,))
        )
        for cid, pattern, box in bb:
            id_roots[cid] |= objects.roots(box.net, box.query, pattern, box.via, strict=True)
            id_name[cid] = clock_names[cid]
    return id_roots, id_name


def _sql_port_bindings(
    conn: sqlite3.Connection,
) -> Callable[[Iterable[str]], list[clocks.PortBinding]]:
    """The *bindings* of :func:`hdl_kgraph.graph.clocks.mixed_port_objects`
    (#294) from SQLite, mirroring
    :func:`hdl_kgraph.graph.clocks.graph_port_bindings`."""

    def bindings(ports: Iterable[str]) -> list[clocks.PortBinding]:
        out: list[clocks.PortBinding] = []
        for chunk in _chunks(set(ports)):
            placeholders = ", ".join("?" for _ in chunk)
            for src, dst, attrs_json in conn.execute(
                f"SELECT src, dst, attrs FROM edges WHERE kind = ? AND dst IN ({placeholders})",
                (EdgeKind.CONNECTS.value, *chunk),
            ):
                attrs = json.loads(attrs_json) if attrs_json else {}
                out.append((str(src), str(dst), clocks.binding_expr(attrs)))
        return sorted(out)

    return bindings


def _declared_safe_crossings(
    conn: sqlite3.Connection,
    view: clocks.AliasView,
    names: _Names,
    inactive: clocks.SdcInactive = clocks.NO_INACTIVE,
    drop: Container[tuple[str, str, str]] = (),
    sources: clocks.GeneratedSources | None = None,
    uncovered: set[str] | None = None,
    top: Container[tuple[str, str, str]] = (),
    *,
    shapes: Callable[[], Shapes],
) -> clocks.DeclaredSafe:
    """SDC-declared safe crossings from SQLite (M10), mirroring
    :func:`hdl_kgraph.graph.clocks._declared_safe_crossings`: ``(async clock-root
    pairs, directional false-path clock pairs, false-path net roots, the
    object false paths)``; one spanning several options is read jointly
    (:class:`hdl_kgraph.graph.clocks.FalsePaths`, #314). Clock
    groups suppress both directions; a clock-to-clock ``set_false_path`` is
    directional (``-from A -to B`` declares only A→B safe); a ``-setup`` /
    ``-hold`` (or ``-rise`` / ``-fall``) only one (#280) and one-edge
    objects (#297) count only when false paths on the same objects cover
    both checks, transitions and edges (#305). The SDC facts whose
    guard fails (*inactive*, #283) are not read, nor the ``get_ports``
    matches in *drop* (#294), nor the misdirected ones of a joint option,
    nor a lone ``-from`` or ``-through`` output port in *top*
    (:func:`hdl_kgraph.graph.clocks.port_direction_state`, #342, #347, #348). A
    ``get_clocks -include_generated_clocks`` object also names the clocks
    generated from its clocks (#311).
    *uncovered*, when given, collects the half false paths no other
    completes (#307)."""
    black_box = _sql_black_box_nets(conn, inactive)
    objects = clocks.SdcObjects(view, lambda: _SqlHierarchy(conn, inactive), names.name, black_box)
    skip = inactive.nodes
    id_roots, id_name = _sdc_clock_roots(conn, objects, inactive)
    generated = _sql_generated(conn, objects, id_roots, inactive, sources)
    name_roots: dict[str, set[str]] = defaultdict(set)
    for cid, roots in id_roots.items():
        name_roots[id_name[cid]] |= roots
    all_clock_roots: set[str] = set().union(*id_roots.values()) if id_roots else set()

    async_pairs: set[frozenset[str]] = set()
    paths = clocks.FalsePaths(all_clock_roots, name_roots)
    # The black-box pin objects of each false path (#282), read with its others.
    box_objects: dict[str, list[tuple[str, clocks.BlackBoxNet]]] = defaultdict(list)
    for tc_id, pattern, box in _sql_black_box_constraint_objects(conn, black_box, skip):
        box_objects[tc_id].append((pattern, box))
    for tc_id, attrs_json in conn.execute(
        "SELECT id, attrs FROM nodes WHERE kind = ?", (NodeKind.TIMING_CONSTRAINT.value,)
    ).fetchall():
        if tc_id in skip:
            continue
        attrs = json.loads(attrs_json) if attrs_json else {}
        set_type = attrs.get("set_type")
        if set_type == "clock_groups" and (attrs.get("asynchronous") or attrs.get("exclusive")):
            declared = clocks.active_groups(tc_id, attrs, inactive)
            if declared is None:
                continue  # every group guarded off (#283)
            groups = [
                set().union(*(name_roots.get(name, set()) for name in grp)) if grp else set()
                for grp in declared
            ]
            for grp_roots, generated_names in zip(
                groups, clocks.group_generated(attrs, tc_id, inactive), strict=True
            ):
                grp_roots |= generated.roots_named(generated_names)  # #311
            if not groups:
                # Bare ``-asynchronous`` (no -group): all clocks mutually async.
                groups = [{root} for root in sorted(all_clock_roots)]
            for i in range(len(groups)):
                for j in range(i + 1, len(groups)):
                    async_pairs.update(frozenset((a, b)) for a in groups[i] for b in groups[j])
        elif set_type == "false_path":
            found: list[tuple[clocks.FalsePathObject, bool]] = []
            flagged = clocks.false_path_generated(attrs)
            registers: set[tuple[str, str]] = set()
            ports: set[tuple[str, str]] = set()
            wrong: set[tuple[str, str]] = set()
            applied_wrong: dict[tuple[str, str], set[str]] = defaultdict(set)
            joint = len(clocks.false_path_options(attrs)) > 1
            lost: dict[tuple[str, str], set[str]] = defaultdict(set)
            cells: dict[tuple[str, str], set[clocks.CellObject]] = defaultdict(set)
            elements: set[tuple[str, str]] = set()
            pins: dict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)
            pin_paths: list[tuple[str, str, clocks.PinPath]] = []
            bits = ObjectBits(shapes)  # #692
            edges = conn.execute(
                "SELECT json_extract(e.attrs, '$.query'), json_extract(e.attrs, '$.via'), "
                "json_extract(e.attrs, '$.selects'), e.rowid, e.dst, dn.kind, "
                "json_extract(e.attrs, '$.role'), json_extract(e.attrs, '$.pattern'), "
                "json_extract(e.attrs, '$.element'), json_extract(dn.attrs, '$.direction') "
                "FROM edges e JOIN nodes dn ON dn.id = e.dst WHERE e.kind = ? AND e.src = ?",
                (EdgeKind.CONSTRAINS.value, tc_id),
            )
            read = (
                (edge, chain)
                for edge in edges
                for chain in inactive.vias(edge[3], _register_via(*edge[:3]))
            )
            for edge, reg_via in read:
                query, via, selects, _ref, dst, dkind, role, pattern, element, direction = edge
                obj = (str(role), str(pattern or ""))
                if dkind == NodeKind.INSTANCE.value:
                    cells[obj].add(_cell_object(str(dst), via, element, selects))  # #329, #343
                elif dkind == NodeKind.CLOCK.value:
                    clock_set = frozenset(id_roots.get(dst, ()))
                    if obj in flagged:
                        clock_set |= generated.roots_from([dst])  # #311
                    found.append(((*obj, clock_set, True), False))
                elif dkind in (NodeKind.PORT.value, NodeKind.SIGNAL.value):
                    if query == "ports" and (tc_id, obj[1], dst) in drop:
                        continue  # a sub-module match left out (#294)
                    state = (
                        clocks.port_direction_state(
                            obj[0], direction, joint, top, (tc_id, obj[1], dst)
                        )
                        if query == "ports"
                        else clocks.PORT_KEPT
                    )
                    obj_roots = frozenset(objects.roots(dst, str(query or ""), obj[1], reg_via))
                    obj_roots = bits.take(obj, str(dst), str(query or ""), obj_roots)
                    if state in (
                        clocks.PORT_KEPT,
                        clocks.PORT_WARNED,
                    ) and objects.merged(obj_roots):
                        elements.add(obj)  # #516, #583
                        if objects.past_limit(obj_roots):
                            paths.past_limit.add(tc_id)
                    if state == clocks.PORT_WARNED:
                        unit = clocks.sub_top_of(top, (tc_id, obj[1], dst))
                        if unit is not None:
                            applied_wrong[obj].add(unit)  # #365
                    elif state != clocks.PORT_KEPT:
                        wrong.add(obj)  # #342, #347
                        if state == clocks.PORT_DROPPED:
                            lost[obj] |= obj_roots
                            continue
                        # This match names no net, but a net of the same
                        # name in the option still does (#348).
                        obj_roots = frozenset()
                    pin = clocks.hier_pin(
                        obj[0], str(query or ""), obj[1], NodeKind(dkind), direction
                    )
                    if pin and obj_roots:
                        pins[obj].add((pin, str(dst)))  # #391
                        found_paths = objects.pin_paths(
                            str(dst), str(query or ""), obj[1], reg_via, pin
                        )
                        pin_paths.extend((*obj, p) for p in found_paths)  # #429
                        obj_roots = frozenset()  # the pin, not its net (#515)
                    found.append(((*obj, obj_roots, False), query == "ports"))
                    if query in clocks.REGISTER_QUERIES:
                        registers.add(obj)  # #316
                    elif query == "ports":
                        ports.add(obj)  # #324
                    if element and not objects.element_exact(dst, reg_via):
                        elements.add(obj)  # #350, #349, #387
            for box_pattern, box in box_objects.get(tc_id, ()):
                box_roots = frozenset(objects.roots(box.net, box.query, box_pattern, box.via))
                boxed = clocks.black_box_false_path_objects(attrs, box_pattern, box_roots)
                for role, *_rest in boxed:
                    bits.take((role, box_pattern), box.net, box.query, box_roots)
                found.extend((obj, False) for obj in boxed)
                if clocks.undecided_box(objects, box) or objects.merged(box_roots):
                    elements.update((role, box_pattern) for role, *_rest in boxed)  # #416
                    if boxed and objects.past_limit(box_roots):
                        paths.past_limit.add(tc_id)
            paths.add(
                tc_id,
                attrs,
                clocks.drop_port_nets(found, lost),
                registers,
                ports,
                clocks.instance_objects(objects, cells),
                wrong,
                elements,
                applied_wrong,
                pins,
                pin_paths,
                bits,
            )
    return clocks.DeclaredSafe(async_pairs, *paths.covered(uncovered), paths)


def _includes_generated(
    conn: sqlite3.Connection, inactive: clocks.SdcInactive = clocks.NO_INACTIVE
) -> bool:
    """Whether a constraint that is read names ``-include_generated_clocks``
    (#311, #325), mirroring :func:`hdl_kgraph.graph.clocks.graph_includes_generated`."""
    return any(
        clocks.includes_generated(str(tc_id), json.loads(attrs_json), inactive)
        for tc_id, attrs_json in conn.execute(
            "SELECT id, attrs FROM nodes WHERE kind = ? "
            "AND json_extract(attrs, '$.include_generated_clocks') IS NOT NULL",
            (NodeKind.TIMING_CONSTRAINT.value,),
        )
    )


def _sql_clock_rows(
    conn: sqlite3.Connection, skip: Container[str] = ()
) -> list[tuple[str, str, dict[str, Any], str, int]]:
    """``(id, name, attrs, file, line)`` of each active CLOCK node (#311)."""
    return [
        (str(cid), str(name), json.loads(attrs_json) if attrs_json else {}, str(file or ""), line)
        for cid, name, attrs_json, file, line in conn.execute(
            "SELECT id, name, attrs, file, line_start FROM nodes WHERE kind = ?",
            (NodeKind.CLOCK.value,),
        ).fetchall()
        if cid not in skip
    ]


def _sql_clock_group_misses(
    conn: sqlite3.Connection, inactive: clocks.SdcInactive
) -> list[clocks.GroupMiss]:
    """SQL twin of :func:`hdl_kgraph.graph.clocks.graph_clock_group_misses` (#531)."""
    skip = inactive.nodes
    groups = [
        (str(tc_id), json.loads(attrs), str(file or ""), int(line))
        for tc_id, attrs, file, line in conn.execute(
            "SELECT id, attrs, file, line_start FROM nodes WHERE kind = ? "
            "AND json_extract(attrs, '$.set_type') = 'clock_groups'",
            (NodeKind.TIMING_CONSTRAINT.value,),
        )
        if tc_id not in skip
    ]
    if not groups:
        return []
    edges = [
        (str(src), str(pattern or ""), str(name))
        for src, pattern, dst, name in conn.execute(
            "SELECT e.src, json_extract(e.attrs, '$.pattern'), e.dst, dn.name "
            "FROM edges e JOIN nodes dn ON dn.id = e.dst WHERE e.kind = ? AND dn.kind = ? "
            "AND json_extract(e.attrs, '$.role') = 'group'",
            (EdgeKind.CONSTRAINS.value, NodeKind.CLOCK.value),
        )
        if dst not in skip
    ]
    names = {name for _id, name, _a, _f, _l in _sql_clock_rows(conn, skip)}
    return clocks.clock_group_misses(groups, names, edges, inactive)


def _sql_generated_objects(
    conn: sqlite3.Connection,
    black_box: clocks.BlackBoxNets | None = None,
    inactive: clocks.SdcInactive = clocks.NO_INACTIVE,
) -> clocks.GeneratedObjects:
    """The objects of the active generated clocks (#413), mirroring
    :func:`hdl_kgraph.graph.clocks.graph_generated_objects`; the facts in
    *inactive* are not read."""
    skip = inactive.nodes
    rows = [
        (cid, attrs)
        for cid, _n, attrs, _f, _l in _sql_clock_rows(conn, skip)
        if attrs.get("generated")
    ]
    if not rows:
        return clocks.GeneratedObjects()
    ids = {cid for cid, _attrs in rows}
    nets = (NodeKind.PORT.value, NodeKind.SIGNAL.value)
    edges = [
        (
            str(src),
            str(role or ""),
            clocks.ClockObject(
                str(dst),
                str(query or ""),
                str(pattern or ""),
                reg_via,
            ),
            kind in nets,
        )
        for ref, src, dst, kind, role, query, pattern, via, selects in conn.execute(
            "SELECT e.rowid, e.src, e.dst, dn.kind, json_extract(e.attrs, '$.role'), "
            "json_extract(e.attrs, '$.query'), json_extract(e.attrs, '$.pattern'), "
            "json_extract(e.attrs, '$.via'), json_extract(e.attrs, '$.selects') "
            "FROM edges e JOIN nodes sn ON sn.id = e.src JOIN nodes dn ON dn.id = e.dst "
            "WHERE e.kind = ? AND sn.kind = ?",
            (EdgeKind.CONSTRAINS.value, NodeKind.CLOCK.value),
        )
        if src in ids
        for reg_via in inactive.vias(ref, _register_via(query, via, selects))
    ]
    return clocks.generated_objects(rows, edges, black_box or _sql_black_box_nets(conn, inactive))


def _sql_generated_sources(
    conn: sqlite3.Connection,
    inactive: clocks.SdcInactive = clocks.NO_INACTIVE,
    tops: Iterable[str] = (),
) -> clocks.GeneratedSources:
    """The generated clocks' source nets (#311), mirroring
    :func:`hdl_kgraph.graph.clocks.graph_generated_sources`."""
    if not _includes_generated(conn, inactive):
        return {}
    return clocks.generated_source_nets(
        _sql_generated_objects(conn, inactive=inactive),
        lambda: _SqlHierarchy(conn),
        _Names(conn).name,
        tops,
    )


def _sql_generated(
    conn: sqlite3.Connection,
    objects: clocks.SdcObjects,
    id_roots: Mapping[str, set[str]],
    inactive: clocks.SdcInactive = clocks.NO_INACTIVE,
    sources: clocks.GeneratedSources | None = None,
) -> clocks.GeneratedClocks:
    """The generated-clock chains (#311), mirroring
    :func:`hdl_kgraph.graph.clocks._graph_generated`."""
    if not _includes_generated(conn, inactive):
        return clocks.NO_GENERATED
    if sources is None:
        sources = _sql_generated_sources(conn, inactive)
    return clocks.generated_clocks(
        [(cid, name, attrs) for cid, name, attrs, _f, _l in _sql_clock_rows(conn, inactive.nodes)],
        id_roots,
        clocks.generated_source_roots(sources, objects),
    )


def _sql_generated_misses(
    conn: sqlite3.Connection,
    view: clocks.AliasView,
    names: _Names,
    inactive: clocks.SdcInactive,
    sources: clocks.GeneratedSources,
) -> list[clocks.GeneratedMiss]:
    """The generated clocks whose master is not known (#311), mirroring
    :func:`hdl_kgraph.graph.clocks.graph_generated_misses`."""
    if not _includes_generated(conn, inactive):
        return []
    objects = clocks.SdcObjects(
        view, lambda: _SqlHierarchy(conn, inactive), names.name, _sql_black_box_nets(conn, inactive)
    )
    id_roots, _id_name = _sdc_clock_roots(conn, objects, inactive)
    gen = _sql_generated(conn, objects, id_roots, inactive, sources)
    rows = _sql_clock_rows(conn)
    decl = {cid: (name, file, int(line)) for cid, name, _a, file, line in rows}
    attrs = {cid: a for cid, _n, a, _f, _l in rows}
    return clocks.generated_misses(
        gen,
        decl.__getitem__,
        lambda cid: clocks.unplaced_sources(attrs[cid], sources.get(cid, ()), objects),
    )


#: SQL twin of :func:`hdl_kgraph.ids.is_named`.
_NAMED = (
    "COALESCE(json_extract(attrs, '$.unresolved'), 0) = 0 "
    "AND json_extract(attrs, '$.refers_to') IS NULL AND json_extract(attrs, '$.shared') IS NULL"
)
#: A node that no generate block declares (#476).
_OUTSIDE_BLOCKS = "COALESCE(json_array_length(attrs, '$.generate'), 0) = 0"


def _sql_named(conn: sqlite3.Connection) -> Callable[[str, str], list[str]]:
    """The *named* lookup of :func:`hdl_kgraph.graph.clocks.sdc_inactive`
    (#283, #295), mirroring :func:`hdl_kgraph.graph.clocks.graph_named`."""
    parsed = f"{_NAMED} AND COALESCE(json_extract(attrs, '$.source'), '') != 'elaborated'"

    def named(query: str, name: str) -> list[str]:
        if query == "ports":
            sql = f"SELECT id FROM nodes WHERE kind = ? AND name = ? AND {parsed}"
            args: tuple[str, ...] = (NodeKind.PORT.value, name)
        elif query == "nets":
            sql = (
                f"SELECT id FROM nodes WHERE kind IN (?, ?) AND name = ? AND {parsed} "
                f"AND {_OUTSIDE_BLOCKS}"
            )
            args = (NodeKind.PORT.value, NodeKind.SIGNAL.value, name)
        elif query == "black_box":
            cell, _sep, port = name.partition("/")
            sql = (
                "SELECT e.src FROM edges e JOIN nodes sn ON sn.id = e.src "
                "JOIN nodes dn ON dn.id = e.dst WHERE e.kind = ? AND sn.kind = ? "
                "AND dn.kind = ? AND COALESCE(json_extract(dn.attrs, '$.unresolved'), 0) "
                "AND sn.name = ? AND dn.name = ?"
            )
            args = (
                EdgeKind.CONNECTS.value,
                NodeKind.INSTANCE.value,
                NodeKind.PORT.value,
                cell,
                port,
            )
        else:
            sql = "SELECT id FROM nodes WHERE kind = ? AND name = ?"
            args = (NodeKind.INSTANCE.value, name)
        found = {str(n) for (n,) in conn.execute(sql, args)}
        if query != "black_box" and vhdl_name(name) != name:  # a VHDL node in any case (#423)
            low = (*args[:-1], vhdl_name(name), Language.VHDL.value)
            found.update(str(n) for (n,) in conn.execute(f"{sql} AND language = ?", low))
        return sorted(found)

    return named


def _sql_sdc_inactive(conn: sqlite3.Connection, tops: Iterable[str] = ()) -> clocks.SdcInactive:
    """SQL twin of :func:`hdl_kgraph.graph.clocks.graph_sdc_inactive` (#283,
    #521)."""
    tops = list(tops)
    inactive = _sql_guarded_off(conn, tops)
    low = clocks.low_objects(
        [
            (clocks.object_key(src, edge), dst, clocks.object_start(edge), ref)
            for ref, src, dst, edge in [*_cell_edges(conn), *_net_edges(conn)]
            if src not in inactive.nodes
        ]
        + clocks.low_boxes(_box_objects(conn, inactive.nodes), _sql_black_box_nets(conn)),
        lambda: _SqlHierarchy(conn),
        _Names(conn).name,
        tops,
    )
    return low.added_to(inactive)


def _box_objects(
    conn: sqlite3.Connection, skip: Container[str]
) -> list[tuple[str, dict[str, Any]]]:
    """``(id, attrs)`` of the SDC nodes
    :func:`hdl_kgraph.graph.clocks.names_design_objects` takes, less *skip*."""
    return [
        (str(src), attrs)
        for src, kind, attrs_json in conn.execute(
            "SELECT id, kind, attrs FROM nodes WHERE kind IN (?, ?)",
            (NodeKind.CLOCK.value, NodeKind.TIMING_CONSTRAINT.value),
        )
        if src not in skip
        and clocks.names_design_objects(NodeKind(kind), attrs := json.loads(attrs_json or "{}"))
    ]


def _net_edges(conn: sqlite3.Connection) -> list[tuple[int, str, str, dict[str, Any]]]:
    """``(row id, SDC node id, net id, attrs)`` of the CONSTRAINS edges to nets
    of the SDC nodes :func:`hdl_kgraph.graph.clocks.names_design_objects` takes."""
    return [
        (ref, str(src), str(dst), json.loads(attrs))
        for ref, src, kind, src_attrs, dst, attrs in conn.execute(
            "SELECT e.rowid, e.src, sn.kind, sn.attrs, e.dst, e.attrs "
            "FROM edges e JOIN nodes sn ON sn.id = e.src JOIN nodes dn ON dn.id = e.dst "
            "WHERE e.kind = ? AND dn.kind IN (?, ?) AND sn.kind IN (?, ?)",
            (
                EdgeKind.CONSTRAINS.value,
                NodeKind.PORT.value,
                NodeKind.SIGNAL.value,
                NodeKind.CLOCK.value,
                NodeKind.TIMING_CONSTRAINT.value,
            ),
        )
        if clocks.names_design_objects(NodeKind(kind), json.loads(src_attrs or "{}"))
    ]


def _cell_edges(conn: sqlite3.Connection) -> list[tuple[int, str, str, dict[str, Any]]]:
    """``(row id, constraint id, INSTANCE id, attrs)`` of the CONSTRAINS edges of
    the false paths' instance objects (#329)."""
    return [
        (ref, str(src), str(dst), json.loads(attrs))
        for ref, src, dst, attrs in conn.execute(
            "SELECT e.rowid, e.src, e.dst, e.attrs "
            "FROM edges e JOIN nodes sn ON sn.id = e.src JOIN nodes dn ON dn.id = e.dst "
            "WHERE e.kind = ? AND dn.kind = ? AND sn.kind = ? "
            "AND json_extract(sn.attrs, '$.set_type') = 'false_path'",
            (EdgeKind.CONSTRAINS.value, NodeKind.INSTANCE.value, NodeKind.TIMING_CONSTRAINT.value),
        )
    ]


def _sql_guarded_off(conn: sqlite3.Connection, tops: Iterable[str]) -> clocks.SdcInactive:
    """The SDC facts whose guard fails (#283)."""
    guarded = [
        (str(node), json.loads(attrs_json), str(file or ""))
        for node, attrs_json, file in conn.execute(
            "SELECT id, attrs, file FROM nodes WHERE kind IN (?, ?) "
            "AND (json_extract(attrs, '$.guard') IS NOT NULL "
            "OR json_extract(attrs, '$.group_guards') IS NOT NULL)",
            (NodeKind.CLOCK.value, NodeKind.TIMING_CONSTRAINT.value),
        )
    ]
    if not guarded:
        return clocks.NO_INACTIVE
    names = _Names(conn)
    return clocks.sdc_inactive(
        guarded,
        _sql_named(conn),
        lambda: _SqlHierarchy(conn),
        names.name,
        tops,
        lambda: _sql_block_nets(conn, names.name, tops),
    )


def _constraint_attrs(conn: sqlite3.Connection, tc_id: str) -> dict[str, Any]:
    """The attrs of the TIMING_CONSTRAINT *tc_id*."""
    row = conn.execute("SELECT attrs FROM nodes WHERE id = ?", (tc_id,)).fetchone()
    return json.loads(row[0]) if row and row[0] else {}


def _sql_black_box_constraint_objects(
    conn: sqlite3.Connection,
    black_box: clocks.BlackBoxNets | None = None,
    skip: Container[str] = (),
) -> list[tuple[str, str, clocks.BlackBoxNet]]:
    """The ``set_case_analysis`` / ``set_false_path`` objects on black-box
    pins (#282), mirroring
    :func:`hdl_kgraph.graph.clocks.graph_black_box_constraint_objects`."""
    items: list[tuple[str, dict[str, Any]]] = []
    for tc_id, attrs_json in conn.execute(
        "SELECT id, attrs FROM nodes WHERE kind = ? "
        "AND json_extract(attrs, '$.set_type') IN ('case_analysis', 'false_path')",
        (NodeKind.TIMING_CONSTRAINT.value,),
    ):
        attrs = json.loads(attrs_json) if attrs_json else {}
        if clocks.has_black_box_candidate(attrs) and tc_id not in skip:
            items.append((str(tc_id), attrs))
    if not items:
        return []
    return clocks.black_box_constraint_objects(items, black_box or _sql_black_box_nets(conn))


def _case_analysis_refs(
    conn: sqlite3.Connection,
    black_box: clocks.BlackBoxNets | None = None,
    inactive: clocks.SdcInactive = clocks.NO_INACTIVE,
) -> list[clocks.CaseRef]:
    """The net-tying ``set_case_analysis`` objects (#222), a black-box
    cell's pin naming the net bound to it (#282), mirroring
    :func:`hdl_kgraph.graph.clocks.graph_case_analysis_refs`."""
    skip = inactive.nodes
    refs: list[clocks.CaseRef] = []
    for tc_id, attrs_json in conn.execute(
        "SELECT id, attrs FROM nodes WHERE kind = ? "
        "AND json_extract(attrs, '$.set_type') = 'case_analysis'",
        (NodeKind.TIMING_CONSTRAINT.value,),
    ).fetchall():
        attrs = json.loads(attrs_json) if attrs_json else {}
        if not clocks.ties_net(attrs) or tc_id in skip:
            continue
        value = attrs.get("value", "")
        for ref, dst, query, pattern, via, selects, every in conn.execute(
            "SELECT e.rowid, e.dst, "
            "json_extract(e.attrs, '$.query'), json_extract(e.attrs, '$.pattern'), "
            "json_extract(e.attrs, '$.via'), json_extract(e.attrs, '$.selects'), "
            "json_extract(e.attrs, '$.hierarchical') "
            "FROM edges e JOIN nodes dn ON dn.id = e.dst "
            "WHERE e.kind = ? AND e.src = ? AND dn.kind IN (?, ?)",
            (EdgeKind.CONSTRAINS.value, tc_id, NodeKind.PORT.value, NodeKind.SIGNAL.value),
        ):
            refs += [
                (
                    tc_id,
                    str(query or ""),
                    str(pattern or ""),
                    dst,
                    clocks.case_value(value),
                    reg_via,  # #387
                    bool(every),  # #582
                )
                for reg_via in inactive.vias(ref, _register_via(query, via, selects))
            ]
    return refs + clocks.black_box_case_refs(
        _sql_black_box_constraint_objects(conn, black_box, skip),
        lambda n: _constraint_attrs(conn, n),
    )


def _case_decls(conn: sqlite3.Connection, skip: Container[str] = ()) -> list[clocks.CaseDecl]:
    """The objects net-tying ``set_case_analysis`` constraints name (#254),
    mirroring :func:`hdl_kgraph.graph.clocks.graph_case_decls`."""
    return clocks.case_decls(
        (tc_id, json.loads(attrs_json) if attrs_json else {}, file, line)
        for tc_id, attrs_json, file, line in conn.execute(
            "SELECT id, attrs, file, line_start FROM nodes WHERE kind = ? "
            "AND json_extract(attrs, '$.set_type') = 'case_analysis'",
            (NodeKind.TIMING_CONSTRAINT.value,),
        ).fetchall()
        if tc_id not in skip
    )


def _clock_object_refs(
    conn: sqlite3.Connection, inactive: clocks.SdcInactive
) -> list[clocks.ClockObjectRef]:
    """The PORT/SIGNAL objects of SDC clocks (#388), mirroring
    :func:`hdl_kgraph.graph.clocks.graph_clock_object_refs`; the facts in
    *inactive* are not read."""
    return sorted(
        (str(name), dst, str(query or ""), str(pattern or ""), reg_via)
        for ref, cid, name, dst, query, pattern, via, selects in conn.execute(
            "SELECT e.rowid, e.src, sn.name, e.dst, json_extract(e.attrs, '$.query'), "
            "json_extract(e.attrs, '$.pattern'), json_extract(e.attrs, '$.via'), "
            "json_extract(e.attrs, '$.selects') FROM edges e "
            "JOIN nodes sn ON sn.id = e.src JOIN nodes dn ON dn.id = e.dst "
            f"WHERE e.kind = ? AND sn.kind = ? AND dn.kind IN (?, ?) AND {_OWN_OBJECT}",
            (
                EdgeKind.CONSTRAINS.value,
                NodeKind.CLOCK.value,
                NodeKind.PORT.value,
                NodeKind.SIGNAL.value,
            ),
        )
        if cid not in inactive.nodes
        for reg_via in inactive.vias(ref, _register_via(query, via, selects))
    )


def _hierarchical_clock_objects(
    conn: sqlite3.Connection, skip: Container[str]
) -> set[tuple[str, str]]:
    """SQL twin of
    :func:`hdl_kgraph.graph.clocks.graph_hierarchical_clock_objects` (#582)."""
    return {
        (str(name), str(pattern or ""))
        for cid, name, pattern in conn.execute(
            "SELECT e.src, sn.name, json_extract(e.attrs, '$.pattern') "
            "FROM edges e JOIN nodes sn ON sn.id = e.src WHERE e.kind = ? AND sn.kind = ? "
            f"AND json_extract(e.attrs, '$.hierarchical') AND {_OWN_OBJECT}",
            (EdgeKind.CONSTRAINS.value, NodeKind.CLOCK.value),
        )
        if cid not in skip
    }


def _clock_decls(conn: sqlite3.Connection, skip: Container[str] = ()) -> list[clocks.ClockDecl]:
    """The net objects SDC clocks are defined on (#264), mirroring
    :func:`hdl_kgraph.graph.clocks.graph_clock_decls`."""
    return clocks.clock_decls(
        (str(name), json.loads(attrs_json) if attrs_json else {}, str(file or ""), int(line))
        for cid, name, attrs_json, file, line in conn.execute(
            "SELECT id, name, attrs, file, line_start FROM nodes WHERE kind = ? "
            "AND json_extract(attrs, '$.objects') IS NOT NULL",
            (NodeKind.CLOCK.value,),
        ).fetchall()
        if cid not in skip
    )


def _clock_flat_rows(conn: sqlite3.Connection) -> list[tuple[str, dict[str, Any], str, int]]:
    """The SDC clocks with ambiguous flattened objects (#392), as rows for
    :func:`hdl_kgraph.graph.clocks.flat_ambiguous_readings`, mirroring
    :func:`hdl_kgraph.graph.clocks.graph_clock_rows`."""
    return [
        (str(name), json.loads(attrs_json), str(file or ""), int(line))
        for name, attrs_json, file, line in conn.execute(
            "SELECT name, attrs, file, line_start FROM nodes WHERE kind = ? "
            "AND json_extract(attrs, '$.flat_ambiguous') IS NOT NULL",
            (NodeKind.CLOCK.value,),
        ).fetchall()
    ]


def _sql_nets_named(
    conn: sqlite3.Connection, any_case: bool = True
) -> Callable[[str, bool], list[str]]:
    """The ``nets_named`` lookup of :func:`hdl_kgraph.graph.clocks.config_case_refs`,
    mirroring :func:`hdl_kgraph.graph.clocks.graph_nets_named` (#237): an exact
    leaf is one indexed lookup (and, with *any_case*, one for the VHDL nets
    it names in any case, #423); a glob scans the PORT/SIGNAL names."""
    kinds = (NodeKind.PORT.value, NodeKind.SIGNAL.value)
    parsed = (f"{_NAMED} AND COALESCE(json_extract(attrs, '$.source'), '') != 'elaborated'") + (
        f" AND {_OUTSIDE_BLOCKS}" if any_case else ""
    )
    vhdl = Language.VHDL.value

    def nets_named(leaf: str, glob: bool) -> list[str]:
        if not glob:
            exact = [
                n
                for (n,) in conn.execute(
                    f"SELECT id FROM nodes WHERE kind IN (?, ?) AND name = ? AND {parsed}",
                    (*kinds, leaf),
                )
            ]
            low = vhdl_name(leaf)
            if not any_case or low == leaf:
                return exact
            return exact + [
                n
                for (n,) in conn.execute(
                    f"SELECT id FROM nodes WHERE kind IN (?, ?) AND name = ? AND language = ? "
                    f"AND {parsed}",
                    (*kinds, low, vhdl),
                )
                if n not in exact
            ]
        return [
            n
            for n, name, language in conn.execute(
                f"SELECT id, name, language FROM nodes WHERE kind IN (?, ?) AND {parsed}", kinds
            )
            if clocks.sdc_step_matches(name, leaf, any_case and language == vhdl)
        ]

    return nets_named


def _sql_sourceless_pins(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """:func:`hdl_kgraph.graph.clocks.graph_sourceless_pins` from SQLite."""
    return [
        (str(inst), str(text or ""))
        for inst, text in conn.execute(
            "SELECT e.src, json_extract(e.attrs, '$.expr_text') FROM edges e "
            "JOIN nodes dn ON dn.id = e.dst WHERE e.kind = ? "
            "AND COALESCE(json_extract(dn.attrs, '$.unresolved'), 0)",
            (EdgeKind.CONNECTS.value,),
        )
    ]


def _sql_black_box_nets(
    conn: sqlite3.Connection, inactive: clocks.SdcInactive = clocks.NO_INACTIVE
) -> clocks.BlackBoxNets:
    """:class:`hdl_kgraph.graph.clocks.BlackBoxNets` from SQLite (#271), less
    the objects in *inactive*,
    mirroring :func:`hdl_kgraph.graph.clocks.graph_black_box_nets`: the named
    bindings of instances to ports of an unresolved stub module."""

    def pins() -> list[clocks.BlackBoxPin]:
        rows = [
            (str(inst), str(inst_name), str(port), str(expr or ""))
            for inst, inst_name, port, expr in conn.execute(
                "SELECT e.src, sn.name, dn.name, json_extract(e.attrs, '$.expr_text') "
                "FROM edges e JOIN nodes sn ON sn.id = e.src JOIN nodes dn ON dn.id = e.dst "
                "WHERE e.kind = ? AND sn.kind = ? AND dn.kind = ? "
                "AND COALESCE(json_extract(dn.attrs, '$.unresolved'), 0)",
                (EdgeKind.CONNECTS.value, NodeKind.INSTANCE.value, NodeKind.PORT.value),
            )
        ]
        return clocks.black_box_pins(
            rows, _sql_nets_named(conn, any_case=False), _SqlHierarchy(conn)
        )

    return clocks.BlackBoxNets(pins, lambda: sql_cell_paths(conn), inactive)


def _sql_black_box_objects(
    conn: sqlite3.Connection,
    black_box: clocks.BlackBoxNets | None = None,
    skip: Container[str] = (),
) -> list[tuple[str, str, clocks.BlackBoxNet]]:
    """The SDC clock objects on black-box pins (#271), mirroring
    :func:`hdl_kgraph.graph.clocks.graph_black_box_objects`."""
    items: list[tuple[str, dict[str, Any]]] = []
    for cid, attrs_json in conn.execute(
        "SELECT id, attrs FROM nodes WHERE kind = ? "
        "AND json_extract(attrs, '$.objects') IS NOT NULL",
        (NodeKind.CLOCK.value,),
    ):
        attrs = json.loads(attrs_json)
        if any(map(clocks.has_object_path, attrs.get("objects") or ())) and cid not in skip:
            items.append((str(cid), attrs))
    if not items:
        return []
    return clocks.black_box_objects(items, black_box or _sql_black_box_nets(conn))


def _sql_sdc_paths(
    conn: sqlite3.Connection, inactive: clocks.SdcInactive | None = None
) -> clocks.SdcPaths | None:
    """SQL twin of :func:`hdl_kgraph.graph.clocks.graph_sdc_paths` (#279, #296,
    #329)."""
    if inactive is None:
        inactive = _sql_sdc_inactive(conn)
    skip = inactive.nodes
    objects: list[tuple[str, str, str]] = []
    elements: list[clocks.ElementSelect] = []
    chains: list[tuple[str, str, tuple[str, ...]]] = []
    merging: set[tuple[str, bool]] = set()  # #516
    ports: set[tuple[str, bool]] = set()  # #583
    waiving: list[tuple[str, str, str | tuple[str, ...]]] = []  # #584
    names = _Names(conn)
    included = functools.cache(lambda: _includes_generated(conn, inactive))
    for ref, src, kind, src_attrs, dst, role, query, pattern, via, selects, way in conn.execute(
        "SELECT e.rowid, e.src, sn.kind, sn.attrs, e.dst, json_extract(e.attrs, '$.role'), "
        "json_extract(e.attrs, '$.query'), "
        "json_extract(e.attrs, '$.pattern'), json_extract(e.attrs, '$.via'), "
        "json_extract(e.attrs, '$.selects'), json_extract(dn.attrs, '$.direction') "
        "FROM edges e JOIN nodes sn ON sn.id = e.src JOIN nodes dn ON dn.id = e.dst "
        "WHERE e.kind = ? AND dn.kind IN (?, ?) AND (sn.kind = ? OR (sn.kind = ? "
        "AND json_extract(sn.attrs, '$.set_type') IN ('false_path', 'case_analysis')))",
        (
            EdgeKind.CONSTRAINS.value,
            NodeKind.PORT.value,
            NodeKind.SIGNAL.value,
            NodeKind.CLOCK.value,
            NodeKind.TIMING_CONSTRAINT.value,
        ),
    ):
        if src in skip:
            continue
        attrs = json.loads(src_attrs) if src_attrs else {}
        if not clocks.expands_for(NodeKind(kind), attrs, role, included):
            continue
        named_by = {
            "query": query,
            "pattern": pattern,
            "via": _json(via),
            "selects": _json(selects),
        }
        for edge in inactive.attrs(ref, named_by):
            known = len(objects), len(chains)
            reg_via = clocks.register_via(edge)
            elements += clocks.via_elements(edge)  # #349, #387
            path = clocks.register_via_pattern(
                str(pattern or ""), reg_via, names.name, str(query or "")
            )  # #350, #373
            objects.append((str(dst), str(query or ""), path))
            chains += clocks.id_chain(str(dst), str(query or ""), reg_via)
            if clocks.is_false_path(NodeKind(kind), attrs):
                merging |= clocks.merging_net(str(dst), str(query or ""), path, edge)
                if clocks.port_merges(role, attrs, str(query or ""), way):
                    ports.add((str(dst), clocks.idle_port(role, way)))
            if clocks.is_false_path(NodeKind(kind), attrs) or inactive.apart(str(src), pattern):
                waiving += [*objects[known[0] :], *chains[known[1] :]]
    # The instance objects of the false paths (#329), by name path (#343).
    for ref, src, dst, edge in _cell_edges(conn):
        if src in skip or ref in inactive.edges:  # #521
            continue
        elements += clocks.select_elements(clocks.cell_chain(dst, edge), edge)  # #349
        known = len(objects), len(chains)
        obj = clocks.cell_object(dst, edge)
        pattern = str(edge.get("pattern") or "")
        if clocks.object_key(src, edge) in inactive.low_objects:
            chains += clocks.id_chain(clocks.step_id(dst), clocks.INSTANCE_QUERY, (*obj[1], obj[0]))
        else:
            path = clocks.cell_object_path(pattern, obj, names.name)
            objects.append((dst, clocks.INSTANCE_QUERY, path))
            chains += clocks.cell_id_chain(pattern, path, obj)  # #394
        waiving += [*objects[known[0] :], *chains[known[1] :]]
        if edge.get("role") != "to":
            merging |= {(port, False) for port in _output_ports(conn, dst)}
    black_box = _sql_black_box_nets(conn, inactive)
    boxes = _sql_black_box_constraint_objects(conn, black_box, skip)
    merging |= {(box.net, False) for _tc, _pattern, box in boxes}
    clocked = [
        *_sql_black_box_objects(conn, black_box, skip),
        *clocks.black_box_objects(
            [
                (cid, attrs)
                for cid, _n, attrs, _f, _l in _sql_clock_rows(conn, skip)
                if clocks.reads_sources(attrs, included)
            ],
            black_box,
            "sources",
        ),
    ]
    named, parts, ids = clocks.box_sdc_paths([*clocked, *boxes])
    set_types = dict(
        conn.execute(
            "SELECT id, json_extract(attrs, '$.set_type') FROM nodes WHERE kind = ?",
            (NodeKind.TIMING_CONSTRAINT.value,),
        )
        if boxes
        else ()
    )
    waiving += clocks.waiving_boxes(
        [*clocked, *boxes], lambda n: {"set_type": set_types.get(n)}, inactive
    )
    return clocks.sdc_paths(
        [*objects, *named],
        names.name,
        [*elements, *parts],
        [*chains, *ids],
        merging,
        ports,
        waiving,
    )


def _output_ports(conn: sqlite3.Connection, inst: str) -> list[str]:
    """SQL twin of :func:`hdl_kgraph.graph.clocks._graph_output_ports` (#516)."""
    return [
        str(port)
        for (port,) in conn.execute(
            "SELECT p.id FROM edges i JOIN edges d ON d.src = i.dst AND d.kind = ? "
            "JOIN nodes p ON p.id = d.dst AND p.kind = ? WHERE i.kind = ? AND i.src = ? "
            "AND COALESCE(json_extract(p.attrs, '$.direction'), '') != 'input'",
            (
                EdgeKind.DECLARES.value,
                NodeKind.PORT.value,
                EdgeKind.INSTANTIATES.value,
                inst,
            ),
        )
    ]


def _clock_port_refs(conn: sqlite3.Connection, skip: Container[str] = ()) -> list[clocks.PortRef]:
    """The SDC clocks' resolved ``get_ports`` objects (#271), mirroring
    :func:`hdl_kgraph.graph.clocks.graph_clock_port_refs`."""
    return sorted(
        ((str(name), str(pattern or ""), str(file or ""), int(line)), str(port))
        for cid, name, file, line, pattern, port in conn.execute(
            "SELECT e.src, sn.name, sn.file, sn.line_start, json_extract(e.attrs, '$.pattern'), "
            "e.dst "
            "FROM edges e JOIN nodes sn ON sn.id = e.src JOIN nodes dn ON dn.id = e.dst "
            "WHERE e.kind = ? AND sn.kind = ? AND dn.kind = ? "
            f"AND json_extract(e.attrs, '$.query') = 'ports' AND {_OWN_OBJECT}",
            (EdgeKind.CONSTRAINS.value, NodeKind.CLOCK.value, NodeKind.PORT.value),
        )
        if cid not in skip
    )


def _input_delays(
    conn: sqlite3.Connection, inactive: clocks.SdcInactive
) -> list[clocks.InputDelay]:
    """SQL twin of :func:`hdl_kgraph.graph.clocks.graph_input_delays` (#822):
    what *inactive* holds is not read."""
    skip = inactive.nodes
    return sorted(
        (str(src), str(clock), str(dst))
        for src, clock, dst in conn.execute(
            "SELECT e.src, json_extract(sn.attrs, '$.clock'), e.dst FROM edges e "
            "JOIN nodes sn ON sn.id = e.src JOIN nodes dn ON dn.id = e.dst "
            "WHERE e.kind = ? AND sn.kind = ? AND dn.kind = ? "
            "AND json_extract(sn.attrs, '$.set_type') = 'input_delay' "
            "AND json_extract(sn.attrs, '$.clock') IS NOT NULL",
            (EdgeKind.CONSTRAINS.value, NodeKind.TIMING_CONSTRAINT.value, NodeKind.PORT.value),
        )
        if src not in skip and dst not in skip and clock
    )


def _constraint_objects(
    conn: sqlite3.Connection, inactive: clocks.SdcInactive
) -> tuple[list[clocks.ConstraintRow], list[clocks.ConstraintEdge]]:
    """The checked timing constraints (#281) and their CONSTRAINS edges,
    mirroring :func:`hdl_kgraph.graph.clocks.graph_constraint_objects`;
    what *inactive* holds (guard fails, #283; an instance below the top level,
    #521) is not read."""
    skip = inactive.nodes
    rows: list[clocks.ConstraintRow] = []
    for tc_id, attrs_json, file, line in conn.execute(
        "SELECT id, attrs, file, line_start FROM nodes WHERE kind = ? "
        "AND json_extract(attrs, '$.set_type') IN ('case_analysis', 'false_path')",
        (NodeKind.TIMING_CONSTRAINT.value,),
    ).fetchall():
        attrs = json.loads(attrs_json) if attrs_json else {}
        if clocks.constraint_command(attrs) and tc_id not in skip:
            rows.append((str(tc_id), attrs, str(file or ""), int(line)))
    if not rows:
        return [], []
    ids = {r[0] for r in rows}
    edges: list[clocks.ConstraintEdge] = [
        (
            str(src),
            str(query or ""),
            str(pattern or ""),
            str(dst),
            NodeKind(dkind),
            reg_via,
        )
        for ref, src, query, pattern, dst, dkind, via, selects in conn.execute(
            "SELECT e.rowid, e.src, "
            "json_extract(e.attrs, '$.query'), json_extract(e.attrs, '$.pattern'), "
            "e.dst, dn.kind, json_extract(e.attrs, '$.via'), json_extract(e.attrs, '$.selects') "
            "FROM edges e "
            "JOIN nodes sn ON sn.id = e.src "
            "JOIN nodes dn ON dn.id = e.dst WHERE e.kind = ? AND sn.kind = ?",
            (EdgeKind.CONSTRAINS.value, NodeKind.TIMING_CONSTRAINT.value),
        )
        if src in ids and dst not in skip
        for reg_via in inactive.vias(ref, _register_via(query, via, selects))
    ]
    return rows, edges


def _cdc_suspects(
    conn: sqlite3.Connection,
    view: clocks.AliasView,
    views: SharedViews,
    names: _Names,
    tops: Iterable[str],
    static: list[str] | None = None,
    same_clock: clocks.SameClock | None = None,
    async_groups: str = clocks.DEFAULT_ASYNC_GROUPS,
    inactive: clocks.SdcInactive | None = None,
    taken: Compile | None = None,
    apart: Iterable[str] = (),
    reset_reads: str = clocks.DEFAULT_RESET_READS,
    quasi_static: Iterable[str] = (),
    clock_cells: Sequence[clocks.ClockCell] = (),
    implies: Sequence[tuple[str, str]] = (),
) -> tuple[list[dict[str, Any]], clocks.CdcIndex]:
    """CDC suspects through the oracle's own :func:`hdl_kgraph.graph.clocks.cdc_crossings`
    (per-process domains, the combinational bridge to a fixpoint (#213), #180
    contexts),
    shaped and sorted like ``clocks.cdc_suspects``. Each suspect carries
    ``declared_safe`` (SDC-suppressed crossing, M10) and ``declared_async``
    (#276, :func:`hdl_kgraph.graph.clocks.sdc_verdict`)."""
    tops = list(tops)
    # The SDC facts whose guard fails (#283) are not read.
    if inactive is None:
        inactive = _sql_sdc_inactive(conn, tops)
    taken = taken or views.compiles.default
    skip = inactive.nodes

    def sdc_place(node_id: str) -> tuple[str, str, int]:
        name, file, line = conn.execute(
            "SELECT name, file, line_start FROM nodes WHERE id = ?", (node_id,)
        ).fetchone()
        return str(name), str(file or ""), int(line)

    # The generated clocks' source nets, for -include_generated_clocks (#311).
    sources = _sql_generated_sources(conn, inactive, tops)
    constraints, constraint_edges = _constraint_objects(conn, inactive)
    # The top-level get_ports matches, for a lone misdirected one (#347).
    top = clocks.top_ports(
        constraints,
        constraint_edges,
        lambda: _SqlHierarchy(conn),
        names.name,
        tops,
        _sql_port_bindings(conn),
    )
    facts = _SqlSyncFacts(conn)
    black_box = _sql_black_box_nets(conn, inactive)
    in_blocks = functools.cache(lambda: _sql_block_nets(conn, names.name, tops))
    # Input ports an SDC set_input_delay -clock launches in its clock (#822).
    delay_clocked, delay_drives = clocks.input_delay_launchers(
        _input_delays(conn, inactive), _clock_object_refs(conn, inactive), views.directions
    )
    clocked = list(_process_edges(conn, EdgeKind.CLOCKED_BY)) + delay_clocked
    # With `[cdc] reset_reads = "rdc"`, a net read only as the process's own
    # asynchronous reset test is left to the RDC view (#820).
    reset_tests = clocks.reset_test_reads(_reset_uses(conn)) if reset_reads == "rdc" else set()
    reads = [r for r in _process_edges(conn, EdgeKind.READS) if (r[0], r[1]) not in reset_tests]
    drives = list(_process_edges(conn, EdgeKind.DRIVES)) + delay_drives
    resets_whole = list(_process_edges(conn, EdgeKind.RESETS, whole=True))
    case_refs = _case_analysis_refs(conn, black_box, inactive) + (
        clocks.config_case_refs(
            static, _sql_nets_named(conn), black_box=black_box, blocks=in_blocks
        )
        if static
        else []
    )

    bindings = clocks.bit_bindings(taken.bindings(views.bindings), view.bits)
    linked = [
        *taken.bindings(views.selects),
        *clocks.expression_operands(taken.expressions(views.expressions)),
    ]
    # The modules with a tied net on some instances only (#657).
    named: dict[str, set[ties.Naming]] = {}
    bit_facts = views.bit_facts
    shapes = functools.cache(lambda: Shapes(bit_facts.design, bit_facts.names))
    case_values = {ref[0]: ref[4] for ref in case_refs}
    first = clocks.case_analysis_ties(
        case_refs, lambda: _SqlHierarchy(conn), names.name, tops, named=named
    )
    scope = ties.tie_scope(
        named,
        bindings,
        linked,
        lambda: _SqlHierarchy(conn, inactive),
        names.name,
        lambda: views.directions,
        tie_bits(first, named, case_values, shapes),
        OpenNets(lambda: _sql_sourceless_pins(conn), lambda: _SqlHierarchy(conn)),
    )
    if ties.apart(scope.modules, view):
        view = views.clock_view(inactive, taken, scope.modules)
    # A declared clock cell passes its input clock to its output (#819).
    celled, cell_misses = clocks.cell_gates(clock_cells, _cell_pins(conn, clock_cells))
    if celled:
        view = views.clock_view(inactive, taken, scope.modules, celled)
    # A clock mux whose select is tied passes the clock it picks (#819).
    pins = [n for n, by in named.items() if scope.pin(n, by)]
    held = ties.Ties(first, pins, scope).held(view).roots
    tied = clocks.tied_muxes(view, taken.driving(views.muxes), held)
    muxed = (*celled, *tied)
    if tied:
        view = views.clock_view(inactive, taken, scope.modules, muxed)

    reach: list[BitReach] = []

    def reach_of(index: clocks.CdcIndex, view: clocks.AliasView) -> BitReach:
        if not reach:
            reach.append(BitReach(bit_facts, index, view, facts))
        return reach[0].again(index, view)

    def analyse(view: clocks.AliasView) -> shared_cells.Analysis:
        half_ids: set[str] = set()
        matched: set[tuple[str, str]] = set()
        case_ambiguous: dict[tuple[str, str], list[str]] = {}
        safe = _declared_safe_crossings(
            conn,
            view,
            names,
            inactive,
            sources=sources,
            uncovered=half_ids,
            top=top,
            shapes=shapes,
        )
        objects = clocks.SdcObjects(
            view, lambda: _SqlHierarchy(conn, inactive), names.name, black_box
        )
        namings: dict[str, set[ties.Naming]] = {}
        unread: set[tuple[str, str]] = set()
        tied = clocks.case_analysis_ties(
            case_refs,
            lambda: _SqlHierarchy(conn),
            names.name,
            tops,
            matched,
            case_ambiguous,
            narrow=objects.tied,
            named=namings,
        )
        raw, index = clocks.cdc_analysis(
            view,
            clocked,
            reads,
            drives,
            resets_whole,
            ties.Ties(
                tied,
                (n for n, by in namings.items() if scope.pin(n, by)),
                scope,
                tie_bits(tied, namings, case_values, shapes, unread),
                reach_of,
                unread,
            ),
            facts,
            defer=True,
            tops=tops,
        )
        facts.seed(index, raw)
        bits = safe.paths.reach = reach_of(index, view)
        raw = synchronizers.refine_crossings(index, raw, facts, clocks.base_id, bits)
        unheld = ties.not_held(namings, index, matched)
        return shared_cells.Analysis(
            raw, index, safe, objects, half_ids, matched, case_ambiguous, bits, unheld
        )

    # The modules whose instances the verdicts have to tell apart (#656).
    settled = shared_cells.settle(
        view,
        lambda cells: views.clock_view(inactive, taken, [*scope.modules, *cells], muxed),
        analyse,
        bindings,
        linked,
        facts,
        lambda: _SqlHierarchy(conn),
        apart,
    )
    view, found = settled.view, settled.analysis
    raw, index, safe, objects = found.crossings, found.index, found.safe, found.objects
    quasi = clocks.quasi_static_nets(  # #827
        quasi_static,
        _sql_nets_named(conn),
        lambda: _SqlHierarchy(conn),
        names.name,
        tops,
        view,
        objects,
        black_box,
        in_blocks,
    )
    index.view, index.cells, index.apart = view, settled.cells, settled.apart
    index.count_hidden()
    facts.seed(index, index.static)
    clocks.refine_static(index, facts, found.bits)
    # The joint false paths (#314) read each crossing's ends; those they
    # cannot match are noted.
    joint = bool(safe.paths.joint)
    resets = (
        clocks.reset_reads(view, _process_edges(conn, EdgeKind.RESETS))
        if joint or safe.paths.hier_pins  # #391: a pin note's flop
        else set()
    )
    undecided = clocks.UnsettledPaths()
    cones = synchronizers.launch_cones(index, facts, clocks.base_id)
    raw, waived = clocks.timed_launchers(index, raw, safe, resets, cones, undecided, found.bits)
    raw = clocks.in_one_compile(index, raw, _apart_branches(conn))
    # Attrs are needed only for the suspect signal (name/file/line) and the
    # domain roots (names) — a bounded set.
    base = clocks.base_id
    attrs = _node_attrs(conn, {base(sig) for sig, *_ in raw})
    if view.contexts is not None:
        names.prefetch(view.contexts.instance_ids() | set(view.contexts.roots))
    names.prefetch({base(n) for _s, _d, root, _p, rroot, _c in raw for n in (root, rroot)})

    labels = clocks.path_labels(view)

    def instance(node_id: str) -> str | None:
        path = clocks.ctx_path(node_id)
        return None if path is None else clocks.context_label(path, names.qual, names.name, labels)

    sites = clocks.CrossingSites(view, names.qual, names.name, tops)
    groups = clocks.same_clock_groups(same_clock or [])
    generated = _sql_generated_objects(conn, black_box, inactive)
    declared = clocks.sdc_same_clock(
        generated,
        groups,
        objects,
        lambda: _SqlHierarchy(conn),
        names.name,
        tops,
    )
    sdc_groups = index.sdc_same_clock = declared.groups
    misses: list[tuple[int, str]] = []
    group_ambiguous: dict[tuple[int, str], list[str]] = {}
    configured = (
        clocks.same_clock_nets(
            groups,
            _sql_nets_named(conn),
            lambda: _SqlHierarchy(conn),
            names.name,
            tops,
            misses,
            black_box,
            group_ambiguous,
            blocks=in_blocks,
        )
        if groups
        else []
    )
    classes = clocks.add_sdc_same_clock(
        index, configured, declared, view, names.name, objects, misses, group_ambiguous
    )
    implied = clocks.resolve_implies(
        implies,
        _sql_nets_named(conn),
        lambda: _SqlHierarchy(conn),
        names.name,
        tops,
        black_box,
        in_blocks,
    )
    index.implies_nets = implied.nets
    masters = clocks.generated_masters(
        generated, view, objects, lambda: _SqlHierarchy(conn), names.name, tops
    )
    elements = clocks.element_reads(
        views.bit_facts.design, index, view, names.name, classes, masters, facts
    )
    syncs, unsyncs = synchronizers.classify_with_reasons(
        index, raw, facts, clocks.base_id, elements, settled.joined, found.bits
    )
    branches = synchronizers.branch_alternatives(raw, syncs, facts, clocks.base_id)
    clock_ambiguous: dict[clocks.ClockDecl, list[str]] = {}
    clock_misses = clocks.clock_object_misses(
        _clock_decls(conn, skip),
        [*groups, *sdc_groups],
        _sql_nets_named(conn),
        lambda: _SqlHierarchy(conn),
        names.name,
        tops,
        clocks.decided_box_nets(black_box, objects),
        clock_ambiguous,
        clocks.chained_clock_objects(_clock_object_refs(conn, inactive), objects)  # #388
        | _hierarchical_clock_objects(conn, skip),
    )
    clock_misses = sorted({*clock_misses, *clocks.low_clock_misses(inactive, sdc_place)})
    port_notes = clocks.port_object_notes(
        _clock_port_refs(conn, skip),
        objects,
        lambda: _SqlHierarchy(conn),
        names.name,
        tops,
        set(clock_misses),
    )
    clock_notes = clocks.clock_object_notes(
        [row[1:] for row in _sql_clock_rows(conn, skip)],
        _clock_object_refs(conn, inactive),
        objects,
        clocks.clock_patterns_said(
            _sql_black_box_objects(conn, black_box, skip), misses, port_notes
        ),
        clock_misses,
    )
    case_decls = _case_decls(conn, skip)
    constraint_notes = clocks.port_object_notes(
        clocks.constraint_port_refs(constraints, constraint_edges),
        objects,
        lambda: _SqlHierarchy(conn),
        names.name,
        tops,
        clocks.case_misses(case_decls, found.matched),
    )
    path_misses = clocks.false_path_misses(
        constraints,
        constraint_edges,
        objects,
        _sql_black_box_constraint_objects(conn, black_box, skip),
        set(constraint_notes),
        clocks.register_roots(index),
        clocks.clocked_processes(index),
        shapes,
    )
    # The crossings waived only through the sub-module matches of a get_ports
    # object that also matches a top-level port (#294).
    mixed = clocks.mixed_port_objects(
        constraints,
        constraint_edges,
        lambda: _SqlHierarchy(conn),
        names.name,
        tops,
        _sql_port_bindings(conn),
    )
    sub_safe = (
        _declared_safe_crossings(
            conn,
            view,
            names,
            inactive,
            clocks.mixed_port_drops(mixed),
            sources,
            top=top,
            shapes=shapes,
        )
        if mixed
        else safe
    )
    sub_safe.paths.reach = found.bits
    all_waived: list[tuple[clocks.Crossing, bool]] = []
    index.sdc_inactive = inactive
    index.generated_sources = sources
    index.sdc_top_ports = top

    # A crossing between two domains of one `[cdc] same_clock` group (#248) is
    # not listed, unless declared safe: kept in the index, after the
    # classification above, so the others read as without the declaration.
    rows = []
    listed: list[clocks.FeedKey] = []  # #518
    for row in zip(raw, syncs, unsyncs, branches, strict=True):
        sig, driver, root, proc, reader_root, _conf = row[0]
        unsynchronized = synchronizers.counts_unsynchronized(row[1], row[3])
        ends = (
            clocks.crossing_ends(
                index,
                sig,
                root,
                reader_root,
                driver,
                (proc,),
                (proc, view.find(sig)) in resets,
                safe.paths.through,
            )
            if joint
            else None
        )
        verdict = clocks.sdc_verdict(
            safe, sig, root, reader_root, unsynchronized, async_groups, ends, undecided
        )
        if not verdict[0] and clocks.one_clock(classes, root, reader_root):
            index.same_clock.append(row[0])
            continue
        marked = clocks.quasi_marked(quasi, view, sig, unsynchronized, verdict[0])
        rows.append((*row, verdict, marked))
        if not verdict[0]:
            listed.append(clocks.feed_key(sig, root, (proc,), reader_root))
        else:
            all_waived.append((row[0], unsynchronized))
    path_misses += clocks.idle_through_misses(index, constraints, safe.paths.idle_through())
    generated_miss = _sql_generated_misses(conn, view, names, inactive, sources)
    readings = clocks.flat_ambiguous_readings([*constraints, *_clock_flat_rows(conn)])
    by_ports = (
        clocks.waived_by_ports(index, all_waived, sub_safe, resets, cones, async_groups, found.bits)
        if mixed
        else []
    )
    index.unmatched = clocks.unmatched_names(
        static or [],
        case_decls,
        found.matched,
        groups,
        sdc_groups,
        misses,
        clock_misses,
        found.case_ambiguous,
        group_ambiguous,
        clock_ambiguous,
        port_notes,
        constraint_notes,
        path_misses,
        inactive.misses,
        clocks.port_waivers(mixed, objects, [(n, attrs[base(n)][0]) for n in by_ports]),
        clocks.half_false_path_notes(constraints, safe.paths.settle(found.half_ids)),
        generated_miss,
        clocks.port_direction_notes(constraints, safe.paths.misdirected),
        clocks.port_direction_applied_notes(constraints, safe.paths.misdirected_applied),
        readings,
        pin_direction_notes(  # #391
            constraints,
            safe.paths,
            index,
            names.name,
            raw,
            view,
            resets,
            facts,
            in_blocks,
        ),
        _sql_clock_group_misses(conn, inactive),
        clock_notes,
        clocks.source_misses(
            generated,
            sdc_place,
            lambda: _SqlHierarchy(conn),
            names.name,
            tops,
            generated_miss,
        ),
        clocks.other_clock_objects([row[1:] for row in _sql_clock_rows(conn, skip)]),
        unheld=found.unheld,
        quasi=quasi,
        cell_misses=[(clock_cells[i], n) for i, n in cell_misses],
        implies=implied,
    )
    clocks.note_array_steps(index.unmatched, lambda: _sql_instance_arrays(conn))  # #427
    clocks.note_low_objects(
        index.unmatched,
        inactive,
        sdc_place,
        lambda query, name: clocks.top_readings(
            black_box.cells, _SqlHierarchy(conn), names.name, tops, query, name
        ),
    )
    clocks.note_other_tops(index.unmatched, inactive, sdc_place, constraints, tops)
    clocks.note_clock_objects(index.unmatched, clock_notes, lambda: _sql_instance_arrays(conn))
    clocks.note_block_nets(index.unmatched, in_blocks)
    clocks.note_source_objects(
        index.unmatched, generated_miss, readings, lambda: _sql_instance_arrays(conn), in_blocks
    )  # #413
    index.false_path_notes = clocks.false_path_notes(constraints)
    clocks.note_undecided(index, undecided)
    clocks.note_fed_through(index, clocks.fed_nets(safe.paths, listed, names.name))
    cells = shared_cells.launch_names(
        [row[0] for row in rows], index, view, _SqlHierarchy(conn), names.qual, instance
    )
    registers = clocks.crossing_register_names(index, facts, names.qual)  # #824
    suspects: list[dict[str, Any]] = [
        {
            "signal_id": base(sig),
            "signal_name": attrs[base(sig)][0],
            "file": attrs[base(sig)][1],
            "line": attrs[base(sig)][2],
            "driver_id": base(driver),
            "driver_domain": clocks.display_name(root, names.name, labels),
            "reader_id": base(proc),
            "reader_domain": clocks.display_name(reader_root, names.name, labels),
            "confidence": conf,
            "declared_safe": verdict[0],
            "driver_instance": instance(driver),
            "reader_instance": instance(proc),
            "synchronizer": (
                None if sync is None else dataclasses.asdict(sync.labelled(names.qual))
            ),
            "unsynchronized": (
                None if unsync is None else dataclasses.asdict(unsync.labelled(names.qual))
            ),
            "conditional": branch,
            "site": sites.site(driver, proc, root, reader_root),
            "placement": sites.placement(driver, proc, root, reader_root),
            "declared_async": verdict[1],
            "waived_launchers": tuple(
                clocks.launcher_label(reg, names.qual, instance)
                for reg in waived.get((sig, root, proc, reader_root), ())
                if not verdict[0]
            ),
            "cell": cell,
            "roots": (root, reader_root, sig),
            "paths": (clocks.ctx_path(driver), clocks.ctx_path(proc)),
            "quasi_static": marked,
            "source_registers": (),
            "destination_registers": (),
            **registers(sig, root, proc),
        }
        for (
            (sig, driver, root, proc, reader_root, conf),
            sync,
            unsync,
            branch,
            verdict,
            marked,
        ), cell in zip(rows, cells, strict=True)
    ]
    suspects.sort(
        key=lambda s: clocks.suspect_sort_key(
            s["synchronizer"],
            s["signal_name"],
            s["reader_id"],
            s["driver_domain"],
            s["reader_instance"],
            s["driver_instance"],
            s["signal_id"],
            s["driver_id"],
            s["conditional"],
        )
    )
    return suspects, index


class _SqlDesign:
    """SQL twin of :class:`hdl_kgraph.graph.clocks.GraphDesign` (#548)."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._instances: dict[str, list[str]] = {}

    def named(self, name: str) -> list[Decl]:
        # Every kind, for the (kind, name) index.
        kinds = [k.value for k in NodeKind]
        return self._decls(
            f"kind IN ({', '.join('?' for _ in kinds)}) AND name = ?", (*kinds, name)
        )

    def _decls(self, where: str, values: tuple[str, ...]) -> list[Decl]:
        rows = self._conn.execute(
            "SELECT id, kind, name, qualified_name, file, language, attrs, unit FROM nodes "
            f"WHERE {where}",
            values,
        )
        return [
            decl_from(nid, kind, held, qualified, file, language, json.loads(attrs), unit or file)
            for nid, kind, held, qualified, file, language, attrs, unit in rows.fetchall()
        ]

    def imports(self, scope: str) -> list[tuple[str, str]]:
        rows = self._conn.execute(
            "SELECT p.name, json_extract(e.attrs, '$.symbol') "
            "FROM edges e JOIN nodes p ON p.id = e.dst WHERE e.src = ? AND e.kind = ?",
            (scope, EdgeKind.IMPORTS.value),
        )
        return [(package, symbol or "*") for package, symbol in rows.fetchall()]

    def uses(self, unit: str) -> list[tuple[str, str]]:
        rows = self._conn.execute(
            "SELECT dst, json_extract(attrs, '$.symbol') FROM edges WHERE src = ? AND kind = ?",
            (unit, EdgeKind.USES_PACKAGE.value),
        )
        return [(package, symbol or "all") for package, symbol in rows.fetchall()]

    def architectures(self, entity: str) -> list[Decl]:
        return self._decls(
            "kind = ? AND json_extract(attrs, '$.of_entity') = ?",
            (NodeKind.ARCHITECTURE.value, entity),
        )

    def instances(self, unit: str) -> list[str]:
        if unit not in self._instances:  # a scan: no index on the name
            rows = self._conn.execute(
                "SELECT DISTINCT e.src FROM nodes u JOIN edges e ON e.dst = u.id AND e.kind = ? "
                "WHERE u.qualified_name = ? AND e.src NOT LIKE 'elab:%'",
                (EdgeKind.INSTANTIATES.value, unit),
            )
            self._instances[unit] = [inst for (inst,) in rows.fetchall()]
        return self._instances[unit]

    def overrides(self, unit: str) -> list[list[Any]]:
        rows = self._conn.execute(
            "SELECT DISTINCT i.id, json_extract(i.attrs, '$.param_overrides'), "
            "json_extract(i.attrs, '$.cut') "
            "FROM nodes u JOIN edges e ON e.dst = u.id AND e.kind = ? "
            "JOIN nodes i ON i.id = e.src "
            "WHERE u.qualified_name = ? AND i.id NOT LIKE 'elab:%'",
            (EdgeKind.INSTANTIATES.value, unit),
        )
        return [overrides_of(json.loads(raw or "[]"), cut) for _id, raw, cut in rows.fetchall()]

    def port_reads(self) -> Iterator[PortRead]:
        rows = self._conn.execute(
            "SELECT e.src, p.id, e.dst, n.name, json_extract(e.attrs, '$.expr_text'), "
            "json_extract(e.attrs, '$.select'), json_extract(i.attrs, '$.array'), "
            "json_extract(i.attrs, '$.cut'), json_extract(i.attrs, '$.loop_vars') "
            "FROM edges e JOIN nodes n ON n.id = e.dst JOIN nodes i ON i.id = e.src "
            "JOIN edges u ON u.src = e.src AND u.kind = ? "
            "JOIN edges d ON d.src = u.dst AND d.kind = ? "
            "JOIN nodes p ON p.id = d.dst AND p.kind = ? "
            "AND p.name = json_extract(e.attrs, '$.via_port') "
            "WHERE e.kind = ? AND json_extract(e.attrs, '$.derived') = 'connects'",
            (
                EdgeKind.INSTANTIATES.value,
                EdgeKind.DECLARES.value,
                NodeKind.PORT.value,
                EdgeKind.READS.value,
            ),
        )
        for inst, formal, net, name, expr, select, array, cut, loops in rows.fetchall():
            held = json.loads(loops or "[]")
            yield port_read_from(inst, formal, net, name, expr, select, array, cut, held)

    def connections(self) -> Iterator[tuple[str, str, Any]]:
        yield from self._conn.execute(
            "SELECT src, dst, json_extract(attrs, '$.expr_text') FROM edges "
            "WHERE kind = ? AND src NOT LIKE 'elab:%'",
            (EdgeKind.CONNECTS.value,),
        ).fetchall()

    def odd_connections(self) -> Iterator[tuple[str, str]]:
        rows = self._conn.execute(
            "SELECT i.qualified_name, i.name, json_extract(e.attrs, '$.expr_text'), "
            "json_extract(e.attrs, '$.port_name'), p.kind, "
            "json_extract(p.attrs, '$.unresolved'), json_extract(p.attrs, '$.direction') "
            "FROM edges e JOIN nodes p ON p.id = e.dst JOIN nodes i ON i.id = e.src "
            "WHERE e.kind = ?",
            (EdgeKind.CONNECTS.value,),
        )
        for qualified, name, expr, port_name, *port in rows.fetchall():
            row = odd_connection(qualified, name, expr, port_name, (port[0], port[1], port[2]))
            if row is not None:
                yield row

    def parameters(self, unit: str) -> Iterator[tuple[str, dict[str, Any]]]:
        rows = self._conn.execute(
            "SELECT name, qualified_name, attrs FROM nodes WHERE kind = ?",
            (NodeKind.PARAMETER.value,),
        )
        for name, held, attrs in rows.fetchall():
            if decl_scope(held, name) == unit:
                yield name, json.loads(attrs)

    def nets(self, scope: str) -> list[str]:
        rows = self._conn.execute(
            "SELECT id, qualified_name, name FROM nodes WHERE kind IN (?, ?)",
            (NodeKind.SIGNAL.value, NodeKind.PORT.value),
        )
        return [nid for nid, held, name in rows.fetchall() if decl_scope(held, name) == scope]

    def all_nets(self) -> Iterator[tuple[str, str, str]]:
        yield from self._conn.execute(
            "SELECT id, qualified_name, name FROM nodes WHERE kind IN (?, ?)",
            (NodeKind.SIGNAL.value, NodeKind.PORT.value),
        ).fetchall()

    def unseen(self) -> Iterator[tuple[str, Any, Any, Any]]:
        rows = self._conn.execute(
            "SELECT qualified_name, attrs FROM nodes WHERE "
            + " OR ".join("attrs LIKE ?" for _key in UNSEEN_ATTRS),
            [f'%"{key}"%' for key in UNSEEN_ATTRS],
        )
        for qualified, raw in rows.fetchall():
            attrs = json.loads(raw)
            found = [attrs.get(key) for key in UNSEEN_ATTRS]
            if any(found):
                yield qualified, found[0], found[1], found[2]

    def uncertain(self) -> tuple[bool, bool]:
        def some(where: str, *args: str) -> bool:
            row = self._conn.execute(f"SELECT 1 FROM nodes WHERE {where} LIMIT 1", args)
            return row.fetchone() is not None

        return (
            some("json_extract(attrs, '$.defparam')"),
            some("kind = ? AND json_extract(attrs, '$.unresolved')", NodeKind.PACKAGE.value),
        )


class _SqlSyncFacts(synchronizers.MappingFacts):
    """Synchronizer facts (#190) from SQLite, bounded to what the classifier
    touches: the crossing readers/drivers and their nets are fetched in one
    batch up front, anything a chain reaches beyond them one id at a time."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        index: clocks.CdcIndex | None = None,
        raw: list[clocks.Crossing] | None = None,
    ) -> None:
        self._conn = conn
        self._rows: dict[str, tuple[str, str, dict[str, Any]] | None] = {}
        super().__init__(self._proc_row, self._net_row)
        if index is not None:
            self.seed(index, raw or [])

    def seed(self, index: clocks.CdcIndex, raw: list[clocks.Crossing]) -> None:
        """Fetch the crossing readers/drivers of *raw* and their nets in one batch."""
        procs = {proc for _s, driver, _r, proc, _rr, _c in raw for proc in (driver, proc)}
        nets = {sig for sig, *_ in raw}
        for proc in procs:
            nets.update(sig for _root, _c, sig in index.reads.get(proc, []))
            nets.update(sig for _root, _c, sig in index.drives.get(proc, []))
        self._fetch({clocks.base_id(n) for n in procs | nets})

    def _fetch(self, ids: set[str]) -> None:
        missing = {i for i in ids if i not in self._rows}
        for chunk in _chunks(missing):
            placeholders = ", ".join("?" for _ in chunk)
            for nid, name, language, attrs in self._conn.execute(
                f"SELECT id, name, language, attrs FROM nodes WHERE id IN ({placeholders})",
                chunk,
            ):
                self._rows[nid] = (name, language, json.loads(attrs))
        for i in missing:
            self._rows.setdefault(i, None)

    def prefetch(self, ids: set[str]) -> None:
        """Fetch *ids* (real ids) in one batch ahead of their lookups (#225)."""
        self._fetch(ids)

    def _row(self, node_id: str) -> tuple[str, str, dict[str, Any]] | None:
        if node_id not in self._rows:
            self._fetch({node_id})
        return self._rows[node_id]

    def _proc_row(self, node_id: str) -> tuple[str, dict[str, Any]] | None:
        row = self._row(node_id)
        return None if row is None else (row[1], row[2])

    def _net_row(self, node_id: str) -> tuple[str, dict[str, Any]] | None:
        row = self._row(node_id)
        return None if row is None else (row[0], row[2])


# --------------------------------------------------------------------------- #
# bounded node-attribute fetches
# --------------------------------------------------------------------------- #
def _process_edges(
    conn: sqlite3.Connection, kind: EdgeKind, whole: bool = False
) -> Iterator[tuple[str, str, float]]:
    """``(src, dst, confidence)`` for edges of *kind* whose src is a PROCESS node;
    *whole*: not those to a part of a net only (``part``, #622). SQL twin of
    ``clocks.process_edges``, which leaves the same reads out (#750).

    Pushes the ``kind='process'`` filter into SQL (a join), so the oracle's
    ``if g.nodes[proc]["kind"] is not PROCESS: continue`` never needs every
    node's kind loaded into memory.
    """
    yield from conn.execute(
        "SELECT e.src, e.dst, e.confidence FROM edges e JOIN nodes n ON n.id = e.src "
        "WHERE e.kind = ? AND n.kind = ?"
        + (" AND json_extract(e.attrs, '$.part') IS NULL" if whole else "")
        + (" AND json_extract(e.attrs, '$.role') IS NOT 'loop'" if kind is EdgeKind.READS else ""),
        (kind.value, NodeKind.PROCESS.value),
    )


def _reset_uses(conn: sqlite3.Connection) -> list[clocks.ResetUse]:
    """SQL twin of :func:`hdl_kgraph.graph.clocks.graph_reset_uses` (#820)."""
    return [
        (src, dst, name or "", json.loads(attrs) if attrs else None, bool(is_async))
        for src, dst, name, attrs, is_async in conn.execute(
            "SELECT e.src, e.dst, d.name, p.attrs, json_extract(e.attrs, '$.is_async') "
            "FROM edges e JOIN nodes p ON p.id = e.src JOIN nodes d ON d.id = e.dst "
            "WHERE e.kind = ? AND p.kind = ? AND json_extract(e.attrs, '$.part') IS NULL",
            (EdgeKind.RESETS.value, NodeKind.PROCESS.value),
        )
    ]


def _net_reads(conn: sqlite3.Connection) -> list[tuple[str, str, float]]:
    """The *reads* of :func:`hdl_kgraph.graph.clocks.alias_view` (#583)."""
    return [*_process_edges(conn, EdgeKind.READS), *_process_edges(conn, EdgeKind.RESETS)]


def _kinds_of(conn: sqlite3.Connection, ids: set[str]) -> dict[str, str]:
    """``id -> kind`` for *ids* (chunked under the host-var cap)."""
    out: dict[str, str] = {}
    for chunk in _chunks(ids):
        placeholders = ", ".join("?" for _ in chunk)
        out.update(conn.execute(f"SELECT id, kind FROM nodes WHERE id IN ({placeholders})", chunk))
    return out


def _node_attrs(conn: sqlite3.Connection, ids: set[str]) -> dict[str, tuple[str, str, int]]:
    """``id -> (name, file, line_start)`` for *ids* (chunked)."""
    out: dict[str, tuple[str, str, int]] = {}
    for chunk in _chunks(ids):
        placeholders = ", ".join("?" for _ in chunk)
        for nid, name, file, line in conn.execute(
            f"SELECT id, name, file, line_start FROM nodes WHERE id IN ({placeholders})", chunk
        ):
            out[nid] = (name, file, line)
    return out


def _chunks(ids: set[str]) -> Iterator[list[str]]:
    """Yield *ids* in lists no larger than the SQLite host-var cap (:data:`_IN_CHUNK`)."""
    seq = list(ids)
    for start in range(0, len(seq), _IN_CHUNK):
        yield seq[start : start + _IN_CHUNK]
