"""The compiles whose `` `ifdef `` branches change a clock, a reset (#639) or a
signal (#640) of an instance.

Without defines the graph holds the code of every branch. Where the branches
connect different clocks to one port (`` `ifdef X .c(ca), `else .c(cb), `endif ``),
the design has another clock tree in each compile. With both connections ``ca``
and ``cb`` would be one net, and no crossing between them would be listed; with
one of them, those of the other compile are missing. Two signals on one port
would be one net as well, and a flop that reads one would get the crossings of the
other. So the clock and reset analysis runs once for the compile without defines and
once more for each other choice of such connections, and what only the others list
is added (:func:`added_rows`). Signals past the limits share a few more analyses
(:attr:`Compiles.loose`).

Shared by the NetworkX and the SQL builder, which differ only in how they read
the connections.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Container, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cache, cached_property
from itertools import product
from typing import TYPE_CHECKING, Any

from hdl_kgraph.parser.positional import Branches, read_branches
from hdl_kgraph.schema import CONFIDENCE_AMBIGUOUS

if TYPE_CHECKING:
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

#: ``(instance, formal port, actual net)``: one connection.
Connection = tuple[str, str, str]


@dataclass(frozen=True)
class Compile:
    """One choice of the connections that the branches change."""

    #: What it defines, ``X, !Y``; empty for the compile without defines.
    label: str = ""
    #: The connections it does not have.
    without: frozenset[Connection] = frozenset()

    def has(self, inst: str, formal: str, actual: str) -> bool:
        return (inst, formal, actual) not in self.without

    def bindings(self, rows: Sequence[Any]) -> list[Any]:
        """Those of *rows*, tuples that start with a :data:`Connection`, that it has."""
        return [r for r in rows if (r[0], r[1], r[2]) not in self.without]

    def expressions(self, rows: Sequence[PortExpression]) -> list[PortExpression]:
        """Those of *rows* that it has: every net of one is connected where it is."""
        if not self.without:
            return list(rows)
        return [
            e
            for e in rows
            if all(self.has(e.inst, e.formal, net) for net, _c in (*e.nets, *e.index))
        ]


@dataclass(frozen=True)
class Compiles:
    """The compiles to analyse."""

    default: Compile = Compile()
    others: tuple[Compile, ...] = ()
    #: The labels of those past :data:`MAX_COMPILES`.
    left_out: tuple[str, ...] = ()
    #: The connections that make the difference, for :func:`moving_nets`.
    choices: frozenset[Connection] = frozenset()
    #: Those of the ports past the limits: the default analysis has the compiled ones
    #: only, others have one of each port (:func:`_swaps`) and one has all.
    loose: frozenset[Connection] = frozenset()


NO_COMPILES = Compiles()


def branch_compiles(
    rows: Iterable[tuple[str, str, str, Iterable[Iterable[Sequence[Any]]] | None]],
    on_clock: Callable[[set[str]], set[str]],
) -> Compiles:
    """The compiles of a design, from the connections *rows* ``(instance, formal,
    actual, branches)`` (any of the *branches* makes it; none: always there) of the
    instances some of whose connections are in an `` `ifdef `` branch. *on_clock*
    tells which of some formals are on the way of a clock or a reset."""
    tests: dict[Connection, set[Branches]] = defaultdict(set)
    for inst, formal, actual, stored in rows:
        tests[inst, formal, actual].update(read_branches(b) for b in stored or ((),))
    nets: dict[tuple[str, str], set[str]] = defaultdict(set)
    for inst, formal, actual in tests:
        nets[inst, formal].add(actual)
    several = {port for port, actuals in nets.items() if len(actuals) > 1}
    if not several:
        return NO_COMPILES
    clocked = on_clock({formal for _inst, formal in several})
    taken_ports = {port for port in several if port[1] in clocked}
    taken_ports |= _signal_ports(tests, taken_ports, several - taken_ports)
    choices = {c for c in tests if (c[0], c[1]) in taken_ports}
    # The signals of more ports than compiles are analysed (#640): exact without
    # defines, and connected in every other compile, one of which is for them.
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
    defaults = {(t.condition, t.default) for c in choices for here in tests[c] for t in here}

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
        name = min(map(label, alike)) if at else (0, "")
        compiles.append((name, Compile(name[1], (frozenset(choices) - taken) | gone)))
    (_name, default), *others = compiles
    ordered = [compile_ for _name, compile_ in sorted(others, key=lambda c: c[0])]
    analysed = ordered[:MAX_COMPILES]
    if skipped:
        names = sorted({t.condition for c in loose for b in tests[c] for t in b if t.condition})
        more = f", +{len(names) - MAX_NAMED} more" if len(names) > MAX_NAMED else ""
        label_ = f"a choice of {', '.join(names[:MAX_NAMED])}{more}"
        swaps = _swaps({c: tests[c] for c in loose}, skipped)
        analysed[:0] = [
            *(Compile(label_, default.without | gone) for gone in swaps),
            Compile(label_, default.without),
        ]
        default = Compile("", default.without | skipped)
    return Compiles(
        default,
        tuple(analysed),
        tuple([c.label for c in ordered[MAX_COMPILES:]] + left),
        frozenset(choices),
        frozenset(loose),
    )


def _holds(alternatives: Iterable[Branches], assumed: Mapping[str, bool]) -> bool:
    """Whether the compile with the macros *assumed* has one of the *alternatives*."""
    return any(
        all(assumed.get(t.condition, t.default) == t.holds for t in branches)
        for branches in alternatives
    )


def _swaps(
    loose: Mapping[Connection, set[Branches]], skipped: set[Connection]
) -> list[frozenset[Connection]]:
    """What is missing where each port of the connections *loose* has the next one of
    its *skipped* branches, or the compiled one if there are no more: every branch
    counts once with no other of its port, so that a waiver of one signal leaves the
    others. A path through two ports may need another combination."""
    ports: dict[tuple[str, str], dict[frozenset[Branches], set[Connection]]] = defaultdict(dict)
    for connection in sorted(skipped):
        kinds = ports[connection[:2]]
        kinds.setdefault(frozenset(loose[connection]), set()).add(connection)
    out = []
    for turn in range(min(MAX_SWAPS, max(map(len, ports.values())))):
        kept: set[Connection] = set()
        swapped = set()
        for port, kinds in ports.items():
            if turn < len(kinds):
                kept |= list(kinds.values())[turn]
                swapped.add(port)
        out.append(
            frozenset(c for c in loose if c not in kept and (c in skipped or c[:2] in swapped))
        )
    return out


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
    are told apart by compiles as well (#640): each that needs no more of them than
    are analysed, beside those that the ports *clocks* need. The signals of the
    others are one net in the other compiles, which can list a crossing too many but
    hides none."""
    made: dict[tuple[str, str], set[frozenset[Branches]]] = defaultdict(set)
    for (inst, formal, _actual), held in tests.items():
        made[inst, formal].add(frozenset(held))
    alike: dict[frozenset[frozenset[Branches]], list[tuple[str, str]]] = defaultdict(list)
    for port in signals:
        alike[frozenset(made[port])].append(port)

    def names(kinds: Iterable[frozenset[Branches]]) -> set[str]:
        return {t.condition for held in kinds for here in held for t in here if t.condition}

    taken = set().union(*(made[port] for port in clocks))
    out: set[tuple[str, str]] = set()
    for kinds, ports in sorted(alike.items(), key=lambda each: (len(names(each[0])), min(each[1]))):
        conditions = names(taken | kinds)
        if not names(kinds) or len(conditions) > MAX_CONDITIONS:
            continue
        ways = [{}, *_combinations(conditions)]
        compiles = {frozenset(k for k in taken | kinds if _holds(k, way)) for way in ways}
        if len(compiles) - 1 <= MAX_COMPILES:
            taken |= kinds
            out.update(ports)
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
class NetFlow:
    """How the nets that are one net are connected, by their ids without instance
    path; what :class:`Sources` needs."""

    #: On another clock, reset or signal in each compile (:func:`moving_nets`).
    moving: Container[str] = frozenset()
    #: Get their value from a net that is one net with them.
    fed: Container[str] = frozenset()
    #: The top-level units above a net or a process (``clocks.elaboration_tops``).
    tops_of: Callable[[str], frozenset[str]] = lambda _node: frozenset()


class Sources:
    """What each net of an analysis is the net of: the nets at its start, which are
    the same in every compile. A formal port is not enough: ``cap.c`` is on another
    clock in each, and is one net with every ``.c(...)`` of a module that is not
    analysed per instance."""

    def __init__(self, uf: Any, flow: NetFlow) -> None:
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

    def _start(self, root: str) -> frozenset[str]:
        from hdl_kgraph.graph.clocks import base_id

        kept = [
            n for n in {root, *self._members.get(root, ())} if base_id(n) not in self._flow.moving
        ]
        return frozenset([n for n in kept if base_id(n) not in self._flow.fed] or kept)

    def named(self, sources: frozenset[str]) -> str | None:
        """The net of this analysis that has the *sources* of a net of another."""
        roots = sorted({self._find(n) for n in sources})
        return next((root for root in roots if same_sources(self.of(root), sources)), None)


def same_sources(one: frozenset[str], other: frozenset[str]) -> bool:
    """Whether two nets of two analyses are the same one: one starts at every net
    that the other starts at. A module analysed per instance in one of them only
    has its nets once there and once per instance here."""
    from hdl_kgraph.graph.clocks import base_id

    if not one or not other:
        return False

    def within(small: frozenset[str], large: frozenset[str]) -> bool:
        real = {base_id(n) for n in large if base_id(n) == n}
        copied = {base_id(n) for n in large if base_id(n) != n}
        return all(
            n in large or base_id(n) in real or (base_id(n) == n and n in copied) for n in small
        )

    return within(one, other) or within(other, one)


def _same_place(one: str | None, other: str | None) -> bool:
    """Whether two instance paths can be one: None stands for every instance."""
    return one is None or other is None or one == other


def _verdict(row: Mapping[str, Any]) -> tuple[Any, ...]:
    """What the analysis says of a crossing: why it is none, or its synchronizer."""
    sync, unsync = row["synchronizer"], row.get("unsynchronized")
    return (
        None if sync is None else (sync["kind"], sync["stages"]),
        None if unsync is None else unsync["reason"],
        row["declared_safe"],
    )


#: What the analysis of another compile found: its label, its nets and the crossings.
OtherRows = tuple[str, Sources, list[dict[str, Any]]]


def added_rows(
    rows: list[dict[str, Any]],
    default: Sources,
    others: Sequence[OtherRows],
    name_of: Callable[[str], str],
) -> list[dict[str, Any]]:
    """*rows*, the crossings of the compile without defines, and those that only
    the *others* have: each with the label as ``only_with``, a confidence
    of 0.6 at most and its clocks named as in *rows*. A crossing is the same one if
    the two processes, the clocks, the signal and what is said of it are; a safe one
    is not added to one that is listed there."""
    from hdl_kgraph.graph.clocks import display_name
    from hdl_kgraph.graph.synchronizers import counts_unsynchronized

    if not others:
        return rows
    same = cache(same_sources)
    held: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        nets = [default.beside(row["driver_id"], root) for root in row["roots"]]
        held[row["driver_id"], row["reader_id"]].append({**row, "same": nets})
    out = list(rows)
    for label, sources, found in others:
        fresh: list[dict[str, Any]] = []
        for row in found:
            nets = [sources.beside(row["driver_id"], root) for root in row["roots"]]
            safe = row["declared_safe"] or not counts_unsynchronized(
                row["synchronizer"], row.get("conditional")
            )
            if any(
                _same_place(old["driver_instance"], row["driver_instance"])
                and _same_place(old["reader_instance"], row["reader_instance"])
                and all(map(same, old["same"], nets))
                and (safe or _verdict(old) == _verdict(row))
                for old in held[row["driver_id"], row["reader_id"]]
            ):
                continue
            fresh.append(
                {
                    **row,
                    "confidence": min(row["confidence"], CONFIDENCE_AMBIGUOUS),
                    "only_with": label,
                    "same": nets,
                    **{
                        end: display_name(root, name_of)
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
    seen: set[str] = set()
    for connection, src, dst in flows:
        if connection in compiles.choices or connection in compiles.loose:
            seen.add(dst)
        onward[src].add(dst)
    pending = list(seen)
    while pending:
        fresh = onward.get(pending.pop(), set()) - seen
        seen |= fresh
        pending.extend(fresh)
    return seen


def shape_compiles(compiles: Compiles, qual_of: Callable[[str], str]) -> dict[str, Any]:
    """The payload keys about *compiles*, present only when they say something:
    ``ifdef_compiles``, those analysed beside the one without defines, and
    ``ifdef_compiles_left_out``, those that were not, with the instances whose clock
    or reset depends on the branches."""
    out: dict[str, Any] = {}
    if compiles.others:
        out["ifdef_compiles"] = list(dict.fromkeys(c.label for c in compiles.others))
    if compiles.left_out:
        names = sorted({qual_of(inst) for inst, _formal, _actual in compiles.choices})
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
    "Compile",
    "Compiles",
    "OtherRows",
    "NetFlow",
    "Sources",
    "added_rows",
    "branch_compiles",
    "left_out_lines",
    "moving_nets",
    "same_sources",
    "shape_compiles",
    "upstream",
]
