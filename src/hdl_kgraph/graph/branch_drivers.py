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

A cell without contents is the exception, as nothing says what it does: a stub, or one that
is not declared. It counts as a difference only if no clock of the other branches goes into
it. If another declaration of the cell has contents, they tell which clocks come through.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Collection, Container, Hashable, Iterable, Mapping
from functools import cached_property
from itertools import combinations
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
#: Nets one behind the other that are followed.
_MAX_NETS = 60
#: An input of logic that is no clock: a register, or the latch of a clock gate.
_HELD: Hashable = ("held",)


_INDEX_RE = re.compile(r"\[[^][]*\]")


class _Unknown(Exception):
    """The value may come from something that is not followed."""


class _Register(_Unknown):
    """The value comes from a register: a divided clock."""


class _Opaque(Exception):
    """The value comes out of a cell without contents. *clocks* go into it, or through it
    as another declaration of the cell tells if they are *exact*."""

    def __init__(self, clocks: Origin, exact: bool = False) -> None:
        super().__init__(clocks, exact)
        self.clocks = clocks
        self.exact = exact

    def may_be(self, other: _Opaque) -> bool:
        """Whether both may be the same clock."""
        if not self.clocks or not other.clocks:
            return True
        if self.exact and other.exact:
            return self.clocks == other.clocks
        return not self.clocks.isdisjoint(other.clocks)


def is_target(name: str, text: str | None) -> bool:
    """Whether the output connected to the expression *text* drives the net *name*, and
    does not only read it in an index (``q[i]``)."""
    left, last = text or name, ""
    while left != last:
        left, last = _INDEX_RE.sub(" ", left), left
    return re.search(rf"(?<![\w$]){re.escape(name)}(?![\w$])", left) is not None


def port_name(port: str) -> str:
    """The module and the name of the port with this id, without the file."""
    return port.rsplit("::", 1)[-1].partition("@")[0]


