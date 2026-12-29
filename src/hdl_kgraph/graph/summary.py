"""Whole-design summaries, precomputed at build time (scalability).

Clock-domain/CDC and UVM-topology reports are genuinely global — they scan
every CLOCKED_BY/DRIVES/READS/EXTENDS edge — so, unlike the structural queries,
they cannot be answered from a bounded subgraph. Instead the build computes
them once (the full graph is already in memory there) and persists the result;
the MCP tools then read a small JSON blob rather than re-loading the whole
graph per call. The functions here shape exactly the dicts those tools return,
so :mod:`hdl_kgraph.mcp.server` and the persisted summary share one source.
"""

from __future__ import annotations

import dataclasses
import enum
import heapq
import json
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from typing import Any

import networkx as nx

from hdl_kgraph.graph import clocks, power, protocols, rdc, subsystems, synchronizers, uvm
from hdl_kgraph.graph.bits import shape_undecided
from hdl_kgraph.graph.branch_compiles import (
    Compiles,
    NetFlow,
    OtherRows,
    added_rows,
    shape_compiles,
)
from hdl_kgraph.graph.lookups import unchanged
from hdl_kgraph.graph.tie_copies import shape_derived


def jsonable(value: Any) -> Any:
    """Recursively convert enums/dataclasses/tuples to JSON-safe values."""
    if isinstance(value, enum.Enum):
        return value.value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        fields = dataclasses.fields(value)
        if any(f.metadata.get("omit_default") for f in fields):
            # A field marked so is left out while it holds its default (#826).
            return {
                f.name: jsonable(getattr(value, f.name))
                for f in fields
                if not (f.metadata.get("omit_default") and getattr(value, f.name) == f.default)
            }
        return jsonable(dataclasses.asdict(value))
    if isinstance(value, dict):
        return {k: jsonable(v) for k, v in value.items()}
    if isinstance(value, (set, frozenset)):
        return sorted((jsonable(v) for v in value), key=repr)
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    return value


def _domain_scope(graph: nx.MultiDiGraph, clock_id: str) -> dict[str, Any]:
    """Where a domain's clock net is declared.

    Domains are keyed by alias-root, but reported by *name* — and a design
    routinely has several unrelated nets called ``clk`` that were never
    aliased together (a standalone module, an uninstantiated testbench). The
    payload then showed four entries all headed ``"clk"`` with nothing to tell
    them apart, which is unusable to a reader and to an assistant. Carry the
    declaring scope so identically-named domains stay distinguishable.

    A net inside a module analysed per instance (#180) is qualified by its
    *declaration* (``soc_top.core_clk``); the instance paths it occurs at are
    listed by :func:`group_domains` (#193), so the copies of one net under
    several tops are one entry, not one per top.
    """
    data = graph.nodes.get(clocks.base_id(clock_id))
    if not data:
        return {"qualified_name": None, "file": None, "line": None}
    span = data.get("line_span") or (None, None)
    return {
        "qualified_name": clocks.bit_name(data.get("qualified_name") or None, clock_id),
        "file": data.get("file") or None,
        "line": span[0],
    }


#: Cap on the instance paths listed per grouped domain / CDC entry (#193);
#: ``instance_count`` / ``occurrence_count`` stay exact.
MAX_GROUP_INSTANCES = 4


def _merge_groups(
    rows: Iterable[tuple[dict[str, Any], str | None]],
) -> dict[str, tuple[dict[str, Any], list[str]]]:
    """:func:`merge_instances` before shaping: merge key -> (entry, paths)."""
    groups: dict[str, tuple[dict[str, Any], list[str]]] = {}
    for n, (entry, instance) in enumerate(rows):
        key = _merge_key(n, entry, instance)
        held = groups.get(key)
        if held is None:
            groups[key] = (dict(entry), [] if instance is None else [instance])
            continue
        held[0]["min_confidence"] = min(held[0]["min_confidence"], entry["min_confidence"])
        if instance is not None:  # always: an ordinary row's key is its own
            held[1].append(instance)
    return groups


def _merge_key(n: int, entry: dict[str, Any], instance: str | None) -> str:
    """The :func:`merge_instances` key of row *n*: unique for an ordinary entry."""
    if instance is None:
        return f"real:{n}"
    return json.dumps({**entry, "min_confidence": None})


def _shape_merged(entry: dict[str, Any], paths: list[str]) -> dict[str, Any]:
    return {
        **entry,
        "instance_count": len(paths),
        "instances": clocks.diverse_paths(dict.fromkeys(paths, 0), MAX_GROUP_INSTANCES),
    }


def merge_instances(rows: Iterable[tuple[dict[str, Any], str | None]]) -> list[dict[str, Any]]:
    """Merge per-instance copies that report identically (#193, #201).

    *rows* is ``(entry, instance)``; *instance* is ``None`` for an ordinary
    entry, which is never merged. Copies equal but for ``min_confidence``
    become one entry with the lowest confidence, ``instance_count`` and up to
    :data:`MAX_GROUP_INSTANCES` ``instances`` (:func:`clocks.diverse_paths`).
    Unsorted; callers sort with their own total key.
    """
    return [_shape_merged(entry, paths) for entry, paths in _merge_groups(rows).values()]


