"""Whether the branches that drive a clock net make a difference (#689).

A clock gate is often written once per library, each in an `` `ifdef `` branch::

    `ifdef FPGA
      BUFGCE u(.I(clk), .CE(en), .O(gclk));
    `else
      assign gclk = clk & en_latch;
    `endif

``gclk`` is gated from ``clk`` in both, so one analysis is enough. :class:`Drivers`
follows each driver of such a net back to the nets of its own module, through copies,
gates, ``?:`` and the instances between. What it says holds in every instance of the
module and whatever other branches are taken: another net that branches drive is an end.
Whatever it does not know for certain counts as a difference, which costs an analysis.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Collection, Container, Hashable, Iterable, Mapping
from typing import TYPE_CHECKING, Any

from hdl_kgraph.schema import EdgeKind

if TYPE_CHECKING:
    from hdl_kgraph.graph.branch_compiles import Connection

#: ``(process, attrs, refs)`` of a process that drives a net, the *refs* its DRIVES and
#: READS edges as ``(kind, net, name, confidence)``.
Writer = tuple[str, Mapping[str, Any], Collection[tuple[EdgeKind, str, str, float]]]
#: Where a net gets its value from, one entry per driver.
Origin = frozenset[Hashable]

_OUT = ("output", "out", "buffer")
_IN = ("input", "in")
#: The processes that only pass their inputs on.
_ASSIGNS = ("continuous_assign", "gate")
#: Instances one in the other that are followed.
_MAX_DEPTH = 8
#: An input of logic that is no clock: a register, or the latch of a clock gate.
_HELD: Hashable = ("held",)


_INDEX_RE = re.compile(r"\[[^][]*\]")


class _Unknown(Exception):
    """The value may come from something that is not followed."""


def is_target(name: str, text: str | None) -> bool:
    """Whether the output connected to the expression *text* drives the net *name*, and
    does not only read it in an index (``q[i]``)."""
    left, last = text or name, ""
    while left != last:
        left, last = _INDEX_RE.sub(" ", left), left
    return re.search(rf"(?<![\w$]){re.escape(name)}(?![\w$])", left) is not None


class Drivers:
    """Where nets get their values from. *bindings* are the connections ``(instance,
    formal, actual, confidence)`` of whole nets, *links* the ports and nets
    ``(formal, actual, outward)`` that are connected otherwise, *directions* those of the
    ports. *writers* gives the processes that drive a net, *clocked* are the registers,
    *pins* the nets on clock and reset pins and *copies* the pairs of nets of an assign
    of one to the other."""

    def __init__(
        self,
        bindings: Iterable[tuple[str, str, str, float]],
        links: Iterable[tuple[str, str, bool]],
        directions: Mapping[str, str],
        writers: Callable[[str], Collection[Writer]],
        clocked: Container[str],
        pins: Collection[str],
        copies: Iterable[tuple[str, str]],
    ) -> None:
        self._outputs: dict[str, set[tuple[str, str]]] = defaultdict(set)
        self._actuals: dict[tuple[str, str], set[str]] = defaultdict(set)
        pairs = list(copies)
        self._partly: set[str] = set()
        for formal, actual, outward in links:
            pairs.append((formal, actual))
            if outward:
                self._partly.add(actual)
        for inst, formal, actual, _conf in bindings:
            pairs.append((formal, actual))
            self._actuals[inst, formal].add(actual)
            if directions.get(formal, "") not in _IN:
                self._outputs[actual].add((inst, formal))
        self._directions = directions
        self._pairs = pairs
        self._writers = writers
        self._clocked = clocked
        self._pins = pins
        self._ends: Container[str] = ()
        self._one_net: Callable[[str], str] | None = None
        self._clock_nets: set[str] = set()

    def on_pins(self, nets: Iterable[str]) -> set[str]:
        """Those of *nets* that are one net with a clock or a reset pin in some compile."""
        if self._one_net is None:
            from hdl_kgraph.graph.clocks import alias_uf

            self._one_net = alias_uf(self._pairs).find
            self._clock_nets = set(map(self._one_net, self._pins))
        find = self._one_net
        return {net for net in nets if find(net) in self._clock_nets}

    def alike(self, drivers: Iterable[Connection], ends: Container[str]) -> bool:
        """Whether a net has the same clock from each of its *drivers*. *ends* are
        the nets that branches drive."""
        self._ends = ends
        found: dict[str, set[Hashable]] = defaultdict(set)
        try:
            for src, formal, net in drivers:
                if formal:
                    found[src] |= self._output(src, formal, ())
                    continue
                for writer in self._writers(net):
                    if writer[0] == src:
                        found[src] |= self._process(writer, net, ())
        except _Unknown:
            return False
        first, *others = map(frozenset, found.values())
        return bool(first) and all(other == first for other in others)

    def _output(self, inst: str, formal: str, path: tuple[str, ...]) -> Origin:
        """What drives the output *formal* of *inst*, inside of it; nothing for the
        port of a black box."""
        if self._directions.get(formal) not in _OUT or len(path) >= _MAX_DEPTH:
            raise _Unknown
        return self._drivers(formal, (*path, inst))

    def _net(self, net: str, path: tuple[str, ...]) -> Origin:
        """The origins of *net* in the instance *path*, which starts in the module of
        the net in question."""
        if net in self._ends:
            return frozenset({("net", path, net)})
        if self._directions.get(net) in _IN and path:
            actuals = self._actuals.get((path[-1], net), ())
            if len(actuals) != 1:
                raise _Unknown
            return self._net(next(iter(actuals)), path[:-1])
        return self._drivers(net, path) or frozenset({("net", path, net)})

    def _drivers(self, net: str, path: tuple[str, ...]) -> Origin:
        if net in self._partly or self._directions.get(net, "in") not in (*_IN, *_OUT):
            raise _Unknown
        found: set[Hashable] = set()
        for writer in self._writers(net):
            found |= self._process(writer, net, path)
        for inst, formal in self._outputs.get(net, ()):
            if path and inst == path[-1]:
                continue
            found |= self._output(inst, formal, path)
        return frozenset(found)

    def _process(self, writer: Writer, net: str, path: tuple[str, ...]) -> Origin:
        """What the process *writer* gives *net*."""
        proc, attrs, refs = writer
        if proc in self._clocked:
            raise _Unknown  # a divided clock: of which clock, and which register
        written = [name for kind, dst, name, _c in refs if kind is EdgeKind.DRIVES and dst == net]
        assigns = [a for a in attrs.get("assigns") or () if a[0] in written]
        if (
            attrs.get("style") not in _ASSIGNS
            or attrs.get("cond_generate")
            or attrs.get("part_copies")
            or attrs.get("parts")  # bits of a net
            or len(written) != 1
            or len(assigns) != 1
            or len(assigns[0]) > 3
            and assigns[0][3]
        ):
            raise _Unknown
        nets: dict[str, set[str]] = defaultdict(set)
        for kind, dst, name, _conf in refs:
            if kind is EdgeKind.READS:
                nets[name].add(dst)
        _lhs, how, reads, *_rest = assigns[0]

        def read(name: str) -> str:
            if len(nets[name]) != 1:
                raise _Unknown
            return next(iter(nets[name]))

        def origin(name: str) -> Origin:
            return self._input(read(name), path)

        if how == "copy" and [written[0], *reads] in (attrs.get("net_aliases") or ()):
            return self._net(read(reads[0]), path)
        if how != "logic" or not reads:
            raise _Unknown
        # Which input lets the others pass matters where a constraint ties it.
        drops = frozenset(
            (origin(name), value, frozenset(map(origin, dropped)))
            for name, value, dropped in attrs.get("select_drops") or ()
        )
        return frozenset({("logic", frozenset(map(origin, reads)), drops)})

    def _input(self, net: str, path: tuple[str, ...]) -> Origin:
        """The origins of a net that the logic of an assign reads."""
        writers = self._writers(net)
        if writers and not self._outputs.get(net) and not self.on_pins((net,)):
            styles = {w[1].get("style") for w in writers if w[0] not in self._clocked}
            if styles.isdisjoint(_ASSIGNS):
                return frozenset({_HELD})
        return self._net(net, path)
