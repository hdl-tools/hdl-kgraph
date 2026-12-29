"""Reset-domain crossings (#225).

The CDC bridge (:func:`hdl_kgraph.graph.clocks._bridge_combinational`) lets a
reset net take a launch domain through one combinational process at most, and
none from another reset net (#641): followed fully, reset networks (a PLL lock ANDed in, a scan
reset mux, synchronized resets ANDed together) carried their launchers'
domains to every flop and datapath they touch, some 1 800 extra suspects on
the validation SoC. This module looks at those networks separately, per
asynchronous reset rather than per flop, and never counts in
``cdc_suspect_count``:

* **The view.** :func:`rdc_view` is :func:`hdl_kgraph.graph.clocks.alias_view`
  with the CLOCKED_BY *and* RESETS targets as roots: a module instantiated on
  several resets (a reset mux, a reset synchronizer) is analysed per instance
  path like one on several clocks (#180), so its output formal does not merge
  every reset it produces; whole-net copies on reset paths alias too (#198).
  Clock domains, gated clocks (#216) and select links (#224) resolve as in the
  clock view.
* **Launch domains.** For each asynchronous reset net (the alias root of an
  ``is_async`` RESETS target), walk back from it through every combinational
  process driving it, at any depth, to the registers that drive it: their
  clock domains are the reset's launch domains (:func:`reset_sources`). A
  register ends the walk, so a reset a synchronizer re-times in domain B is
  launched in B whatever resets the synchronizer itself. An undriven net (a
  primary reset input) launches nothing.
* **Crossings.** A reset launched in domain A that asynchronously resets
  flops clocked in domain B ≠ A is a reset-domain crossing: its de-assertion
  is not synchronized to B. The flops of a recognized reset synchronizer
  (:func:`hdl_kgraph.graph.synchronizers.reset_sync_stages`: two or more
  stages loading a constant, async assert / sync de-assert) are exempt, since
  asserting them asynchronously is their purpose. One crossing per (reset,
  launching register, reset domain), naming the flops it resets and why:

  - ``logic_after_sync`` — a recognized reset synchronizer in B drives the
    reset too, but logic after it (an AND of resets, a scan reset mux) mixes
    in the A-domain register;
  - ``sync_in_other_domain`` — the A-domain register is itself a reset
    synchronizer: the reset is synchronized, but to A, not to the flops' B;
  - ``no_synchronizer`` — neither.

  A launcher is paired only with flops some top-level unit elaborates
  together with it (:func:`hdl_kgraph.graph.clocks.elaboration_tops`): a
  shared formal port can merge the resets of several testbenches.
* **Case analysis.** A net an SDC ``set_case_analysis 0|1`` ties (#222) is
  quasi-static, so the walk back from a reset stops there: a scan-mode
  select tied to 0 launches no crossing through the DFT reset muxes it
  drives, and a reset tied constant has no launcher at all. What the ties
  hide is counted (``rdc_static_suppressed_count``), never dropped silently.
* **Synchronous resets (#238).** A reset read as a condition in a clocked
  process (a non-``is_async`` RESETS edge: reset-named, #226) is read as data
  by the CDC report, which lets it take a launch domain through one
  combinational process at most. The deeper ones are reported here, walked
  back like an asynchronous reset, as ``sync_reset_no_synchronizer``: a
  launch domain the CDC report already gives the reset (a register driving
  it directly or through one process, :func:`_cdc_launch_domains`) is left
  to that report, so each crossing is in exactly one view and
  ``cdc_suspect_count`` does not move.
* **Multi-clock processes (#238).** A launcher or flop clocked by several
  domains (#212) counts in each of them; a launcher and a flop on exactly
  the same clocks are not paired, and an entry involving such a process is
  marked ``ambiguous`` and counted (``rdc_ambiguous_count``).
* **SDC exceptions (#238, #276).** A ``set_false_path`` on the reset net
  declares its crossings safe: they are dropped and counted
  (``rdc_suppressed_count``). ``set_clock_groups -asynchronous`` (or
  ``-logically_exclusive`` / ``-physically_exclusive``) and a clock-to-clock
  ``set_false_path`` only declare the clocks asynchronous: as in the CDC
  report, an unsynchronized crossing between them stays listed, marked
  ``declared_async`` (every reset-domain crossing is unsynchronized in its
  reset domain), unless ``[cdc] async_groups = "all"`` (:func:`declared_safe`).
* **Payload.** :func:`shape_rdc` lists one entry per reason and *reach*: the
  launching registers that reach exactly the same flops through the same
  resets are one entry, so a structure (a PLL model's lock registers, a
  scan-mode register behind every DFT reset mux) is listed once with all its
  sources, however many instance paths it occurs in; the instance paths of
  launchers analysed per instance are named (``launcher_instances``).

* **Tied selects (#236).** The walk also skips what a tied select does not
  pick: the other operand of a ``?:``, the arms of an ``if``/``case`` it does
  not take, the rest of an AND it makes 0
  (:func:`hdl_kgraph.graph.clocks.tied_drops`), for asynchronous and
  synchronous resets alike. :func:`_cdc_launch_domains` mirrors the CDC
  bridge with the same drops, and a flop that reads a synchronous reset only
  where a tied select does not pick is not reset by it.

Not modelled: the `` `ifdef`` alternative marking of #193.
"""

from __future__ import annotations

import functools
from collections import defaultdict
from collections.abc import Callable, Container, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import cache
from typing import Any

from hdl_kgraph.graph import clocks, reset_data, synchronizers, ties
from hdl_kgraph.graph.bit_reach import BitReach
from hdl_kgraph.graph.bits import BitFacts, ClockBits
from hdl_kgraph.graph.branch_compiles import ClockSource, Compile, NetFlow, covers, same_clock
from hdl_kgraph.graph.lookups import edges_of
from hdl_kgraph.graph.port_expressions import PortExpression
from hdl_kgraph.graph.shapes import Shapes
from hdl_kgraph.graph.tie_bits import constant_reads
from hdl_kgraph.graph.tie_copies import carry_ties