def shape_reset_groups(
    groups: Iterable[clocks.ResetGroup],
    qual_of: Callable[[str], str],
    name_of: Callable[[str], str],
    labels: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """The ``reset-tree`` payload: one entry per reset net (#201).

    Keys keep the :class:`~hdl_kgraph.graph.clocks.ResetGroup` field order,
    then ``instance_count`` / ``instances`` (appended). A reset net declared
    inside a module analysed per instance is one group per instance path in
    the analysis; the copies that report identically (same names, processes,
    flavour, collapse flag) are merged as for clock domains
    (:func:`merge_instances`). ``process_ids`` are always real node ids. An
    ordinary group has ``instance_count`` 0. Shared by the NetworkX and SQL
    paths; the sort is total.
    """
    rows = (
        (
            {
                "reset_id": g.reset_id,
                "reset_names": g.reset_names,
                "is_async": g.is_async,
                "process_ids": g.process_ids,
                "min_confidence": g.min_confidence,
                "collapsed": g.collapsed,
            },
            _instance_of(g.root_id or g.reset_id, qual_of, name_of, labels),
        )
        for g in groups
    )
    return sorted(
        merge_instances(rows),
        key=lambda r: (r["reset_names"][0], r["reset_id"], r["instances"], json.dumps(r)),
    )


def reset_summary(graph: nx.MultiDiGraph) -> list[dict[str, Any]]:
    """The ``reset-tree`` payload from a materialised graph; SQL twin
    ``storage.summaries.reset_summary_sql``."""
    view = clocks.reset_view(graph)
    return shape_reset_groups(
        clocks.reset_tree(graph, view),
        lambda n: _node_label(graph, n),
        lambda n: _node_name(graph, n),
        clocks.path_labels(view),
    )


@dataclasses.dataclass(frozen=True)
class DomainEvidence:
    """What a ``domains`` row is, structurally, for folding (#210): the
    analysed alias-root (:attr:`~hdl_kgraph.graph.clocks.ClockDomain.root_id`),
    the real ids of the processes it clocks, and the real ids of its
    per-instance-copy members (:func:`hdl_kgraph.graph.clocks.copy_members`).
    Never part of the payload."""

    root_id: str
    process_ids: tuple[str, ...]
    copy_ids: tuple[str, ...]


#: The keys of a ``domains`` entry that say where its clock net is declared.
#: A folded entry (#210) carries them per declaration, in ``declarations``.
DECLARATION_KEYS = ("qualified_name", "file", "line", "instance_count", "instances")


def group_domains(
    rows: Iterable[tuple[dict[str, Any], str | None, DomainEvidence]],
    tops_of: Callable[[str], frozenset[str]] | None = None,
) -> list[dict[str, Any]]:
    """The ``domains`` payload: one entry per clock net *declaration* (#193),
    the per-top declarations of one clock folded together (#210).

    *rows* is one ``(entry, instance, evidence)`` per analysed domain, where
    *instance* is the instance path of a per-instance copy (#180) or ``None``.
    Copies of one net that report identically (same declaration, aliases,
    counts, collapse flag) are merged; ``instance_count`` says how many,
    ``instances`` lists up to :data:`MAX_GROUP_INSTANCES` paths spread across
    distinct parents (:func:`hdl_kgraph.graph.clocks.diverse_paths`, #197; the
    list is cut exactly when ``instance_count`` is larger), and
    ``min_confidence`` is the lowest among them (a copy's confidence is capped
    by the bindings of its path, so a top in another file would otherwise
    split the entry). An ordinary net has ``instance_count`` 0 and is never
    merged. Copies whose counts differ stay separate entries, so no count is
    averaged away. The merged entries are then folded across tops
    (:func:`fold_domains`) when *tops_of* (``clocks.elaboration_tops``) is
    given.

    Shared by both payload builders, so the NetworkX and SQL paths cannot
    drift; the sort is total (every field is a key).
    """
    rows = list(rows)
    groups = _merge_groups((entry, instance) for entry, instance, _ev in rows)
    evidence: dict[str, tuple[set[str], set[str], set[str]]] = {}
    for n, (entry, instance, ev) in enumerate(rows):
        roots, procs, copies = evidence.setdefault(
            _merge_key(n, entry, instance), (set(), set(), set())
        )
        roots.add(ev.root_id)
        procs.update(ev.process_ids)
        copies.update(ev.copy_ids)
    merged = [
        (_shape_merged(entry, paths), evidence[key]) for key, (entry, paths) in groups.items()
    ]
    domains = [entry for entry, _ev in merged] if tops_of is None else fold_domains(merged, tops_of)
    return sorted(domains, key=_domain_sort_key)


def _domain_sort_key(d: dict[str, Any]) -> tuple[Any, ...]:
    first = d["declarations"][0] if "declarations" in d else d
    return (
        str(d["clock"]),
        first["qualified_name"] or "",
        first["file"] or "",
        -1 if first["line"] is None else first["line"],
        first.get("instances", []),
        json.dumps(d),
    )


def fold_domains(
    merged: list[tuple[dict[str, Any], tuple[set[str], set[str], set[str]]]],
    tops_of: Callable[[str], frozenset[str]],
) -> list[dict[str, Any]]:
    """Fold the per-top declarations of one clock into one entry (#210).

    A design instantiated by several tops (the design top, an FPGA wrapper,
    testbenches) has its clock declared once per top: each testbench's own
    ``tck_i`` drives the DUT's ``tck_i`` port. Those copies are the **same
    clock** — and are folded — when all of these hold:

    * they clock exactly the same processes, by declaration (the real ids
      behind every per-instance copy): the same logic of the design, so a
      testbench with an always block of its own on its clock, or one driving
      another DUT, never folds. The signals those processes drive follow from
      them (DRIVES edges of the declarations); only the alias-root naming a
      driven output differs per top (``tb_a.tdo_o`` vs ``tb_b.tdo_o``), so the
      signal *sets* are not compared, ``signal_count`` is;
    * they reach exactly the same declarations of the expanded design through
      alias tracing (:func:`clocks.copy_members`: ``soc_top.tck_i``, the
      formals below it), their own top-level nets aside. Without this, a
      design that instantiates one module on both of its clocks in mirrored
      order has two clocks clocking the same process declarations, and a
      testbench naming its ``io`` clock ``sys_clk`` would fold into the real
      ``sys_clk``. A domain with no per-instance member never folds (two
      tops driving one unexpanded module are one domain already);
    * no elaboration holds two of them (:func:`clocks.elaboration_tops`, the
      coexistence test of #176): two clocks of one top that clock the same
      module's processes through two instances are distinct clocks;
    * they report identically but for where they are declared and
      ``min_confidence`` (same name, aliases, counts), and none is collapsed.

    The name is never evidence: two testbenches' unrelated ``clk`` nets clock
    different processes and stay separate. A group whose members are not
    pairwise elaboration-disjoint is left wholly unfolded.

    A folded entry has ``declarations`` in place of the :data:`DECLARATION_KEYS`:
    one ``{qualified_name, file, line}`` per member, sorted, with its own
    ``instance_count`` / ``instances`` when it is a per-instance copy, and its
    own ``min_confidence`` when it differs from the entry's (the lowest).
    Every declaration is kept (no cap); each ``instances`` list keeps its
    #193 cap, cut exactly when its ``instance_count`` is larger.
    """
    candidates: dict[str, list[int]] = {}
    for n, (entry, (_roots, procs, copies)) in enumerate(merged):
        if entry.get("collapsed") or not copies:
            continue
        shown = {k: v for k, v in entry.items() if k not in DECLARATION_KEYS}
        key = json.dumps([{**shown, "min_confidence": None}, sorted(procs), sorted(copies)])
        candidates.setdefault(key, []).append(n)
    folded: dict[int, list[int]] = {}
    for members in candidates.values():
        if len(members) < 2:
            continue
        tops = [frozenset().union(*(tops_of(r) for r in merged[m][1][0])) for m in members]
        if sum(map(len, tops)) != len(frozenset().union(*tops)):
            continue  # two of them coexist in one elaboration: distinct clocks
        folded[members[0]] = members
    skip = {m for members in folded.values() for m in members[1:]}
    out: list[dict[str, Any]] = []
    for n, (entry, _ev) in enumerate(merged):
        if n in skip:
            continue
        out.append(entry if n not in folded else _fold([merged[m][0] for m in folded[n]]))
    return out


def _fold(entries: list[dict[str, Any]]) -> dict[str, Any]:
    entries = sorted(entries, key=_domain_sort_key)
    low = min(e["min_confidence"] for e in entries)
    declarations = []
    for e in entries:
        decl: dict[str, Any] = {k: e[k] for k in ("qualified_name", "file", "line")}
        if e["instance_count"]:
            decl |= {"instance_count": e["instance_count"], "instances": e["instances"]}
        if e["min_confidence"] != low:
            decl["min_confidence"] = e["min_confidence"]
        declarations.append(decl)
    out: dict[str, Any] = {}
    for k, v in entries[0].items():
        if k == "qualified_name":
            out["declarations"] = declarations
        elif k not in DECLARATION_KEYS:
            out[k] = v
    out["min_confidence"] = low
    return out


def unfold_domain(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """A stored ``domains`` entry as the entries it stands for unfolded
    (#210): itself when not folded, else one per declaration, each exactly the
    entry :func:`group_domains` would have listed without folding (compacted,
    #207, keys in their order). Readers that report per declaration (the
    review digest, the mental model) read every entry through this, so their
    output does not depend on the shape."""
    if "declarations" not in entry:
        return [entry]
    out = []
    for decl in entry["declarations"]:
        row: dict[str, Any] = {}
        for k, v in entry.items():
            if k == "declarations":
                row |= {key: decl.get(key) for key in ("qualified_name", "file", "line")}
            else:
                row[k] = v
        row["min_confidence"] = decl.get("min_confidence", entry["min_confidence"])
        if decl.get("instance_count"):
            row |= {"instance_count": decl["instance_count"], "instances": decl["instances"]}
        out.append(row)
    return out


def unfold_domains(domains: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """:func:`unfold_domain` over a ``domains`` list, order kept."""
    return [row for entry in domains for row in unfold_domain(entry)]


def domain_instance_count(entry: dict[str, Any]) -> int:
    """The per-instance copies a ``domains`` entry stands for (#193), summed
    over its declarations when folded (#210)."""
    return sum(row.get("instance_count", 0) for row in unfold_domain(entry))


def group_suspects(suspects: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """CDC suspects grouped by site (#193): one entry per distinct crossing.

    A module analysed per instance path (#180) reports a crossing once per
    path, so one SoC instantiated by four tops listed every crossing four
    times, and a FIFO used by ten testbenches ten times under ten clock names.
    Occurrences are merged when they are the same crossing of the design — the
    same signal, driver and reader process, the same domain pair, the same
    synchronizer verdict (kind / stages / evidence, or the reason for none,
    #203), the same ``conditional`` mark and the same SDC verdict — and differ
    only in *where* they occur.

    The domain pair of a per-instance crossing is named relative to its
    ``scope``, the module it occurs in (:class:`hdl_kgraph.graph.clocks.CrossingSites`):
    ``cdc_gray_fifo`` ``rd_clk_i -> wr_clk_i``, whatever top-level clocks drive
    those ports. Other crossings keep their absolute domain names and a ``null``
    scope.

    ``occurrence_count`` is the number of per-instance crossings merged (they
    sum to ``cdc_suspect_count``); ``instances`` lists up to
    :data:`MAX_GROUP_INSTANCES` of the reader instance paths (the driver's when
    the reader is outside every per-instance module), chosen to cover distinct
    uses (:func:`_listed_uses`, #197); ``instances_truncated: true`` is added
    when any use was left out. A scoped entry also has ``clock_pairs`` (#196):
    the distinct clocks its scope-relative domains resolve to, named by
    declaration, each with its occurrence count, configured-top pairs first,
    then most frequent —
    ``{"soc_top.cpu_gated_clk -> soc_top.core_clk": 12}`` — at most
    :data:`MAX_CLOCK_PAIRS` (``clock_pairs_truncated: true`` when more).
    ``confidence`` and the synchronizer's confidence are the lowest among the
    occurrences. An entry with ``synchronizer: null`` also has ``why``, the
    reason (:class:`hdl_kgraph.graph.synchronizers.Unsynchronized`) and, for
    ``logic_before_sync``, ``via``: the qualified name of the process
    between the launching register and the crossing (``timer.assign@230``).
    An entry listed although an SDC domain-level declaration covers it,
    because it has no recognized synchronizer (#276), ends with
    ``declared_async: true``. One that a ``set_false_path`` waives for some of
    its launching registers only (#517) ends with ``waived_launchers``, those
    registers' processes (qualified name, and instance path of a per-instance
    copy) in any occurrence, at most :data:`MAX_WAIVED_LAUNCHERS`, with
    ``waived_launcher_count`` when there are more; ``driver_id`` is one whose
    paths are timed.

    The safe uses of a synchronizer cell that is analysed per instance for its
    verdicts alone (#656, :mod:`hdl_kgraph.graph.shared_cells`) are one entry
    whatever net each crosses on, so that a hundred right ones are not a hundred
    entries: ``sources`` names those nets, at most :data:`MAX_CELL_SOURCES`, with
    ``source_count`` when there are more. ``signal_id`` and ``driver_id`` are
    those of one use. A use without a synchronizer keeps an entry of its own.
    """
    return [entry for entry, _ in _grouped(suspects)]


def _grouped(suspects: Iterable[dict[str, Any]]) -> list[tuple[dict[str, Any], bool]]:
    """:func:`group_suspects` with, for each entry, whether any of its
    occurrences is under a configured top (``[build].top``), for
    :func:`select_listed` (#217). Configured-top pairs rank first in
    ``clock_pairs`` (#204), so then the entry's first pair is one of them."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for s in suspects:
        sync = s.get("synchronizer")
        site = s.get("site")
        where = (
            ["abs", s["driver_domain"], s["reader_domain"]]
            if site is None
            else [
                "rel",
                site["scope_id"],
                site["driver_domain"],
                site["reader_domain"],
                site["driver_path"],
                site["reader_path"],
            ]
        )
        # The equal safe uses of a shared synchronizer cell are one entry (#656).
        safe_cell = s.get("cell") is not None and not synchronizers.is_unsynchronized(sync)
        key = json.dumps(
            [
                None if safe_cell else s["signal_id"],
                None if safe_cell else s["driver_id"],
                s["reader_id"],
                where,
                s["declared_safe"],
                None
                if sync is None
                else [sync["kind"], sync["stages"], sync["evidence"], sync.get("via")],
                s.get("unsynchronized"),
                s.get("conditional"),
                # Appended (#276): an occurrence listed despite an SDC
                # domain-level declaration is not merged with one without.
                *([True] if s.get("declared_async") else []),
                # Of another compile only (#639).
                *([s["only_with"]] if s.get("only_with") else []),
                # A testbench reads the first stage of this one (#571).
                *([sync["read_by"]] if sync is not None and sync.get("read_by") else []),
                # On a `[cdc] quasi_static` net (#827).
                *(["quasi_static"] if s.get("quasi_static") else []),
            ]
        )
        groups.setdefault(key, []).append(s)
    out: list[tuple[dict[str, Any], bool]] = []
    for members in groups.values():
        first = members[0]
        site = first.get("site")
        sync = first.get("synchronizer")
        if sync is not None:
            sync = {**sync, "confidence": min(m["synchronizer"]["confidence"] for m in members)}
            # A handshake's request synchronizer (#235): present only when set.
            if sync.get("via") is None:
                sync.pop("via", None)
            lookers = sync.pop("read_by", None)
        else:
            lookers = None
        instances, truncated = _listed_uses(members)
        pairs = _clock_pairs(members) if site is not None else None
        entry: dict[str, Any] = {
            "signal_id": first["signal_id"],
            "signal_name": first["signal_name"],
            "file": first["file"],
            "line": first["line"],
            "driver_id": first["driver_id"],
            "driver_domain": first["driver_domain"] if site is None else site["driver_domain"],
            "reader_id": first["reader_id"],
            "reader_domain": first["reader_domain"] if site is None else site["reader_domain"],
            "scope": None if site is None else site["scope"],
            "confidence": min(m["confidence"] for m in members),
            "declared_safe": first["declared_safe"],
            "synchronizer": sync,
        }
        # Why there is no synchronizer (#203), on null entries only: terse
        # keys, ``via`` only when a process is named.
        unsync = first.get("unsynchronized")
        if unsync is not None:
            entry["why"] = unsync["reason"]
            if unsync.get("via") is not None:
                entry["via"] = unsync["via"]
        entry |= {
            "conditional": first.get("conditional"),
            "occurrence_count": len(members),
            "instances": instances,
        }
        # Optional keys, present only when they say something (#196/#197):
        # the stored summary is read whole into an assistant's context.
        if truncated:
            entry["instances_truncated"] = True
        # The nets the uses of a shared cell cross on (#656).
        sources = sorted({m["cell"] for m in members if m.get("cell") is not None})
        if len(members) > 1 and sources:
            entry["sources"] = sources[:MAX_CELL_SOURCES]
            if len(sources) > MAX_CELL_SOURCES:
                entry["source_count"] = len(sources)
        if pairs is not None:
            entry["clock_pairs"] = {f"{d} -> {r}": n for d, r, n in pairs[:MAX_CLOCK_PAIRS]}
            if len(pairs) > MAX_CLOCK_PAIRS:
                entry["clock_pairs_truncated"] = True
        # Listed although SDC declares its clocks asynchronous (#276): it has
        # no recognized synchronizer. Present only when true.
        if first.get("declared_async"):
            entry["declared_async"] = True
        # The defines of the compile that has it, if the one without has not (#639).
        if first.get("only_with"):
            entry["only_with"] = first["only_with"]
        # The launching registers whose paths a false path waives (#517).
        waived = sorted({reg for m in members for reg in m.get("waived_launchers") or ()})
        if waived:
            entry["waived_launchers"] = waived[:MAX_WAIVED_LAUNCHERS]
            if len(waived) > MAX_WAIVED_LAUNCHERS:
                entry["waived_launcher_count"] = len(waived)
        # The testbenches that read its first stage by name (#571).
        if lookers:
            entry["read_by_name"] = list(lookers[:MAX_LOOKERS])
            if len(lookers) > MAX_LOOKERS:
                entry["read_by_name_count"] = len(lookers)
        # On a `[cdc] quasi_static` net (#827): listed, not counted as unsynchronized.
        if first.get("quasi_static"):
            entry["quasi_static"] = True
        # The registers on both ends (#824), over its occurrences.
        for key, count_key, cap in (
            ("source_registers", "source_register_count", MAX_REGISTERS),
            ("destination_registers", "destination_register_count", MAX_REGISTERS),
        ):
            regs = sorted({r for m in members for r in m.get(key) or ()})
            if regs:
                entry[key] = regs[:cap]
                if len(regs) > cap:
                    entry[count_key] = len(regs)
        configured = any((m.get("placement") or {}).get("configured") for m in members)
        out.append((entry, configured))
    return sorted(
        out,
        key=lambda item: (
            _listing_tier(item[0]),
            item[0]["signal_name"],
            item[0]["reader_id"],
            item[0]["driver_domain"],
            item[0]["reader_domain"],
            item[0]["signal_id"],
            item[0]["driver_id"],
            json.dumps(item[0]),
        ),
    )


def _listing_tier(entry: dict[str, Any]) -> int:
    """Where a grouped CDC entry sorts, so the listed-entry cap cuts the least
    useful entries first (#207): ``0`` for an entry that counts as
    unsynchronized (the ones to review), ``2`` for an `` `ifdef``-alternative
    crossing that is unsynchronized but NOT counted because the selected
    branch synchronizes it (:func:`hdl_kgraph.graph.synchronizers.counts_unsynchronized`)
    or that is on a ``[cdc] quasi_static`` net (#827), ``1`` for everything else
    (synchronized crossings)."""
    if counts_unsynchronized(entry):
        return 0
    return 2 if synchronizers.is_unsynchronized(entry["synchronizer"]) else 1


def counts_unsynchronized(entry: Mapping[str, Any]) -> bool:
    """Whether a CDC occurrence or entry counts in ``unsynchronized_count``
    (:func:`hdl_kgraph.graph.synchronizers.counts_unsynchronized`), which one on a
    ``[cdc] quasi_static`` net does not (#827)."""
    return not entry.get("quasi_static") and synchronizers.counts_unsynchronized(
        entry["synchronizer"], entry.get("conditional")
    )


#: Cap on the testbenches listed per CDC entry that read its synchronizer (#571).
MAX_LOOKERS = 5

#: Cap on the source and on the destination registers listed per CDC entry (#824).
MAX_REGISTERS = 5

#: Cap on the resolved clock pairs listed per scoped CDC entry (#196).
MAX_CLOCK_PAIRS = 4


def _clock_pairs(members: list[dict[str, Any]]) -> list[tuple[str, str, int]]:
    """The distinct declared clock pairs of a scoped entry's occurrences (#196).

    A clock is named by its net in the module the top instantiates
    (:meth:`hdl_kgraph.graph.clocks.CrossingSites.placement`), so one design
    under several tops adds occurrences, not pairs. Pairs that occur under a
    configured top (``[build].top``) come first, as in :func:`_listed_uses`
    (#204), so testbench-only pairs cannot push a pair of the configured
    design out of the capped list; then most frequent first. With no
    configured top the order is by count alone.
    """
    counts: dict[tuple[str, str], int] = {}
    configured: set[tuple[str, str]] = set()
    for m in members:
        place = m.get("placement")
        if place is None:
            continue
        pair = (place["clocks"][0], place["clocks"][1])
        counts[pair] = counts.get(pair, 0) + 1
        if place["configured"]:
            configured.add(pair)
    ranked = sorted(counts.items(), key=lambda kv: (kv[0] not in configured, -kv[1], kv[0]))
    return [(d, r, n) for (d, r), n in ranked]


def _listed_uses(members: list[dict[str, Any]]) -> tuple[list[str], bool]:
    """The instance paths listed for one CDC entry, and whether any was left out (#197).

    Every occurrence is first reduced to a *use*: occurrences that differ only
    by the top they are under (the same instance names below the same design
    module, but starting at a different instance, i.e. in another parent) are
    one use, listed relative to the design
    (``soc_top.u_cpu_axi_cdc.u_w_fifo``, the instance's qualified name). An
    occurrence under a configured top (``[build].top``) is always listed that
    way; one in a single top keeps its full path (``tb_fifo.u_dut``).

    Up to :data:`MAX_GROUP_INSTANCES` uses are then chosen: configured-top
    uses first, then uses shared by several tops, then the rest (testbenches,
    harnesses); within that order each pick is the use sharing the shortest
    leading path with those already picked, so the list spreads across
    distinct parents before listing siblings. The result is sorted.
    """
    sites: dict[str, set[str]] = {}
    labels: dict[str, tuple[str, str, bool]] = {}
    plain: set[str] = set()
    for m in members:
        place = m.get("placement")
        if place is None:
            label = m.get("reader_instance") or m.get("driver_instance")
            if label is not None:
                plain.add(label)
            continue
        key = json.dumps(place["use"])
        sites.setdefault(key, set()).add(place["site"])
        held = labels.get(key)
        full = place["full"] if held is None else min(held[0], place["full"])
        labels[key] = (full, place["design"], place["configured"])
    rank: dict[str, int] = dict.fromkeys(plain, 2)
    for key, (full, design, configured) in labels.items():
        if configured:
            chosen, r = design, 0
        elif len(sites[key]) > 1:
            chosen, r = design, 1
        else:
            chosen, r = full, 2
        rank[chosen] = min(rank.get(chosen, r), r)
    return clocks.diverse_paths(rank, MAX_GROUP_INSTANCES), len(rank) > MAX_GROUP_INSTANCES


#: Cap on the ``sources`` a CDC entry names (#656).
MAX_CELL_SOURCES = 4

#: Cap on the ``waived_launchers`` a CDC entry names (#517).
MAX_WAIVED_LAUNCHERS = 5

#: Cap on the listed CDC entries (groups, #193); every count stays exact.
MAX_CDC_ENTRIES = 50

#: Cap on the (clock pair, reason) groups a cut CDC list counts as left out (#217).
MAX_CDC_OMITTED_GROUPS = 50


def _listing_group(entry: dict[str, Any]) -> tuple[str, dict[str, str]]:
    """The (clock pair, reason) group of a grouped CDC entry, for
    :func:`select_listed` (#217).

    The pair is the entry's first ``clock_pairs`` key (a configured-top pair
    when there is one, #204), else its own ``driver_domain -> reader_domain``.
    The reason is ``{"why": ...}`` for an entry with no synchronizer (#203),
    else ``{"synchronizer": kind}``, so an unsafe ``multi_bit_n_flop`` and a
    safe synchronizer never share a group."""
    pairs = entry.get("clock_pairs")
    pair = next(iter(pairs)) if pairs else f"{entry['driver_domain']} -> {entry['reader_domain']}"
    sync = entry["synchronizer"]
    if sync is not None:
        return pair, {"synchronizer": sync["kind"]}
    return pair, {"why": entry["why"]} if entry.get("why") is not None else {}


def select_listed(
    ranked: list[tuple[dict[str, Any], bool]], cap: int
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """The entries listed under *cap*, and a count of those left out per group (#217).

    *ranked* is :func:`_grouped`'s output: entries in listing order, each with
    whether it occurs under a configured top. An uncut list is returned whole,
    in that order, with no counts. A cut list fills the listing tiers in
    order (:func:`_listing_tier`, #207: unsynchronized, synchronized, then
    not-counted `` `ifdef`` alternatives). Within the tier where the cap
    falls, each next entry is the one whose launch process (``driver_id``)
    has been listed least (#234), then whose (clock pair, reason) group
    (:func:`_listing_group`) has been listed least (#217), so one wide
    fan-out cannot fill the list: neither a launching register seen under
    many tops (each its own clock pair) nor many crossings of one busy pair.
    Ties go to groups with an occurrence under a configured top (#204), then
    by pair and reason, then by the listing order. With one launch process
    this is a round-robin over the groups. The picked entries are returned in
    the listing order, so the list reads as before.

    The counts cover the entries that count as unsynchronized (the ones to
    review): each of their groups with entries left out, configured-top
    groups first, then by pair and reason, maps to how many —
    ``"<clock pair>: <reason>": n``, the reason being the
    ``why`` or the unsafe synchronizer kind (no ``: <reason>`` when unknown):
    ``{"soc_top.core_clk -> soc_top.cpu_clk: no_synchronizer": 12}``. A flat
    map like ``clock_pairs``, because the summary is read whole into an
    assistant's context (#207); at most :data:`MAX_CDC_OMITTED_GROUPS` groups,
    the first in that order. Synchronized entries and not-counted
    alternatives left out are not broken down: ``cdc_group_count`` and
    ``unsynchronized_group_count`` say how many there are.
    """
    if len(ranked) <= cap:
        return [entry for entry, _ in ranked], {}
    groups: dict[tuple[int, str], tuple[tuple[Any, ...], list[int]]] = {}
    # Per entry: its tier, launch-process key and group key.
    keys: list[tuple[int, tuple[int, str], tuple[int, str]]] = []
    for index, (entry, configured) in enumerate(ranked):
        tier = _listing_tier(entry)
        pair, reason = _listing_group(entry)
        label = ": ".join([pair, *reason.values()])
        key = (tier, label)
        rank = (tier, not configured, label)
        held = groups.get(key)
        groups[key] = (rank, [index]) if held is None else (min(held[0], rank), [*held[1], index])
        keys.append((tier, (tier, entry["driver_id"]), key))
    # Picks so far per launch process and per group. Both only grow, so a
    # heap of possibly stale priorities is re-checked on pop (lazy update).
    by_launcher: dict[tuple[int, str], int] = {}
    by_group: dict[tuple[int, str], int] = {}

    def priority(index: int) -> tuple[Any, ...]:
        tier, launcher, group = keys[index]
        return (
            tier,
            by_launcher.get(launcher, 0),
            by_group.get(group, 0),
            groups[group][0],
            index,
        )

    heap = [priority(i) for i in range(len(ranked))]
    heapq.heapify(heap)
    picked: set[int] = set()
    while heap and len(picked) < cap:
        held_priority = heapq.heappop(heap)
        index = held_priority[-1]
        current = priority(index)
        if current != held_priority:
            heapq.heappush(heap, current)
            continue
        picked.add(index)
        _, launcher, group = keys[index]
        by_launcher[launcher] = by_launcher.get(launcher, 0) + 1
        by_group[group] = by_group.get(group, 0) + 1
    ordered = sorted(groups.items(), key=lambda g: g[1][0])
    omitted = {
        label: left
        for (tier, label), (_, indices) in ordered
        if tier == 0 and (left := sum(1 for i in indices if i not in picked))
    }
    return [ranked[i][0] for i in sorted(picked)], dict(
        list(omitted.items())[:MAX_CDC_OMITTED_GROUPS]
    )


def shape_cdc(
    active: list[dict[str, Any]], suppressed: list[dict[str, Any]], capped: bool = True
) -> dict[str, Any]:
    """The CDC part of the ``clock_domains`` payload from per-occurrence suspect
    dicts — shared by both builders so the counts cannot drift (#193).

    With *capped* false (``query cdc --all``, #825) both lists are whole: no
    entry is left out, so nothing is ``truncated`` or ``omitted``."""
    cap = MAX_CDC_ENTRIES if capped else None
    ranked = _grouped(active)
    groups = [entry for entry, _ in ranked]
    listed, omitted = select_listed(ranked, len(ranked) if cap is None else cap)
    ranked_suppressed = _grouped(suppressed)
    listed_suppressed, omitted_suppressed = select_listed(
        ranked_suppressed, len(ranked_suppressed) if cap is None else cap
    )
    return {
        "cdc_suspect_count": len(active),
        # Crossings with no recognized synchronizer, or an unsafe one (#190),
        # minus `ifdef alternatives synchronized in the selected branch (#193).
        "unsynchronized_count": sum(1 for s in active if counts_unsynchronized(s)),
        "cdc_suspects": listed,
        "cdc_suppressed_count": len(suppressed),
        "cdc_suppressed": listed_suppressed,
        # Distinct (signal, driver, reader) sites (#180).
        "cdc_site_count": len({(s["signal_id"], s["driver_id"], s["reader_id"]) for s in active}),
        # Entries of `cdc_suspects` before the cap, and how many of them count
        # as unsynchronized (#193).
        "cdc_group_count": len(groups),
        "unsynchronized_group_count": sum(1 for g in groups if counts_unsynchronized(g)),
        # Unsynchronized occurrences NOT counted because they are `ifdef
        # alternatives of a crossing synchronized in the selected branch.
        "conditional_excluded_count": sum(
            1
            for s in active
            if synchronizers.is_unsynchronized(s["synchronizer"])
            and not synchronizers.counts_unsynchronized(s["synchronizer"], s.get("conditional"))
        ),
        # Whether either list was cut at MAX_CDC_ENTRIES (#207).
        "cdc_suspects_truncated": cap is not None and len(groups) > cap,
        "cdc_suppressed_truncated": cap is not None and len(ranked_suppressed) > cap,
        # What a cut list left out, per (clock pair, reason) group (#217).
        "cdc_suspects_omitted": omitted,
        "cdc_suppressed_omitted": omitted_suppressed,
        # Unsynchronized crossings on `[cdc] quasi_static` nets (#827).
        "quasi_static_count": sum(1 for s in active if s.get("quasi_static")),
    }


#: Per-entry keys left out of the stored ``clock_domains`` payload when they
#: hold their default (#207): the summary is read whole into an assistant's
#: context, and these were most of the repeated text. Absent means the value
#: here, so a reader uses ``entry.get(key, default)``.
DOMAIN_DEFAULTS: dict[str, Any] = {
    "collapsed": False,
    "instance_count": 0,
    "instances": [],
    "gated": [],
}
CDC_DEFAULTS: dict[str, Any] = {"scope": None, "declared_safe": False, "conditional": None}


def compact_domain(entry: dict[str, Any]) -> dict[str, Any]:
    """A ``domains`` entry without its default-valued keys (#207).

    :data:`DOMAIN_DEFAULTS` are dropped when they hold the default, and
    ``aliases`` when it is exactly ``[clock]`` (the net goes by no other
    name). Absent ``aliases`` therefore means ``[clock]``."""
    out = {k: v for k, v in entry.items() if k not in DOMAIN_DEFAULTS or v != DOMAIN_DEFAULTS[k]}
    if out.get("aliases") == [out["clock"]]:
        del out["aliases"]
    return out


def compact_suspect(entry: dict[str, Any]) -> dict[str, Any]:
    """A ``cdc_suspects`` / ``cdc_suppressed`` entry without the
    :data:`CDC_DEFAULTS` keys that hold their default (#207): absent ``scope``
    and ``conditional`` mean ``null``, absent ``declared_safe`` means ``false``
    (every ``cdc_suppressed`` entry keeps ``declared_safe: true``)."""
    return {k: v for k, v in entry.items() if k not in CDC_DEFAULTS or v != CDC_DEFAULTS[k]}


#: Cap on the collapse evidence list, mirroring the CDC top-50 cap: enough to
#: act on, bounded so a pathological design cannot bloat the stored summary.
MAX_ALIAS_COLLAPSES = 20


def shape_alias_collapses(
    domains: list[clocks.ClockDomain], label: dict[str, str]
) -> list[dict[str, Any]]:
    """The ``alias_collapses`` payload: which port merged which nets (#176).

    *label* maps node id -> qualified name. Qualified, not short: a collapsed
    domain's aliases are the *callee's* formal port names (``wr_clk_i``), which
    match none of the design's own clock nets, so bare names in the evidence
    would be unreadable next to the domain header.

    Shared by both payload builders — :func:`clock_summary` and
    ``storage.summaries.clock_summary_sql`` — so the order and the cap cannot
    drift between the NetworkX and SQL paths.
    """
    rows = [
        {
            "clock": domain.clock_names[0] if domain.clock_names else domain.clock_id,
            "port": label.get(site.formal_id, site.formal_id),
            "nets": [label.get(net, net) for net in site.net_ids],
        }
        for domain in domains
        if domain.collapsed
        for site in domain.collapse_sites
    ]
    return rows[:MAX_ALIAS_COLLAPSES]


def _node_label(
    graph: nx.MultiDiGraph, node_id: str, labels: Mapping[str, str] | None = None
) -> str:
    """Qualified name of *node_id*, falling back to its bare name then its id.

    A per-instance copy (#180) reads ``async_axi_fifo.u_fwd.wr_clk_i``, with *labels*
    (:func:`~hdl_kgraph.graph.clocks.path_labels`) also its generate blocks.
    """
    if clocks.base_id(node_id) != node_id:
        return clocks.qualified_label(
            node_id, lambda n: _node_label(graph, n), lambda n: _node_name(graph, n), labels
        )
    data = graph.nodes.get(node_id)
    if not data:
        return node_id
    return str(data.get("qualified_name") or data.get("name") or node_id)


def _node_name(graph: nx.MultiDiGraph, node_id: str) -> str:
    data = graph.nodes.get(node_id)
    return str(data.get("name") or node_id) if data else node_id


def clock_summary(
    graph: nx.MultiDiGraph,
    tops: Iterable[str] = (),
    static: Iterable[str] = (),
    same_clock: Iterable[Iterable[str]] = (),
    async_groups: str = clocks.DEFAULT_ASYNC_GROUPS,
    compiles: Compiles | None = None,
    capped: bool = True,
    reset_reads: str = clocks.DEFAULT_RESET_READS,
    quasi_static: Iterable[str] = (),
    clock_cells: Iterable[clocks.ClockCell] = (),
    implies: Iterable[tuple[str, str]] = (),
) -> dict[str, Any]:
    """The ``clock_domains`` tool payload: domains plus CDC suspects.

    *capped* false lists every CDC entry, not the top
    :data:`MAX_CDC_ENTRIES` (#825). *quasi_static* is the ``[cdc] quasi_static``
    list (#827). *clock_cells* is the ``[cdc] clock_cells`` list (#819),
    *implies* the ``[rdc] implies`` list (#823).

    A module instantiated on several clocks is analysed per instance path
    (#180); ``instance_contexts`` lists those modules and paths, and a crossing
    found inside one names it (``driver_instance``/``reader_instance``).
    ``cdc_analysis`` is ``"degraded"`` when a domain is *still* ``collapsed``
    after that (#176): multi-instance clock aliasing merged distinct nets the
    expansion could not separate, so crossings through those domains are
    invisible and ``cdc_suspect_count`` is a lower bound, not a clean bill of
    health. ``"complete"`` means every collapse site was resolved.
    """
    # An SDC object under a failed guard (#283) expands nothing (#296).
    tops, static = list(tops), list(static)
    inactive = clocks.graph_sdc_inactive(graph, tops)
    compiles = compiles or clocks.graph_compiles(graph)  # #639
    view = clocks.clock_view(graph, inactive, compiles.default)
    others = compiles.beside(view)
    groups = clocks.same_clock_groups(same_clock)
    quasi = list(quasi_static)
    cells = list(clock_cells)
    pairs = list(implies)
    suspect_objs, index = clocks.cdc_report(
        graph,
        view,
        tops,
        static,
        groups,
        async_groups,
        compiles.default,
        reset_mode=reset_reads,
        quasi_static=quasi,
        clock_cells=cells,
        implies=pairs,
    )
    view = index.view or view  # with the shared cells apart (#656)
    domain_objs = clocks.clock_domains(graph, view)

    def name_of(node_id: str) -> str:
        return _node_name(graph, node_id)

    def qual_of(node_id: str) -> str:
        return _node_label(graph, node_id)

    copies = clocks.copy_members(view)
    labels = clocks.path_labels(view)
    rows = (
        (
            {
                "clock": d.clock_names[0] if d.clock_names else d.clock_id,
                "aliases": d.clock_names,
                **_domain_scope(graph, d.root_id or d.clock_id),
                "process_count": len(d.process_ids),
                "signal_count": len(d.signal_ids),
                "min_confidence": d.min_confidence,
                "collapsed": d.collapsed,
                "gated": shape_gated(d, name_of, qual_of),
            },
            _instance_of(d.root_id or d.clock_id, qual_of, name_of, labels),
            domain_evidence(d, copies),
        )
        for d in domain_objs
    )
    domains = group_domains(rows, clocks.elaboration_tops(clocks.GraphHierarchy(graph)))
    label = {
        node_id: _node_label(graph, node_id, labels)
        for d in domain_objs
        for site in d.collapse_sites
        for node_id in (site.formal_id, *site.net_ids)
    }
    suspects = jsonable(suspect_objs)
    flow = NetFlow()
    other_rows: list[OtherRows] = []
    other_resets: list[rdc.Found] = []
    other_indexes: list[clocks.CdcIndex] = []
    collapsed = any(d.collapsed for d in domain_objs)
    if compiles.others:
        flow = clocks.net_flow(
            compiles,
            clocks.alias_bindings(graph),
            clocks.select_bindings(graph),
            clocks.expression_bindings(graph),
            compiles.copies(clocks.assign_copies(graph), clocks.assign_copies(graph, skipped=True)),
            clocks.assign_gates(graph),
            clocks.graph_port_directions(graph),
            clocks.GraphHierarchy(graph),
        )
    analyses = [view.bits]
    for taken in others:
        other_view = clocks.clock_view(graph, inactive, taken)
        objs, other = clocks.cdc_report(
            graph,
            other_view,
            tops,
            static,
            groups,
            async_groups,
            taken,
            index.apart,
            reset_mode=reset_reads,
            quasi_static=quasi,
            clock_cells=cells,
            implies=pairs,
        )
        other_view = other.view or other_view
        nets = other_view.sources(flow)
        analyses.append(other_view.bits)
        other_rows.append((taken, nets, jsonable(objs), clocks.row_launchers(other)))
        collapsed = collapsed or bool(other_view.collapses)
        found: list[tuple[clocks.AliasView, list[rdc.RdcCrossing]]] = []
        undecided = clocks.UnsettledPaths()
        passed: set[tuple[str, str]] = set()
        fed: dict[clocks.FedPin, set[str]] = {}
        rdc.graph_rdc_keys(
            graph,
            qual_of,
            name_of,
            other.static_values,
            other.same_clock_nets,
            async_groups,
            other.sdc_inactive,
            undecided,
            other.generated_sources,
            passed,
            other.sdc_top_ports,
            fed,
            taken,
            found,
            implies_nets=other.implies_nets,
        )
        clocks.note_undecided(other, undecided)
        clocks.note_through_passed(other, passed)
        clocks.note_fed_through(other, fed)
        other_indexes.append(other)
        other_resets += [(taken.label, *each) for each in found]
    rdc_undecided = clocks.UnsettledPaths()
    rdc_passed: set[tuple[str, str]] = set()
    rdc_fed: dict[clocks.FedPin, set[str]] = {}
    rdc_keys = rdc.graph_rdc_keys(
        graph,
        qual_of,
        name_of,
        index.static_values,
        index.same_clock_nets,
        async_groups,
        index.sdc_inactive,
        rdc_undecided,
        index.generated_sources,
        rdc_passed,
        index.sdc_top_ports,
        rdc_fed,
        compiles.default,
        others=other_resets,
        flow=flow,
        implies_nets=index.implies_nets,
    )
    clocks.note_undecided(index, rdc_undecided)  # #314
    clocks.note_through_passed(index, rdc_passed)  # #340
    clocks.note_fed_through(index, rdc_fed)  # #518
    clocks.join_compiles(index, other_indexes, compiles.others)  # #639
    ambiguous = clocks.shape_ambiguous(index, qual_of, name_of)
    return assemble_clock_payload(
        # Read this before the counts below: on a degraded result the crossing
        # list is incomplete by construction, not empty because the design is
        # clean (#176). Collapses resolved per instance (#180) do not degrade.
        analysis_status(collapsed, ambiguous[0]),
        domains,
        added_rows(suspects, view.sources(flow), other_rows, name_of, labels),
        shape_alias_collapses(domain_objs, label),
        # Modules analysed per instance path because they are instantiated on
        # more than one clock (#180).
        clocks.shape_instance_contexts(view, qual_of, name_of),
        ambiguous,
        clocks.capped_count(index),
        clocks.shape_static(index, qual_of, name_of, labels),
        rdc_keys,
        clocks.shape_same_clock(
            index, groups, name_of, rdc_keys.pop("rdc_same_clock_suppressed_count", 0), labels
        ),
        clocks.shape_unmatched(index),
        {
            **shape_compiles(compiles, qual_of),
            **shape_undecided(analyses, qual_of),
            **shape_derived(index, qual_of, name_of, labels),
        },
        capped,
    )


def shape_gated(
    d: clocks.ClockDomain, name_of: Callable[[str], str], qual_of: Callable[[str], str]
) -> list[dict[str, Any]]:
    """The ``gated`` list of a ``domains`` entry (#216): the clocks gated from
    this one, each ``{clock, from, via}`` — the gated net, the net it is gated
    from (this domain's clock, or another gated clock), and the qualified name
    of the gating process. Rows that read the same (one ICG module instantiated
    in several places of one domain) are listed once with their ``count``,
    present only when above 1. Shared by both builders; every gated clock is
    listed (each was a ``domains`` entry of its own before #216)."""
    counts: dict[tuple[str, str, str], int] = defaultdict(int)
    for gate in d.gated:
        key = (
            clocks.net_name(gate.clock_id, name_of),
            clocks.net_name(gate.source_id, name_of),
            qual_of(gate.via_id),
        )
        counts[key] += 1
    return [
        {"clock": clock, "from": src, "via": via, **({"count": n} if n > 1 else {})}
        for (clock, src, via), n in sorted(counts.items())
    ]


def analysis_status(degraded: bool, ambiguous_count: int) -> str:
    """The ``cdc_analysis`` value; shared by both builders.

    ``"degraded"``: clock aliasing merged distinct nets (#176), so whole
    domains are blind. Else ``"partial"``: some multi-clock processes were
    skipped (``ambiguous_process_count``, #212), so the crossings through
    them are missing. Else ``"complete"``.
    """
    if degraded:
        return "degraded"
    return "partial" if ambiguous_count else "complete"


def domain_evidence(d: clocks.ClockDomain, copies: dict[str, frozenset[str]]) -> DomainEvidence:
    """The :class:`DomainEvidence` of a domain record (#210), *copies* from
    :func:`clocks.copy_members`; shared by both builders."""
    root = d.root_id or d.clock_id
    return DomainEvidence(root, tuple(d.process_ids), tuple(sorted(copies.get(root, ()))))


def _instance_of(
    root_id: str,
    qual_of: Callable[[str], str],
    name_of: Callable[[str], str],
    labels: Mapping[str, str] | None = None,
) -> str | None:
    """The instance path of a per-instance domain root (#180), else ``None``;
    *labels* as :func:`hdl_kgraph.graph.clocks.context_label` reads them (#393)."""
    path = clocks.ctx_path(root_id)
    return None if path is None else clocks.context_label(path, qual_of, name_of, labels)


def assemble_clock_payload(
    analysis: str,
    domains: list[dict[str, Any]],
    suspects: list[dict[str, Any]],
    alias_collapses: list[dict[str, Any]],
    instance_contexts: list[dict[str, Any]],
    ambiguous: tuple[int, list[dict[str, Any]]] = (0, []),
    clock_capped: int = 0,
    static: dict[str, Any] | None = None,
    rdc_keys: dict[str, Any] | None = None,
    same_clock: dict[str, Any] | None = None,
    unmatched: dict[str, Any] | None = None,
    compiles: Mapping[str, Any] | None = None,
    capped: bool = True,
) -> dict[str, Any]:
    """The ``clock_domains`` payload, in its key order — shared by the NetworkX
    and SQL builders, which supply per-occurrence suspect dicts. Keys added
    after #180 are appended, so the established order never moves. Entries
    are stored without their default-valued keys (:func:`compact_domain`,
    :func:`compact_suspect`, #207)."""
    cdc = shape_cdc(
        [s for s in suspects if not s["declared_safe"]],
        [s for s in suspects if s["declared_safe"]],
        capped,
    )
    payload: dict[str, Any] = {
        "cdc_analysis": analysis,
        "domains": [compact_domain(d) for d in domains],
        "cdc_suspect_count": cdc["cdc_suspect_count"],
        "unsynchronized_count": cdc["unsynchronized_count"],
        "cdc_suspects": [compact_suspect(g) for g in cdc["cdc_suspects"]],
        # Crossings an SDC constraint declares safe — reported, not silently
        # dropped, so a suppressed crossing stays visible (M10).
        "cdc_suppressed_count": cdc["cdc_suppressed_count"],
        "cdc_suppressed": [compact_suspect(g) for g in cdc["cdc_suppressed"]],
        "alias_collapses": alias_collapses,
        "instance_contexts": instance_contexts,
        "cdc_site_count": cdc["cdc_site_count"],
        "cdc_group_count": cdc["cdc_group_count"],
        "unsynchronized_group_count": cdc["unsynchronized_group_count"],
        "conditional_excluded_count": cdc["conditional_excluded_count"],
        # Per-instance domain copies merged into `domains` entries (#193).
        "domain_instance_count": sum(domain_instance_count(d) for d in domains),
    }
    # Present only when a list was cut (#207), like `instances_truncated`:
    # then `cdc_group_count` / `cdc_suppressed_count` say how many there are.
    for key in ("cdc_suspects_truncated", "cdc_suppressed_truncated"):
        if cdc[key]:
            payload[key] = True
    # Likewise only on a cut list (#217): how many entries each (clock pair,
    # reason) group has beyond those listed.
    for key in ("cdc_suspects_omitted", "cdc_suppressed_omitted"):
        if cdc[key]:
            payload[key] = cdc[key]
    # Present only when some process was skipped (#212): a process clocked by
    # two or more domains has no single domain, so its reads and drives were
    # not checked and `cdc_analysis` is "partial". The count is exact; the
    # list names the first few (`process`, `clocks`).
    if ambiguous[0]:
        payload["ambiguous_process_count"] = ambiguous[0]
        payload["ambiguous_processes"] = ambiguous[1]
    # Present only when some crossing was cut (#227): a net carrying a clock
    # to a clock pin (a gated clock, a clock mux, a PLL pass-through) takes a
    # domain through one combinational process at most, so crossings on it
    # or behind it, deeper than that, are not listed. The count says how many.
    if clock_capped:
        payload["clock_capped_count"] = clock_capped
    # Present only when an SDC `set_case_analysis` ties a net (#222):
    # `static_nets` names the tied nets; `static_suppressed_count` counts the
    # crossings they hide (a tied net hands no domain on through logic), and
    # `static_suppressed` names the nets those crossings are on.
    payload |= static or {}
    # Present only when some asynchronous reset crosses domains (#225): a
    # reset launched by registers of one domain, through any depth of logic,
    # resetting flops of another without a reset synchronizer there. Counted
    # apart from `cdc_suspect_count` (:func:`rdc.shape_rdc`).
    payload.update(rdc_keys or {})
    # Present only when the `[cdc] same_clock` config declares clocks one
    # domain (#248): the crossings between two of them that are not listed
    # (`same_clock_suppressed_count`, `rdc_same_clock_suppressed_count`) and
    # the declared groups with the domains they matched
    # (:func:`clocks.shape_same_clock`).
    payload.update(same_clock or {})
    # Present only when a `[cdc] static` pattern, a `[cdc] same_clock`
    # member or an SDC `set_case_analysis` / generated-clock object matches
    # no net (#254): a mistyped or renamed name does nothing, and would
    # otherwise look like a tie that hides no crossing
    # (:func:`clocks.shape_unmatched`).
    payload.update(unmatched or {})
    # Present only when `ifdef branches connect different clocks or resets to one
    # port (#639, :func:`~hdl_kgraph.graph.branch_compiles.shape_compiles`).
    # And only when it is not known which bit of a net some clock pin is on (#661,
    # :func:`~hdl_kgraph.graph.bits.shape_undecided`). And only when a net has the
    # value of a tied one (#428, :func:`~hdl_kgraph.graph.tie_copies.shape_derived`).
    payload.update(compiles or {})
    # Present only when a crossing is on a `[cdc] quasi_static` net (#827): listed
    # with `quasi_static: true`, not counted in `unsynchronized_count`.
    if cdc["quasi_static_count"]:
        payload["quasi_static_count"] = cdc["quasi_static_count"]
    return payload


def power_summary(graph: nx.MultiDiGraph) -> dict[str, Any]:
    """The ``power_domains`` tool payload: UPF domains, elements, strategies (M10)."""
    domains = power.power_domains(graph)
    return {
        "domain_count": len(domains),
        "isolated_count": sum(1 for d in domains if d.isolated),
        "domains": jsonable(domains[:50]),
    }


#: Cap on the listed protocol groups (counts stay exact); bounded so a design
#: with thousands of valid/ready ports cannot bloat the stored summary.
MAX_PROTOCOLS = 100


def protocol_summary(graph: nx.MultiDiGraph) -> dict[str, Any]:
    """The ``protocols`` tool payload: recognised port-group protocols (#170).

    Counts are exact; the ``protocols`` list is capped at :data:`MAX_PROTOCOLS`
    (``truncated`` says so). Confidence tiers are documented in
    :mod:`hdl_kgraph.graph.protocols`.
    """
    groups = protocols.protocols(graph)
    by_family: dict[str, int] = {}
    by_confidence: dict[str, int] = {}
    for p in groups:
        by_family[p.family] = by_family.get(p.family, 0) + 1
        key = f"{p.confidence:.1f}"
        by_confidence[key] = by_confidence.get(key, 0) + 1
    return {
        "protocol_count": len(groups),
        "by_family": dict(sorted(by_family.items())),
        "by_confidence": dict(sorted(by_confidence.items())),
        "truncated": len(groups) > MAX_PROTOCOLS,
        "protocols": jsonable(groups[:MAX_PROTOCOLS]),
    }


def uvm_summary(graph: nx.MultiDiGraph) -> dict[str, Any]:
    """The ``uvm_topology`` tool payload: components and TEST_COVERS links."""
    return {
        "components": jsonable(uvm.uvm_topology(graph)),
        "test_covers": jsonable(uvm.test_covers(graph)),
    }


#: name -> builder, the single registry the build iterates and the reader keys on.
BUILDERS: dict[str, Callable[..., dict[str, Any]]] = {
    "clock_domains": clock_summary,
    "power_domains": power_summary,
    "protocols": protocol_summary,
    # #171: derived subsystems + their relations, persisted as a summary rather
    # than SUBSYSTEM nodes / RELATES_TO edges (no schema bump; see the module).
    "subsystems": subsystems.subsystem_summary,
    "uvm_topology": uvm_summary,
}


def build_summaries(
    graph: nx.MultiDiGraph,
    tops: Iterable[str] = (),
    static: Iterable[str] = (),
    same_clock: Iterable[Iterable[str]] = (),
    async_groups: str = clocks.DEFAULT_ASYNC_GROUPS,
    reset_reads: str = clocks.DEFAULT_RESET_READS,
    quasi_static: Iterable[str] = (),
    clock_cells: Iterable[clocks.ClockCell] = (),
    implies: Iterable[tuple[str, str]] = (),
) -> dict[str, dict[str, Any]]:
    """Compute every persisted whole-design summary from *graph*.

    *tops* are the configured top modules (``[build].top``), which the clock
    summary prefers when listing instance paths (#197); *static* is the
    ``[cdc] static`` list (#237), tied like SDC ``set_case_analysis``;
    *same_clock* the ``[cdc] same_clock`` groups (#248), each one clock;
    *async_groups* the ``[cdc] async_groups`` mode (#276), *reset_reads*
    the ``[cdc] reset_reads`` mode (#820), *quasi_static* the ``[cdc]
    quasi_static`` list (#827), *clock_cells* the ``[cdc] clock_cells`` list
    (#819), *implies* the ``[rdc] implies`` list (#823).

    The result is passed straight to ``json.dumps`` by the pipeline, so run it
    through :func:`jsonable` here — one place — rather than trusting every
    builder to return only JSON-native types.
    """
    tops = tuple(tops)
    static = tuple(static)
    groups = clocks.same_clock_groups(same_clock)
    with unchanged(graph):
        return _summaries(
            graph,
            tops,
            static,
            groups,
            async_groups,
            reset_reads,
            tuple(quasi_static),
            tuple(clock_cells),
            tuple(implies),
        )


def _summaries(
    graph: nx.MultiDiGraph,
    tops: tuple[str, ...],
    static: tuple[str, ...],
    groups: clocks.SameClock,
    async_groups: str,
    reset_reads: str = clocks.DEFAULT_RESET_READS,
    quasi_static: tuple[str, ...] = (),
    clock_cells: tuple[clocks.ClockCell, ...] = (),
    implies: tuple[tuple[str, str], ...] = (),
) -> dict[str, dict[str, Any]]:
    compiles = clocks.graph_compiles(graph)
    shared: dict[str, Callable[[], dict[str, Any]]] = {
        "clock_domains": lambda: clock_summary(
            graph,
            tops,
            static,
            groups,
            async_groups,
            compiles,
            reset_reads=reset_reads,
            quasi_static=quasi_static,
            clock_cells=clock_cells,
            implies=implies,
        ),
        "subsystems": lambda: subsystems.subsystem_summary(graph, compiles),
    }
    return {
        name: jsonable(shared[name]() if name in shared else builder(graph))
        for name, builder in BUILDERS.items()
    }
