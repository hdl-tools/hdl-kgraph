"""A ``set_case_analysis`` value behind plain copies and inversions (#428).

``assign func_mode = ~scan_mode;`` hands the value on that ``scan_mode`` is tied
to, inverted, and so do ``assign b = a;``, an ``always_comb`` that assigns ``b``
once and under no condition, and the gates ``buf`` and ``not``
(:attr:`~hdl_kgraph.graph.synchronizers.ProcFacts.moves`), in chains too. Any other
logic does not: a net that an ``&`` makes 0 is no tie.

Only a net of one bit is followed, from a net of one bit. The analysis has one
node for all bits of a net, and one tied bit of a vector says nothing of a copy of
it. A net with any other driver has no value, nor does one whose name the
process may mean two nets by. An input port that merges it with the net of another
instance (:class:`~hdl_kgraph.graph.clocks.JoiningFormals`) does not hand it on.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any, NamedTuple

if TYPE_CHECKING:
    from hdl_kgraph.graph.clocks import AliasView, CdcIndex
    from hdl_kgraph.graph.synchronizers import Facts
    from hdl_kgraph.graph.ties import TiedNets

#: Process -> ``(net root, confidence, net)`` of what it reads or drives.
Edges = Mapping[str, list[tuple[str, float, str]]]

_FLIPPED = {"0": "1", "1": "0"}


def carry_ties(
    view: AliasView,
    tied: TiedNets,
    nets: Iterable[str],
    reads: Edges,
    drives: Edges,
    readers: Mapping[str, Iterable[str]],
    drivers: Mapping[str, Iterable[str]],
    facts: Facts,
) -> tuple[dict[str, str], dict[str, str], list[str]]:
    """The values of *tied*, by alias root and by net as read, with those of the nets
    behind plain copies and inversions of the tied nets *nets*; and those nets: real
    ids, or the copied ids of a net that has a value in some instances only. A net
    that has a value already keeps it. Shared by the CDC bridge and the RDC walk, and
    by both builders."""
    from hdl_kgraph.graph.clocks import base_id

    out, behind = dict(tied.roots), dict(tied.reads)
    if facts is None or not any((*out.values(), *behind.values())):
        return out, behind, []
    vector = {r for net in nets if not _one_bit(facts, base_id(net)) for r in view.roots_of(net)}
    pins = {view.find(net) for net, value in behind.items() if value}
    fresh = {root for root, value in out.items() if value} | pins
    prefetch = getattr(facts, "prefetch", None)  # the SQL facts batch their reads
    found: set[str] = set()

    def moved(proc: str) -> dict[str, str]:
        """Net of one bit that *proc* only moves another one to -> its value."""
        held = facts.proc(base_id(proc))
        if held is None or not held.moves:
            return {}
        sources, targets = _by_name(facts, reads, proc), _by_name(facts, drives, proc)
        each: dict[str, str] = {}
        for lhs, rhs, inverted in held.moves:
            source, target = sources.get(rhs, []), targets.get(lhs, [])
            if len(source) == len(target) == 1 and source[0].bit and target[0].bit:
                net, root = source[0].net, source[0].root
                value = "" if root in vector else behind.get(net) or out.get(root, "")
                each[target[0].net] = _FLIPPED.get(value, "") if inverted else value
        return each

    while fresh:
        procs = sorted({p for root in fresh for p in readers.get(root, ())})
        if prefetch is not None and procs:
            prefetch({base_id(p) for p in procs})
        procs = [p for p in procs if (held := facts.proc(base_id(p))) is not None and held.moves]
        near = sorted({r for p in procs for r, _conf, _net in drives.get(p, ()) if r not in out})
        fresh = set()
        if prefetch is not None and near:
            prefetch(
                {
                    base_id(i)
                    for root in near
                    for p in drivers.get(root, ())
                    for i in (p, *(n for _r, _c, n in (*reads.get(p, ()), *drives.get(p, ()))))
                }
            )
        for root in near:
            driven: dict[str, set[str]] = defaultdict(set)  # net -> the values it is driven to
            for proc in drivers.get(root, ()):
                each = moved(proc)
                for target, _conf, net in drives.get(proc, ()):
                    if target == root:
                        driven[net].add(each.get(net, ""))
            if view.joining is None or not any(map(_only, zip(driven.values()))):
                continue
            joined = _joined(view, facts, root)
            for net in sorted(driven):
                if net in behind or root in out or not _only([driven[net]]):
                    continue
                here = view.joining.connected(net, joined)
                value = _only(driven[n] for n in (here if joined else driven) if n in driven)
                if not value or not all(_one_bit(facts, base_id(n)) for n in here):
                    continue
                if joined:
                    behind.update((n, value) for n in here if n not in behind)
                else:
                    out[root] = value
                found.update(here & driven.keys())
                fresh.add(root)
    return out, behind, _named(view, found)


def _only(values: Iterable[set[str]]) -> str:
    """The one value in all of *values*, or ``""``."""
    each = set().union(*values)
    return each.pop() if len(each) == 1 else ""


def shape_derived(
    index: CdcIndex,
    qual_of: Callable[[str], str],
    name_of: Callable[[str], str],
    labels: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """The nets of :func:`carry_ties` in the clock payload, as ``static_derived``
    (as ``static_nets`` is), and their number; nothing if there is none."""
    from hdl_kgraph.graph.clocks import MAX_STATIC_NAMES, qualified_label

    derived = set(index.static_derived)
    nets = sorted({qualified_label(net, qual_of, name_of, labels) for net in derived})
    if not nets:
        return {}
    return {"static_derived_count": len(derived), "static_derived": nets[:MAX_STATIC_NAMES]}


def _one_bit(facts: Facts, net: str) -> bool:
    held = facts.net(net)
    return held is not None and not held.wide


def _joined(view: AliasView, facts: Facts, root: str) -> set[str]:
    """The input ports that make several nets one net *root*. An output port does
    not: what drives it, drives them all."""
    from hdl_kgraph.graph.clocks import base_id

    found = [] if view.joining is None else view.joining(root)
    held = [(formal, facts.net(base_id(formal))) for formal in found]
    return {formal for formal, net in held if net is None or not net.output}


class _Net(NamedTuple):
    net: str
    bit: bool  # of one bit
    root: str


def _by_name(facts: Facts, edges: Edges, proc: str) -> dict[str, list[_Net]]:
    """Name -> the nets that *proc* means by it."""
    from hdl_kgraph.graph.clocks import base_id

    out: dict[str, list[_Net]] = defaultdict(list)
    for root, _conf, net in edges.get(proc, ()):
        held = facts.net(base_id(net))
        if held is not None:
            out[held.name].append(_Net(net, not held.wide, root))
    return out


def _named(view: AliasView, found: set[str]) -> list[str]:
    """The nets *found*, one that all copies of a net are in by its real id."""
    from hdl_kgraph.graph.clocks import base_id

    ctx = view.contexts
    out: set[str] = set()
    for net in found:
        real = base_id(net)
        whole = ctx is None or all(copy in found for copy in ctx.copies(real))
        out.add(real if whole else net)
    return sorted(out)