#: The reasons a reset-domain crossing is reported, in precedence order.
RDC_REASONS = (
    "logic_after_sync",
    "sync_in_other_domain",
    "no_synchronizer",
    "sync_reset_no_synchronizer",
)


@dataclass(frozen=True)
class RdcCrossing:
    """One reset launched in one domain and resetting flops in another.

    Ids are as analysed (per-instance copies included, #180)."""

    reset: str
    launch_root: str
    domain_root: str
    flops: tuple[str, ...]
    launcher: str
    depth: int
    via: str | None
    why: str
    #: The launcher or a flop is clocked by several domains (#212, #238).
    ambiguous: bool = False
    #: An SDC domain-level declaration (``set_clock_groups`` or a clock-to-clock
    #: ``set_false_path``) covers the crossing, which is still listed (#276).
    declared_async: bool = False
    #: The compile that has it, if the one without defines has not (#639).
    only_with: str = ""


#: What the analysis of another compile found (#639): its label, its view and
#: the crossings.
Found = tuple[str, clocks.AliasView, list[RdcCrossing]]


def added_crossings(
    crossings: list[RdcCrossing], view: clocks.AliasView, others: Iterable[Found], flow: NetFlow
) -> list[RdcCrossing]:
    """*crossings*, those of the compile without defines as analysed in *view*, and
    those that only the *others* have (#639), their clocks as in *view* where it has
    them. *flow* is :func:`clocks.net_flow`."""
    base = clocks.base_id
    same = cache(same_clock)
    default = view.sources(flow)
    # (launcher, reason, flop), without instance paths -> (launch clock, clock, flop)
    held: dict[tuple[str, str, str], list[tuple[ClockSource, ClockSource, str]]]
    held = defaultdict(list)
    ctx = view.contexts

    def each(flop: str) -> list[str]:
        """The copies of *flop*, of another compile, that *view* tells apart (#687)."""
        path = clocks.ctx_path(flop)
        paths = () if ctx is None else ctx.paths.get(ctx.owner.get(base(flop), ""), ())
        inside = [p for p in paths if covers(path, p)]
        return [clocks.ctx_id(base(flop), p) for p in inside if not covers(p, path)] or [flop]

    for c in crossings:
        launch = default.clock(c.launcher, c.launch_root)
        domain = default.clock(c.launcher, c.domain_root)
        for flop in c.flops:
            held[base(c.launcher), c.why, base(flop)].append((launch, domain, flop))
    out = list(crossings)
    for label, other, found in others:
        sources = other.sources(flow)
        fresh = []
        for c in found:
            launch = sources.clock(c.launcher, c.launch_root)
            domain = sources.clock(c.launcher, c.domain_root)
            new = tuple(
                flop
                for flop in dict.fromkeys(copy for flop in c.flops for copy in each(flop))
                if not any(
                    covers(clocks.ctx_path(old), clocks.ctx_path(flop))
                    and same(old_launch, launch)
                    and same(old_domain, domain)
                    for old_launch, old_domain, old in held[base(c.launcher), c.why, base(flop)]
                )
            )
            if new:
                out.append(
                    replace(
                        c,
                        flops=new,
                        launch_root=(launch[0] and default.named(launch[1])) or c.launch_root,
                        domain_root=(domain[0] and default.named(domain[1])) or c.domain_root,
                        only_with=label,
                    )
                )
                fresh += [(c, launch, domain, flop) for flop in new]
        for c, launch, domain, flop in fresh:
            held[base(c.launcher), c.why, base(flop)].append((launch, domain, flop))
    return out


def rdc_view(
    bindings: list[clocks.Binding],
    clocked: Iterable[tuple[str, str]],
    resets: Iterable[tuple[str, str]],
    hierarchy: Callable[[], clocks.Hierarchy],
    copies: Iterable[clocks.Copy] = (),
    gates: Iterable[clocks.Gate] = (),
    drives: Callable[[], Iterable[tuple[str, str, float]]] = lambda: (),
    selects: Iterable[clocks.SelectBinding] = (),
    sdc: clocks.SdcPaths | None = None,
    expressions: Iterable[PortExpression] = (),
    reads: Callable[[], Iterable[tuple[str, str, float]]] = lambda: (),
    bits: ClockBits | None = None,
    apart: Iterable[str] = (),
    looks: clocks.Looks = clocks.NO_LOOKS,
) -> clocks.AliasView:
    """The aliasing the RDC analysis reads: clock *and* reset targets as roots,
    expanded like the clock view where an SDC object names one instance
    (*sdc*, #279), and the modules *apart*, too."""
    clocked = list(clocked)
    resets = list(resets)
    return clocks.alias_view(
        bindings,
        [*clocked, *resets],
        hierarchy,
        copies,
        gates,
        drives,
        selects,
        sdc=sdc,
        expressions=expressions,
        clock_edges=clocked,
        reads=reads,
        bits=bits,
        resets=resets,
        apart=apart,
        looks=looks,
    )


