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
from typing import Any

import networkx as nx

from hdl_kgraph.graph import clocks, power, protocols, subsystems, synchronizers, uvm


def jsonable(value: Any) -> Any:
    """Recursively convert enums/dataclasses/tuples to JSON-safe values."""
    if isinstance(value, enum.Enum):
        return value.value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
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
    """
    data = graph.nodes.get(clocks.base_id(clock_id))
    if not data:
        return {"qualified_name": None, "file": None, "line": None}
    span = data.get("line_span") or (None, None)
    if clocks.ctx_path(clock_id) is not None:
        # A net inside a module analysed per instance (#180): qualify it by
        # its instance path, or every copy would read as the same declaration.
        qualified: str | None = _node_label(graph, clock_id)
    else:
        qualified = data.get("qualified_name") or None
    return {
        "qualified_name": qualified,
        "file": data.get("file") or None,
        "line": span[0],
    }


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


def _node_label(graph: nx.MultiDiGraph, node_id: str) -> str:
    """Qualified name of *node_id*, falling back to its bare name then its id.

    A per-instance copy (#180) reads ``async_axi_fifo.u_fwd.wr_clk_i``.
    """
    if clocks.ctx_path(node_id) is not None:
        return clocks.qualified_label(
            node_id, lambda n: _node_label(graph, n), lambda n: _node_name(graph, n)
        )
    data = graph.nodes.get(node_id)
    if not data:
        return node_id
    return str(data.get("qualified_name") or data.get("name") or node_id)


def _node_name(graph: nx.MultiDiGraph, node_id: str) -> str:
    data = graph.nodes.get(node_id)
    return str(data.get("name") or node_id) if data else node_id


def clock_summary(graph: nx.MultiDiGraph) -> dict[str, Any]:
    """The ``clock_domains`` tool payload: domains plus CDC suspects.

    A module instantiated on several clocks is analysed per instance path
    (#180); ``instance_contexts`` lists those modules and paths, and a crossing
    found inside one names it (``driver_instance``/``reader_instance``).
    ``cdc_analysis`` is ``"degraded"`` when a domain is *still* ``collapsed``
    after that (#176): multi-instance clock aliasing merged distinct nets the
    expansion could not separate, so crossings through those domains are
    invisible and ``cdc_suspect_count`` is a lower bound, not a clean bill of
    health. ``"complete"`` means every collapse site was resolved.
    """
    view = clocks.clock_view(graph)
    domain_objs = clocks.clock_domains(graph, view)
    domains = [
        {
            "clock": d.clock_names[0] if d.clock_names else d.clock_id,
            "aliases": d.clock_names,
            **_domain_scope(graph, d.root_id or d.clock_id),
            "process_count": len(d.process_ids),
            "signal_count": len(d.signal_ids),
            "min_confidence": d.min_confidence,
            "collapsed": d.collapsed,
        }
        for d in domain_objs
    ]
    label = {
        node_id: _node_label(graph, node_id)
        for d in domain_objs
        for site in d.collapse_sites
        for node_id in (site.formal_id, *site.net_ids)
    }
    suspects = clocks.cdc_suspects(graph, view)
    active = [s for s in suspects if not s.declared_safe]
    suppressed = [s for s in suspects if s.declared_safe]
    return {
        # Read this before the counts below: on a degraded result the crossing
        # list is incomplete by construction, not empty because the design is
        # clean (#176). Collapses resolved per instance (#180) do not degrade.
        "cdc_analysis": "degraded" if any(d.collapsed for d in domain_objs) else "complete",
        "domains": domains,
        "cdc_suspect_count": len(active),
        # Of those, the crossings with no recognized synchronizer, or a unsafe
        # one (a bus synchronized bit by bit); listed first (#190).
        "unsynchronized_count": sum(
            1 for s in active if synchronizers.is_unsynchronized(s.synchronizer)
        ),
        "cdc_suspects": jsonable(active[:50]),
        # Crossings an SDC constraint declares safe — reported, not silently
        # dropped, so a suppressed crossing stays visible (M10).
        "cdc_suppressed_count": len(suppressed),
        "cdc_suppressed": jsonable(suppressed[:50]),
        "alias_collapses": shape_alias_collapses(domain_objs, label),
        # Modules analysed per instance path because they are instantiated on
        # more than one clock (#180); appended last for key-order stability.
        "instance_contexts": clocks.shape_instance_contexts(
            view, lambda n: _node_label(graph, n), lambda n: _node_name(graph, n)
        ),
        # Distinct (signal, driver, reader) sites behind the active suspects:
        # a crossing inside a module analysed per instance is listed once per
        # instance path, so this is the number of places to review (#180).
        "cdc_site_count": len({(s.signal_id, s.driver_id, s.reader_id) for s in active}),
    }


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
BUILDERS = {
    "clock_domains": clock_summary,
    "power_domains": power_summary,
    "protocols": protocol_summary,
    # #171: derived subsystems + their relations, persisted as a summary rather
    # than SUBSYSTEM nodes / RELATES_TO edges (no schema bump; see the module).
    "subsystems": subsystems.subsystem_summary,
    "uvm_topology": uvm_summary,
}


def build_summaries(graph: nx.MultiDiGraph) -> dict[str, dict[str, Any]]:
    """Compute every persisted whole-design summary from *graph*.

    The result is passed straight to ``json.dumps`` by the pipeline, so run it
    through :func:`jsonable` here — one place — rather than trusting every
    builder to return only JSON-native types.
    """
    return {name: jsonable(builder(graph)) for name, builder in BUILDERS.items()}
