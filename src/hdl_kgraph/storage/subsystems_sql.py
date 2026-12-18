"""Bounded, SQL-native ``subsystems`` summary (#171).

The out-of-core twin of :func:`hdl_kgraph.graph.subsystems.subsystem_summary`,
used when the persisted summary is absent and by the bounded incremental
``update`` (which never holds the whole graph). It fills the same
:class:`~hdl_kgraph.graph.subsystems.SubsystemFacts` from bounded queries and
hands them to the one shared :func:`~hdl_kgraph.graph.subsystems.summarize`, so
the two payloads are byte-identical (``tests/test_subsystems.py`` pins it).

What is read: the tops; the unit-level instantiation DAG as a ``GROUP BY``
aggregate (one row per distinct parent/child unit pair, not per instance); the
tops' direct instances and their port bindings; the net-alias pairs the clock
report already scans; and the subsystem units' ``SPEAKS_PROTOCOL`` edges — never
the dataflow bulk, never a whole-graph load. Kept apart from
:mod:`hdl_kgraph.storage.summaries` (whose helpers it reuses) so the subsystem
layer stays one self-contained unit.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from hdl_kgraph.graph import clocks, subsystems
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.summaries import _alias_pairs, _chunks


def subsystem_summary_sql(conn: sqlite3.Connection) -> dict[str, Any]:
    """The ``subsystems`` payload from SQLite (see the module docstring)."""
    facts = subsystems.SubsystemFacts()
    unit_kinds = sorted(subsystems.SUBSYSTEM_UNIT_KINDS)
    kind_ph = ", ".join("?" for _ in unit_kinds)
    for node_id, name, file in conn.execute(
        f"SELECT id, name, file FROM nodes WHERE kind IN ({kind_ph}) "
        "AND COALESCE(json_extract(attrs, '$.unresolved'), 0) = 0 "
        "AND id NOT IN (SELECT dst FROM edges WHERE kind = ?)",
        (*unit_kinds, EdgeKind.INSTANTIATES.value),
    ):
        facts.tops.append((node_id, name, file))

    # Unit-level DAG: DECLARES(holder -> INSTANCE) x INSTANTIATES, with a VHDL
    # architecture folded onto the entity it IMPLEMENTS.
    for parent, child, n, stub in conn.execute(
        "SELECT COALESCE(impl.dst, d.src), i.dst, COUNT(*), "
        "  COALESCE(json_extract(t.attrs, '$.unresolved'), 0) "
        "FROM edges i "
        "JOIN nodes inst ON inst.id = i.src AND inst.kind = ? "
        "JOIN edges d ON d.dst = i.src AND d.kind = ? "
        "LEFT JOIN edges impl ON impl.src = d.src AND impl.kind = ? "
        "JOIN nodes t ON t.id = i.dst "
        "WHERE i.kind = ? GROUP BY 1, 2",
        (
            NodeKind.INSTANCE.value,
            EdgeKind.DECLARES.value,
            EdgeKind.IMPLEMENTS.value,
            EdgeKind.INSTANTIATES.value,
        ),
    ):
        facts.dag.setdefault(parent, {})[child] = int(n)
        if stub:
            facts.stubs.add(child)

    top_ids = {t[0] for t in facts.tops}
    holder_top = {tid: tid for tid in top_ids}
    for chunk in _chunks(top_ids):
        placeholders = ", ".join("?" for _ in chunk)
        for arch, tid in conn.execute(
            f"SELECT src, dst FROM edges WHERE kind = ? AND dst IN ({placeholders})",
            (EdgeKind.IMPLEMENTS.value, *chunk),
        ):
            holder_top[arch] = tid

    inst_top: dict[str, str] = {}
    for chunk in _chunks(set(holder_top)):
        placeholders = ", ".join("?" for _ in chunk)
        for holder, inst_id in conn.execute(
            "SELECT d.src, n.id FROM edges d JOIN nodes n ON n.id = d.dst "
            f"WHERE d.kind = ? AND n.kind = ? AND d.src IN ({placeholders})",
            (EdgeKind.DECLARES.value, NodeKind.INSTANCE.value, *chunk),
        ):
            inst_top[inst_id] = holder_top[holder]

    raw: list[tuple[str, str, str, float, str]] = []
    wildcard_ports: set[tuple[str, str]] = set()
    for chunk in _chunks(set(inst_top)):
        placeholders = ", ".join("?" for _ in chunk)
        rows = conn.execute(
            "SELECT i.src, inst.name, i.dst, i.confidence, t.name, t.kind, t.file, t.line_start, "
            "  COALESCE(json_extract(t.attrs, '$.unresolved'), 0) "
            "FROM edges i JOIN nodes inst ON inst.id = i.src JOIN nodes t ON t.id = i.dst "
            f"WHERE i.kind = ? AND i.src IN ({placeholders})",
            (EdgeKind.INSTANTIATES.value, *chunk),
        )
        for inst_id, inst_name, target, conf, t_name, t_kind, t_file, t_line, t_stub in rows:
            facts.children.append((inst_top[inst_id], inst_id, inst_name, target, float(conf)))
            facts.units[target] = (t_name, t_kind, t_file, int(t_line), bool(t_stub))
        for inst_id, net, net_name, conf, kind, derived, wildcard, port in conn.execute(
            "SELECT e.src, e.dst, n.name, e.confidence, e.kind, "
            "  json_extract(e.attrs, '$.derived'), json_extract(e.attrs, '$.wildcard'), "
            "  COALESCE(json_extract(e.attrs, '$.via_port'), json_extract(e.attrs, '$.port_name')) "
            "FROM edges e JOIN nodes n ON n.id = e.dst "
            f"WHERE e.kind IN (?, ?, ?) AND e.src IN ({placeholders})",
            (EdgeKind.READS.value, EdgeKind.DRIVES.value, EdgeKind.CONNECTS.value, *chunk),
        ):
            if kind == EdgeKind.CONNECTS.value:
                if wildcard:
                    wildcard_ports.add((inst_id, str(port)))
            elif derived == "connects":
                raw.append((inst_id, net, net_name, float(conf), str(port)))
    facts.bindings = [
        (inst, net, name, conf, (inst, port) in wildcard_ports)
        for inst, net, name, conf, port in raw
    ]

    uf = clocks.alias_uf(_alias_pairs(conn))
    clock_roots = {
        uf.find(dst)
        for (dst,) in conn.execute(
            "SELECT DISTINCT dst FROM edges WHERE kind = ?", (EdgeKind.CLOCKED_BY.value,)
        )
    }
    reset_roots = {
        uf.find(dst)
        for (dst,) in conn.execute(
            "SELECT DISTINCT dst FROM edges WHERE kind = ?", (EdgeKind.RESETS.value,)
        )
    }
    facts.net_class = subsystems.classify_nets(
        {b[1] for b in facts.bindings}, uf, clock_roots, reset_roots
    )

    for chunk in _chunks({c[3] for c in facts.children}):
        placeholders = ", ".join("?" for _ in chunk)
        for unit, family, conf in conn.execute(
            "SELECT e.src, json_extract(p.attrs, '$.family'), e.confidence "
            "FROM edges e JOIN nodes p ON p.id = e.dst "
            f"WHERE e.kind = ? AND e.src IN ({placeholders})",
            (EdgeKind.SPEAKS_PROTOCOL.value, *chunk),
        ):
            if family:
                subsystems.add_speaks(facts.speaks, unit, str(family), float(conf))
    return subsystems.summarize(facts)