def rdc_index(
    view: clocks.AliasView,
    clocked: Iterable[tuple[str, str, float]],
    reads: Iterable[tuple[str, str, float]],
    drives: Iterable[tuple[str, str, float]],
) -> clocks.CdcIndex:
    """The per-process facts of *view*: :func:`clocks.cdc_analysis`'s index
    without the bridge (domains, reads, drives, select links, expressions)."""
    find = view.find
    proc_domain: dict[str, tuple[str, float]] = {}
    proc_roots: dict[str, set[str]] = defaultdict(set)
    for proc, clock, conf in view.expand_edges(clocked, cap=True):
        root = find(clock)
        proc_roots[proc].add(root)
        held = proc_domain.get(proc)
        if held is None:
            proc_domain[proc] = (root, conf)
        elif held[0] != root:
            proc_domain[proc] = ("", 0.0)
    ambiguous = {p for p, d in proc_domain.items() if not d[0]}
    read_facts: dict[str, list[tuple[str, float, str]]] = defaultdict(list)
    drive_facts: dict[str, list[tuple[str, float, str]]] = defaultdict(list)
    readers: dict[str, set[str]] = defaultdict(set)
    drivers: dict[str, set[str]] = defaultdict(set)
    link_reads = [(lid, src, conf) for lid, src, _dst, conf in view.links]
    link_reads += [(x.id, sig, conf) for x in view.expressions for sig, conf in x.reads]
    link_drives = [(lid, dst, conf) for lid, _src, dst, conf in view.links]
    link_drives += [(x.id, sig, conf) for x in view.expressions for sig, conf in x.drives]
    for proc, sig, conf in [*view.expand_edges(reads), *link_reads]:
        read_facts[proc].append((find(sig), conf, sig))
        readers[find(sig)].add(proc)
    for proc, sig, conf in [*view.expand_edges(drives), *link_drives]:
        drive_facts[proc].append((find(sig), conf, sig))
        drivers[find(sig)].add(proc)
    return clocks.CdcIndex(
        proc_domain={p: d for p, d in proc_domain.items() if d[0]},
        reads=dict(read_facts),
        drives=dict(drive_facts),
        readers={k: sorted(v) for k, v in readers.items()},
        drivers={k: sorted(v) for k, v in drivers.items()},
        ambiguous=ambiguous,
        ambiguous_roots={p: sorted(proc_roots[p]) for p in sorted(ambiguous)},
        links={lid: (find(src), find(dst)) for lid, src, dst, _c in view.links},
        expressions={x.id: x.facts for x in view.expressions},
    )


def reset_sources(
    index: clocks.CdcIndex,
    reset: str,
    tied: Container[str] = (),
    drops: Mapping[str, Container[str]] | None = None,
) -> dict[str, tuple[int, str]]:
    """The registers driving *reset* (a net root) through combinational
    logic of any depth: register -> (depth, first process from the reset).

    A breadth-first walk back from the reset through its drivers; a
    clocked process (multi-clock ones included) ends it, and so does a net
    an SDC ``set_case_analysis`` ties (*tied*, alias roots, #222): a
    constant launches nothing. Nor does the walk follow what a tied select
    does not pick (*drops*: process -> net roots, :func:`clocks.tied_drops`,
    #236): a DFT reset mux whose scan-mode select is tied to 0 is followed
    through its functional reset only. Per register the shallowest path is
    kept, then the smallest first process: order-free."""
    drops = drops or {}
    clocked = index.proc_domain.keys() | index.ambiguous
    best: dict[str, tuple[int, str]] = {}
    seen: dict[str, str] = {reset: ""}
    frontier = {reset: ""}
    depth = 0
    while frontier:
        nxt: dict[str, str] = {}
        for net, via in sorted(frontier.items()):
            if net in tied:
                continue
            for proc in index.drivers.get(net, ()):
                if proc in clocked:
                    held = best.get(proc)
                    if held is None or (depth, via) < held:
                        best[proc] = (depth, via)
                    continue
                first = via or proc
                gone = drops.get(proc, ())
                for root, _conf, _sig in index.reads.get(proc, ()):
                    if root in gone:
                        continue
                    if root not in seen and (root not in nxt or first < nxt[root]):
                        nxt[root] = first
        seen.update(nxt)
        frontier = nxt
        depth += 1
    return best


