"""Modules whose instances a CDC verdict has to tell apart (#656).

Aliasing is name-level: a module has one node per port, so its instances on one
clock share the nets they are connected to. A verdict that rests on such a net
is one for all of them, and a synchronizer cell used well in one place hid that
it is used badly in another: with logic in front of it, or, for a one-flop cell,
without a second flop behind it.

:func:`settle` finds these modules from the verdicts themselves. The classifier
records the nets whose drivers or readers it asks for
(:attr:`~hdl_kgraph.graph.synchronizers._Classifier.asked`). Where such a net is
*joined* by a port whose instances are connected to different things, and what
is asked for lies outside the module, the answer mixes the instances: the module
is analysed per instance (:func:`~hdl_kgraph.graph.clocks.instance_contexts`),
like one on two clocks, and the crossings are judged again, until no verdict
rests on a joined net. A net joined by an output port is no such net for its
drivers: they are inside the module, the same for every instance.

What cannot be told apart (more instances than
:data:`~hdl_kgraph.graph.clocks.MAX_CONTEXTS`, or a port with more
`` `ifdef `` branches in one instance than are analysed apart, #640) stays
joined, and gets the strictest verdict:
:func:`~hdl_kgraph.graph.synchronizers.classify_with_reasons` with
:attr:`Settled.joined`.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from hdl_kgraph.graph import clocks, synchronizers
from hdl_kgraph.graph.bit_reach import BitReach


@dataclass
class Analysis:
    """The crossings of one view (:func:`~hdl_kgraph.graph.clocks.cdc_analysis`),
    and what the report reads of the SDC objects resolved in it."""

    crossings: list[clocks.Crossing]
    index: clocks.CdcIndex
    safe: clocks.DeclaredSafe
    objects: clocks.SdcObjects
    half_ids: set[str]
    matched: set[tuple[str, str]]
    case_ambiguous: dict[tuple[str, str], list[str]]
    bits: BitReach
    #: The ties that do not hold, and why (:func:`~hdl_kgraph.graph.ties.not_held`, #657).
    unheld: dict[tuple[str, str], str]


@dataclass
class Settled:
    """The view the crossings are judged in and its :class:`Analysis`; the
    modules analysed per instance for the verdicts alone, and the questions
    whose answer still mixes instances."""

    view: clocks.AliasView
    analysis: Analysis
    cells: frozenset[str] = frozenset()
    joined: frozenset[synchronizers.Question] = frozenset()
    #: What :func:`settle` split; :attr:`cells` are these and the modules above.
    apart: frozenset[str] = frozenset()


def _asked(found: Analysis, facts: Any, joined: _JoinedNets) -> set[synchronizers.Question]:
    """What the verdicts on the crossings *found* rest on, and what the crossings do that
    exist through a port that joins nets of *joined*, only."""
    classifier = synchronizers._Classifier(found.index, facts, clocks.base_id, bits=found.bits)
    classifier.asked = set()
    open_: list[clocks.Crossing] = []
    for crossing in found.crossings:
        if not joined.crosses(*crossing[:2], crossing[3]):
            classifier.launchers(crossing[0])
        sync = classifier.classify(crossing)
        if sync is None or synchronizers.is_unsynchronized(sync):
            open_.append(crossing)
    for c in open_:
        if (
            classifier.async_fifo(*c) is None
            and classifier.handshake(c[0], c[3], c[2], c[4]) is None
        ):
            classifier.inverted(c)
    return classifier.asked


class _JoinedNets:
    """The nets of *view* that ports join whose instances are connected to
    different things: nets, parts of a net, expressions, or nothing."""

    def __init__(
        self,
        view: clocks.AliasView,
        index: Any,
        bindings: list[clocks.Binding],
        linked: Iterable[clocks.SelectBinding],
        hierarchy: Callable[[], clocks.Hierarchy],
    ) -> None:
        self._index = index
        ctx = view.contexts
        linked = list(linked)
        marks = sorted({(inst, formal) for inst, formal, *_rest in linked})
        every = [*bindings, *(self._own(inst, formal) for inst, formal in marks)]
        opened = clocks.unbound_formals(every, hierarchy)(sorted({b[1] for b in every}))
        every += opened
        if ctx is not None:
            every = ctx.bindings(every)
        actuals: dict[str, set[str]] = defaultdict(set)
        takers: dict[tuple[str, str], set[str]] = defaultdict(set)
        for n, (inst, formal, actual, _conf) in enumerate(every):
            # An actual of its own is another one in each copy of the instance.
            own = actual.startswith(clocks._LINK_MARK)
            actuals[formal].add(f"{actual}{clocks._LINK_MARK}{n}" if own else actual)
            if not own:
                takers[formal, actual].add(inst)
        #: The nets as they are with the joining ports cut.
        self._pieces = clocks.alias_uf(
            (formal, next(iter(nets))) for formal, nets in actuals.items() if len(nets) == 1
        )
        for net, other in clocks.named_twice(every):  # #571
            self._pieces.union(net, other)
        find = self._pieces.find
        #: net -> its joining ports, each with the nets of its instances
        self.ports: dict[str, list[tuple[str, set[str]]]] = defaultdict(list)
        for formal, nets in actuals.items():
            outside = {find(net) for net in nets} if len(nets) > 1 else set()
            if len(outside) > 1:
                self.ports[view.find(formal)].append((formal, outside))
        #: net -> the ports several instances are connected to it, or to a part
        #: of it (#685), with
        self.feeds: dict[str, set[str]] = defaultdict(set)
        parts = [(inst, formal, net, conf) for inst, formal, net, conf, out in linked if not out]
        for inst, formal, actual, _conf in parts if ctx is None else ctx.bindings(parts):
            takers[formal, actual].add(inst)
        for (formal, actual), insts in takers.items():
            if len(insts) > 1:
                self.feeds[view.find(actual)].add(formal)

        self._hierarchy = hierarchy
        #: The nets of packages and of ``$unit`` (#573), one for every instance.
        self.shared = {view.find(net) for net in hierarchy().shared_nets()}
        self._above: dict[str, list[tuple[str, str]]] = {}
        self._counts: dict[str, dict[str, int]] = {}

    def _instances(self, unit: str) -> list[tuple[str, str]]:
        """``(instance, the unit it is in)`` of the module or architecture *unit*."""
        if unit not in self._above:
            h = self._hierarchy()
            units = [unit, *h.implemented([unit]).get(unit, [])]
            insts = sorted({i for found in h.instances_of(units).values() for i in found})
            parents = h.declarers(insts)
            self._above[unit] = [(i, p) for i in insts for p in parents.get(i, ())]
        return self._above[unit]

    def _copies(self, unit: str) -> dict[str, int]:
        """How often each top level of the design has *unit*."""
        if unit not in self._counts:
            self._counts[unit] = {}  # in a module that holds itself
            above = self._instances(unit)
            out: dict[str, int] = defaultdict(int, {} if above else {unit: 1})
            for _inst, parent in above:
                for top, count in self._copies(parent).items():
                    out[top] += count
            self._counts[unit] = out
        return self._counts[unit]

    def _several(self, member: str, unit: str) -> set[str]:
        """What to split for one *member* of *unit* per instance: *member* and the
        instances it is under, each if its unit has several instances."""
        found: set[str] = set()
        seen: set[str] = set()
        todo = [(member, unit)]
        while todo:
            node, scope = todo.pop()
            above = self._instances(scope)
            if len(above) > 1:
                found.add(node)
            if scope not in seen:
                seen.add(scope)
                todo += above
        return found

    def _on_shared(self, name: str, question: str) -> set[str]:
        """Nodes of the modules to split where a process on the net *name* of a
        package stands for one in each of several instances (#573): there is no
        port that tells them apart."""
        if name not in self.shared:
            return set()
        ends = self._index.drivers if question == "drivers" else self._index.readers
        pseudo = self._index.links.keys() | self._index.expressions.keys()
        members: set[str] = set()
        for proc in ends.get(name, ()):
            if proc not in pseudo:
                path = clocks.ctx_path(proc)
                members.add(clocks.step_id(path[0]) if path else clocks.base_id(proc))
        found: set[str] = set()
        for member, units in self._hierarchy().declarers(members).items():
            for unit in units:
                if max(self._copies(unit).values(), default=0) > 1:
                    found |= self._several(member, unit)
        return found

    @staticmethod
    def _own(inst: str, formal: str) -> clocks.Binding:
        mark = clocks._LINK_MARK
        return inst, formal, f"{mark}{inst}{mark}{formal}", 1.0

    def mixing(self, name: str, question: str) -> set[str]:
        """The ports that make the answer to a question one for several
        instances which differ in it, and what :meth:`_on_shared` finds."""
        if question == "shape":
            # Two nets of a process that only a port joins read as one.
            roots: dict[str, set[str]] = defaultdict(set)
            for table in (self._index.reads, self._index.drives):
                for root, _conf, net in table.get(name, ()):
                    if root in self.ports:
                        roots[root].add(self._pieces.find(net))
            return {
                formal
                for root, pieces in roots.items()
                if len(pieces) > 1
                for formal, _outside in self.ports[root]
            }
        if question == "fanout":
            return self.feeds.get(name, set()) | self._on_shared(name, question)
        ports = self.ports.get(name, [])
        if question == "net":
            return {formal for formal, _outside in ports}
        shared = self._on_shared(name, question)
        if not ports:
            return shared
        ends, table = (
            (self._index.drivers, self._index.drives)
            if question == "drivers"
            else (self._index.readers, self._index.reads)
        )
        pseudo = self._index.links.keys() | self._index.expressions.keys()
        where: set[str] = set()  # the pieces with a process
        linked: set[str] = set()  # those with a part of a net or an expression
        for proc in ends.get(name, ()):
            for root, _conf, net in table.get(proc, ()):
                if root == name:
                    (linked if proc in pseudo else where).add(self._pieces.find(net))
        where |= linked
        return shared | {
            formal
            for formal, outside in ports
            if where & outside or self._pieces.find(formal) in linked
        }

    def crosses(self, sig: str, driver: str, reader: str) -> bool:
        """Whether *driver* reaches *reader* on *sig* whatever ports join, or
        *reader* is behind such a port, and so on the nets of every instance.
        Behind the output of a shared buffer it gets the data of one of them."""
        ports = self.ports.get(sig)
        if not ports:
            return True
        find = self._pieces.find
        real = {find(formal) for formal, _outside in ports}
        real |= {find(n) for root, _c, n in self._index.drives.get(driver, ()) if root == sig}
        nets = (n for root, _c, n in self._index.reads.get(reader, ()) if root == sig)
        return not real.isdisjoint(map(find, nets))

    def questions(self) -> Iterable[tuple[str, str]]:
        """Every question about the joined nets."""
        for net in self.ports:
            yield net, "drivers"
            yield net, "readers"
        for net in self.feeds:
            yield net, "fanout"
        for net in self.shared:
            yield net, "drivers"
            yield net, "readers"


def settle(
    view: clocks.AliasView,
    rebuild: Callable[[list[str]], clocks.AliasView],
    analyse: Callable[[clocks.AliasView], Analysis],
    bindings: list[clocks.Binding],
    linked: list[clocks.SelectBinding],
    facts: Any,
    hierarchy: Callable[[], clocks.Hierarchy],
    split_before: Iterable[str] = (),
) -> Settled:
    """*view*, with the modules the verdicts on the crossings have to tell apart
    analysed per instance. *rebuild* makes the view with these modules, *analyse*
    judges the crossings of a view, *linked* are the ports connected to a part
    of a net or an expression, *split_before* the modules another compile of the
    design (#639) needed apart. A design where no net is joined pays for one look
    at its ports."""
    known = view.contexts.paths.keys() if view.contexts is not None else frozenset()
    apart = set(split_before)
    if apart:
        view = rebuild(sorted(apart))
    while True:
        found = analyse(view)
        cells = view.contexts.paths.keys() - known if view.contexts is not None else ()
        settled = Settled(view, found, frozenset(cells), apart=frozenset(apart))
        joined = _JoinedNets(view, found.index, bindings, linked, hierarchy)
        if not any(joined.mixing(*question) for question in joined.questions()):
            return settled
        asked = _asked(found, facts, joined)
        mixed = {q: mixing for q in asked if (mixing := joined.mixing(*q))}
        split = {clocks.base_id(p) for mixing in mixed.values() for p in mixing}
        declarers = hierarchy().declarers(sorted(split))
        modules = {m for found_in in declarers.values() for m in found_in}
        units = hierarchy().implemented(sorted(modules))
        modules = {m for unit in modules for m in units.get(unit, [unit])}
        if modules <= apart:
            settled.joined = frozenset(mixed)
            return settled
        apart |= modules
        del found, settled, joined  # large, and not needed beside the next ones
        view = rebuild(sorted(apart))


def launch_names(
    crossings: Iterable[clocks.Crossing],
    index: clocks.CdcIndex,
    view: clocks.AliasView,
    h: clocks.Hierarchy,
    qual_of: Callable[[str], str],
    instance: Callable[[str], str | None],
) -> list[str | None]:
    """The :attr:`~hdl_kgraph.graph.clocks.CdcSuspect.cell` of each of *crossings*:
    the qualified name of its :func:`_launch_net` with its generate blocks
    (``top.gg.a_q``, #476), which nets of two blocks can share, and with its
    instance path when it is a per-instance copy. Shared by both builders."""
    nets = [_launch_net(index, view, sig, proc) for sig, _d, _r, proc, _rr, _c in crossings]
    infos = h.step_infos({clocks.base_id(net) for net in nets if net is not None})

    def named(net_id: str) -> str:
        qual, info = qual_of(net_id), infos.get(net_id)
        if info is None or not info[4] or not qual.endswith(f".{info[0]}"):
            return qual
        return ".".join([qual[: -len(info[0]) - 1], *info[4], info[0]])

    return [None if n is None else clocks.launcher_label(n, named, instance) for n in nets]


def _launch_net(
    index: clocks.CdcIndex, view: clocks.AliasView, sig: str, reader: str
) -> str | None:
    """The net the crossing
    *sig* is launched on, as its driver names it, where *reader* is in a module
    of :attr:`~hdl_kgraph.graph.clocks.CdcIndex.cells`. The bus of a bit select
    (``.d(q[0])``) is that net, not the port."""
    ctx = view.contexts
    if ctx is None or ctx.owner.get(clocks.base_id(reader)) not in index.cells:
        return None
    seen: set[str] = set()
    while sig not in seen:
        seen.add(sig)
        drivers = index.drivers.get(sig, [])
        if len(drivers) != 1 or drivers[0] not in index.links:
            break
        sig = index.links[drivers[0]][0]
    names = [net for p in drivers for root, _c, net in index.drives.get(p, ()) if root == sig]
    return min(names, default=sig)
