"""Pass 2's reading of an SDC cell path, over a linked design (#416).

A pin of a black-box cell is resolved when the analyses run
(:class:`hdl_kgraph.graph.clocks.BlackBoxNets`, #271): the net it names is
the one the instance's connection list binds, which pass 2 knows only once
every CONNECTS edge is linked. Its path still reads as every other SDC
object's does: generate scopes (#394, #401), array and loop indexes (#427),
unnamed blocks (#419), Quartus ``:`` and flattened names (#351). So
:class:`CellPaths` runs the linker's own readers (``_Linker._cell_chains``,
``_flat_lookup``) on indexes seeded from the linked graph, or lazily from
SQLite (as the bounded linker does), instead of a second matcher. It binds
nothing and emits no edge.
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from typing import Any, NamedTuple

import networkx as nx

from hdl_kgraph.graph.builder import (
    _CONSTRAINS_QUERY_KINDS,
    _cell_steps,
    _Chain,
    _element_attrs,
    _every_copy,
    _folds,
    _has_glob,
    _is_glob_step,
    _Linker,
    _pin_leaf,
    _Select,
    _Selects,
    _shown_step,
)
from hdl_kgraph.graph.clocks import (
    REGISTER_QUERY,
    object_separator,
    register_cell,
    sdc_step_matches,
    split_sdc_path,
)
from hdl_kgraph.graph.lookups import kept
from hdl_kgraph.graph.provenance import declaring_scope
from hdl_kgraph.ids import is_named
from hdl_kgraph.names import vhdl_name
from hdl_kgraph.parser.base import UnresolvedRef
from hdl_kgraph.schema import EdgeKind, Node, NodeKind


class CellMatch(NamedTuple):
    """One way an SDC cell path names an instance."""

    inst: str
    #: The path above the instance is plain instance names: the analyses
    #: check it by name, as they do a net's (``object_path``).
    by_name: bool
    #: ``via`` and ``selects`` of the instances above it, as pass 2 stores
    #: them on a CONSTRAINS edge; empty when *by_name*.
    attrs: Mapping[str, Any]
    #: The elements of the instance itself the path names (``None``: all).
    select: _Select | None
    #: The path above the instance has a glob, a ``[*]`` or a ``:*`` (#477).
    every: bool = False


class CellPaths:
    """The instances an SDC cell path names, read as pass 2 reads a
    ``get_cells`` path. Shared by the NetworkX and SQL paths, which only
    differ in how *linker*'s indexes are filled."""

    def __init__(self, linker: _Linker) -> None:
        self._linker = linker

    def is_vhdl(self, inst: str) -> bool:
        """Whether the instance *inst* is declared in a VHDL unit."""
        return self._linker._is_vhdl(inst)

    def matches(self, path: str, cells: Iterable[str], leaf: str, suffix: str) -> list[CellMatch]:
        """The :class:`CellMatch` of each of the instances *cells* that the
        cell *path* names. *suffix* is the rest of the object (``/A``) and
        *leaf* its pin: a flattened *path* (#351) that also reads as a parsed
        unit's *leaf*, or as several of *cells*, names none (#397)."""
        linker = self._linker
        if linker._has_entity_step(path):
            return []  # Quartus's name of another instance (#513)
        steps = _cell_steps(path) or [(path, "")]
        last = len(steps) - 1
        # Only `/` steps above the cell, none indexed: read by name.
        plain = (
            suffix.startswith("/")
            and ":" not in path
            and last == path.count("/")
            and not any(selects for _name, selects in steps[:-1])
        )
        wanted = sorted(set(cells))
        named = {steps[-1][0], "".join(steps[-1])}  # ``\\u_bb[0]`` too (#474)
        out: list[CellMatch] = []
        every = _every_copy(steps[:-1])
        chained = False
        for inst in wanted:
            node = linker.node_obj[inst]
            vhdl = linker._is_vhdl(inst)
            if not any(sdc_step_matches(node.name, name, vhdl) for name in named):
                continue
            own = linker._cell_chains(inst, [steps[-1]], 0) if plain else []
            if own:
                out.append(CellMatch(inst, True, {}, own[0][1][-1]))
            for via, selects in linker._cell_chains(inst, steps, last):
                chained = True
                if not own or len(via) != last:
                    out.append(self._chain(inst, via, selects, every))
        if chained:
            return out
        names = [name for name, _selects in steps]
        among = set(wanted)
        signals = linker._leaf_signals(_CONSTRAINS_QUERY_KINDS["pins"], leaf)

        def binds(chains: list[_Chain]) -> bool:
            return any(inst in among for inst, _v, _s in chains) or bool(
                linker._bind_register_chains(chains, signals)
            )

        # A glob names other instances only if they hold the pin (#418).
        glob = any(map(_is_glob_step, names))
        if (
            plain
            and not steps[-1][1]
            and all(map(linker._instances_named, names))
            and (not glob or linker._held_by_name(names, signals, wanted))
        ) or linker._path_chains(steps, binds if glob else None):
            return out  # names other instances: no flattened name
        ref = UnresolvedRef(
            src_id="",
            edge_kind=EdgeKind.CONSTRAINS,
            target_name=path + suffix,
            line_span=(0, 0),
            attrs={"query": "pins"},
        )
        found, _tried = linker._flat_lookup(ref, path, suffix, binds)
        return out + [
            self._chain(inst, via, sels, glob and not self._spells(path, via))
            for inst, via, sels in found
            if inst in among
        ]

    def flat_readings(self, pattern: str, query: str, is_start: Callable[[str], bool]) -> list[str]:
        """The paths the SDC object *pattern* of a *query* also reads as, as a
        flattened name, from an instance *is_start* is true for down (#647).
        Pass 2 reads a name as written first (``u_v/r`` for ``r`` of an instance
        ``u_v``), so it does not look for ``u/v/r`` where one is anywhere.
        Sorted; none for a glob."""
        linker = self._linker
        sep = object_separator(pattern)
        parts = split_sdc_path(pattern, sep)
        if _has_glob(pattern):
            return []
        tail = ""  # what follows the net's name in the object
        nets = None if query == "cells" else parts.pop()
        if nets is not None:
            if query == REGISTER_QUERY:
                if (cell := register_cell(nets)) is None and parts:
                    tail = f"/{nets}"
                    cell = register_cell(nets := parts.pop())
                name = cell["stem"] if cell is not None else nets
            else:
                name = _pin_leaf(nets)
            tail = nets[len(name) :] + tail
            nets = name
        path = "/".join(parts)
        folds = [("", nets)] if nets is None else [("", nets), *_folds(nets)]
        kinds = _CONSTRAINS_QUERY_KINDS["pins" if query == "pins" else "nets"]
        out: set[str] = set()
        for head, leaf in folds:
            whole = "/".join(filter(None, (path, head)))
            if not whole:
                continue
            signals = [] if leaf is None else linker._leaf_signals(kinds, leaf)
            for steps in [_cell_steps(whole) or [(whole, "")], *linker._flat_readings(whole)]:
                chains = [
                    (inst, via, sels)
                    for inst, via, sels in linker._path_chains(steps)
                    if is_start((*via, inst)[0])
                ]
                if chains and (leaf is None or linker._bind_register_chains(chains, signals)):
                    shown = "/".join(_shown_step(*step) for step in steps)
                    out.add(shown if leaf is None else f"{shown}/{leaf}{tail}")
        return sorted(out - {pattern})

    def _spells(self, path: str, via: tuple[str, ...]) -> bool:
        """Whether the part of the flattened cell *path* before its first
        glob spells all of the instance chain *via*, so the glob is in the
        name of the cell under it (``u_u_b*``, #477)."""
        if not via:
            return False
        head = re.split(r"[*?\[]", path, maxsplit=1)[0]
        return any(
            (inst, above) == (via[-1], via[:-1])
            for at, ch in enumerate(head)
            if ch in "/_" and at
            for steps in ([(head[:at], "")], *self._linker._flat_readings(head[:at]))
            for inst, above, _selects in self._linker._path_chains(steps)
        )

    @staticmethod
    def _chain(inst: str, via: tuple[str, ...], selects: _Selects, every: bool) -> CellMatch:
        attrs = {"via": list(via), **_element_attrs(selects[:-1])} if via else {}
        return CellMatch(inst, False, attrs, selects[-1], every)

    def same_name(self, nets: Iterable[str]) -> bool:
        """Whether *nets*, those one name may bind in a unit, are signals of
        different generate blocks: the graph does not say which one a block's
        instance sees. An `` `ifdef `` alternative is no other signal."""
        nodes = [self._linker.node_obj[net] for net in nets]
        signals = [n for n in nodes if n.kind is NodeKind.SIGNAL and not n.attrs.get("conditional")]
        return len(signals) > 1

    def splits(self, inst: str, net: str, select: _Select | None) -> bool:
        """Whether the elements *select* of the instance *inst* are only
        some of the iterations of a generate loop that declares *net*: each
        iteration has its own *net*, which the graph holds once. A net
        declared outside every loop is one net for all of them. An IR from
        before the INSTANCE ``loop_nets`` attr does not say, so its net is
        read as the innermost scope's."""
        if select is None:
            return False
        key, _label, ranges, valid = select
        if len(valid) == 1 if valid is not None else ranges and all(lo == hi for lo, hi in ranges):
            return False  # the only iteration there is
        attrs = self._linker.node_obj[inst].attrs
        scopes = [str(scope) for scope in attrs.get("generate") or ()]
        nets = attrs.get("loop_nets")
        name = self._linker.node_obj[net].name
        depth = len(scopes) if nets is None else int(nets.get(name, 0))
        loops = sum(scope.endswith("[]") for scope in scopes[:depth])
        indexes = key.strip("[]").split("][")  # the loops outermost first, then the array's
        return any(index != "*" for index in indexes[:loops])