class Drivers:
    """Where nets get their values from. *bindings* are the connections ``(instance,
    formal, actual, confidence)`` of whole nets, *links* the ports and nets
    ``(formal, actual, outward)`` that are connected otherwise, *directions* those of the
    ports. *writers* gives the processes that drive a net, *clocked* are the registers,
    *pins* the nets on clock and reset pins, *clocks* those on clock pins, and *copies* the
    pairs of nets of an assign of one to the other."""

    def __init__(
        self,
        bindings: Iterable[tuple[str, str, str, float]],
        links: Iterable[tuple[str, str, bool]],
        directions: Mapping[str, str],
        writers: Callable[[str], Collection[Writer]],
        clocked: Container[str],
        pins: Collection[str],
        clocks: Collection[str],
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
        self._clocks = clocks
        self._ends: Container[str] = ()
        self._known: dict[tuple[str, tuple[str, ...]], Origin | Exception] = {}
        self._busy: list[str] = []
        self._shared: dict[Origin, Origin] = {}
        self._clocks_in: dict[Origin, Origin] = {}

    def on_pins(self, nets: Iterable[str]) -> set[str]:
        """Those of *nets* that are one net with a clock or a reset pin in some compile."""
        return {net for net in nets if self._one_net(net) in self._pin_nets}

    @cached_property
    def _one_net(self) -> Callable[[str], str]:
        from hdl_kgraph.graph.clocks import alias_uf

        find: Callable[[str], str] = alias_uf(self._pairs).find
        return find

    @cached_property
    def _pin_nets(self) -> set[str]:
        return set(map(self._one_net, self._pins))

    @cached_property
    def _clock_nets(self) -> set[str]:
        return set(map(self._one_net, self._clocks))

    @cached_property
    def _declared(self) -> dict[str, list[str]]:
        """The ports of one name of all the modules of one name."""
        found: dict[str, list[str]] = defaultdict(list)
        for port in sorted(self._directions):
            found[port_name(port)].append(port)
        return found

    @cached_property
    def _inputs(self) -> dict[str, list[str]]:
        """The nets on the inputs of each instance."""
        found: dict[str, list[str]] = defaultdict(list)
        for (inst, formal), actuals in sorted(self._actuals.items()):
            if self._directions.get(formal) not in _OUT:
                found[inst] += sorted(actuals)
        return found

    def alike(self, drivers: Iterable[Connection], ends: Container[str]) -> bool:
        """Whether a net has the same clock from each of its *drivers*. *ends* are
        the nets that branches drive."""
        self._ends = ends
        self._known.clear()
        found: dict[str, set[Hashable]] = defaultdict(set)
        cells: dict[str, list[_Opaque]] = defaultdict(list)
        for src, formal, net in drivers:
            try:
                if formal:
                    origins = [self._output(src, formal, ())]
                else:
                    writers = (w for w in self._writers(net) if w[0] == src)
                    origins = [self._process(writer, net, ()) for writer in writers]
                found[src].update(*origins)
            except _Opaque as cell:
                cells[src].append(cell)
            except _Unknown:
                return False
        different = {frozenset(origin) for origin in found.values()}
        if len(different) > 1 or frozenset() in different:
            return False
        clocks = [_Opaque(self._clocks_of(origin), True) for origin in different]
        clocks += [cell for src, each in cells.items() if src not in found for cell in each]
        return all(one.may_be(other) for one, other in combinations(clocks, 2))

    def _output(self, inst: str, formal: str, path: tuple[str, ...]) -> Origin:
        """What drives the output *formal* of *inst*, inside of it."""
        inside = (*path, inst)
        direction = self._directions.get(formal)
        if direction is not None and direction not in _OUT or len(path) >= _MAX_DEPTH:
            raise _Unknown
        try:
            origin = self._drivers(formal, inside)
            if origin and (self._clocks_of(origin) or not self._clocks_into(inst, path)):
                return origin
        except _Register:
            raise
        except _Unknown:
            if self._takes_a_clock(formal, inside) or not self._clocks_into(inst, path):
                raise
        for other in self._declared.get(port_name(formal), ()):
            if other == formal:
                continue
            try:
                clocks = self._clocks_of(self._drivers(other, inside))
            except _Register as register:
                raise _Unknown from register
            except (_Unknown, _Opaque):
                continue
            if clocks:
                raise _Opaque(clocks, exact=True)
        raise _Opaque(self._clocks_into(inst, path))

    def _is_clock(self, net: str) -> bool:
        return self._one_net(net) in self._clock_nets

    def _clocks_of(self, origin: Origin) -> Origin:
        """The clocks among the nets of *origin*."""
        if origin in self._clocks_in:
            return self._clocks_in[origin]
        found: set[Hashable] = set()
        for each in origin:
            if isinstance(each, tuple) and each[0] == "logic":
                found |= frozenset().union(*map(self._clocks_of, each[1]))
            elif isinstance(each, tuple) and each[0] == "net" and self._is_clock(each[2]):
                found.add(each)
        self._clocks_in[origin] = frozenset(found)
        return self._clocks_in[origin]

    def _clocks_into(self, inst: str, path: tuple[str, ...]) -> Origin:
        """The clocks on the inputs of *inst*."""
        found: set[Hashable] = set()
        for net in self._inputs.get(inst, ()):
            try:
                found |= self._clocks_of(self._net(net, path))
            except _Opaque as cell:
                found |= cell.clocks
            except _Unknown:
                if self._is_clock(net):
                    found.add(("net", path, net))
        return frozenset(found)

    def _takes_a_clock(self, net: str, path: tuple[str, ...]) -> bool:
        """Whether any logic leads from a clock, or from what is not followed, to *net*
        inside of the instance *path*."""
        pending, seen = [(net, path)], {(net, path)}
        while pending:
            net, at = pending.pop()
            if net in self._partly or len(at) > _MAX_DEPTH:
                return True
            fresh: list[tuple[str, tuple[str, ...]]] = []
            if self._directions.get(net) in _IN:
                if len(at) == len(path):
                    if any(map(self._is_clock, self._on_input(net, at))):
                        return True
                    continue
                fresh += [(actual, at[:-1]) for actual in self._on_input(net, at)]
            for proc, _attrs, refs in self._writers(net):
                if proc in self._clocked:
                    return True
                fresh += [(dst, at) for kind, dst, _name, _c in refs if kind is EdgeKind.READS]
            fresh += [(f, (*at, i)) for i, f in self._outputs.get(net, ()) if i != at[-1]]
            pending += [each for each in fresh if each not in seen]
            seen.update(fresh)
        return False

    def _on_input(self, formal: str, path: tuple[str, ...]) -> set[str]:
        """What the instance *path* has on its input *formal*, which may be that of
        another declaration of its module."""
        if actuals := self._actuals.get((path[-1], formal)):
            return actuals
        others = self._declared.get(port_name(formal), ())
        return set().union(*(self._actuals.get((path[-1], other), ()) for other in others))

    def _net(self, net: str, path: tuple[str, ...]) -> Origin:
        """The origins of *net* in the instance *path*, which starts in the module of
        the net in question."""
        if (net, path) not in self._known:
            if len(self._busy) >= _MAX_NETS:
                raise _Unknown
            self._known[net, path] = _Unknown()  # for a loop
            self._busy.append(net)
            try:
                origin = self._follow(net, path)
                # Equal ones are one object: a comparison need not look into them.
                self._known[net, path] = self._shared.setdefault(origin, origin)
            except (_Unknown, _Opaque) as unknown:
                self._known[net, path] = unknown
            finally:
                self._busy.pop()
        known = self._known[net, path]
        if isinstance(known, Exception):
            raise known
        return known

    def _follow(self, net: str, path: tuple[str, ...]) -> Origin:
        if net in self._ends:
            return frozenset({("net", path, net)})
        if self._directions.get(net) in _IN and path:
            actuals = self._on_input(net, path)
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
            raise _Register  # of which clock, and which register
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