def rdc_crossings(
    index: clocks.CdcIndex,
    async_resets: Iterable[tuple[str, str, float]],
    view: clocks.AliasView,
    facts: synchronizers.Facts,
    prefetch: Callable[[set[str]], None] = lambda _ids: None,
    tops_of: Callable[[str], frozenset[str]] | None = None,
    static_nets: Iterable[str] | Mapping[str, str] = (),
    sync_resets: Iterable[tuple[str, str, float]] = (),
    bits: BitReach | None = None,
    apart: Callable[[str, str], bool] | None = None,
) -> list[RdcCrossing]:
    """Every reset-domain crossing (see the module docstring), one per
    (reset, launching register, reset domain), sorted by ids.

    *async_resets* are the ``is_async`` RESETS edges ``(process, net,
    confidence)`` in real ids; they are expanded per instance through *view*.
    *sync_resets* are the other RESETS edges of processes (#238): the
    synchronous resets, whose crossings the CDC report does not already list
    (:func:`_cdc_launch_domains`) are reported as
    ``sync_reset_no_synchronizer``.
    *prefetch* is told which real ids the synchronizer recognition is about to
    read, so the SQL path can fetch them in one batch. *tops_of* (node ->
    the top-level units elaborating it, :func:`clocks.elaboration_tops`)
    keeps a launcher and a flop apart unless some top holds both.
    *static_nets* are the nets SDC case analysis ties (#222), real ids: the
    walk back from a reset stops at them (:func:`reset_sources`). When it maps
    each net to its tied value (:attr:`clocks.CdcIndex.static_values`, #236),
    the walk also skips what a tied select does not pick.

    A process clocked by several domains (:attr:`clocks.CdcIndex.ambiguous`,
    #212) counts in each of them; a launcher and a flop clocked by exactly
    the same domains are not paired, and a crossing involving either is
    marked ``ambiguous`` (#238). With *bits* a launcher and a flop are paired only if
    it may write a bit of the reset that the flop reads (#632), and never if they are
    *apart* (:class:`clocks.ApartBranches`, #737)."""
    base = clocks.base_id

    def roots(proc: str) -> tuple[str, ...]:
        held = index.proc_domain.get(proc)
        if held is not None:
            return (held[0],)
        return tuple(index.ambiguous_roots.get(proc, ()))

    def grouped(edges: Iterable[tuple[str, str, float]]) -> dict[tuple[str, str], set[str]]:
        """(reset root, domain root) -> the flops it resets."""
        out: dict[tuple[str, str], set[str]] = defaultdict(set)
        for proc, net, _conf in view.expand_edges(edges):
            for domain in roots(proc):
                out[(view.find(net), domain)].add(proc)
        return out

    def per_reset(groups: dict[tuple[str, str], set[str]]) -> dict[str, dict[str, set[str]]]:
        out: dict[str, dict[str, set[str]]] = defaultdict(dict)
        for (reset, domain), flops in groups.items():
            out[reset][domain] = flops
        return out

    async_resets = list(async_resets)
    sync_resets = list(sync_resets)
    groups = grouped(async_resets)
    by_reset = per_reset(groups)
    held = ties.held(view, static_nets)
    tied = held.roots
    values, reads, _nets = carry_ties(
        view, held, static_nets, index.reads, index.drives, index.readers, index.drivers, facts
    )
    constant, true = constant_reads(held, bits, index.readers, index.drivers)
    drops = clocks.tied_drops(
        index.reads,
        index.readers,
        values,
        facts,
        index.expressions,
        reads,
        index.proc_domain.keys() | index.ambiguous,
        constant,
        true,
    )
    # The flops on a tied pin (#657) or bit (#693), which the reset does not reach.
    behind = {
        (view.find(net), proc)
        for proc, net, _conf in (
            view.expand_edges([*async_resets, *sync_resets]) if held.reads else ()
        )
        if net in held.reads
    } | {(root, proc) for proc, roots in constant.items() for root in roots}
    # A flop reading a synchronous reset only where a tied select does not
    # pick it (#236) is not reset by it: like the CDC bridge's reader.
    by_sync = per_reset(
        {
            key: kept
            for key, flops in grouped(sync_resets).items()
            if (
                kept := {
                    p for p in flops if key[0] not in drops.get(p, ()) and (key[0], p) not in behind
                }
            )
        }
    )
    sources = {
        reset: reset_sources(index, reset, tied, drops)
        for reset in sorted(by_reset.keys() | by_sync)
    }

    def launch_of(reset: str) -> set[str]:
        return {d for r in sources[reset] for d in roots(r)}

    # Only the (reset, domain) pairs some crossing may involve need the
    # synchronizer recognition: a launcher's own pair, a crossing's flops.
    candidates: dict[str, set[str]] = {}
    for reset, domains in sorted(by_reset.items()):
        launch = launch_of(reset)
        if any(launch - {d} for d in domains):
            candidates[reset] = launch
    wanted: set[tuple[str, str]] = set()
    launcher_resets = _launcher_resets(groups)
    for reset in candidates:
        wanted.update((reset, d) for d in by_reset[reset])
        for reg in sources[reset]:
            wanted.update(launcher_resets.get(reg, ()))
    procs = sorted({p for key in wanted for p in groups[key]})
    prefetch(
        {
            base(n)
            for p in procs
            for n in (
                p,
                *(s for _r, _c, s in index.reads.get(p, ())),
                *(s for _r, _c, s in index.drives.get(p, ())),
            )
        }
    )
    sync_of_proc: dict[str, int] = {}
    for key in sorted(wanted):
        flops = groups[key]
        stages = synchronizers.reset_sync_stages(index, facts, base, flops)
        for proc in flops:
            drives = {root for root, _c, _s in index.drives.get(proc, ())}
            if drives and drives <= stages.keys():
                n = max(stages[r] for r in drives)
                sync_of_proc[proc] = max(n, sync_of_proc.get(proc, 0))

    def is_sync(proc: str) -> bool:
        return sync_of_proc.get(proc, 0) > 0

    def together(a: str, b: str) -> bool:
        if apart is not None and apart(a, b):
            return False
        return tops_of is None or bool(tops_of(a) & tops_of(b))

    def launchers_by_domain(reset: str) -> dict[str, list[str]]:
        out: dict[str, list[str]] = defaultdict(list)
        for reg in sorted(sources[reset]):
            for domain in roots(reg):
                out[domain].append(reg)
        return out

    def crossing(
        reset: str, src: str, dst: str, hit: tuple[str, ...], reg: str, why: str
    ) -> RdcCrossing:
        depth, via = sources[reset][reg]
        odd = len(roots(reg)) > 1 or any(len(roots(p)) > 1 for p in hit)
        return RdcCrossing(reset, src, dst, hit, reg, depth, via or None, why, odd)

    def reaches(reg: str, proc: str, reset: str) -> bool:
        held = None if bits is None else bits.reached(proc, reset)
        return held is None or any(reg in registers for registers in held.values())

    out: list[RdcCrossing] = []
    for reset, launch in sorted(candidates.items()):
        by_domain = launchers_by_domain(reset)
        for domain, flops in sorted(by_reset[reset].items()):
            raw = sorted(p for p in flops if not is_sync(p) and (reset, p) not in behind)
            for src_domain in sorted(launch - {domain}):
                for reg in by_domain[src_domain]:
                    # A shared formal can merge the resets of several tops
                    # (#193): pair a launcher only with flops of its own top.
                    # A launcher and a flop on the same clocks never cross.
                    hit = tuple(
                        p
                        for p in raw
                        if together(reg, p)
                        and set(roots(p)) != set(roots(reg))
                        and reaches(reg, p, reset)
                    )
                    if not hit:
                        continue
                    if any(
                        is_sync(r) and together(reg, r) and any(reaches(r, p, reset) for p in hit)
                        for r in by_domain.get(domain, ())
                    ):
                        why = "logic_after_sync"
                    elif is_sync(reg):
                        why = "sync_in_other_domain"
                    else:
                        why = "no_synchronizer"
                    out.append(crossing(reset, src_domain, domain, hit, reg, why))
    if by_sync:
        reset_nets = {
            view.find(net) for _p, net, _c in view.expand_edges([*async_resets, *sync_resets])
        }
    for reset, by_domain_flops in sorted(by_sync.items()):
        launch = launch_of(reset)
        if not any(launch - {d} for d in by_domain_flops):
            continue
        # What the CDC report already lists (#238): a reset read as data in
        # a single-clock flop, launched in a domain a register reaches it
        # from directly or through one combinational process.
        listed = _cdc_launch_domains(index, reset, reset_nets, tied, drops)
        by_domain = launchers_by_domain(reset)
        for domain, flops in sorted(by_domain_flops.items()):
            for src_domain in sorted(launch - {domain}):
                for reg in by_domain[src_domain]:
                    hit = tuple(
                        p
                        for p in sorted(flops)
                        if together(reg, p)
                        and set(roots(p)) != set(roots(reg))
                        and not (p in index.proc_domain and src_domain in listed)
                        and reaches(reg, p, reset)
                    )
                    if hit:
                        out.append(crossing(reset, src_domain, domain, hit, reg, SYNC_RESET_REASON))
    return out


