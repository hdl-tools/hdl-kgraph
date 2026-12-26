"""What the analyses read of a graph again and again, kept while it does not change (#793).

The whole-design analyses ask one graph the same questions many times: every edge of some
kinds, the ports of a module by name, the port bindings. Each answer is a walk over the
design. Within :func:`unchanged` an answer is read once:

    with unchanged(graph):
        ...  # nothing here adds, removes or edits a node or an edge of *graph*

Outside of it, and for any other graph (a restricted view of *graph* too), every question
is answered from the graph as it is, so nobody has to know about this module to be right.
What is kept belongs to the thread that asked, and goes with the ``with`` block.
"""

from __future__ import annotations

import functools
from collections import defaultdict
from collections.abc import Callable, Hashable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, TypeVar

import networkx as nx

from hdl_kgraph.schema import EdgeKind, NodeKind

T = TypeVar("T")

#: ``(source, target, data)``
GraphEdge = tuple[str, str, dict[str, Any]]


class Lookups:
    """What was read of the graph *g*."""

    def __init__(self, g: nx.MultiDiGraph) -> None:
        self.g = g
        #: kind -> ``(place in the order of g.edges, edge)``
        self._edges: dict[EdgeKind, list[tuple[int, GraphEdge]]] | None = None
        self._units: dict[str, list[str]] | None = None
        self._ports: dict[str, dict[str, list[str]]] = {}
        self._others: dict[tuple[EdgeKind, bool], dict[str, list[str]]] = {}
        self._answers: dict[Hashable, Any] = {}

    def edges(self, kinds: Iterable[EdgeKind]) -> list[GraphEdge]:
        """The edges of *kinds*, in the order of ``g.edges``."""
        if self._edges is None:
            held: dict[EdgeKind, list[tuple[int, GraphEdge]]] = defaultdict(list)
            for at, edge in enumerate(self.g.edges(data=True)):
                held[edge[2]["kind"]].append((at, edge))
            self._edges = dict(held)
        rows = [self._edges.get(kind, []) for kind in dict.fromkeys(kinds)]
        if len(rows) == 1:
            return [edge for _at, edge in rows[0]]
        merged = sorted((row for some in rows for row in some), key=lambda row: row[0])
        return [edge for _at, edge in merged]

    def formals(self, inst: str, port: str) -> list[str]:
        """The ports called *port* of the modules that *inst* is an instance of."""
        if self._units is None:
            held: dict[str, list[str]] = defaultdict(list)
            for src, unit, _data in self.edges([EdgeKind.INSTANTIATES]):
                held[src].append(unit)
            self._units = dict(held)
        return [found for unit in self._units.get(inst, ()) for found in self._named(unit, port)]

    def _named(self, unit: str, name: str) -> Sequence[str]:
        """The ports called *name* that *unit* declares."""
        if unit not in self._ports:
            held: dict[str, list[str]] = defaultdict(list)
            for _, child, data in self.g.out_edges(unit, data=True):
                node = self.g.nodes[child]
                if data["kind"] is EdgeKind.DECLARES and node["kind"] is NodeKind.PORT:
                    held[node["name"]].append(child)
            self._ports[unit] = dict(held)
        return self._ports[unit].get(name, ())

    def others(self, kind: EdgeKind, outgoing: bool) -> dict[str, list[str]]:
        """The nodes at the other end of the edges of *kind* that leave a node, or that
        enter it, sorted, by the node."""
        if (kind, outgoing) not in self._others:
            held: dict[str, set[str]] = defaultdict(set)
            for src, dst, _data in self.edges([kind]):
                held[src if outgoing else dst].add(dst if outgoing else src)
            self._others[kind, outgoing] = {node: sorted(ends) for node, ends in held.items()}
        return self._others[kind, outgoing]

    def once(self, question: Hashable, ask: Callable[[], T]) -> T:
        """What *ask* answered to *question* the first time."""
        if question not in self._answers:
            self._answers[question] = ask()
        answer: T = self._answers[question]
        return answer


_KEPT: ContextVar[tuple[Lookups, ...]] = ContextVar("graph_lookups", default=())


def kept(g: nx.MultiDiGraph) -> Lookups | None:
    """The :class:`Lookups` of *g*, if it is :func:`unchanged` here."""
    return next((lookups for lookups in _KEPT.get() if lookups.g is g), None)


def edges_of(g: nx.MultiDiGraph, *kinds: EdgeKind) -> list[GraphEdge]:
    """The edges of *g* that are of one of *kinds*, in the order of ``g.edges``."""
    if (lookups := kept(g)) is not None:
        return lookups.edges(kinds)
    wanted = set(kinds)
    return [(u, v, d) for u, v, d in g.edges(data=True) if d["kind"] in wanted]


@contextmanager
def unchanged(g: nx.MultiDiGraph) -> Iterator[None]:
    """Nothing changes *g* until this ends, so that it is read once."""
    if kept(g) is not None:
        yield
        return
    size = g.number_of_nodes(), g.number_of_edges()
    token = _KEPT.set((*_KEPT.get(), Lookups(g)))
    try:
        yield
    finally:
        _KEPT.reset(token)
    assert size == (g.number_of_nodes(), g.number_of_edges()), "the graph has changed"


def read_once(read: Callable[..., list[T]]) -> Callable[..., list[T]]:
    """*read*, a function of a graph and of hashable arguments that lists something of it,
    asked once per :func:`unchanged` graph. Each caller has a list of its own."""

    @functools.wraps(read)
    def reader(g: nx.MultiDiGraph, *args: Hashable, **kwargs: Hashable) -> list[T]:
        lookups = kept(g)
        if lookups is None:
            return read(g, *args, **kwargs)
        question = (read, args, tuple(sorted(kwargs.items())))
        return list(lookups.once(question, lambda: read(g, *args, **kwargs)))

    return reader
