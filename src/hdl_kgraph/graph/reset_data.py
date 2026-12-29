"""Data paths between flops under different asynchronous resets (#823).

The reset-domain crossings of :mod:`hdl_kgraph.graph.rdc` are resets launched
in one clock that reset flops of another. This module looks at the other half
of a reset-domain check: a register ``a`` under asynchronous reset ``rst_a_n``
whose value reaches, directly or through combinational logic, a register ``q``
of the **same** clock under another asynchronous reset ``rst_b_n``. While
``rst_a_n`` asserts alone, ``a`` changes asynchronously to the clock and ``q``
can go metastable.

* **Reset domains.** A register's reset domain is the set of alias roots of
  its asynchronous RESETS targets (in the RDC view, so per-instance copies
  stay apart, #180). A register with no asynchronous reset neither launches
  nor captures one of these crossings.
* **Implied resets.** Asserting ``rst_a_n`` is harmless when it also asserts
  every reset of ``q``: a reset of ``q`` that ``rst_a_n`` drives, through
  combinational logic (``rst_b_n = rst_a_n & por_n``) or through a register it
  resets asynchronously (a reset synchronizer, whose async assert follows
  ``rst_a_n``), at any depth, is implied by it (:func:`upstream_resets`).
  Polarity is not checked.
* **One entry per register pair.** The launching and capturing processes,
  the nets read, the clock, both reset domains and the first combinational
  process on the way (``via``).

* **Qualifiers.** A reader that loads under a condition driven, directly or
  through combinational logic, by a register of the same clock that every
  source reset the reader's resets do not imply also resets (asynchronously, or
  through a reset it drives) is held off while the source reset asserts, if
  that register's reset value disables the load: the usual qualified
  crossing. The entry stays listed and counted, with that register's net as
  ``qualifier``: the facts record a process's conditions, not which
  assignment each one guards, and the reset value is not compared with the
  condition, so it is for review.

Shared by the NetworkX and SQL builders through :func:`hdl_kgraph.graph.rdc.finish_rdc`.

* **Declared order.** ``[rdc] implies = [["rst_a_n", "rst_b_n"]]`` declares
  that asserting ``rst_a_n`` always asserts ``rst_b_n``: one more edge of
  :func:`upstream_resets`, so the data paths from flops under ``rst_a_n`` to
  flops under ``rst_b_n`` are not listed (counted in
  ``rdc_data_implied_count``), and a register under ``rst_b_n`` can qualify
  them.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from hdl_kgraph.graph import clocks

#: Cap on the ``rdc_data_crossings`` entries listed.
MAX_RESET_DATA_ENTRIES = 20

#: Cap on the nets, and on the resets, one entry names.
MAX_RESET_DATA_NAMES = 3


@dataclass(frozen=True)
class ResetDataCrossing:
    """A register under some asynchronous resets read by a register of the same
    clock under others that they do not imply. Ids are as analysed."""

    launcher: str
    reader: str
    signals: tuple[str, ...]
    domain_root: str
    source_resets: tuple[str, ...]
    reader_resets: tuple[str, ...]
    via: str | None
    #: The net of a register that holds the capture off while the source resets
    #: assert (#823), as analysed, or ``None``.
    qualifier: str | None = None


def reset_domains(
    view: clocks.AliasView, async_resets: Iterable[tuple[str, str, float]]
) -> dict[str, frozenset[str]]:
    """Process -> the alias roots of its asynchronous resets (*async_resets*:
    ``(process, net, confidence)``), per instance path."""
    out: dict[str, set[str]] = defaultdict(set)
    for proc, net, _conf in view.expand_edges(async_resets):
        out[proc].add(view.find(net))
    return {p: frozenset(r) for p, r in out.items()}


def upstream_resets(
    index: clocks.CdcIndex,
    domains: Mapping[str, frozenset[str]],
    implied: Mapping[str, Iterable[str]] = MappingProxyType({}),
) -> Callable[[str], frozenset[str]]:
    """The nets whose assertion asserts reset root *r*: *r*, and through every
    process driving it, the nets a combinational one reads and the
    asynchronous resets of a register, and the roots *implied* declares assert
    it (``[rdc] implies``, #823), transitively."""
    seen: dict[str, frozenset[str]] = {}

    def of(root: str) -> frozenset[str]:
        if root in seen:
            return seen[root]
        found: set[str] = set()
        stack = [root]
        while stack:
            net = stack.pop()
            if net in found:
                continue
            found.add(net)
            stack.extend(implied.get(net, ()))
            for proc in index.drivers.get(net, ()):
                if proc in index.ambiguous:
                    continue
                if proc in index.proc_domain:
                    stack.extend(domains.get(proc, ()))
                else:
                    stack.extend(r for r, _c, _s in index.reads.get(proc, ()))
        seen[root] = frozenset(found)
        return seen[root]

    return of


def condition_registers(index: clocks.CdcIndex, net: str) -> dict[str, set[str]]:
    """Register -> the nets it drives that *net* is driven from, back through
    combinational processes (every read of one), starting at *net* itself."""
    found: dict[str, set[str]] = defaultdict(set)
    seen, stack = {net}, [net]
    while stack:
        at = stack.pop()
        for proc in index.drivers.get(at, ()):
            if proc in index.ambiguous:
                continue
            if proc in index.proc_domain:
                found[proc].add(at)
                continue
            for root, _c, _s in index.reads.get(proc, ()):
                if root not in seen:
                    seen.add(root)
                    stack.append(root)
    return found


def reset_data_crossings(
    index: clocks.CdcIndex,
    view: clocks.AliasView,
    async_resets: Iterable[tuple[str, str, float]],
    conditions: Callable[[str], frozenset[str] | None] = lambda _proc: None,
    declared: Mapping[str, Iterable[str]] = MappingProxyType({}),
) -> list[ResetDataCrossing]:
    """The register pairs of one clock whose resets do not imply each other's
    (#823; see the module docstring). *conditions* gives the roots a process
    reads in a condition, ``None`` when its facts are not known; *declared* the
    roots the ``[rdc] implies`` pairs declare assert each reset root
    (:func:`hdl_kgraph.graph.clocks.implied_roots`)."""
    domains = reset_domains(view, async_resets)
    reset_nets = {r for roots in domains.values() for r in roots}
    registers = {p for p in index.proc_domain if domains.get(p)}
    # net root -> launching register -> the first combinational process on the
    # way ("" for none), to a fixpoint through combinational processes.
    launch: dict[str, dict[str, str]] = defaultdict(dict)
    for proc in sorted(registers):
        for root, _c, _s in index.drives.get(proc, ()):
            launch[root].setdefault(proc, "")
    combinational = sorted(
        p for p in index.reads if p not in index.proc_domain and p not in index.ambiguous
    )
    work = True
    while work:
        work = False
        for proc in combinational:
            came: dict[str, str] = {}
            for root, _c, _s in index.reads.get(proc, ()):
                for launcher, via in launch.get(root, {}).items():
                    came.setdefault(launcher, via or proc)
            if not came:
                continue
            for root, _c, _s in index.drives.get(proc, ()):
                held = launch[root]
                for launcher, via in came.items():
                    if launcher not in held:
                        held[launcher] = via
                        work = True
    upstream = upstream_resets(index, domains, declared)

    def asserts(reg: str) -> frozenset[str]:
        """The nets whose assertion resets *reg*."""
        return frozenset().union(*(upstream(r) for r in domains.get(reg, ())))

    def qualifier(reader: str, clock: str, unimplied: frozenset[str]) -> str | None:
        """The first net (by id) of a register of *clock* that a condition of
        *reader* is driven from and that every reset of *unimplied* resets."""
        held = conditions(reader)
        if not held or not unimplied:
            return None
        nets = sorted(
            net
            for cond in held
            for reg, driven in condition_registers(index, cond).items()
            if index.proc_domain[reg][0] == clock and unimplied <= asserts(reg)
            for net in driven
        )
        return nets[0] if nets else None

    pairs: dict[tuple[str, str], tuple[set[str], str]] = {}
    for reader in sorted(registers):
        mine = domains[reader]
        clock = index.proc_domain[reader][0]
        implied = frozenset().union(*(upstream(r) for r in mine))
        for root, _c, _s in index.reads.get(reader, ()):
            if root in mine or root in reset_nets:
                continue
            for launcher, via in sorted(launch.get(root, {}).items()):
                if launcher == reader or index.proc_domain[launcher][0] != clock:
                    continue
                theirs = domains[launcher]
                if theirs == mine or theirs <= implied:
                    continue
                signals, first = pairs.setdefault((launcher, reader), (set(), via))
                signals.add(root)
                if via and (not first or via < first):
                    pairs[launcher, reader] = (signals, via)
    out: list[ResetDataCrossing] = []
    for (launcher, reader), (signals, via) in sorted(pairs.items()):
        clock = index.proc_domain[reader][0]
        implied = frozenset().union(*(upstream(r) for r in domains[reader]))
        unimplied = frozenset(domains[launcher] - implied)
        out.append(
            ResetDataCrossing(
                launcher,
                reader,
                tuple(sorted(signals)),
                clock,
                tuple(sorted(domains[launcher])),
                tuple(sorted(domains[reader])),
                via or None,
                # A crossing net read as a condition is no qualifier of itself.
                qualifier(reader, clock, unimplied)
                if not signals & (conditions(reader) or set())
                else None,
            )
        )
    return out


def shape_reset_data(
    crossings: Iterable[ResetDataCrossing],
    qual_of: Callable[[str], str],
    name_of: Callable[[str], str],
    labels: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """The ``clock_domains`` keys of the crossings (#823), present only when
    there is one: ``rdc_data_count`` (entries before the cap) and
    ``rdc_data_crossings``, at most :data:`MAX_RESET_DATA_ENTRIES`, plus
    ``rdc_data_crossings_truncated`` on a cut list.

    One entry per pair of processes, by declaration, and pair of reset sets:
    ``launcher`` and ``reader``, ``signals`` (the nets the reader reads, the
    first :data:`MAX_RESET_DATA_NAMES`, ``signal_count`` past that), ``clock``,
    ``source_resets`` and ``reader_resets`` (the reset nets, by declaration),
    ``via`` (the first combinational process from the launcher; absent for a
    direct read), ``qualifier`` (last, present only when one is found: the
    register net that holds the capture off while the source resets assert),
    and, for processes analysed per instance path (#180),
    ``instances`` (``launcher path -> reader path``, the first
    :data:`MAX_RESET_DATA_NAMES`) and ``instance_count``. So the copies of one
    pair with the same resets in several instances are one entry, and two
    instances with the resets swapped are two."""
    base = clocks.base_id

    def resets(roots: Iterable[str]) -> tuple[str, ...]:
        return tuple(sorted({qual_of(base(r)) for r in roots}))

    def place(node_id: str) -> str:
        path = clocks.ctx_path(node_id)
        return "" if path is None else clocks.context_label(path, qual_of, name_of, labels)

    rows: dict[tuple[str, str, tuple[str, ...], tuple[str, ...], str], dict[str, Any]] = {}
    for c in crossings:
        key = (
            qual_of(base(c.launcher)),
            qual_of(base(c.reader)),
            resets(c.source_resets),
            resets(c.reader_resets),
            "" if c.qualifier is None else qual_of(base(c.qualifier)),
        )
        row = rows.setdefault(
            key,
            {
                "signals": set(),
                "clock": clocks.display_name(c.domain_root, name_of, labels),
                "via": None,
                "instances": set(),
            },
        )
        row["signals"].update(name_of(base(s)) for s in c.signals)
        if c.via is not None:
            via = qual_of(base(c.via))
            row["via"] = via if row["via"] is None else min(row["via"], via)
        ends = (place(c.launcher), place(c.reader))
        if any(ends):
            row["instances"].add(" -> ".join(e or "-" for e in ends))
    if not rows:
        return {}
    listed: list[dict[str, Any]] = []
    for (launcher, reader, source, mine, qualified), row in sorted(rows.items()):
        signals = sorted(row["signals"])
        paths = sorted(row["instances"])
        listed.append(
            {
                "launcher": launcher,
                "reader": reader,
                "signals": signals[:MAX_RESET_DATA_NAMES],
                **({"signal_count": len(signals)} if len(signals) > MAX_RESET_DATA_NAMES else {}),
                "clock": row["clock"],
                "source_resets": list(source[:MAX_RESET_DATA_NAMES]),
                "reader_resets": list(mine[:MAX_RESET_DATA_NAMES]),
                **({"via": row["via"]} if row["via"] else {}),
                **(
                    {"instances": paths[:MAX_RESET_DATA_NAMES], "instance_count": len(paths)}
                    if paths
                    else {}
                ),
                # Held off by a register the source resets reset (#823).
                **({"qualifier": qualified} if qualified else {}),
            }
        )
    out: dict[str, Any] = {
        "rdc_data_count": len(listed),
        "rdc_data_crossings": listed[:MAX_RESET_DATA_ENTRIES],
    }
    if len(listed) > MAX_RESET_DATA_ENTRIES:
        out["rdc_data_crossings_truncated"] = True
    return out