def graph_cell_paths(g: nx.MultiDiGraph) -> CellPaths:
    """:class:`CellPaths` over a materialised graph."""
    if (lookups := kept(g)) is not None:
        return lookups.once(graph_cell_paths, lambda: _graph_cell_paths(g))
    return _graph_cell_paths(g)


def _graph_cell_paths(g: nx.MultiDiGraph) -> CellPaths:
    linker = _Linker([])
    for node_id, data in g.nodes(data=True):
        node = Node(
            id=node_id,
            kind=data["kind"],
            name=str(data["name"]),
            qualified_name=str(data.get("qualified_name") or ""),
            file=str(data.get("file") or ""),
            line_span=data.get("line_span", (0, 0)),
            language=data["language"],
            attrs=data["attrs"],
        )
        linker.node_obj[node_id] = node
        if is_named(node.attrs):  # as link_incremental seeds them
            linker.definitions[(node.kind, node.name)].append(node_id)
            linker.definitions_ci[(node.kind, vhdl_name(node.name))].append(node_id)
    scopes: defaultdict[str, list[tuple[str, str]]] = defaultdict(list)
    for src, dst, data in g.edges(data=True):
        if data["kind"] is EdgeKind.DECLARES:
            linker.children[src].append(linker.node_obj[dst])
            scopes[dst].append((src, data.get("unit", "")))
    for dst, rows in scopes.items():
        scope = declaring_scope(rows, None)
        if scope is not None:
            linker.parent[dst] = scope
    return CellPaths(linker)


def sql_cell_paths(conn: sqlite3.Connection) -> CellPaths:
    """:class:`CellPaths` over SQLite: the indexes the bounded linker (#119)
    reads lazily, with no file dirty."""
    from hdl_kgraph.graph import bounded_link

    clean: set[str] = set()
    linker = _Linker([])
    linker.node_obj = nodes = bounded_link._LazyNodeObj(conn, clean)
    linker.definitions = bounded_link._LazyDefs(conn, clean, ci=False)  # type: ignore[assignment]
    linker.definitions_ci = bounded_link._LazyDefs(conn, clean, ci=True)  # type: ignore[assignment]
    linker.children = bounded_link._LazyChildren(conn, clean, nodes)  # type: ignore[assignment]
    linker.parent = bounded_link._LazyParent(conn, clean)  # type: ignore[assignment]
    return CellPaths(linker)
