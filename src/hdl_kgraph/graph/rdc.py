"""Reset-domain crossings (#225).

The CDC bridge (:func:`hdl_kgraph.graph.clocks._bridge_combinational`) lets a
reset net take a launch domain through one combinational process at most and
pass none on: followed fully, reset networks (a PLL lock ANDed in, a scan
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
* **Payload.** :func:`shape_rdc` lists one entry per reason and *reach*: the
  launching registers that reach exactly the same flops through the same
  resets are one entry, so a structure (a PLL model's lock registers, a
  scan-mode register behind every DFT reset mux) is listed once with all its
  sources, however many instance paths it occurs in.

  The walk also skips what a tied select does not pick (#236): the other
  operand of a ``?:``, the arms of an ``if``/``case`` it does not take, the
  rest of an AND it makes 0 (:func:`hdl_kgraph.graph.clocks.tied_drops`).

Not modelled: synchronous resets (a reset read as data is the CDC report's),
multi-clock (ambiguous, #212) launchers or flops, ``set_clock_groups`` /
``set_false_path``, and the `` `ifdef`` alternative marking of #193.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Container, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from hdl_kgraph.graph import clocks, synchronizers

#: The reasons a reset-domain crossing is reported, in precedence order.
RDC_REASONS = ("logic_after_sync", "sync_in_other_domain", "no_synchronizer")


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


def rdc_view(
    bindings: list[clocks.Binding],
    clocked: Iterable[tuple[str, str]],
    resets: Iterable[tuple[str, str]],
    hierarchy: Callable[[], clocks.Hierarchy],
    copies: Iterable[clocks.Copy] = (),
    gates: Iterable[clocks.Gate] = (),
    drives: Callable[[], Iterable[tuple[str, str, float]]] = lambda: (),
    selects: Iterable[clocks.SelectBinding] = (),
) -> clocks.AliasView:
    """The aliasing the RDC analysis reads: clock *and* reset targets as roots."""
    return clocks.alias_view(
        bindings, [*clocked, *resets], hierarchy, copies, gates, drives, selects
    )


def rdc_index(
    view: clocks.AliasView,
    clocked: Iterable[tuple[str, str, float]],
    reads: Iterable[tuple[str, str, float]],
    drives: Iterable[tuple[str, str, float]],
) -> clocks.CdcIndex:
    """The per-process facts of *view*: :func:`clocks.cdc_analysis`'s index
    without the bridge (domains, reads, drives, select links)."""
    find = view.find
    proc_domain: dict[str, tuple[str, float]] = {}
    for proc, clock, conf in view.expand_edges(clocked, cap=True):
        root = find(clock)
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
    link_drives = [(lid, dst, conf) for lid, _src, dst, conf in view.links]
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
        links={lid: (find(src), find(dst)) for lid, src, dst, _c in view.links},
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
) -> list[RdcCrossing]:
    """Every reset-domain crossing (see the module docstring), one per
    (reset, launching register, reset domain), sorted by ids.

    *async_resets* are the ``is_async`` RESETS edges ``(process, net,
    confidence)`` in real ids; they are expanded per instance through *view*.
    *prefetch* is told which real ids the synchronizer recognition is about to
    read, so the SQL path can fetch them in one batch. *tops_of* (node ->
    the top-level units elaborating it, :func:`clocks.elaboration_tops`)
    keeps a launcher and a flop apart unless some top holds both.
    *static_nets* are the nets SDC case analysis ties (#222), real ids: the
    walk back from a reset stops at them (:func:`reset_sources`). When it maps
    each net to its tied value (:attr:`clocks.CdcIndex.static_values`, #236),
    the walk also skips what a tied select does not pick."""
    base = clocks.base_id
    # (reset root, domain root) -> the flops it resets asynchronously.
    groups: dict[tuple[str, str], set[str]] = defaultdict(set)
    for proc, net, _conf in view.expand_edges(async_resets):
        held = index.proc_domain.get(proc)
        if held is not None:
            groups[(view.find(net), held[0])].add(proc)
    by_reset: dict[str, dict[str, set[str]]] = defaultdict(dict)
    for (reset, domain), flops in groups.items():
        by_reset[reset][domain] = flops
    tied: set[str] = set().union(*(view.roots_of(n) for n in sorted(set(static_nets))))
    drops: dict[str, set[str]] = {}
    if isinstance(static_nets, Mapping) and any(static_nets.values()):
        values = clocks.tied_values(view, static_nets)
        drops = clocks.tied_drops(index.reads, index.readers, values, facts)
    sources = {reset: reset_sources(index, reset, tied, drops) for reset in sorted(by_reset)}
    # Only the (reset, domain) pairs some crossing may involve need the
    # synchronizer recognition: a launcher's own pair, a crossing's flops.
    candidates: dict[str, set[str]] = {}
    for reset, domains in sorted(by_reset.items()):
        launch = {index.proc_domain[r][0] for r in sources[reset] if r in index.proc_domain}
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
        return tops_of is None or bool(tops_of(a) & tops_of(b))

    out: list[RdcCrossing] = []
    for reset, launch in sorted(candidates.items()):
        regs = sources[reset]
        by_domain: dict[str, list[str]] = defaultdict(list)
        for reg in sorted(regs):
            held = index.proc_domain.get(reg)
            if held is not None:
                by_domain[held[0]].append(reg)
        for domain, flops in sorted(by_reset[reset].items()):
            raw = sorted(p for p in flops if not is_sync(p))
            for src_domain in sorted(launch - {domain}):
                for reg in by_domain[src_domain]:
                    # A shared formal can merge the resets of several tops
                    # (#193): pair a launcher only with flops of its own top.
                    hit = tuple(p for p in raw if together(reg, p))
                    if not hit:
                        continue
                    if any(is_sync(r) and together(reg, r) for r in by_domain.get(domain, ())):
                        why = "logic_after_sync"
                    elif is_sync(reg):
                        why = "sync_in_other_domain"
                    else:
                        why = "no_synchronizer"
                    depth, via = regs[reg]
                    out.append(
                        RdcCrossing(reset, src_domain, domain, hit, reg, depth, via or None, why)
                    )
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
    ``set_case_analysis`` ties hide (#222, :func:`static_hidden`)."""
    hidden = {"rdc_static_suppressed_count": static_hidden} if static_hidden else {}
    base = clocks.base_id
    per_launcher: dict[tuple[str, str], list[RdcCrossing]] = defaultdict(list)
    for c in crossings:
        per_launcher[(base(c.launcher), c.why)].append(c)
    if not per_launcher:
        return hidden
    # (why, reach) -> launchers; reach = the (reset, flops) pairs, by real id.
    groups: dict[tuple[str, frozenset[tuple[str, frozenset[str]]]], list[str]] = defaultdict(list)
    for (launcher, why), members in sorted(per_launcher.items()):
        reach: dict[str, set[str]] = defaultdict(set)
        for c in members:
            reach[base(c.reset)].update(base(p) for p in c.flops)
        key = frozenset((r, frozenset(f)) for r, f in reach.items())
        groups[(why, key)].append(launcher)
    every: set[str] = set()
    rows: list[dict[str, Any]] = []
    for (why, reach_key), launchers in groups.items():
        members = [c for launcher in launchers for c in per_launcher[(launcher, why)]]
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
                    {clocks.display_name(c.launch_root, name_of) for c in members}
                ),
                "reset_domains": sorted(
                    {clocks.display_name(c.domain_root, name_of) for c in members}
                ),
                "resets": resets[:MAX_RDC_RESETS],
                "reset_count": len(resets),
                "flop_count": len(flops),
                "depth": depth,
                **({"via": via} if via else {}),
            }
        )
    rows.sort(key=lambda r: (RDC_REASONS.index(r["why"]), r["launchers"], r["resets"]))
    listed, omitted = _select(rows)
    out: dict[str, Any] = {
        "rdc_count": len(rows),
        "rdc_flop_count": len(every),
        "rdc_crossings": listed,
    }
    if len(listed) < len(rows):
        out["rdc_crossings_truncated"] = True
        out["rdc_crossings_omitted"] = omitted
    return out | hidden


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
) -> dict[str, Any]:
    """The RDC payload keys over a materialised graph (the NetworkX oracle);
    *static_nets* are the case-analysis ties (:attr:`clocks.CdcIndex.static_values`)."""
    from hdl_kgraph.schema import EdgeKind, NodeKind

    def edges(kind: EdgeKind) -> list[tuple[str, str, dict[str, Any]]]:
        return [(u, v, d) for u, v, d in g.edges(data=True) if d["kind"] is kind]

    def process_edges(kind: EdgeKind) -> list[tuple[str, str, float]]:
        return [
            (u, v, d["confidence"])
            for u, v, d in edges(kind)
            if g.nodes[u]["kind"] is NodeKind.PROCESS
        ]

    resets = edges(EdgeKind.RESETS)
    view = rdc_view(
        clocks.alias_bindings(g),
        [(u, v) for u, v, _d in edges(EdgeKind.CLOCKED_BY)],
        [(u, v) for u, v, _d in resets],
        lambda: clocks.GraphHierarchy(g),
        clocks.assign_copies(g),
        clocks.assign_gates(g),
        lambda: process_edges(EdgeKind.DRIVES),
        clocks.select_bindings(g),
    )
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
    async_resets = [
        (u, v, d["confidence"])
        for u, v, d in resets
        if g.nodes[u]["kind"] is NodeKind.PROCESS and d["attrs"].get("is_async")
    ]
    tops_of = clocks.elaboration_tops(clocks.GraphHierarchy(g))
    found = rdc_crossings(
        index, async_resets, view, facts, tops_of=tops_of, static_nets=static_nets or ()
    )
    hidden = 0
    if static_nets:
        hidden = static_hidden(
            found, rdc_crossings(index, async_resets, view, facts, tops_of=tops_of)
        )
    return shape_rdc(found, qual_of, name_of, hidden)
