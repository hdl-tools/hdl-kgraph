"""Power-domain analysis (M10 UPF power intent).

Reads ``POWER_DOMAIN`` nodes (from UPF ``create_power_domain``) and the
``CONSTRAINS`` edges that bind each domain to the design instances it contains,
surfacing every domain with its resolved elements and its isolation/retention/
level-shifter strategies — the power-intent analogue of the clock-domain
report. Everything is name-level and evidence-scored; UPF is never evaluated.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import networkx as nx

from hdl_kgraph.schema import EdgeKind, NodeKind


@dataclass
class PowerDomain:
    """One UPF power domain: its elements and power-management strategies."""

    name: str
    file: str
    line: int
    #: Resolved element instances (qualified names), sorted.
    elements: list[str] = field(default_factory=list)
    #: Element-query names the UPF declared but pass 2 could not resolve
    #: (``.`` — the design root — and instances absent from the parsed design).
    unresolved_elements: list[str] = field(default_factory=list)
    #: Isolation/retention/level-shifter strategy dicts, in declaration order.
    strategies: list[dict[str, Any]] = field(default_factory=list)
    supply: str | None = None
    min_confidence: float = 1.0

    @property
    def isolated(self) -> bool:
        """True when an isolation strategy applies to this domain."""
        return any(s.get("kind") == "isolation" for s in self.strategies)


#: The keys of a strategy as the UPF parser writes them. A node read from the
#: database has them sorted, so the report puts them in this order (#592).
STRATEGY_KEYS = (
    "kind",
    "name",
    "applies_to",
    "isolation_signal",
    "isolation_sense",
    "clamp_value",
    "retention_supply_set",
    "location",
)


def _in_order(strategy: dict[str, Any]) -> dict[str, Any]:
    keys = [key for key in STRATEGY_KEYS if key in strategy]
    return {key: strategy[key] for key in [*keys, *sorted(strategy.keys() - set(keys))]}


def power_domains(g: nx.MultiDiGraph) -> list[PowerDomain]:
    """Every UPF power domain with its resolved elements and strategies."""
    domains: list[PowerDomain] = []
    for node_id, data in g.nodes(data=True):
        if data["kind"] is not NodeKind.POWER_DOMAIN:
            continue
        attrs = data["attrs"]
        declared = list(attrs.get("elements") or [])
        resolved: dict[str, str] = {}  # instance -> its name; two objects may name one
        found: set[str] = set()  # the objects that pass 2 bound
        min_conf = 1.0
        for _src, dst, edge in g.out_edges(node_id, data=True):
            if edge["kind"] is not EdgeKind.CONSTRAINS:
                continue
            resolved[dst] = g.nodes[dst].get("qualified_name") or g.nodes[dst]["name"]
            found.add(str(edge["attrs"].get("pattern")))
            min_conf = min(min_conf, edge["confidence"])
        unresolved = [e for e in declared if e not in found]
        domains.append(
            PowerDomain(
                name=data["name"],
                file=data["file"],
                line=data["line_span"][0],
                elements=sorted(resolved.values()),
                unresolved_elements=unresolved,
                strategies=[_in_order(s) for s in attrs.get("strategies") or []],
                supply=attrs.get("supply"),
                min_confidence=min_conf if resolved else 1.0,
            )
        )
    return sorted(domains, key=lambda d: d.name)