#: The reason of a synchronous reset's crossing (#238).
SYNC_RESET_REASON = "sync_reset_no_synchronizer"


def _cdc_launch_domains(
    index: clocks.CdcIndex,
    reset: str,
    reset_nets: Container[str],
    tied: Container[str],
    drops: Mapping[str, Container[str]] | None = None,
) -> set[str]:
    """The launch domains the CDC report gives *reset* (a net root), read as
    data (:func:`clocks._bridge_combinational`): those of the single-clock
    registers driving it directly or through one combinational process,
    reading a net that is neither a reset nor tied, nor one a tied select
    does not pick (*drops*, #236, as the bridge's reads). Deeper ones are
    the RDC view's (#238)."""
    drops = drops or {}
    out: set[str] = set()
    for proc in index.drivers.get(reset, ()):
        held = index.proc_domain.get(proc)
        if held is not None:
            out.add(held[0])
            continue
        if proc in index.ambiguous:
            continue
        gone = drops.get(proc, ())
        for root, _conf, _sig in index.reads.get(proc, ()):
            if root in reset_nets or root in tied or root in gone:
                continue
            for reg in index.drivers.get(root, ()):
                held = index.proc_domain.get(reg)
                if held is not None:
                    out.add(held[0])
    return out


def static_hidden(tied: list[RdcCrossing], untied: list[RdcCrossing]) -> int:
    """How many crossings SDC case-analysis ties hide (#222): found with the
    ties ignored (*untied*) and not with them (*tied*), by real ids."""

    def keys(crossings: list[RdcCrossing]) -> set[tuple[str, ...]]:
        base = clocks.base_id
        return {
            (base(c.reset), base(c.launcher), base(c.launch_root), base(c.domain_root))
            for c in crossings
        }

    return len(keys(untied) - keys(tied))


#: SDC-declared safe crossings, as :func:`hdl_kgraph.graph.clocks._declared_safe_crossings`
#: returns them: ``(async clock-root pairs, directional false-path clock
#: pairs, false-path net roots, the object false paths)``, in the RDC view's
#: roots.
DeclaredSafe = clocks.DeclaredSafe


def declared_safe(
    crossings: list[RdcCrossing],
    safe: DeclaredSafe,
    async_groups: str = clocks.DEFAULT_ASYNC_GROUPS,
    index: clocks.CdcIndex | None = None,
    undecided: set[str] | None = None,
) -> tuple[list[RdcCrossing], int]:
    """*crossings* without those an SDC constraint declares safe (#238), and
    how many (reset, launcher, domain pair) crossings that drops, by real ids.

    As in the CDC report (M10, :func:`hdl_kgraph.graph.clocks.sdc_verdict`):
    a port or signal ``set_false_path`` endpoint suppresses every crossing on
    that net, here the reset. ``set_clock_groups -asynchronous`` (or
    ``-exclusive``, between its groups both ways) and a clock-to-clock
    ``set_false_path -from A -to B`` (only from A to B) declare the clocks
    asynchronous: every reset-domain crossing is unsynchronized in its reset
    domain by construction, so it is kept, marked ``declared_async`` (#276),
    unless *async_groups* is ``"all"``, which suppresses it as before.

    A false path whose objects span several options (#314) matches the
    reset as the crossing net, its launcher's clock and net as the launch
    and the reset flops' clock and nets as the capture (*index*'s drives,
    :func:`hdl_kgraph.graph.clocks.crossing_ends`); *undecided* collects
    those the graph cannot match."""
    kept: list[RdcCrossing] = []
    joint = index is not None and bool(safe.paths.joint)
    for c in crossings:
        ends = (
            clocks.crossing_ends(
                index,
                c.reset,
                c.launch_root,
                c.domain_root,
                c.launcher,
                c.flops,
                True,
                safe.paths.through,
            )
            if joint and index is not None
            else None
        )
        is_safe, is_async = clocks.sdc_verdict(
            safe, c.reset, c.launch_root, c.domain_root, True, async_groups, ends, undecided
        )
        if not is_safe:
            kept.append(replace(c, declared_async=True) if is_async else c)
    return kept, static_hidden(kept, crossings)


def _launcher_resets(groups: dict[tuple[str, str], set[str]]) -> dict[str, list[tuple[str, str]]]:
    """process -> the (reset, domain) groups it belongs to."""
    out: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for key, procs in sorted(groups.items()):
        for proc in procs:
            out[proc].append(key)
    return out


#: Cap on the ``rdc_crossings`` entries listed; ``rdc_count`` stays exact.
MAX_RDC_ENTRIES = 20

#: Cap on the resets one ``rdc_crossings`` entry names; ``reset_count`` stays exact.
MAX_RDC_RESETS = 3

#: Cap on the launchers one ``rdc_crossings`` entry names; ``launcher_count`` stays exact.
MAX_RDC_LAUNCHERS = 3


