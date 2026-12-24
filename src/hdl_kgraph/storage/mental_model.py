"""The ``mental-model`` bundle: a bounded, agent-sized overview of the design (#168).

An agent that treats the graph as its *single source of truth* first needs to
orient itself: what the tops are, the shape of the hierarchy, the clock / reset /
power / UVM structure, the subsystems and how they relate, and — before trusting
any of it — how much of the graph was *proven* versus *inferred*. Each of those
lives behind a separate tool; this module assembles them into one small JSON
document an agent can load in a single call.

Contract:

* **Bounded.** Everything comes from :class:`~hdl_kgraph.storage.query.GraphQuery`
  methods (bounded subgraphs, persisted summaries or their out-of-core SQL
  fallbacks) and a few ``GROUP BY`` aggregates. The aggregates stream through
  SQLite — the node histogram uses ``idx_nodes_kind_name`` as a covering index;
  the edge histogram is one sequential scan of ``edges`` — so RAM stays flat no
  matter the design size. :meth:`SqliteStore.load` is never called.
* **Capped.** Every list is wrapped in a ``{total, count, truncated, items}``
  envelope and clipped to ``max_items``; the hierarchy tree is clipped to
  ``max_nodes`` and reports what it omitted.
* **Honest.** The ``trust`` section comes first in reading order: the edge
  confidence histogram, the unresolved-stub count, and plain-language warnings
  (parse errors, a ``degraded`` CDC analysis, a syntactic-only build) so an
  agent knows which parts of the rest are guesses.
* **Deterministic.** Same database in, byte-identical JSON out: every list has a
  total order and nothing is timestamped at read time.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import TYPE_CHECKING, Any

from hdl_kgraph.graph import summary
from hdl_kgraph.schema import EdgeKind, NodeKind

if TYPE_CHECKING:  # pragma: no cover - typing only
    from hdl_kgraph.storage.query import GraphQuery

#: Bundle format identifier and version; bump the version on a breaking shape change.
MENTAL_MODEL_FORMAT = "hdl-kgraph/mental-model"
MENTAL_MODEL_VERSION = 1

#: Defaults shared by the CLI, the ``tools`` mirror and the MCP tool.
DEFAULT_DEPTH = 2
DEFAULT_MAX_NODES = 100
DEFAULT_MAX_ITEMS = 25

#: Upper bounds so a caller cannot turn the summary back into a full dump.
MAX_DEPTH = 16
MAX_NODES = 2_000
MAX_ITEMS = 500

#: Confidence tiers, highest first, labelled as in ``schema.py``.
_CONFIDENCE_LABELS = (
    (1.0, "resolved"),
    (0.8, "unique name match"),
    (0.6, "ambiguous match"),
    (0.4, "naming heuristic"),
)

_TOP_KINDS = (NodeKind.MODULE.value, NodeKind.ENTITY.value)


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, int(value)))


def _envelope(items: list[Any], max_items: int) -> dict[str, Any]:
    """``{total, count, truncated, items}`` over the first *max_items* of *items*."""
    shown = items[:max_items]
    return {
        "total": len(items),
        "count": len(shown),
        "truncated": len(items) > len(shown),
        "items": shown,
    }


def _sorted_counts(counter: Counter[str]) -> dict[str, int]:
    """A count mapping ordered by count (desc) then key, for stable output."""
    return dict(sorted(counter.items(), key=lambda kv: (-kv[1], kv[0])))


def build_mental_model(
    q: GraphQuery,
    *,
    top: str | None = None,
    depth: int = DEFAULT_DEPTH,
    max_nodes: int = DEFAULT_MAX_NODES,
    max_items: int = DEFAULT_MAX_ITEMS,
) -> dict[str, Any]:
    """Assemble the bundle from *q*'s database.

    *top* selects the hierarchy root; without it the top-level unit with the most
    direct instances is used (ties broken by name), and every top is still listed
    under ``tops``. Raises :class:`ValueError` when *top* names no design unit,
    matching :meth:`GraphQuery.hierarchy`.
    """
    depth = _clamp(depth, 1, MAX_DEPTH)
    max_nodes = _clamp(max_nodes, 1, MAX_NODES)
    max_items = _clamp(max_items, 1, MAX_ITEMS)

    design, files, graph_shape, confidence, stubs, tops = _aggregates(q)

    hierarchy: dict[str, Any] | None = None
    root_name = top if top is not None else (tops[0]["name"] if tops else None)
    if root_name is not None:
        tree = q.hierarchy(root_name, depth, max_nodes)
        hierarchy = {
            "top": root_name,
            "depth": depth,
            "nodes_omitted": tree["nodes_omitted"],
            "root": _compact_tree(tree["root"]),
        }

    clocks = _clock_section(q.clock_domains(), max_items)
    resets = _reset_section(q.reset_tree(), max_items)
    uvm = _uvm_section(q.uvm_topology())
    power = _power_section(q.power_domains(), max_items)
    protocols = _protocol_section(q.protocols(), max_items)
    subsystems = _subsystem_section(q.subsystems(), max_items)

    warnings = _warnings(design, files, confidence, stubs, clocks, resets)
    unfinished = q.unfinished_update_warning()
    trust = {
        "edge_confidence": confidence,
        "unresolved_stubs": stubs,
        "warnings": [unfinished, *warnings] if unfinished is not None else warnings,
    }

    return {
        "format": MENTAL_MODEL_FORMAT,
        "version": MENTAL_MODEL_VERSION,
        "trust": trust,
        "design": design,
        "files": files,
        "graph": graph_shape,
        "tops": _envelope(tops, max_items),
        "hierarchy": hierarchy,
        "clocks": clocks,
        "resets": resets,
        "uvm": uvm,
        "power": power,
        "protocols": protocols,
        "subsystems": subsystems,
        "next": _next_steps(root_name, clocks, subsystems),
    }


# -- aggregates (one connection, streaming GROUP BYs) ---------------------------


def _aggregates(
    q: GraphQuery,
) -> tuple[
    dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], int, list[dict[str, Any]]
]:
    store = q._store
    with store._connect() as conn:
        meta = store._check_version(conn)
        try:
            stats = json.loads(meta.get("build_stats", "{}"))
        except ValueError:
            stats = {}
        design = {
            "tool_version": meta.get("tool_version"),
            "schema_version": meta.get("schema_version"),
            "built_at": meta.get("built_at"),
            "enriched": bool(stats.get("enriched", False)),
        }

        by_language: Counter[str] = Counter()
        skipped: Counter[str] = Counter()
        error_files = 0
        parse_errors = 0
        for language, error_count, skipped_reason in conn.execute(
            "SELECT language, parse_error_count, skipped_reason FROM files"
        ):
            if skipped_reason is not None:
                skipped[str(skipped_reason)] += 1
                continue
            by_language[str(language)] += 1
            if error_count:
                error_files += 1
                parse_errors += int(error_count)
        files = {
            "parsed": sum(by_language.values()),
            "by_language": _sorted_counts(by_language),
            "skipped": _sorted_counts(skipped),
            "with_parse_errors": error_files,
            "parse_errors": parse_errors,
        }

        node_kinds: Counter[str] = Counter()
        for kind, n in conn.execute("SELECT kind, COUNT(*) FROM nodes GROUP BY kind"):
            node_kinds[str(kind)] += int(n)
        edge_kinds: Counter[str] = Counter()
        by_confidence: Counter[float] = Counter()
        for kind, conf, n in conn.execute(
            "SELECT kind, confidence, COUNT(*) FROM edges GROUP BY kind, confidence"
        ):
            edge_kinds[str(kind)] += int(n)
            by_confidence[round(float(conf), 2)] += int(n)
        graph_shape = {
            "nodes": sum(node_kinds.values()),
            "edges": sum(edge_kinds.values()),
            "node_kinds": _sorted_counts(node_kinds),
            "edge_kinds": _sorted_counts(edge_kinds),
        }

        # Stub ids are ``unresolved:{kind}:{name}`` (ids.py): a PK range scan.
        stubs = int(
            conn.execute("SELECT COUNT(*) FROM nodes WHERE id GLOB 'unresolved:*'").fetchone()[0]
        )

        tops = _ranked_tops(conn)

    return design, files, graph_shape, _confidence_section(by_confidence), stubs, tops


def _confidence_section(by_confidence: Counter[float]) -> dict[str, Any]:
    total = sum(by_confidence.values())
    known = {value for value, _ in _CONFIDENCE_LABELS}
    tiers = [
        {"confidence": value, "meaning": label, "edges": by_confidence.get(value, 0)}
        for value, label in _CONFIDENCE_LABELS
    ]
    for value in sorted((v for v in by_confidence if v not in known), reverse=True):
        tiers.append({"confidence": value, "meaning": "other", "edges": by_confidence[value]})
    inferred = sum(n for value, n in by_confidence.items() if value < 1.0)
    return {
        "total_edges": total,
        "tiers": tiers,
        "inferred_edges": inferred,
        "inferred_ratio": round(inferred / total, 4) if total else 0.0,
    }


def _ranked_tops(conn: Any) -> list[dict[str, Any]]:
    """Top-level units (no incoming INSTANTIATES), most direct instances first."""
    kind_ph = ", ".join("?" for _ in _TOP_KINDS)
    rows = conn.execute(
        "SELECT n.name, n.kind, n.file, "
        "  (SELECT COUNT(*) FROM edges e JOIN nodes c ON c.id = e.dst "
        "   WHERE e.src = n.id AND e.kind = ? AND c.kind = ?) AS instances "
        f"FROM nodes n WHERE n.kind IN ({kind_ph}) "
        "AND n.id NOT GLOB 'unresolved:*' "
        "AND n.id NOT IN (SELECT dst FROM edges WHERE kind = ?)",
        (
            EdgeKind.DECLARES.value,
            NodeKind.INSTANCE.value,
            *_TOP_KINDS,
            EdgeKind.INSTANTIATES.value,
        ),
    ).fetchall()
    tops: list[dict[str, Any]] = [
        {"name": str(name), "kind": str(kind), "file": str(file), "instances": int(count)}
        for name, kind, file, count in rows
    ]
    tops.sort(key=lambda t: (-t["instances"], t["name"], t["file"]))
    return tops


def _compact_tree(node: dict[str, Any]) -> dict[str, Any]:
    """The ``get_hierarchy`` tree, trimmed to what an overview needs.

    Full nodes carry ids and nulls (~200 bytes each); here a node is its instance
    name, the unit it instantiates, and only the flags that say something —
    ``confidence`` when below 1.0, ``unresolved``/``truncated`` when true.
    ``get_hierarchy`` still returns the full form for drilling in."""
    instance = node.get("instance_name")
    module = node.get("module_name")
    out: dict[str, Any] = (
        {"instance": instance, "module": module} if instance else {"module": module}
    )
    if node.get("architecture"):
        out["architecture"] = node["architecture"]
    if node.get("unresolved"):
        out["unresolved"] = True
    elif node.get("confidence", 1.0) < 1.0:
        out["confidence"] = node["confidence"]
    if node.get("truncated"):
        out["truncated"] = True
    children = node.get("children") or []
    if children:
        out["children"] = [_compact_tree(child) for child in children]
    return out


# -- summary sections (condensed from the whole-design reports) ---------------


def _clock_section(payload: dict[str, Any], max_items: int) -> dict[str, Any]:
    domains = [
        {
            "clock": d.get("clock"),
            "qualified_name": d.get("qualified_name"),
            "file": d.get("file"),
            "line": d.get("line"),
            "process_count": d.get("process_count", 0),
            "signal_count": d.get("signal_count", 0),
            "collapsed": bool(d.get("collapsed", False)),
            # Per-instance copies this declaration stands for (#193); 0 for an
            # ordinary net.
            "instance_count": d.get("instance_count", 0),
        }
        # One row per declaration: a folded entry (#210) is read unfolded.
        for d in summary.unfold_domains(payload.get("domains", []))
    ]
    domains.sort(key=lambda d: (-d["process_count"], str(d["clock"]), str(d["qualified_name"])))
    return {
        "cdc_analysis": payload.get("cdc_analysis", "complete"),
        "domain_count": len(domains),
        "cdc_suspect_count": payload.get("cdc_suspect_count", 0),
        # Crossings with no recognized synchronizer (#190). A summary written
        # before #190 has no classification: every suspect counts.
        "unsynchronized_count": payload.get(
            "unsynchronized_count", payload.get("cdc_suspect_count", 0)
        ),
        "cdc_suppressed_count": payload.get("cdc_suppressed_count", 0),
        "alias_collapse_count": len(payload.get("alias_collapses", [])),
        "domains": _envelope(domains, max_items),
        # Distinct crossings behind the per-occurrence counts above, and the
        # `ifdef-alternative occurrences synchronized in the selected branch
        # (#193). A summary written before #193 has one entry per occurrence.
        "cdc_group_count": payload.get("cdc_group_count", payload.get("cdc_suspect_count", 0)),
        "unsynchronized_group_count": payload.get(
            "unsynchronized_group_count",
            payload.get("unsynchronized_count", payload.get("cdc_suspect_count", 0)),
        ),
        "conditional_excluded_count": payload.get("conditional_excluded_count", 0),
        # Multi-clock processes the CDC analysis skipped (#212); 0 when absent.
        "ambiguous_process_count": payload.get("ambiguous_process_count", 0),
    }


def _reset_section(payload: list[dict[str, Any]], max_items: int) -> dict[str, Any]:
    resets: list[dict[str, Any]] = [
        {
            "names": sorted(r.get("reset_names", [])),
            "is_async": bool(r.get("is_async", False)),
            "process_count": len(r.get("process_ids", [])),
            "collapsed": bool(r.get("collapsed", False)),
            # Per-instance copies this reset net stands for (#201); 0 for an
            # ordinary net.
            "instance_count": r.get("instance_count", 0),
        }
        for r in payload
    ]
    resets.sort(key=lambda r: (-r["process_count"], r["names"]))
    return {
        "reset_count": len(resets),
        "collapsed_count": sum(1 for r in resets if r["collapsed"]),
        "resets": _envelope(resets, max_items),
    }


def _uvm_section(payload: dict[str, Any]) -> dict[str, Any]:
    roles: Counter[str] = Counter(str(c.get("role")) for c in payload.get("components", []))
    return {
        "component_count": sum(roles.values()),
        "components_by_role": _sorted_counts(roles),
        "test_covers_count": len(payload.get("test_covers", [])),
    }


def _protocol_section(payload: dict[str, Any], max_items: int) -> dict[str, Any]:
    """Counts by family plus a capped ``unit/name: family role (confidence)`` list.

    The ``protocols`` payload's own list is already capped (100); the counts are
    exact, so ``total`` comes from ``protocol_count``, not the list length.
    """
    items = [
        {
            "unit": p.get("unit"),
            "name": p.get("name"),
            "family": p.get("family"),
            "role": p.get("role"),
            "confidence": p.get("confidence"),
        }
        for p in payload.get("protocols", [])
    ]
    shown = items[:max_items]
    total = int(payload.get("protocol_count", len(items)))
    return {
        "protocol_count": total,
        "by_family": dict(payload.get("by_family", {})),
        "protocols": {
            "total": total,
            "count": len(shown),
            "truncated": total > len(shown),
            "items": shown,
        },
    }


def _subsystem_section(payload: dict[str, Any], max_items: int) -> dict[str, Any]:
    """The "Organize/Abstract" layer (#171): subsystem count, a capped list of
    the largest subsystems, and the strongest relations between them.

    Subsystems are ranked by sub-tree size (``unit_count``, then
    ``instance_count``) so the blocks worth knowing come first; relations keep
    the payload's strongest-first order. Counts are exact (``total`` comes from
    the payload's counts, not the possibly capped list lengths).
    """
    subs = [
        {
            "id": s.get("id"),
            "unit": s.get("unit"),
            "unit_count": s.get("unit_count", 0),
            "instance_count": s.get("instance_count", 0),
            "relation_count": s.get("relation_count", 0),
        }
        for s in payload.get("subsystems", [])
    ]
    subs.sort(key=lambda s: (-s["unit_count"], -s["instance_count"], str(s["id"])))
    rels = [
        {
            "a": r.get("a"),
            "b": r.get("b"),
            "kind": r.get("kind"),
            "weight": r.get("weight"),
            "confidence": r.get("confidence"),
        }
        for r in payload.get("relations", [])
    ]
    sub_total = int(payload.get("subsystem_count", len(subs)))
    rel_total = int(payload.get("relation_count", len(rels)))
    shown_subs = subs[:max_items]
    shown_rels = rels[:max_items]
    return {
        "subsystem_count": sub_total,
        "relation_count": rel_total,
        "relations_by_kind": dict(payload.get("by_kind", {})),
        "subsystems": {
            "total": sub_total,
            "count": len(shown_subs),
            "truncated": sub_total > len(shown_subs),
            "items": shown_subs,
        },
        "top_relations": {
            "total": rel_total,
            "count": len(shown_rels),
            "truncated": rel_total > len(shown_rels),
            "items": shown_rels,
        },
    }


def _power_section(payload: dict[str, Any], max_items: int) -> dict[str, Any]:
    domains = sorted(
        (
            {"name": d.get("name"), "elements": len(d.get("elements", []))}
            for d in payload.get("domains", [])
        ),
        key=lambda d: str(d["name"]),
    )
    return {
        "domain_count": payload.get("domain_count", len(domains)),
        "domains": _envelope(domains, max_items),
    }


# -- reading aids ---------------------------------------------------------------


def _warnings(
    design: dict[str, Any],
    files: dict[str, Any],
    confidence: dict[str, Any],
    stubs: int,
    clocks: dict[str, Any],
    resets: dict[str, Any],
) -> list[str]:
    out: list[str] = []
    if clocks["cdc_analysis"] == "degraded":
        out.append(
            f"clock analysis is {clocks['cdc_analysis']}: {clocks['alias_collapse_count']} "
            "alias collapse(s) merged distinct clocks, so unsynchronized_count is a LOWER "
            "BOUND; call clock_domains and read the RTL for domains marked collapsed"
        )
    if clocks["ambiguous_process_count"]:
        out.append(
            f"clock analysis skipped {clocks['ambiguous_process_count']} process(es) clocked "
            "by more than one domain, so unsynchronized_count is a LOWER BOUND; call "
            "clock_domains (`ambiguous_processes`) and read those processes in the RTL"
        )
    if clocks["unsynchronized_count"]:
        out.append(
            f"{clocks['unsynchronized_count']} of {clocks['cdc_suspect_count']} CDC "
            "suspect(s) have no recognized synchronizer, at "
            f"{clocks['unsynchronized_group_count']} distinct crossing(s); call "
            "clock_domains (listed first, each says `why`) and review them in the RTL"
        )
    if resets["collapsed_count"]:
        out.append(
            f"{resets['collapsed_count']} reset group(s) merged nets through a shared port; "
            "treat their grouping as approximate"
        )
    if files["with_parse_errors"]:
        out.append(
            f"{files['parse_errors']} parse error(s) in {files['with_parse_errors']} file(s): "
            "facts from those files may be incomplete (`hdl-kgraph status --errors`)"
        )
    if stubs:
        out.append(
            f"{stubs} unresolved reference stub(s) (vendor IP, missing files or macros); "
            "edges to them are not proven"
        )
    if confidence["inferred_edges"]:
        out.append(
            f"{confidence['inferred_ratio']:.1%} of edges are name-inferred (confidence < 1.0), "
            "not syntactically proven"
        )
    if not design["enriched"]:
        out.append(
            "syntactic tier only (built without --enrich): parameters and generate "
            "branches are not elaborated"
        )
    return out


def _next_steps(root: str | None, clocks: dict[str, Any], subsystems: dict[str, Any]) -> list[str]:
    steps = []
    if root is not None:
        steps.append(f"get_hierarchy(top={root!r}, depth=...) for a deeper tree")
    steps.append("find_module(name) / port_map(module) for a unit's interface")
    steps.append("who_instantiates(name) / impact_of_change(target) for usage and blast radius")
    if clocks["domain_count"]:
        steps.append("clock_domains() for per-domain detail and CDC suspects")
    if subsystems["subsystem_count"]:
        steps.append("subsystems() for every subsystem and how they relate")
    return steps
