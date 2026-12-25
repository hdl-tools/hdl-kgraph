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
drivers: they are inside the module, the same for every instance. The crossings
themselves rest on their drivers: one that gets there in no instance, but into one and
out of another, makes a crossing that is none, or has the wrong driver
(:meth:`_JoinedNets.strangers`, #723).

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
from hdl_kgraph.graph.port_expressions import EXPR_SEP

#: How many ways into a crossing are looked at one by one. With more, the instances of
#: the modules on them are told apart unseen, whether a wrong driver is there or not.
MAX_WAYS = 10_000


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
    """What the verdicts on the crossings *found* rest on, what the crossings do that
    exist through a port that joins nets of *joined*, only, and the drivers that some of
    them have only because these are one net for all instances (#723)."""
    classifier = synchronizers._Classifier(found.index, facts, clocks.base_id, bits=found.bits)
    classifier.asked = set()
    open_: list[clocks.Crossing] = []
    for crossing in found.crossings:
        if not joined.crosses(*crossing[:2], crossing[3]):
            classifier.launchers(crossing[0])
        classifier.asked |= joined.strangers(crossing)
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
        used: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        takers: dict[tuple[str, str], set[str]] = defaultdict(set)
        for n, (inst, formal, actual, _conf) in enumerate(every):
            # An actual of its own is another one in each copy of the instance.
            own = actual.startswith(clocks._LINK_MARK)
            net = f"{actual}{clocks._LINK_MARK}{n}" if own else actual
            actuals[formal].add(net)
            used[formal][inst].add(net)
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
        self._outside = {f: nets for ports in self.ports.values() for f, nets in ports}
        #: joining port -> instance -> the nets it is connected to there
        self._used = {
            formal: {inst: {find(net) for net in nets} for inst, nets in used[formal].items()}
            for formal in self._outside
        }
        self._ends: dict[str, set[str]] = defaultdict(set)  # net -> the joining ports on it
        for formal, outside in self._outside.items():
            for net in (find(formal), *outside):
                self._ends[net].add(formal)
        self._views: dict[tuple[str, str], frozenset[str]] = {}
        self._walked: set[tuple[str, str]] = set()  # by :meth:`strangers`
        #: By :meth:`strangers`: net -> its pieces that such a driver is on.
        self._foreign: dict[str, set[str]] = defaultdict(set)
        self._launching: dict[tuple[str, str], set[str]] = {}
        #: net -> the ports several instances are connected to it, or to a part
        #: of it (#685), with
        self.feeds: dict[str, set[str]] = defaultdict(set)
        #: ``(source, target, outward)`` of the links of a part of a net -> their instances
        self._linking: dict[tuple[str, str, bool], set[str]] = defaultdict(set)
        for out in (False, True):
            ends = [(inst, formal, net, conf) for inst, formal, net, conf, o in linked if o is out]
            for inst, formal, net, _conf in ends if ctx is None else ctx.bindings(ends):
                self._linking[(formal, net, True) if out else (net, formal, False)].add(inst)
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
        if question == "launch":
            return self._between(name) or self.mixing(name, "drivers")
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

    def _between(self, name: str) -> set[str]:
        """The ports that join a driver which :meth:`strangers` found on the net *name*
        with nets that it does not reach (#723)."""
        foreign = self._foreign[name]
        return {
            formal
            for formal, outside in self.ports.get(name, ())
            if len({frozenset(foreign & self._seen_from(net, formal)) for net in outside}) > 1
        }

    def _seen_from(self, net: str, by: str = "") -> frozenset[str]:
        """The nets that are *net* for some instance: into a module by a port and out
        of it by another one, not back by the same into a second instance. *by* is the
        port that leads to *net*."""
        if (net, by) not in self._views:
            seen, todo = {(net, by)}, [(net, by)]
            while todo:
                at, last = todo.pop()
                for port in self._ends.get(at, ()):
                    if port == last:
                        continue
                    inside = self._pieces.find(port)
                    for step in self._outside[port] if inside == at else (inside,):
                        if (step, port) not in seen:
                            seen.add((step, port))
                            todo.append((step, port))
            self._views[net, by] = frozenset(at for at, _last in seen)
        return self._views[net, by]

    def strangers(self, crossing: clocks.Crossing) -> set[synchronizers.Question]:
        """The nets on the way into *crossing* that have a driver which does not get
        there in any instance: what it brings is of another one (#723). It counts only if
        that is a register which could be named instead of the right ones: no constant, no
        input of the design, and no register that gets there on another way.
        A way leaves a module by the instance it came in by. With more than
        :data:`MAX_WAYS` of them the instances are left out, and every net on the way is
        asked for."""
        sig, _driver, _launch, reader, domain, _conf = crossing
        index, find = self._index, self._pieces.find
        reads = {find(n) for root, _c, n in index.reads.get(reader, ()) if root == sig}
        if all((net, domain) in self._walked for net in reads):
            return set()
        self._walked |= {(net, domain) for net in reads}
        todo: list[tuple[str, str, tuple[str, ...]]] = [(sig, net, ()) for net in reads]
        seen = set(todo)
        depth = clocks.MAX_CONTEXT_DEPTH
        met: dict[str, set[str]] = defaultdict(set)  # net -> its pieces on the way
        passed: set[str] = set()  # the drivers on the way that are no registers
        while todo:
            name, net, path = todo.pop()
            met[name].add(net)
            if depth and len(seen) > MAX_WAYS:
                depth = 0
                todo = list({(name, net, ()) for name, net, _path in seen})
                seen = set(todo)
                continue
            ways: list[tuple[str, str, tuple[str, ...]]] = []
            for proc in index.drivers.get(name, ()):
                if proc in index.proc_domain or net not in self._driven(proc, name):
                    continue
                for beyond in self._over(proc, path, depth):
                    passed.add(proc)
                    ways += [(root, find(n), beyond) for root, _c, n in index.reads.get(proc, ())]
            for port in self._ends.get(net, ()):
                used = self._used[port]
                if find(port) == net:
                    up = [path[-1]] if path and path[-1] in used else used
                    rest = path[:-1] if path and path[-1] in used else path
                    ways += [(name, out, rest) for inst in up for out in used[inst]]
                if len(path) < depth or not depth:
                    ways += [
                        (name, find(port), (*path, inst) if depth else ())
                        for inst, nets in used.items()
                        if net in nets
                    ]
            fresh = set(ways) - seen
            seen |= fresh
            todo += fresh
        # Registers that a stranger brings are no reason if they get there in any case.
        right: set[str] = set()
        strange: list[tuple[str, str]] = []
        for name, nets in met.items():
            for proc in index.drivers.get(name, ()):
                register = proc in index.proc_domain
                reached = register and not nets.isdisjoint(self._driven(proc, name))
                if depth and (reached or proc in passed):
                    right |= {proc} if register else set()
                elif name in self.ports:
                    strange.append((name, proc))
        found: set[synchronizers.Question] = set()
        for name, proc in strange:
            if self._launchers(proc, domain) - right:
                self._foreign[name] |= self._driven(proc, name)
                found.add((name, "launch"))
        return found

    def _over(self, proc: str, path: tuple[str, ...], depth: int) -> list[tuple[str, ...]]:
        """The instances that a way is in behind *proc*. An expression or a part of a net on
        a port is outside of its instance for an input, and inside for an output."""
        inward = False
        insts: set[str] = set()
        if EXPR_SEP in proc:
            inst, _formal, side, *_rest = proc.split(EXPR_SEP)
            inward, insts = side == "o", {inst}
        elif clocks.LINK_SEP in proc:
            target, source = proc.split(clocks.LINK_SEP, 1)
            inward = (source, target, True) in self._linking
            insts = self._linking.get((source, target, inward), set())
        if not depth or not insts:
            return [path]
        if inward:
            return [(*path, inst) for inst in insts] if len(path) < depth else []
        if not path:
            return [path]
        same = clocks.step_id(path[-1]) in {clocks.step_id(inst) for inst in insts}
        return [path[:-1]] if same else []

    def _launchers(self, proc: str, domain: str) -> set[str]:
        """*proc* if it is a register on another clock than *domain*, or those that it gets
        the value of through logic and any port."""
        index = self._index
        if (proc, domain) not in self._launching:
            seen, todo = {proc}, [proc]
            found: set[str] = set()
            while todo:
                at = todo.pop()
                if at in index.proc_domain:
                    if index.proc_domain[at][0] != domain:
                        found.add(at)
                    continue
                before = {
                    p for net, _c, _n in index.reads.get(at, ()) for p in index.drivers.get(net, ())
                }
                todo += before - seen
                seen |= before
            self._launching[proc, domain] = found
        return self._launching[proc, domain]

    def _driven(self, proc: str, name: str) -> set[str]:
        """The pieces of the net *name* that *proc* drives."""
        rows = self._index.drives.get(proc, ())
        return {self._pieces.find(n) for root, _c, n in rows if root == name}

    def questions(self) -> Iterable[tuple[str, str]]:
        """Every question about the joined nets but that for a wrong launching register."""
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
        if not joined.ports and not any(joined.mixing(*q) for q in joined.questions()):
            return settled
        asked = _asked(found, facts, joined)
        mixed = {q: mixing for q in asked if (mixing := joined.mixing(*q))}
        split = {clocks.base_id(p) for mixing in mixed.values() for p in mixing}
        declarers = hierarchy().declarers(sorted(split))
        modules = {m for found_in in declarers.values() for m in found_in}
        units = hierarchy().implemented(sorted(modules))
        modules = {m for unit in modules for m in units.get(unit, [unit])}
        if modules <= apart:
            settled.joined = frozenset(
                (net, "drivers" if question == "launch" else question) for net, question in mixed
            )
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
