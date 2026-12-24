"""A ``set_case_analysis`` value behind plain copies and inversions (#428).

``assign func_mode = ~scan_mode;`` hands the value on that ``scan_mode`` is tied
to, inverted, and so do ``assign b = a;``, an ``always_comb`` that assigns ``b``
once and under no condition, and the gates ``buf`` and ``not``
(:attr:`~hdl_kgraph.graph.synchronizers.ProcFacts.moves`), in chains too. Any other
logic does not: a net that an ``&`` makes 0 is no tie.

Only a net of one bit is followed, from a net of one bit. The analysis has one
node for all bits of a net, and one tied bit of a vector says nothing of a copy of
it. A net with any other driver keeps no value, nor does one whose name the
process may mean two nets by.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hdl_kgraph.graph.clocks import AliasView
    from hdl_kgraph.graph.synchronizers import Facts

#: Process -> ``(net root, confidence, net)`` of what it reads or drives.
Edges = Mapping[str, list[tuple[str, float, str]]]

_FLIPPED = {"0": "1", "1": "0"}


def carry_ties(
    view: AliasView,
    ties: Mapping[str, str],
    values: Mapping[str, str],
    reads: Edges,
    drives: Edges,
    readers: Mapping[str, Iterable[str]],
    drivers: Mapping[str, Iterable[str]],
    facts: Facts,
) -> tuple[dict[str, str], list[str]]:
    """*values* (alias root -> tied value, of the tied nets *ties*) with those of the
    nets behind plain copies and inversions, and those nets: real ids, or the copied
    ids of a net that has a value in some instances only. A net that has a
    value already keeps it. Shared by the CDC bridge and the RDC walk, and by
    both builders."""
    from hdl_kgraph.graph.clocks import base_id

    out = dict(values)
    vector = {
        root for net in ties if not _one_bit(facts, base_id(net)) for root in view.roots_of(net)
    }
    fresh = sorted(root for root, value in values.items() if value and root not in vector)
    prefetch = getattr(facts, "prefetch", None)  # the SQL facts batch their reads
    found: set[str] = set()

    def moved(proc: str) -> dict[str, tuple[str, bool]]:
        """Net of one bit that *proc* only moves another one to -> the root of
        that one, and whether inverted."""
        held = facts.proc(base_id(proc))
        if held is None or not held.moves:
            return {}
        sources, targets = _by_name(facts, reads, proc), _by_name(facts, drives, proc)
        each: dict[str, tuple[str, bool]] = {}
        for lhs, rhs, inverted in held.moves:
            source, target = sources.get(rhs, []), targets.get(lhs, [])
            if len(source) == len(target) == 1 and source[0][1] and target[0][1]:
                each[target[0][0]] = (source[0][2], inverted)
        return each

    while fresh:
        procs = sorted({p for root in fresh for p in readers.get(root, ())})
        if prefetch is not None and procs:
            prefetch({base_id(p) for p in procs})
        procs = [p for p in procs if (held := facts.proc(base_id(p))) is not None and held.moves]
        near = sorted(
            {root for p in procs for root, _conf, _net in drives.get(p, ()) if root not in out}
        )
        fresh = []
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
            nets: set[str] = set()
            driven: set[str] = set()  # the values of its drivers, "" for no copy of a tie
            for proc in drivers.get(root, ()):
                each = moved(proc)
                for target, _conf, net in drives.get(proc, ()):
                    if target != root:
                        continue
                    nets.add(net)
                    source, inverted = each.get(net, ("", False))
                    if source == root and not inverted:
                        continue  # a rename: the two nets are one
                    value = "" if source in vector else out.get(source, "")
                    driven.add(_FLIPPED.get(value, "") if inverted else value)
            if len(driven) == 1 and (value := driven.pop()):
                out[root] = value
                found.update(nets)
                fresh.append(root)
    return out, _named(view, found)


def _one_bit(facts: Facts, net: str) -> bool:
    held = facts.net(net)
    return held is not None and not held.wide


def _by_name(facts: Facts, edges: Edges, proc: str) -> dict[str, list[tuple[str, bool, str]]]:
    """Name -> the ``(net id, whether of one bit, root)`` that *proc* means by it."""
    from hdl_kgraph.graph.clocks import base_id

    out: dict[str, list[tuple[str, bool, str]]] = defaultdict(list)
    for root, _conf, net in edges.get(proc, ()):
        held = facts.net(base_id(net))
        if held is not None:
            out[held.name].append((net, not held.wide, root))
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
