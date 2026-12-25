"""The compiles whose `` `ifdef `` branches change a clock, a reset (#639) or a
signal (#640) of an instance, or drive a clock or reset net (#689).

Without defines the graph holds the code of every branch. Where the branches
connect different clocks to one port (`` `ifdef X .c(ca), `else .c(cb), `endif ``),
the design has another clock tree in each compile. With both connections ``ca``
and ``cb`` would be one net, and no crossing between them would be listed; with
one of them, those of the other compile are missing. Two signals on one port
would be one net as well, and a flop that reads one would get the crossings of the
other. So the clock and reset analysis runs once for the compile without defines and
once more for each other choice of such connections, and what only the others list
is added (:func:`added_rows`). Signals whose combinations are past the limits have
each branch analysed, not each combination (:func:`_loose_compiles`).

Shared by the NetworkX and the SQL builder, which differ only in how they read
the connections.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Collection, Container, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import cache, cached_property, partial
from itertools import product
from typing import TYPE_CHECKING, Any

from hdl_kgraph.graph.branch_drivers import port_name
from hdl_kgraph.parser.positional import Branches, read_branches
from hdl_kgraph.schema import CONFIDENCE_AMBIGUOUS

if TYPE_CHECKING:
    from hdl_kgraph.graph.branch_drivers import Drivers
    from hdl_kgraph.graph.clocks import AliasView
    from hdl_kgraph.graph.port_expressions import PortExpression

#: How many compiles are analysed beside the one without defines; more are named
#: in ``ifdef_compiles_left_out`` and in a build warning.
MAX_COMPILES = 8

#: At most this many analyses for the skipped signals of the other ports (#640).
MAX_SWAPS = 3

#: How many conditions are taken in every combination. With more of them each
#: instance's own are, the others being as without defines; and one by one, each
#: with what its branch needs, if an instance has more.
MAX_CONDITIONS = 6

#: Cap on the compiles and on the instances ``ifdef_compiles_left_out`` names.
MAX_NAMED = 5

#: ``(instance, formal port, actual net)``: one connection. Where branches connect
#: different parts of one net (``ck[0]``, ``ck[1]``) to a clock port, each is one of its
#: own, too, the net followed by :data:`TEXT_SEP` and the expression (#661).
#: A process that drives a clock or reset net in a branch is one with the port ``""`` (#689).
Connection = tuple[str, str, str]
TEXT_SEP = "\x16"


@dataclass(frozen=True)
class Compile:
    """One choice of the connections that the branches change."""

    #: What it defines, ``X, !Y``; empty for the compile without defines.
    label: str = ""
    #: The connections it does not have.
    without: frozenset[Connection] = frozenset()
    #: The connections of the ports that have several of their branches at once (#640):
    #: such a port is one net with all its signals, so an SDC object that names one of
    #: them says nothing of the crossings on that net (``AliasView.choices``).
    joined: frozenset[Connection] = frozenset()
    #: What it has of the processes and instances that drive a net in a branch (#689).
    drivers: frozenset[Connection] = frozenset()
    #: Modules to analyse per instance as well: those that the compile without
    #: defines needs so, for the crossings of each of their instances (#687).
    apart: frozenset[str] = frozenset()

    def runs(self, proc: str, net: str) -> bool | None:
        """Whether it has the process *proc*, which drives *net*; None if that is no
        choice (#689)."""
        key = (proc, "", net)
        return False if key in self.without else True if key in self.drivers else None

    @cached_property
    def present(self) -> frozenset[str]:
        """The instances it has among them."""
        return frozenset(inst for inst, port, _net in self.drivers if port)

    def driving(self, rows: Iterable[Any]) -> list[Any]:
        """Those of *rows*, tuples that start with a process and a net it drives, that
        it has."""
        return [r for r in rows if self.runs(r[0], r[1]) is not False]

    def copies(self, rows: Iterable[Any], skipped: Iterable[Any]) -> list[Any]:
        """The copies it has: of *rows*, and of those in *skipped* branches if the net
        is a choice."""
        if not self.without and not self.drivers:
            return list(rows)
        return sorted([*self.driving(rows), *(r for r in skipped if self.runs(r[0], r[1]))])

    def has(self, inst: str, formal: str, actual: str, text: str | None = None) -> bool:
        """Whether it has the connection, in the expression *text* if one is given."""
        if (inst, formal, actual) in self.without:
            return False
        return text is None or (inst, formal, actual + TEXT_SEP + text) not in self.without

    def bindings(self, rows: Sequence[Any]) -> list[Any]:
        """Those of *rows*, tuples that start with a :data:`Connection`, that it has."""
        return [r for r in rows if (r[0], r[1], r[2]) not in self.without]

    def expressions(self, rows: Sequence[PortExpression]) -> list[PortExpression]:
        """Those of *rows* that it has: every net of one is connected where it is, but
        for a name that means another net in other compiles (#476)."""
        if not self.without:
            return list(rows)
        left = (e.only(partial(self.has, e.inst, e.formal)) for e in rows)
        return [e for e in left if e is not None]


@dataclass(frozen=True)
class Compiles:
    """The compiles to analyse."""

    default: Compile = Compile()
    others: tuple[Compile, ...] = ()
    #: The labels of those past :data:`MAX_COMPILES`.
    left_out: tuple[str, ...] = ()
    #: The connections that make the difference, for :func:`moving_nets`.
    choices: frozenset[Connection] = frozenset()
    #: Those of the ports that change signals only and do not fit into the limits in
    #: every combination (:func:`_loose_compiles`).
    loose: frozenset[Connection] = frozenset()
    #: What drives a net in a branch that makes no choice (#689), as nothing else drives
    #: it, or all with the same clock: such a net is no start of the clock of a choice.
    alone: frozenset[Connection] = frozenset()

    def copies(self, rows: Iterable[Any], skipped: Iterable[Any]) -> list[Any]:
        """The copies that some compile has: *rows*, and of those in *skipped* branches
        the ones that are a choice (#689)."""
        return [*rows, *(r for r in skipped if (r[0], "", r[1]) in self.choices)]

    @cached_property
    def driven(self) -> frozenset[str]:
        """The nets that something in a branch drives, of the clocks and resets those
        with several drivers (#689)."""
        return frozenset(net for _src, _port, net in self.drivers)

    @cached_property
    def drivers(self) -> frozenset[Connection]:
        """What drives them."""
        return self.alone.union(*(each.drivers for each in (self.default, *self.others)))

    def beside(self, view: AliasView) -> list[Compile]:
        """The others, which tell the instances apart that *view*, of the one without
        defines, does (#687)."""
        roots = frozenset() if view.contexts is None else frozenset(view.contexts.roots)
        return [replace(each, apart=roots) for each in self.others]


NO_COMPILES = Compiles()


def branch_compiles(
    rows: Iterable[Sequence[Any]],
    on_clock: Callable[..., set[str]],
    flows: Callable[[], Flows] = lambda: Flows(),
    drivers: Iterable[tuple[Connection, Iterable[Branches]]] = (),
    follow: Callable[[], Drivers] | None = None,
) -> Compiles:
    """The compiles of a design, from the connections *rows* ``(instance, formal,
    actual, branches, expression)`` (any of the *branches* makes it; none: always there) of the
    instances some of whose connections are in an `` `ifdef `` branch. *on_clock*
    tells which of some formals are on the way of a clock or a reset, with ``behind=True``
    which get their value from a clock, *flows* how the design is connected (only called
    past the limits). *drivers* is what drives the nets that something in a branch drives,
    each with the branches it is in: which of several drives a clock net is a choice, too
    (#689), unless they are all alike, as *follow* tells
    (:class:`~hdl_kgraph.graph.branch_drivers.Drivers`)."""
    tests: dict[Connection, set[Branches]] = defaultdict(set)
    texts: dict[Connection, dict[str, set[Branches]]] = defaultdict(lambda: defaultdict(set))
    for inst, formal, actual, stored, *text in rows:
        found_in = {read_branches(b) for b in stored or ((),)}
        tests[inst, formal, actual] |= found_in
        texts[inst, formal, actual][str(text[0] or "").strip() if text else ""] |= found_in
    # Connected in each of its branches, but not to the same bit in all of them (#661).
    parts = {c: held for c, held in texts.items() if len(set(map(frozenset, held.values()))) > 1}
    nets: dict[tuple[str, str], set[str]] = defaultdict(set)
    for inst, formal, actual in tests:
        nets[inst, formal].add(actual)
    several = {port for port, actuals in nets.items() if len(actuals) > 1}
    of_parts = {(inst, formal) for inst, formal, _actual in parts} - several
    several |= of_parts
    driven: dict[str, dict[Connection, set[Branches]]] = defaultdict(lambda: defaultdict(set))
    for connection, held_in in drivers:
        driven[connection[2]][connection] |= set(held_in)
    # Two declarations of the cell of one instance are one driver.
    contested = {
        net
        for net, held in driven.items()
        if len({(src, port_name(port)) for src, port, _net in held}) > 1
    }
    if not several and not contested:
        return NO_COMPILES
    clocked = on_clock({formal for _inst, formal in several} | contested)
    # Clocks that two instances put on one net would be one clock, whoever reads the net.
    beside = {net for net in contested - clocked if any(port for _i, port, _n in driven[net])}
    made: set[str] = set()
    alone = driven.keys() - contested
    if follow is not None and contested:
        origins = follow()
        # Not one that only enables a clock, whatever its branches say.
        made = origins.on_pins(contested)
        if ours := contested & clocked | beside:
            made |= on_clock(ours, behind=True)
        unchanged = {
            net
            for net in made
            if _always(driven[net].values()) and origins.alike(driven[net], contested)
        }
        made -= unchanged
        alone |= unchanged
    taken_ports = {port for port in several if port[1] in clocked}
    several -= of_parts - taken_ports
    parts = {c: held for c, held in parts.items() if (c[0], c[1]) in taken_ports}
    for whole, held in parts.items():
        del tests[whole]
        for expr, branches_of in held.items():
            tests[whole[0], whole[1], whole[2] + TEXT_SEP + expr] = branches_of
    of_nets: set[Connection] = set()
    for net in sorted(made):
        for connection, found_in in driven[net].items():
            if connection not in parts:
                tests[connection] = found_in
                taken_ports.add(connection[:2])
                of_nets.add(connection)

    def with_nets(connections: Iterable[Connection]) -> frozenset[Connection]:
        """*connections* and the nets all parts of which are among them."""
        given = frozenset(connections)
        keys = {c: {(c[0], c[1], c[2] + TEXT_SEP + expr) for expr in parts[c]} for c in parts}
        return given | {c for c, each in keys.items() if each <= given}

    taken_ports |= _signal_ports(tests, taken_ports, several - taken_ports)
    choices = {c for c in tests if (c[0], c[1]) in taken_ports}
    loose = {
        c
        for c in tests
        if (c[0], c[1]) in several - taken_ports and any(t.condition for b in tests[c] for t in b)
    }
    skipped = {c for c in loose if not _holds(tests[c], {})}
    conditions: dict[str, set[str]] = defaultdict(set)  # of each instance
    for choice in choices:
        for branches in tests[choice]:
            conditions[choice[0]].update(t.condition for t in branches if t.condition)
    every = sorted(set().union(*conditions.values()))
    if not every and not skipped:
        return NO_COMPILES

    def has(choice: Connection, assumed: Mapping[str, bool]) -> bool:
        return _holds(tests[choice], assumed)

    def may_have(connection: Connection, assumed: Mapping[str, bool]) -> bool:
        return any(
            all(assumed.get(t.condition, t.holds) == t.holds for t in branches)
            for branches in tests[connection]
        )

    joint = len(every) <= MAX_CONDITIONS
    groups = {tuple(every)} if joint else {tuple(sorted(c)) for c in conditions.values()}
    found: dict[frozenset[Connection], list[dict[str, bool]]] = {
        frozenset(c for c in choices if has(c, {})): [{}]
    }
    ways: list[dict[str, bool]] = []
    for group in sorted(groups):
        if len(group) <= MAX_CONDITIONS:
            ways += _combinations(group)
    if not joint:
        ways += [
            {t.condition: t.holds for t in branches if t.condition}
            for choice in sorted(choices)
            for branches in sorted(tests[choice])
        ]
    for assumed in ways:
        found.setdefault(frozenset(c for c in choices if has(c, assumed)), []).append(assumed)
    left = [] if joint else [f"other combinations of {', '.join(every)}"]
    # A macro that the source defines on the way has both values without defines.
    defaults = {
        (t.condition, t.default) for c in choices | loose for here in tests[c] for t in here
    }

    def label(assumed: Mapping[str, bool]) -> tuple[int, str]:
        told = [c if v else f"!{c}" for c, v in sorted(assumed.items()) if (c, not v) in defaults]
        return len(told), ", ".join(told)

    compiles: list[tuple[tuple[int, str], Compile]] = []
    for at, (taken, alike) in enumerate(found.items()):
        # A connection that is no choice stays where some compile of these has
        # it. Only if every compile is analysed can the others go.
        told = [way for way in alike if way] if joint else []
        gone = {
            c for c in tests if c not in choices and told and not any(may_have(c, w) for w in told)
        }
        way = min(alike, key=label) if at else {}
        gone = gone - loose | {c for c in loose if not has(c, way)}
        without = with_nets(choices - taken | gone)
        compiles.append((label(way), Compile(label(way)[1], without, drivers=taken & of_nets)))
    (_name, default), *others = compiles
    ordered = [compile_ for _name, compile_ in sorted(others, key=lambda c: c[0])]
    analysed = ordered[:MAX_COMPILES]
    if skipped:
        ports = {c: tests[c] for c in choices | loose}
        series, beside_clock = map(frozenset, flows().touching(loose, choices))
        analysed += _loose_compiles(
            ports, frozenset(loose), default, analysed, label, series, beside_clock, of_nets
        )
    return Compiles(
        default,
        tuple(analysed),
        tuple([c.label for c in ordered[MAX_COMPILES:]] + left),
        with_nets(choices),
        frozenset(loose),
        frozenset(c for net in alone for c in driven[net]),
    )


def driver_branches(
    around: Iterable[Sequence[Any]] | None, ways: Iterable[Iterable[Sequence[Any]]] | None
) -> list[Branches]:
    """The branches that something drives a net in (#689): *around* it, the attr
    ``in_branches`` of its node, and of its connection, the attr ``branches`` *ways*."""
    outer = read_branches(around)
    return [outer + read_branches(way) for way in ways or ((),)]


def _holds(alternatives: Iterable[Branches], assumed: Mapping[str, bool]) -> bool:
    """Whether the compile with the macros *assumed* has one of the *alternatives*."""
    return any(
        all(assumed.get(t.condition, t.default) == t.holds for t in branches)
        for branches in alternatives
    )


def _always(drivers: Iterable[set[Branches]]) -> bool:
    """Whether a net has one of its *drivers* in every compile."""
    held = list(drivers)
    names = {t.condition for each in held for branches in each for t in branches if t.condition}
    return len(names) <= MAX_CONDITIONS and all(
        any(_holds(each, way) for each in held) for way in ({}, *_combinations(names))
    )


def _combinations(conditions: Iterable[str]) -> list[dict[str, bool]]:
    names = sorted(conditions)
    values = product((False, True), repeat=len(names))
    return [dict(zip(names, each, strict=True)) for each in values]


def _signal_ports(
    tests: Mapping[Connection, set[Branches]],
    clocks: set[tuple[str, str]],
    signals: set[tuple[str, str]],
) -> set[tuple[str, str]]:
    """Those of the ports *signals*, whose branches connect different signals, that
    are told apart in every combination (#640): all of them if that needs no more
    compiles than are analysed, beside those that the ports *clocks* need; else
    those that need none of their own. See :func:`_loose_compiles` for the others."""
    made: dict[tuple[str, str], set[frozenset[Branches]]] = defaultdict(set)
    for (inst, formal, _actual), held in tests.items():
        made[inst, formal].add(frozenset(held))

    def names(kinds: Iterable[frozenset[Branches]]) -> set[str]:
        return {t.condition for held in kinds for here in held for t in here if t.condition}

    def count(kinds: set[frozenset[Branches]]) -> int:
        """How many compiles tell the *kinds* apart."""
        if len(names(kinds)) > MAX_CONDITIONS:
            return MAX_COMPILES + 2
        ways = [{}, *_combinations(names(kinds))]
        return len({frozenset(k for k in kinds if _holds(k, way)) for way in ways})

    signals = {port for port in signals if names(made[port])}
    taken = set().union(*(made[port] for port in clocks))
    if count(taken.union(*(made[port] for port in signals))) <= MAX_COMPILES + 1:
        return signals
    alone = count(taken)
    free = {
        kinds
        for kinds in {frozenset(made[port]) for port in signals}
        if names(kinds) <= names(taken) and count(taken | kinds) == alone
    }
    return {port for port in signals if frozenset(made[port]) in free}


def _loose_compiles(
    ports: Mapping[Connection, set[Branches]],
    loose: frozenset[Connection],
    default: Compile,
    others: Sequence[Compile],
    label: Callable[[Mapping[str, bool]], tuple[int, str]],
    series: frozenset[Connection],
    clocked: frozenset[Connection],
    of_nets: Collection[Connection],
) -> list[Compile]:
    """The compiles for the connections *loose* of the ports whose signals do not fit
    into the limits (#640), beside those for the clocks, *default* and *others*: each
    skipped branch with everything else as compiled, up to :data:`MAX_COMPILES`; those
    that are left, one of each port at once (:func:`_swaps`); and, for the paths that
    need several of the branches, all branches at once of the ports *series* that a
    path passes one after the other, and on each choice of the clocks of the ports
    *clocked* next to one too (:meth:`Flows.touching`)."""
    skipped = loose & default.without
    seen = {frozenset(ports) - default.without}
    ways: list[dict[str, bool]] = [
        {t.condition: t.holds for t in branches if t.condition}
        for connection in sorted(skipped)
        for branches in sorted(ports[connection])
    ]
    out: list[Compile] = []
    for way in sorted(ways, key=label):
        taken = frozenset(c for c in ports if _holds(ports[c], way))
        if taken not in seen and len(others) + len(out) < MAX_COMPILES:
            seen.add(taken)
            run = taken.intersection(of_nets)
            out.append(Compile(label(way)[1], frozenset(ports) - taken, drivers=run))

    def choice(connections: Iterable[Connection]) -> str:
        names = sorted({t.condition for c in connections for b in ports[c] for t in b} - {""})
        more = f", +{len(names) - MAX_NAMED} more" if len(names) > MAX_NAMED else ""
        return f"a choice of {', '.join(names[:MAX_NAMED])}{more}"

    left = {c for c in skipped if not any(c in taken for taken in seen)}
    if left:
        for change, joined in _swaps(ports, loose, left):
            without = default.without ^ change
            out.append(replace(default, label=choice(left), without=without, joined=joined))
    if series:
        name, without = choice(series), default.without - series
        out.append(replace(default, label=name, without=without, joined=series))
    for each in others if clocked else ():
        name = f"{each.label}, {choice(series | clocked)}"
        without, joined = each.without - series - clocked, series | clocked
        out.append(replace(each, label=name, without=without, joined=joined))
    return out


def _swaps(
    ports: Mapping[Connection, set[Branches]], loose: frozenset[Connection], left: set[Connection]
) -> list[tuple[frozenset[Connection], frozenset[Connection]]]:
    """What changes where each port of the connections *left*, skipped ones, has the
    next one of its branches among them instead of the compiled one, at most
    :data:`MAX_SWAPS` times: the last time it has all that are still left, which are
    the second of each pair (:attr:`Compile.joined`)."""
    kinds: dict[tuple[str, str], dict[frozenset[Branches], set[Connection]]] = defaultdict(dict)
    for connection in sorted(left):
        kinds[connection[:2]].setdefault(frozenset(ports[connection]), set()).add(connection)
    out = []
    for turn in range(min(MAX_SWAPS, max(map(len, kinds.values())))):
        change: set[Connection] = set()
        joined: set[Connection] = set()
        for port, branches in kinds.items():
            now = list(branches.values())[turn : None if turn == MAX_SWAPS - 1 else turn + 1]
            if now:
                change = change.union(*now)
                change |= {c for c in loose if c[:2] == port and _holds(ports[c], {})}
            if len(now) > 1:
                joined = joined.union(*now)
        out.append((frozenset(change), frozenset(joined)))
    return out


def upstream(
    targets: Iterable[str],
    find: Callable[[str], str],
    clocked: Container[str],
    reads: Iterable[tuple[str, str]],
    drives: Iterable[tuple[str, str]],
) -> set[str]:
    """The nets (by *find*) that the nets *targets* come from, through any process
    that is not in *clocked*. *reads* and *drives* are ``(process, net)``, of
    connections that are no plain net too."""
    read_by: dict[str, set[str]] = defaultdict(set)
    for proc, net in reads:
        if proc not in clocked:
            read_by[proc].add(find(net))
    drivers: dict[str, set[str]] = defaultdict(set)
    for proc, net in drives:
        if proc in read_by:
            drivers[find(net)].add(proc)
    seen = {find(net) for net in targets}
    pending = list(seen)
    while pending:
        for proc in drivers.get(pending.pop(), ()):
            fresh = read_by[proc] - seen
            seen |= fresh
            pending.extend(fresh)
    return seen


@dataclass(frozen=True)
class Flows:
    """The way every net takes, by ids without instance path, for :meth:`touching`."""

    #: ``(connection, from, to)``.
    connections: Sequence[tuple[Connection, str, str]] = ()
    #: ``(process, net)`` of the edges of processes.
    reads: Sequence[tuple[str, str]] = ()
    drives: Sequence[tuple[str, str]] = ()
    clocks: Sequence[tuple[str, str]] = ()

    def touching(
        self, loose: Container[Connection], choices: Collection[Connection]
    ) -> tuple[set[Connection], set[Connection]]:
        """Those of the connections *loose* that a path may pass with another of them,
        and those it may pass from or to a flop whose clock comes through one of
        *choices*: only for them a choice of one branch at a time is not enough. The
        logic of a module counts for all its instances, so some are too many."""
        clocked = {proc for proc, _net in self.clocks}
        read: dict[str, set[str]] = defaultdict(set)
        for proc, net in self.reads:
            read[proc].add(net)
        driven: dict[str, set[str]] = defaultdict(set)
        for proc, net in self.drives:
            driven[proc].add(net)
        onward: dict[str, set[str]] = defaultdict(set)
        back: dict[str, set[str]] = defaultdict(set)
        steps = [(src, dst) for _connection, src, dst in self.connections]
        steps += [(r, d) for p in read.keys() - clocked for r in read[p] for d in driven[p]]
        for src, dst in steps:
            onward[src].add(dst)
            back[dst].add(src)

        def reach(nets: Iterable[str], along: Mapping[str, set[str]]) -> set[str]:
            seen = set(nets)
            pending = list(seen)
            while pending:
                fresh = along.get(pending.pop(), set()) - seen
                seen |= fresh
                pending.extend(fresh)
            return seen

        ours = [each for each in self.connections if each[0] in loose]
        after = reach((dst for _c, _src, dst in ours), onward)
        before = reach((src for _c, src, _dst in ours), back)
        series = {c for c, src, dst in ours if src in after or dst in before}
        moving = {dst for c, _src, dst in self.connections if c in choices}
        moved = reach(moving | {c[2] for c in choices if not c[1]}, onward)
        flops = {proc for proc, net in self.clocks if net in moved}
        launched = reach((net for p in flops for net in driven[p]), onward)
        captured = reach((net for p in flops for net in read[p]), back)
        return series, {c for c, src, dst in ours if src in launched or dst in captured}


@dataclass(frozen=True)
class NetFlow:
    """How the nets that are one net are connected, by their ids without instance
    path; what :class:`Sources` needs."""

    #: On another clock, reset or signal in each compile (:func:`moving_nets`).
    moving: Container[str] = frozenset()
    #: Get their value from a net that is one net with them.
    fed: Container[str] = frozenset()
    #: The top-level units above a net or a process (``clocks.elaboration_tops``).
    tops_of: Callable[[str], frozenset[str]] = lambda _node: frozenset()
    #: Driven by a process or an instance in a branch (:attr:`Compiles.driven`).
    chosen: Container[str] = frozenset()


class Sources:
    """What each net of an analysis is the net of: the nets at its start, which are
    the same in every compile. A formal port is not enough: ``cap.c`` is on another
    clock in each, and is one net with every ``.c(...)`` of a module that is not
    analysed per instance. *bits_fed* are the bits of clock vectors (#661) that are
    fed in this analysis."""

    def __init__(self, uf: Any, flow: NetFlow, bits_fed: Container[str] = ()) -> None:
        self._bits_fed = bits_fed
        self._find: Callable[[str], str] = uf.find
        self._flow = flow
        self._nodes: Iterable[str] = uf._parent
        self._of: dict[str, frozenset[str]] = {}

    @cached_property
    def _members(self) -> dict[str, list[str]]:
        members: dict[str, list[str]] = defaultdict(list)
        for node in list(self._nodes):
            members[self._find(node)].append(node)
        return members

    def of(self, root: str) -> frozenset[str]:
        """The nets at the start of *root*, empty if they are not known."""
        if root not in self._of:
            self._of[root] = self._start(root)
        return self._of[root]

    def beside(self, node: str, root: str) -> frozenset[str]:
        """:meth:`of` *root*, less the nets that are never in one elaboration with
        *node*. A module under several tops that is not analysed per instance joins the
        nets of all of them; the others are no difference between two compiles."""
        nets = self.of(root)
        if len(nets) < 2:
            return nets
        tops = self._flow.tops_of(node)
        return frozenset(n for n in nets if tops & self._flow.tops_of(n)) or nets

    def made(self, root: str) -> frozenset[str]:
        """What tells *root* apart if :meth:`of` does not know where it starts, as logic
        behind a choice makes it, such as a clock gate: the nets that branches drive
        (#689), which are in it whatever drives them, or else where that logic is."""
        from hdl_kgraph.graph.clocks import base_id

        nets = {root, *self._members.get(root, ())}
        chosen = frozenset(n for n in nets if base_id(n) in self._flow.chosen)
        return chosen or frozenset(n for n in nets if not self._is_fed(n)) or frozenset({root})

    def clock(self, node: str, root: str) -> ClockSource:
        """Where the clock *root* of *node* starts, and whether that is known. One that
        logic makes behind a choice is itself in each compile."""
        nets = self.beside(node, root)
        return (True, nets) if nets else (False, self.made(root))

    def _is_fed(self, net: str) -> bool:
        from hdl_kgraph.graph.clocks import CTX_SEP, base_id

        return base_id(net) in self._flow.fed or net.rsplit(CTX_SEP, 1)[-1] in self._bits_fed

    def _start(self, root: str) -> frozenset[str]:
        from hdl_kgraph.graph.clocks import base_id

        kept = [
            n for n in {root, *self._members.get(root, ())} if base_id(n) not in self._flow.moving
        ]
        return frozenset([n for n in kept if not self._is_fed(n)] or kept)

    def named(self, sources: frozenset[str]) -> str | None:
        """The net of this analysis that has the *sources* of a net of another."""
        roots = sorted({self._find(n) for n in sources})
        return next((root for root in roots if same_sources(self.of(root), sources)), None)


def same_sources(one: frozenset[str], other: frozenset[str]) -> bool:
    """Whether two nets of two analyses are the same one: one starts at every net
    that the other starts at. A module analysed per instance in one of them only
    has its nets once there and once per instance here, and one that is told apart
    further up has more of them (:func:`covers`)."""
    from hdl_kgraph.graph.clocks import base_id, ctx_path

    if not one or not other:
        return False

    def within(small: frozenset[str], large: frozenset[str]) -> bool:
        if small <= large:
            return True
        paths = defaultdict(list)
        for n in large:
            paths[base_id(n)].append(ctx_path(n))
        return all(
            any(covers(ctx_path(n), p) or covers(p, ctx_path(n)) for p in paths.get(base_id(n), ()))
            for n in small
        )

    return within(one, other) or within(other, one)


#: Where a clock starts, and whether that is known (:meth:`Sources.clock`).
ClockSource = tuple[bool, frozenset[str]]


def same_clock(one: ClockSource, other: ClockSource) -> bool:
    """Whether two clocks of two analyses are the same one. Those that logic makes behind
    a choice (#689) are if they share a net: each has the nets of its own branch, too."""
    from hdl_kgraph.graph.clocks import base_id, ctx_path

    if one[0] != other[0]:
        return False
    if one[0] or same_sources(one[1], other[1]):
        return same_sources(one[1], other[1])
    paths = defaultdict(list)
    for net in one[1]:
        paths[base_id(net)].append(ctx_path(net))
    return any(
        covers(path, ctx_path(net)) or covers(ctx_path(net), path)
        for net in other[1]
        for path in paths.get(base_id(net), ())
    )


def covers(one: Sequence[str] | None, other: Sequence[str] | None) -> bool:
    """Whether the instance path *one* is that of every instance that *other* stands for:
    a path that starts further down stands for all the instances it is in, and None for
    every one."""
    from hdl_kgraph.graph.clocks import step_id

    one, other = one or (), other or ()
    return len(one) <= len(other) and all(
        a == b or (step_id(a) == step_id(b) and step_id(a) in (a, b))
        for a, b in zip(reversed(one), reversed(other), strict=False)
    )


def _verdict(row: Mapping[str, Any]) -> tuple[Any, ...]:
    """What the analysis says of a crossing: why it is none, or its synchronizer."""
    sync, unsync = row["synchronizer"], row.get("unsynchronized")
    return (
        None if sync is None else (sync["kind"], sync["stages"]),
        None if unsync is None else unsync["reason"],
        row["declared_safe"],
    )


#: What the analysis of another compile found: the compile, its nets, the crossings and
#: the processes that launch one of them (it names one, ``clocks.row_launchers``).
OtherRows = tuple[Compile, Sources, list[dict[str, Any]], Callable[[dict[str, Any]], set[str]]]


def added_rows(
    rows: list[dict[str, Any]],
    default: Sources,
    others: Sequence[OtherRows],
    name_of: Callable[[str], str],
    labels: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """*rows*, the crossings of the compile without defines, and those that only
    the *others* have: each with the label as ``only_with``, a confidence
    of 0.6 at most and its clocks named as in *rows*. A crossing is the same one if
    the two processes, the clocks, the signal and what is said of it are, and *rows* has
    it in each instance (#687); a safe one is not added to one that is listed there. Nor
    is one of the signals of several branches at once (:attr:`Compile.joined`), where
    nothing waives it, if it is listed, or waived there from each register that launches
    it."""
    from hdl_kgraph.graph.clocks import display_name
    from hdl_kgraph.graph.synchronizers import counts_unsynchronized

    if not others:
        return rows
    same, same_end = cache(same_sources), cache(same_clock)

    def same_signal(one: frozenset[str], other: frozenset[str]) -> bool:
        """A signal that logic makes of a choice is not known in either: the register
        that launches it is the same one."""
        return same(one, other) or not (one or other)

    def clocks(row: dict[str, Any], sources: Sources) -> list[ClockSource]:
        return [sources.clock(row["driver_id"], root) for root in row["roots"][:2]]

    def same_clocks(one: list[ClockSource], other: list[ClockSource]) -> bool:
        return all(map(same_end, one, other))

    held: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        nets = [default.beside(row["driver_id"], root) for root in row["roots"]]
        place = {**row, "same": nets, "clocks": clocks(row, default)}
        held[row["driver_id"], row["reader_id"]].append(place)
    out = list(rows)
    for taken, sources, found, launchers in others:
        fresh: list[dict[str, Any]] = []
        for row in found:
            nets = [sources.beside(row["driver_id"], root) for root in row["roots"]]
            ends = clocks(row, sources)
            safe = row["declared_safe"] or not counts_unsynchronized(
                row["synchronizer"], row.get("conditional")
            )
            alike = {
                driver: [
                    old
                    for old in held[driver, row["reader_id"]]
                    if all(map(covers, old["paths"], row["paths"]))
                    and same_clocks(old["clocks"], ends)
                    and same_signal(old["same"][2], nets[2])
                    and (safe or taken.joined or _verdict(old) == _verdict(row))
                ]
                for driver in {row["driver_id"], *(launchers(row) if taken.joined else ())}
            }
            if any(not old["declared_safe"] for old in alike[row["driver_id"]]) or all(
                alike.values()
            ):
                continue
            fresh.append(
                {
                    **row,
                    "confidence": min(row["confidence"], CONFIDENCE_AMBIGUOUS),
                    "only_with": taken.label,
                    "same": nets,
                    "clocks": ends,
                    **{
                        end: display_name(root, name_of, labels)
                        for end, clock in zip(
                            ("driver_domain", "reader_domain"), nets, strict=False
                        )
                        if (root := default.named(clock)) is not None
                    },
                }
            )
        for row in fresh:
            held[row["driver_id"], row["reader_id"]].append(row)
        out += fresh
    return out


def moving_nets(
    compiles: Compiles, flows: Iterable[tuple[Connection | None, str, str]]
) -> set[str]:
    """The nets that get their value through one of the choices. *flows*
    are ``(connection, from, to)``, the connection None for an assign: what a choice
    drives moves, and what that drives; the nets it takes from do not."""
    onward: dict[str, set[str]] = defaultdict(set)
    back: dict[str, set[str]] = defaultdict(set)
    seen: set[str] = set()
    driven = {c for c in compiles.drivers if c[1]}
    insts = {inst for inst, _port, _net in driven}
    seen |= {net for _src, _port, net in compiles.alone}
    pins: set[str] = set()
    for connection, src, dst in flows:
        if connection in compiles.choices or connection in compiles.loose:
            seen.add(dst)
        elif connection is not None and connection[0] in insts:
            pins.add(dst)  # an input of an instance that is not in every compile
        onward[src].add(dst)
        back[dst].add(src)
    pending = list(seen)
    while pending:
        fresh = onward.get(pending.pop(), set()) - seen
        seen |= fresh
        pending.extend(fresh)
    # Nor is a net inside of such an instance the same in each (#689).
    inside: set[str] = set()
    pending = [port for _inst, port, _net in driven]
    while pending:
        net = pending.pop()
        if net not in inside and net not in pins:
            inside.add(net)
            pending.extend(back.get(net, ()))
    return seen | inside


def shape_compiles(compiles: Compiles, qual_of: Callable[[str], str]) -> dict[str, Any]:
    """The payload keys about *compiles*, present only when they say something:
    ``ifdef_compiles``, those analysed beside the one without defines, and
    ``ifdef_compiles_left_out``, those that were not, with the instances and nets whose
    clock or reset depends on the branches."""
    out: dict[str, Any] = {}
    if compiles.others:
        out["ifdef_compiles"] = list(dict.fromkeys(c.label for c in compiles.others))
    if compiles.left_out:
        names = sorted({qual_of(inst if port else net) for inst, port, net in compiles.choices})
        out["ifdef_compiles_left_out"] = {
            "count": len(compiles.left_out),
            "with": list(compiles.left_out[:MAX_NAMED]),
            "instances": names[:MAX_NAMED],
            "instance_count": len(names),
        }
    return out


def left_out_lines(payload: Mapping[str, Any]) -> list[str]:
    """The build warning for the compiles that were not analysed."""
    left = payload.get("ifdef_compiles_left_out")
    if not left:
        return []

    def some(names: list[str], count: int) -> str:
        more = count - len(names)
        return "; ".join(names) + (f" (+{more} more)" if more > 0 else "")

    instances = some(left["instances"], left["instance_count"])
    return [
        f"`ifdef branches change the clock or reset of {instances}: the crossings with "
        f"{some(left['with'], left['count'])} are not analysed; build with -D to list them"
    ]


__all__ = [
    "NO_COMPILES",
    "ClockSource",
    "Compile",
    "Compiles",
    "Flows",
    "OtherRows",
    "NetFlow",
    "Sources",
    "added_rows",
    "branch_compiles",
    "covers",
    "driver_branches",
    "left_out_lines",
    "moving_nets",
    "same_clock",
    "same_sources",
    "shape_compiles",
    "upstream",
]