def shape_rdc(
    crossings: Iterable[RdcCrossing],
    qual_of: Callable[[str], str],
    name_of: Callable[[str], str],
    static_hidden: int = 0,
    suppressed: int = 0,
    labels: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """The RDC keys of the ``clock_domains`` payload; shared by both builders.

    One entry per reason and *reach*: the launching registers that reach
    exactly the same flops through the same resets are one entry, however
    many instance paths (#180) they occur in, so a structure is listed once
    with all its sources (a PLL model's lock registers, the two stages of a
    reset synchronizer, a scan-mode register and a board reset feeding the
    same DFT reset mux). Each entry: ``why``, ``launchers`` (qualified names,
    the first :data:`MAX_RDC_LAUNCHERS`) and ``launcher_count``,
    ``launch_domains`` / ``reset_domains`` (the clocks on either side, as the
    CDC list names them), ``resets`` (the reset nets, the first
    :data:`MAX_RDC_RESETS`) and ``reset_count``, ``flop_count`` (distinct
    flops those resets reset from another domain), and the shortest path:
    ``depth`` (combinational processes from a launcher to the reset) and
    ``via`` (the first of them, the process driving the reset; absent at
    depth 0). Entries are ordered by reason (:data:`RDC_REASONS`), then
    first launcher.

    Empty when there is no crossing, so a clean design's payload does not
    change (#207). Otherwise ``rdc_count`` (entries before the cap),
    ``rdc_flop_count`` (distinct flops over all entries) and
    ``rdc_crossings`` (at most :data:`MAX_RDC_ENTRIES`, picked round-robin
    over reasons when cut, as #217 does for CDC); on a cut list only,
    ``rdc_crossings_truncated`` and ``rdc_crossings_omitted`` (reason ->
    entries left out). ``rdc_static_suppressed_count``, present only when
    non-zero, counts the (reset, launcher, domain pair) crossings SDC
    ``set_case_analysis`` ties hide (#222, :func:`static_hidden`).

    #238 appends, each present only when non-zero: an entry's ``ambiguous``
    (``true``: its launcher or a flop is clocked by several domains, so the
    crossing may hold in one mode only) and ``launcher_instances`` /
    ``launcher_instance_count`` (:func:`_instances`); ``rdc_ambiguous_count`` (such
    entries) and ``rdc_suppressed_count`` (the (reset, launcher, domain pair)
    crossings an SDC ``set_false_path`` / ``set_clock_groups`` declares safe,
    :func:`declared_safe`). #276 appends an entry's ``declared_async``
    (``true``: an SDC domain-level declaration covers it, which no longer
    suppresses a reset-domain crossing), present only when true, and #639
    ``only_with``, the defines of the compile that has it."""
    hidden = {"rdc_static_suppressed_count": static_hidden} if static_hidden else {}
    tail = {"rdc_suppressed_count": suppressed} if suppressed else {}
    base = clocks.base_id
    per_launcher: dict[tuple[str, str, bool, bool, str], list[RdcCrossing]] = defaultdict(list)
    for c in crossings:
        per_launcher[(base(c.launcher), c.why, c.ambiguous, c.declared_async, c.only_with)].append(
            c
        )
    if not per_launcher:
        return hidden | tail
    # (why, ambiguous, declared, compile, reach) -> launchers; reach = the (reset,
    # flops) pairs, by real id.
    Reach = frozenset[tuple[str, frozenset[str]]]
    groups: dict[tuple[str, bool, bool, str, Reach], list[str]] = defaultdict(list)
    for (launcher, why, odd, declared, only), members in sorted(per_launcher.items()):
        reach: dict[str, set[str]] = defaultdict(set)
        for c in members:
            reach[base(c.reset)].update(base(p) for p in c.flops)
        key = frozenset((r, frozenset(f)) for r, f in reach.items())
        groups[(why, odd, declared, only, key)].append(launcher)
    every: set[str] = set()
    rows: list[dict[str, Any]] = []
    for (why, odd, declared, only, reach_key), launchers in groups.items():
        members = [
            c for launcher in launchers for c in per_launcher[(launcher, why, odd, declared, only)]
        ]
        flops = {f for _r, fs in reach_key for f in fs}
        every |= flops
        resets = sorted({qual_of(r) for r, _fs in reach_key})
        names = sorted({qual_of(launcher) for launcher in launchers})
        depth, via = min((c.depth, "" if c.via is None else qual_of(base(c.via))) for c in members)
        rows.append(
            {
                "why": why,
                "launchers": names[:MAX_RDC_LAUNCHERS],
                "launcher_count": len(names),
                "launch_domains": sorted(
                    {clocks.display_name(c.launch_root, name_of, labels) for c in members}
                ),
                "reset_domains": sorted(
                    {clocks.display_name(c.domain_root, name_of, labels) for c in members}
                ),
                "resets": resets[:MAX_RDC_RESETS],
                "reset_count": len(resets),
                "flop_count": len(flops),
                "depth": depth,
                **({"via": via} if via else {}),
                **({"ambiguous": True} if odd else {}),
                **_instances(members, qual_of, name_of, labels),
                **({"declared_async": True} if declared else {}),
                **({"only_with": only} if only else {}),
            }
        )
    rows.sort(
        key=lambda r: (
            RDC_REASONS.index(r["why"]),
            r["launchers"],
            r["resets"],
            r.get("ambiguous", False),
            r.get("declared_async", False),
            r.get("only_with", ""),
        )
    )
    listed, omitted = _select(rows)
    out: dict[str, Any] = {
        "rdc_count": len(rows),
        "rdc_flop_count": len(every),
        "rdc_crossings": listed,
    }
    if len(listed) < len(rows):
        out["rdc_crossings_truncated"] = True
        out["rdc_crossings_omitted"] = omitted
    odd_rows = sum(1 for r in rows if r.get("ambiguous"))
    return out | hidden | ({"rdc_ambiguous_count": odd_rows} if odd_rows else {}) | tail


#: Cap on the instance paths one ``rdc_crossings`` entry names (#238).
MAX_RDC_INSTANCES = 3


def _instances(
    members: list[RdcCrossing],
    qual_of: Callable[[str], str],
    name_of: Callable[[str], str],
    labels: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """``launcher_instances`` (the first :data:`MAX_RDC_INSTANCES`) and
    ``launcher_instance_count``: the instance paths of the entry's launchers
    analysed per instance (#180, #238), ``a.u_x.u_sync``, each step in a
    generate block read with its blocks (*labels*, #393); empty when none is."""
    paths = sorted(
        {
            clocks.context_label(path, qual_of, name_of, labels)
            for c in members
            if (path := clocks.ctx_path(c.launcher)) is not None
        }
    )
    if not paths:
        return {}
    return {"launcher_instances": paths[:MAX_RDC_INSTANCES], "launcher_instance_count": len(paths)}


def _select(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Up to :data:`MAX_RDC_ENTRIES` of *rows*, round-robin over their reasons,
    in the order given; and, per reason, how many were left out."""
    if len(rows) <= MAX_RDC_ENTRIES:
        return rows, {}
    members: dict[str, list[int]] = defaultdict(list)
    for i, row in enumerate(rows):
        members[row["why"]].append(i)
    ordered = sorted(members.items(), key=lambda m: RDC_REASONS.index(m[0]))
    picked: set[int] = set()
    depth = 0
    while len(picked) < MAX_RDC_ENTRIES:
        for _why, indices in ordered:
            if depth < len(indices) and len(picked) < MAX_RDC_ENTRIES:
                picked.add(indices[depth])
        depth += 1
    omitted = {
        why: left
        for why, indices in ordered
        if (left := sum(1 for i in indices if i not in picked))
    }
    return [rows[i] for i in sorted(picked)], omitted


def graph_rdc_keys(
    g: Any,
    qual_of: Callable[[str], str],
    name_of: Callable[[str], str],
    static_nets: Iterable[str] | Mapping[str, str] | None = None,
    same_clock_nets: list[list[clocks.SameClockNet]] | None = None,
    async_groups: str = clocks.DEFAULT_ASYNC_GROUPS,
    sdc_inactive: clocks.SdcInactive = clocks.NO_INACTIVE,
    undecided: set[str] | None = None,
    generated_sources: clocks.GeneratedSources | None = None,
    passed: set[tuple[str, str]] | None = None,
    top_ports: Container[tuple[str, str, str]] = (),
    fed: dict[clocks.FedPin, set[str]] | None = None,
    taken: Compile | None = None,
    found: list[tuple[clocks.AliasView, list[RdcCrossing]]] | None = None,
    others: Sequence[Found] = (),
    flow: NetFlow | None = None,
    implies_nets: Sequence[clocks.ImpliesNets] = (),
) -> dict[str, Any]:
    """The RDC payload keys over a materialised graph (the NetworkX oracle);
    *static_nets* are the case-analysis ties (:attr:`clocks.CdcIndex.static_values`),
    *same_clock_nets* the ``[cdc] same_clock`` groups' nets
    (:attr:`clocks.CdcIndex.same_clock_nets`), *sdc_inactive* the SDC facts
    whose guard fails (:attr:`clocks.CdcIndex.sdc_inactive`, #283);
    *undecided* collects the false paths it cannot match (#314);
    *generated_sources* are the generated clocks' source nets
    (:attr:`clocks.CdcIndex.generated_sources`, #311); *passed* collects
    the ``-through`` instance objects some crossing passes through (#340,
    :attr:`clocks.FalsePaths.passed`); *top_ports* are the false paths'
    top-level ``get_ports`` matches (:attr:`clocks.CdcIndex.sdc_top_ports`,
    #347); *fed* collects the pins the listed crossings only pass
    (:func:`clocks.fed_nets`, #518). *taken* is the compile to analyse (#639);
    for the others the crossings go to *found*, and are then *others* of the
    one without defines, with the *flow* (:func:`added_crossings`).
    *implies_nets* are the ``[rdc] implies`` pairs' nets
    (:attr:`clocks.CdcIndex.implies_nets`, #823)."""
    from hdl_kgraph.schema import EdgeKind, NodeKind

    def edges(kind: EdgeKind) -> list[tuple[str, str, dict[str, Any]]]:
        return edges_of(g, kind)

    def process_edges(kind: EdgeKind) -> list[tuple[str, str, float]]:
        return [(u, v, d["confidence"]) for u, v, d in clocks.process_edges(g, kind)]

    resets = edges(EdgeKind.RESETS)
    taken = taken or clocks.graph_compiles(g).default
    view = rdc_view(
        taken.bindings(clocks.alias_bindings(g)),
        [(u, v) for u, v, _d in edges(EdgeKind.CLOCKED_BY)],
        [(u, v) for u, v, _d in resets],
        lambda: clocks.GraphHierarchy(g, taken.present),
        taken.copies(clocks.assign_copies(g), clocks.assign_copies(g, skipped=True)),
        taken.driving(clocks.assign_gates(g)),
        lambda: taken.driving(process_edges(EdgeKind.DRIVES)),
        taken.bindings(clocks.select_bindings(g)),
        clocks.graph_sdc_paths(g, sdc_inactive),
        taken.expressions(clocks.expression_bindings(g)),
        lambda: [*process_edges(EdgeKind.READS), *process_edges(EdgeKind.RESETS)],
        clocks.graph_clock_bits(g, taken),
        [*ties.modules_of(static_nets), *taken.apart],
        clocks.graph_looks(g),
    )
    view.has = taken.has
    index = rdc_index(
        view,
        process_edges(EdgeKind.CLOCKED_BY),
        process_edges(EdgeKind.READS),
        process_edges(EdgeKind.DRIVES),
    )

    def node_facts(node_id: str, language: bool) -> tuple[str, dict[str, Any]] | None:
        data = g.nodes.get(node_id)
        if not data:
            return None
        head = data["language"].value if language else str(data["name"])
        return head, data.get("attrs") or {}

    facts = synchronizers.MappingFacts(
        lambda n: node_facts(n, True), lambda n: node_facts(n, False)
    )
    process_resets = [
        (u, v, d["confidence"], bool(d["attrs"].get("is_async")))
        for u, v, d in resets
        if g.nodes[u]["kind"] is NodeKind.PROCESS
    ]
    tops_of = clocks.elaboration_tops(clocks.GraphHierarchy(g))
    design = clocks.GraphBitFacts(g)
    safe = clocks._declared_safe_crossings(
        g,
        view,
        sdc_inactive,
        sources=generated_sources or {},
        top=top_ports,
        shapes=functools.cache(lambda: Shapes(design.design, design.names)),
    )
    keys = finish_rdc(
        index,
        view,
        facts,
        process_resets,
        safe,
        qual_of,
        name_of,
        tops_of=tops_of,
        static_nets=static_nets or (),
        same_clock_nets=same_clock_nets or [],
        sdc_objects=clocks.SdcObjects(
            view, lambda: clocks.GraphHierarchy(g), name_of, clocks.graph_black_box_nets(g)
        ),
        async_groups=async_groups,
        undecided=undecided,
        fed=fed,
        found_in=found,
        others=others,
        flow=flow,
        design=design,
        apart=clocks.apart_branches(g),
        implies_nets=implies_nets,
    )
    if passed is not None:
        passed |= safe.paths.passed
    return keys


def finish_rdc(
    index: clocks.CdcIndex,
    view: clocks.AliasView,
    facts: synchronizers.Facts,
    resets: list[tuple[str, str, float, bool]],
    safe: DeclaredSafe,
    qual_of: Callable[[str], str],
    name_of: Callable[[str], str],
    prefetch: Callable[[set[str]], None] = lambda _ids: None,
    tops_of: Callable[[str], frozenset[str]] | None = None,
    static_nets: Iterable[str] | Mapping[str, str] = (),
    names_prefetch: Callable[[list[RdcCrossing]], None] = lambda _c: None,
    same_clock_nets: list[list[clocks.SameClockNet]] | None = None,
    sdc_objects: clocks.SdcObjects | None = None,
    async_groups: str = clocks.DEFAULT_ASYNC_GROUPS,
    undecided: set[str] | None = None,
    fed: dict[clocks.FedPin, set[str]] | None = None,
    found_in: list[tuple[clocks.AliasView, list[RdcCrossing]]] | None = None,
    others: Sequence[Found] = (),
    flow: NetFlow | None = None,
    design: BitFacts | None = None,
    apart: Callable[[str, str], bool] | None = None,
    implies_nets: Sequence[clocks.ImpliesNets] = (),
) -> dict[str, Any]:
    """The RDC payload keys from the analysed facts; shared by both builders.
    *undecided* collects the false paths the graph cannot match to a
    crossing (#314, :func:`declared_safe`), *fed* the pins the
    crossings left only pass (:func:`clocks.fed_nets`, #518).

    *resets* are the RESETS edges of processes ``(process, net, confidence,
    is_async)``; *safe* the SDC-declared safe crossings in *view*'s roots.
    The crossings an SDC constraint declares safe are dropped and counted
    first (:func:`declared_safe`), then those case-analysis ties hide
    (:func:`static_hidden`) among the rest. *names_prefetch* is told the
    crossings about to be labelled. Last, a crossing whose launch and reset
    domains are one ``[cdc] same_clock`` group (#248, *same_clock_nets*,
    matched in *view*'s own roots, an SDC object's by *sdc_objects*, #413) is dropped and counted in
    ``rdc_same_clock_suppressed_count`` (by real ids, as
    :func:`static_hidden`), present only when non-zero; the caller moves
    that key among the other ``same_clock`` keys. *design* tells the bits of a reset
    vector apart (:class:`~hdl_kgraph.graph.bit_reach.BitReach`, #632), *apart* the processes that
    no compile has together (#737). The data paths between flops of one clock
    under different asynchronous resets follow, last (#823,
    :func:`~hdl_kgraph.graph.reset_data.shape_reset_data`), with the
    ``[rdc] implies`` pairs (*implies_nets*, matched in *view*'s roots like
    *same_clock_nets*) as reset edges; the entries they hide are counted in
    ``rdc_data_implied_count``, present only when non-zero."""
    bits = safe.paths.reach = None if design is None else BitReach(design, index, view, facts)
    async_resets = [(p, n, c) for p, n, c, flag in resets if flag]
    sync_resets = [(p, n, c) for p, n, c, flag in resets if not flag]
    if not isinstance(static_nets, Mapping):
        static_nets = list(static_nets)

    def run(ties: Iterable[str] | Mapping[str, str]) -> list[RdcCrossing]:
        return rdc_crossings(
            index, async_resets, view, facts, prefetch, tops_of, ties, sync_resets, bits, apart
        )

    found, suppressed = declared_safe(run(static_nets), safe, async_groups, index, undecided)
    hidden = 0
    if static_nets:
        hidden = static_hidden(found, declared_safe(run(()), safe, async_groups, index)[0])
    same_hidden = 0
    if same_clock_nets:
        assert sdc_objects is not None
        classes, _per_group = clocks.same_clock_classes(same_clock_nets, view, name_of, sdc_objects)
        kept = [c for c in found if not clocks.one_clock(classes, c.launch_root, c.domain_root)]
        same_hidden = static_hidden(kept, found)
        found = kept
    if fed is not None:
        keys = [clocks.feed_key(c.reset, c.launch_root, c.flops, c.domain_root) for c in found]
        fed.update(clocks.fed_nets(safe.paths, keys, name_of))
    if found_in is not None:  # of another compile (#639)
        found_in.append((view, found))
        return {}
    labels = clocks.path_labels(view)
    merged = found
    if others:
        merged = added_crossings(found, view, others, flow or NetFlow())
        for _label, other, _found in others:
            labels = {**clocks.path_labels(other), **labels}
    names_prefetch(merged)
    out = shape_rdc(merged, qual_of, name_of, hidden, suppressed, labels)
    if same_hidden:
        out["rdc_same_clock_suppressed_count"] = same_hidden
    # Data paths between flops of one clock under different resets (#823).
    conditions = synchronizers.condition_roots(index, facts, clocks.base_id)
    data = reset_data.shape_reset_data(
        reset_data.reset_data_crossings(index, view, async_resets, conditions),
        qual_of,
        name_of,
        labels,
    )
    if implies_nets:  # #823
        assert sdc_objects is not None
        implied = clocks.implied_roots(implies_nets, view, name_of, sdc_objects)
        unhidden = reset_data.shape_reset_data(
            reset_data.reset_data_crossings(index, view, async_resets, conditions, implied),
            qual_of,
            name_of,
            labels,
        )
        hidden = data.get("rdc_data_count", 0) - unhidden.get("rdc_data_count", 0)
        data = unhidden | ({"rdc_data_implied_count": hidden} if hidden else {})
    return out | data
