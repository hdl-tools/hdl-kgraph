"""The instance arrays an edit of another file gives other widths (#540).

A net on an instance array is split over the elements or goes whole to each of
them, by the widths of the net and of the port (#369). Both may be written with a
parameter of the module that holds the array: ``leaf #(.W(K)) u [3:0] (.d(a_q))``.
Its value is what the instances of that module, all over the design, override it
with. So when an edit changes such an override, the array's connections must be
resolved again, though its file did not change and no name it refers to did.

:func:`reparameterized_arrays` finds these arrays for an ``update``, on both link
paths, from the database (the design before the edit) and the units parsed now. It
goes from the overrides that changed down the hierarchy: in ``mid #(.K(N))`` the
``K`` of ``mid`` changes with the ``N`` of the module around it.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from hdl_kgraph.parser.base import FileIR
from hdl_kgraph.schema import EdgeKind, NodeKind

#: The scopes a parameter belongs to (VHDL is always linked whole).
_UNIT_KINDS = frozenset({NodeKind.MODULE, NodeKind.INTERFACE, NodeKind.PROGRAM})
_UNIT_KIND_VALUES = frozenset(kind.value for kind in _UNIT_KINDS)

#: An override whose value can depend on a parameter where it is written.
_NAME_RE = re.compile(r"[A-Za-z_\\]")


@dataclass
class _Facts:
    """What decides the parameter values of a set of units."""

    #: One entry per parameter: its module, name, default and the like. The module
    #: is ``""`` in a header that is parsed by itself.
    params: Counter[tuple[str, ...]] = field(default_factory=Counter)
    #: One per instance: the module it stands in, its target and its overrides.
    instances: Counter[tuple[str, str, str, bool]] = field(default_factory=Counter)

    def add(self, unit: str, kind: str, name: str, attrs: Mapping[str, Any]) -> None:
        conditional = bool(attrs.get("conditional"))
        if kind == NodeKind.PARAMETER.value:
            read = [attrs.get(key) for key in ("default", "index", "is_localparam")]
            self.params[(unit, name, json.dumps([*read, conditional]))] += 1
        elif kind == NodeKind.INSTANCE.value and attrs.get("target"):
            overrides = json.dumps(attrs.get("param_overrides") or [])
            self.instances[(unit, str(attrs["target"]), overrides, conditional)] += 1


_KINDS_SQL = f"('{NodeKind.INSTANCE.value}', '{NodeKind.PARAMETER.value}')"


def _rows(conn: sqlite3.Connection, sql: str, values: Iterable[str]) -> Iterator[tuple[Any, ...]]:
    """The rows of *sql* with its ``{}`` an IN list of *values*, in chunks."""
    items = sorted(values)
    for start in range(0, len(items), 900):
        chunk = items[start : start + 900]
        yield from conn.execute(sql.format(", ".join("?" for _ in chunk)), chunk)


def _stored_units(conn: sqlite3.Connection, ids: Iterable[str]) -> dict[str, set[str]]:
    """The names of the modules that hold each stored node of *ids*."""
    found: defaultdict[str, set[str]] = defaultdict(set)
    below: dict[str, set[str]] = {node_id: {node_id} for node_id in ids}
    seen: set[tuple[str, str]] = set()
    while below:
        above: defaultdict[str, set[str]] = defaultdict(set)
        for src, dst, kind, name in _rows(
            conn,
            "SELECT e.src, e.dst, n.kind, n.name FROM edges e JOIN nodes n ON n.id = e.src "
            f"WHERE e.kind = '{EdgeKind.DECLARES.value}' AND e.dst IN ({{}})",
            below,
        ):
            for origin in below[dst]:
                if kind in _UNIT_KIND_VALUES:
                    found[origin].add(name)
                elif (origin, src) not in seen:
                    seen.add((origin, src))
                    above[src].add(origin)
        below = dict(above)
    return found


def _stored_facts(conn: sqlite3.Connection, dirty: set[str], fresh_ids: set[str]) -> _Facts:
    """The facts of the *dirty* units before the edit. A node of theirs may be
    stored with another unit, which includes the same header: *fresh_ids*."""
    columns = "SELECT id, kind, name, attrs FROM nodes"
    rows = {
        row[0]: row[1:]
        for sql, values in (
            (f"{columns} WHERE unit IN ({{}}) AND kind IN {_KINDS_SQL}", dirty),
            (f"{columns} WHERE id IN ({{}})", fresh_ids),
        )
        for row in _rows(conn, sql, values)
    }
    units = _stored_units(conn, rows)
    facts = _Facts()
    for node_id, (kind, name, attrs) in rows.items():
        for unit in units.get(node_id, {""}):
            facts.add(unit, kind, name, json.loads(attrs))
    return facts


def _fresh_facts(irs: Iterable[FileIR]) -> tuple[_Facts, set[str]]:
    """The facts of the units parsed now, and the ids they are read from."""
    facts = _Facts()
    counted: set[str] = set()
    for ir in irs:
        nodes = {node.id: node for node in ir.nodes}
        parent = {e.dst: e.src for e in ir.local_edges if e.kind is EdgeKind.DECLARES}
        for node in ir.nodes:
            if node.kind not in (NodeKind.INSTANCE, NodeKind.PARAMETER) or node.id in counted:
                continue
            counted.add(node.id)
            above = parent.get(node.id)
            while above in nodes and nodes[above].kind not in _UNIT_KINDS:
                above = parent.get(above)
            unit = nodes[above].name if above in nodes else ""
            facts.add(unit, node.kind.value, node.name, node.attrs)
    return facts, counted


class _Design:
    """The instances of the design after the edit, by the module they stand in."""

    def __init__(self, conn: sqlite3.Connection, dirty: set[str], fresh: _Facts) -> None:
        self.conn = conn
        self.dirty = dirty
        self.fresh = fresh

    def overridden(self, targets: set[str]) -> set[str]:
        """Those of *targets* that an instance in an unchanged file overrides a
        parameter of."""
        return {
            target
            for target, unit in self.conn.execute(
                "SELECT json_extract(attrs, '$.target'), unit FROM nodes "
                f"WHERE kind = '{NodeKind.INSTANCE.value}' "
                "AND json_extract(attrs, '$.param_overrides[0]') IS NOT NULL"
            )
            if target in targets and unit not in self.dirty
        }

    def handed_on(self, units: set[str]) -> set[str]:
        """The modules whose parameters an instance in one of *units* sets to a
        value that can depend on a parameter there."""
        found = {
            target
            for unit, target, overrides, _ in self.fresh.instances
            if unit in units and _reads_a_name(json.loads(overrides))
        }
        for _id, _unit, attrs in self.stored_instances(units):
            if _reads_a_name(attrs.get("param_overrides") or []):
                found.add(str(attrs.get("target") or ""))
        return found - {""}

    def stored_instances(self, units: set[str]) -> Iterator[tuple[str, str, dict[str, Any]]]:
        """``(id, compilation unit, attrs)`` of the instances the modules named
        *units* hold in unchanged files."""
        kinds = ", ".join(f"'{kind}'" for kind in sorted(_UNIT_KIND_VALUES))
        level = {
            row[0]
            for row in _rows(
                self.conn,
                f"SELECT id FROM nodes WHERE kind IN ({kinds}) AND name IN ({{}})",
                units,
            )
        }
        seen = set(level)
        while level:
            below: set[str] = set()
            for node_id, kind, unit, attrs in _rows(
                self.conn,
                "SELECT n.id, n.kind, n.unit, n.attrs FROM edges e JOIN nodes n ON n.id = e.dst "
                f"WHERE e.kind = '{EdgeKind.DECLARES.value}' AND e.src IN ({{}})",
                level,
            ):
                if node_id in seen or kind in _UNIT_KIND_VALUES:
                    continue
                seen.add(node_id)
                below.add(node_id)
                if kind == NodeKind.INSTANCE.value and unit not in self.dirty:
                    yield node_id, unit, json.loads(attrs)
            level = below


def _reads_a_name(overrides: Iterable[Any]) -> bool:
    return any(
        isinstance(entry, list) and len(entry) > 1 and _NAME_RE.search(str(entry[1]))
        for entry in overrides
    )


def reparameterized_arrays(
    conn: sqlite3.Connection, irs: Iterable[FileIR], dirty: set[str]
) -> set[str]:
    """The instance arrays of unchanged files that stand in a module whose
    parameter values the edit may change.

    *conn*: the database before the edit; *irs*: the link's units, of which those in
    *dirty* were parsed now. Empty, after one query, for a design without instance
    arrays outside *dirty*."""
    arrays = {
        node_id
        for node_id, unit in conn.execute(
            f"SELECT id, unit FROM nodes WHERE kind = '{NodeKind.INSTANCE.value}' "
            "AND attrs LIKE '%\"array\":%' AND json_extract(attrs, '$.array') IS NOT NULL"
        )
        if unit not in dirty
    }
    if not arrays:
        return set()
    fresh, fresh_ids = _fresh_facts(ir for ir in irs if ir.path in dirty)
    stored = _stored_facts(conn, dirty, fresh_ids)
    design = _Design(conn, dirty, fresh)

    changed = _differing(stored.instances, fresh.instances)
    targets = {target for _, target, _, _ in changed}
    # Without an override anywhere every parameter keeps its default.
    known = [*stored.instances, *fresh.instances]
    set_here = {target for _, target, overrides, _ in known if overrides != "[]"}
    level = targets & set_here
    if targets - level:
        level |= design.overridden(targets - level)
    reached = set(level)
    # The parameters of a parsed module set those of the modules below it. Its own
    # arrays are resolved again already.
    declared = {unit for unit, *_ in _differing(stored.params, fresh.params)}
    walked = level | declared
    level = walked
    while level:
        level = design.handed_on(level)
        reached |= level
        level -= walked
        walked |= level
    if not reached:
        return set()
    return {node_id for node_id, _, _ in design.stored_instances(reached)} & arrays


def _differing(before: Counter[Any], after: Counter[Any]) -> set[Any]:
    return set(before - after) | set(after - before)
