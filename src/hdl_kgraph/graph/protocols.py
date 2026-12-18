"""Port-group protocol recognition (#170 — Mental Model W2, "Enrich: Protocols").

Deterministic, name-family recognition of the bus or handshake protocol a
design unit's ports speak, with an honest confidence. No LLM, no elaboration.

Families
--------
* ``axi`` / ``axi-lite`` — the five AXI channels (``aw``/``w``/``b``/``ar``/
  ``r``) sharing a prefix (``m_axi_awvalid``, ``s_axi_rdata`` …). At least two
  channels must carry a ``valid``/``ready`` pair. ``axi`` when any burst/ID
  marker (``awlen``, ``arburst``, ``wlast``, ``rid`` …) is present, else
  ``axi-lite``.
* ``apb`` — ``psel``/``penable`` plus ``paddr`` or ``pwrite``.
* ``ahb`` — ``htrans`` plus ``haddr``.
* ``valid-ready`` — a ``<x>valid``/``<x>ready`` pair (``vld``/``rdy`` too) with
  opposite directions, plus any ``<x>data``/``last``/``keep``/``strb``/``user``/
  ``id``/``dest`` flowing with ``valid``. Ports a bus family already claimed
  never form a valid-ready group, so an AXI port is one ``axi`` group, not five
  handshakes. AXI-Stream lands here (prefix ``s_axis_t``).

A bus family's key must end the port name and its prefix must be empty or end
in ``_`` — so ``prdata`` is APB, never an AXI ``rdata`` with prefix ``p``.
Names are compared case-insensitively after stripping the trailing direction
suffixes the reset classifier also strips (``_i``/``_o``/``_in``/``_out``;
:func:`hdl_kgraph.parser.base.strip_direction_suffix`) and a leading ``i_``/
``o_``. Grouping is by prefix *and* role, so a pass-through stage with
``valid_i``/``ready_o``/``valid_o``/``ready_i`` yields a sink and a source.

Roles come from directions: ``awvalid``/``arvalid``/``psel``/``htrans`` driven
out ⇒ ``master``, in ⇒ ``slave``; ``valid`` out ⇒ ``source``, in ⇒ ``sink``.
On an SV ``interface`` the role is ``interface`` and each confirming modport
gets its own role in ``attrs["modports"]``.

Confidence (the ``SPEAKS_PROTOCOL`` edge and ``attrs["confidence"]``)
---------------------------------------------------------------------
* ``0.4`` — partial: some required signals are missing, or the handshake
  directions are unknown / not opposite.
* ``0.6`` — the complete required-signal set (for valid-ready: the pair with
  opposite directions).
* ``0.8`` — complete *and* confirmed by a declared SV ``modport`` that lists
  every member with protocol-consistent directions.

Recognition runs in pass 1, per file (:func:`annotate_ir`, called by the SV
and VHDL parsers): a unit's own ports, signals and modports are all declared
in its file, so the PROTOCOL nodes travel inside the stored IR and the
incremental ``update`` re-derives them exactly when the file is re-parsed.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

import networkx as nx

from hdl_kgraph.ids import decl_node_id
from hdl_kgraph.parser.base import FileIR, strip_direction_suffix
from hdl_kgraph.schema import (
    CONFIDENCE_AMBIGUOUS,
    CONFIDENCE_HEURISTIC,
    CONFIDENCE_UNIQUE_MATCH,
    Edge,
    EdgeKind,
    Node,
    NodeKind,
)

#: Partial name-family match.
CONFIDENCE_PARTIAL = CONFIDENCE_HEURISTIC  # 0.4
#: Complete required-signal set.
CONFIDENCE_COMPLETE = CONFIDENCE_AMBIGUOUS  # 0.6
#: Complete and confirmed by a declared SV modport.
CONFIDENCE_MODPORT = CONFIDENCE_UNIQUE_MATCH  # 0.8

_UNIT_KINDS = frozenset({NodeKind.MODULE, NodeKind.INTERFACE, NodeKind.PROGRAM, NodeKind.ENTITY})

_AXI_CHANNEL_FIELDS: dict[str, tuple[str, ...]] = {
    "aw": (
        "valid",
        "ready",
        "addr",
        "id",
        "len",
        "size",
        "burst",
        "lock",
        "cache",
        "prot",
        "qos",
        "region",
        "user",
    ),
    "w": ("valid", "ready", "data", "strb", "last", "id", "user"),
    "b": ("valid", "ready", "resp", "id", "user"),
    "ar": (
        "valid",
        "ready",
        "addr",
        "id",
        "len",
        "size",
        "burst",
        "lock",
        "cache",
        "prot",
        "qos",
        "region",
        "user",
    ),
    "r": ("valid", "ready", "data", "resp", "last", "id", "user"),
}
_AXI_REQUIRED = (
    "awvalid",
    "awready",
    "awaddr",
    "wvalid",
    "wready",
    "wdata",
    "bvalid",
    "bready",
    "bresp",
    "arvalid",
    "arready",
    "araddr",
    "rvalid",
    "rready",
    "rdata",
)
#: Any of these makes a group full ``axi`` rather than ``axi-lite``.
_AXI_FULL_MARKERS = frozenset(
    {
        "awlen",
        "arlen",
        "awsize",
        "arsize",
        "awburst",
        "arburst",
        "wlast",
        "rlast",
        "awid",
        "arid",
        "bid",
        "rid",
    }
)


@dataclass(frozen=True)
class _BusSpec:
    family: str
    #: alias (as spelled in a port name) -> canonical key.
    keys: dict[str, str]
    required: tuple[str, ...]
    #: Keys whose direction decides the role: (key, direction meaning master).
    role_keys: tuple[tuple[str, str], ...]


def _axi_keys() -> dict[str, str]:
    keys: dict[str, str] = {}
    for channel, fields in _AXI_CHANNEL_FIELDS.items():
        for f in fields:
            keys[channel + f] = channel + f
            keys[f"{channel}_{f}"] = channel + f
    return keys


_APB_REQUIRED = ("psel", "penable", "pwrite", "paddr", "pwdata", "prdata", "pready")
_AHB_REQUIRED = ("haddr", "htrans", "hwrite", "hsize", "hready", "hrdata", "hwdata")

_BUS_SPECS: tuple[_BusSpec, ...] = (
    _BusSpec(
        family="axi",
        keys=_axi_keys(),
        required=_AXI_REQUIRED,
        role_keys=(
            ("awvalid", "out"),
            ("arvalid", "out"),
            ("wvalid", "out"),
            ("awready", "in"),
            ("arready", "in"),
        ),
    ),
    _BusSpec(
        family="apb",
        keys={
            k: k for k in (*_APB_REQUIRED, "pslverr", "pprot", "pstrb", "pselx", "pwakeup", "puser")
        },
        required=_APB_REQUIRED,
        role_keys=(("psel", "out"), ("penable", "out"), ("prdata", "in")),
    ),
    _BusSpec(
        family="ahb",
        keys={
            k: k
            for k in (
                *_AHB_REQUIRED,
                "hburst",
                "hprot",
                "hresp",
                "hreadyout",
                "hsel",
                "hmastlock",
                "hwstrb",
            )
        },
        required=_AHB_REQUIRED,
        role_keys=(("htrans", "out"), ("haddr", "out"), ("hrdata", "in")),
    ),
)

_VALID_WORDS = ("valid", "vld")
_READY_WORDS = ("ready", "rdy")
#: Payload signals that travel with ``valid`` in a valid-ready group.
_PAYLOAD_WORDS = ("data", "last", "keep", "strb", "user", "id", "dest")


@dataclass(frozen=True)
class _Sig:
    name: str  # original spelling
    base: str  # lowercase, direction suffix / i_ o_ prefix stripped
    direction: str | None  # "in" | "out" | None
    order: int
    span: tuple[int, int]


@dataclass
class PortGroup:
    """One recognised protocol port group of a unit (pass-1 result)."""

    family: str
    role: str
    prefix: str
    #: canonical key -> member signal, in declaration order.
    members: dict[str, _Sig]
    complete: bool
    missing: list[str] = field(default_factory=list)
    #: modport name -> role, for an interface whose modports confirm the group.
    modports: dict[str, str] = field(default_factory=dict)

    @property
    def confidence(self) -> float:
        if not self.complete:
            return CONFIDENCE_PARTIAL
        return CONFIDENCE_MODPORT if self.modports else CONFIDENCE_COMPLETE


def _norm_direction(direction: object) -> str | None:
    d = str(direction or "").lower()
    if d in ("input", "in"):
        return "in"
    if d in ("output", "out", "buffer"):
        return "out"
    return None


def _base(name: str) -> str:
    base = strip_direction_suffix(name).lower()
    if len(base) > 2 and base[:2] in ("i_", "o_"):
        base = base[2:]
    return base


def _match_key(base: str, keys: dict[str, str]) -> tuple[str, str] | None:
    """(prefix, canonical key) for the longest alias *base* ends with, if the
    prefix is empty or ends in ``_``."""
    best: tuple[str, str] | None = None
    best_len = 0
    for alias, key in keys.items():
        if len(alias) > best_len and base.endswith(alias):
            prefix = base[: -len(alias)]
            if not prefix or prefix.endswith("_"):
                best, best_len = (prefix, key), len(alias)
    return best


def _bus_role(spec: _BusSpec, dirs: dict[str, str | None]) -> str:
    for key, master_dir in spec.role_keys:
        d = dirs.get(key)
        if d is not None:
            return "master" if d == master_dir else "slave"
    return "unknown"


def _accept_bus(spec: _BusSpec, present: set[str]) -> bool:
    if spec.family == "axi":
        handshakes = sum(
            1 for ch in _AXI_CHANNEL_FIELDS if f"{ch}valid" in present and f"{ch}ready" in present
        )
        return handshakes >= 2
    if spec.family == "apb":
        return {"psel", "penable"} <= present and bool({"paddr", "pwrite"} & present)
    return {"htrans", "haddr"} <= present  # ahb


def _bus_groups(sigs: list[_Sig]) -> tuple[list[PortGroup], set[str]]:
    groups: list[PortGroup] = []
    claimed: set[str] = set()
    for spec in _BUS_SPECS:
        by_prefix: dict[str, dict[str, _Sig]] = defaultdict(dict)
        for s in sigs:
            if s.name in claimed:
                continue
            hit = _match_key(s.base, spec.keys)
            if hit is not None:
                by_prefix[hit[0]].setdefault(hit[1], s)
        for prefix in sorted(by_prefix):
            members = by_prefix[prefix]
            present = set(members)
            if not _accept_bus(spec, present):
                continue
            family = spec.family
            if family == "axi" and not (present & _AXI_FULL_MARKERS):
                family = "axi-lite"
            missing = [k for k in spec.required if k not in present]
            role = _bus_role(spec, {k: s.direction for k, s in members.items()})
            groups.append(
                PortGroup(
                    family=family,
                    role=role,
                    prefix=prefix,
                    members=dict(sorted(members.items(), key=lambda kv: kv[1].order)),
                    complete=not missing,
                    missing=missing,
                )
            )
            claimed.update(s.name for s in members.values())
    return groups, claimed


def _split_word(base: str, words: tuple[str, ...]) -> str | None:
    for w in words:
        if base.endswith(w):
            return base[: -len(w)]
    return None


def _valid_ready_groups(sigs: list[_Sig], claimed: set[str]) -> list[PortGroup]:
    free = [s for s in sigs if s.name not in claimed]
    valids: dict[str, list[_Sig]] = defaultdict(list)
    readies: dict[str, list[_Sig]] = defaultdict(list)
    by_base: dict[str, list[_Sig]] = defaultdict(list)
    for s in free:
        by_base[s.base].append(s)
        x = _split_word(s.base, _VALID_WORDS)
        if x is not None:
            valids[x].append(s)
            continue
        x = _split_word(s.base, _READY_WORDS)
        if x is not None:
            readies[x].append(s)
    groups: list[PortGroup] = []
    used: set[str] = set()
    for x in sorted(valids):
        for v in valids[x]:
            partner: _Sig | None = None
            for r in readies.get(x, ()):
                if r.name in used:
                    continue
                if v.direction is None or r.direction is None or v.direction != r.direction:
                    partner = r
                    break
            if partner is None:
                continue
            used.update((v.name, partner.name))
            known = v.direction is not None and partner.direction is not None
            role = {"out": "source", "in": "sink"}.get(v.direction or "", "unknown")
            members: dict[str, _Sig] = {"valid": v, "ready": partner}
            for word in _PAYLOAD_WORDS:
                for p in by_base.get(x + word, ()):
                    if p.name not in used and p.direction == v.direction:
                        members[word] = p
                        used.add(p.name)
                        break
            groups.append(
                PortGroup(
                    family="valid-ready",
                    role=role,
                    prefix=x,
                    members=dict(sorted(members.items(), key=lambda kv: kv[1].order)),
                    complete=known,
                    missing=[] if known else ["direction"],
                )
            )
    return groups


def recognise(ports: list[tuple[str, object]]) -> list[PortGroup]:
    """Recognise protocol groups over ``(name, direction)`` pairs.

    The pure core of the analysis (no graph); exposed for tests. Directions
    use the parser spellings (``input``/``output``/``in``/``out``/``inout``);
    anything else (or ``None``) is unknown.
    """
    sigs = [
        _Sig(name=n, base=_base(n), direction=_norm_direction(d), order=i, span=(0, 0))
        for i, (n, d) in enumerate(ports)
    ]
    return _recognise_sigs(sigs)


def _recognise_sigs(sigs: list[_Sig]) -> list[PortGroup]:
    groups, claimed = _bus_groups(sigs)
    groups.extend(_valid_ready_groups(sigs, claimed))
    return sorted(groups, key=lambda g: (g.family, g.prefix, g.role))


# -- interfaces / modports ------------------------------------------------------


def _confirm_with_modports(
    group: PortGroup, modports: list[tuple[str, dict[str, str | None]]]
) -> PortGroup:
    """Re-judge an interface group with each modport's directions.

    A modport confirms the group when it lists every member and its directions
    give a definite role (for valid-ready: ``valid`` and ``ready`` opposite).
    Completeness is then re-evaluated with those directions.
    """
    confirmed: dict[str, str] = {}
    for mp_name, dirs in modports:
        names = [s.name.lower() for s in group.members.values()]
        if not all(n in dirs for n in names):
            continue
        member_dirs = {k: dirs[s.name.lower()] for k, s in group.members.items()}
        if group.family == "valid-ready":
            v, r = member_dirs.get("valid"), member_dirs.get("ready")
            if v is None or r is None or v == r:
                continue
            confirmed[mp_name] = "source" if v == "out" else "sink"
        else:
            spec_family = "axi" if group.family.startswith("axi") else group.family
            spec = next(s for s in _BUS_SPECS if s.family == spec_family)
            role = _bus_role(spec, member_dirs)
            if role == "unknown":
                continue
            confirmed[mp_name] = role
    if not confirmed:
        return group
    complete = group.complete or (group.family == "valid-ready")
    missing = [] if group.family == "valid-ready" else group.missing
    return PortGroup(
        family=group.family,
        role=group.role,
        prefix=group.prefix,
        members=group.members,
        complete=complete and not missing,
        missing=missing,
        modports=dict(sorted(confirmed.items())),
    )


# -- pass-1 IR annotation --------------------------------------------------------


def _stem(group: PortGroup) -> str:
    return group.prefix.rstrip("_") or group.family


def _node_names(groups: list[PortGroup]) -> list[str]:
    """Display names, unique within the unit: the prefix (or family when
    unprefixed); every group sharing a stem gets its role appended, so a
    pass-through stage reads ``valid-ready_sink``/``valid-ready_source``."""
    counts: dict[str, int] = defaultdict(int)
    for g in groups:
        counts[_stem(g)] += 1
    names: list[str] = []
    taken: set[str] = set()
    for g in groups:
        stem = _stem(g)
        name = stem if counts[stem] == 1 else f"{stem}_{g.role}"
        candidate, n = name, 2
        while candidate in taken:
            candidate = f"{name}{n}"
            n += 1
        taken.add(candidate)
        names.append(candidate)
    return names


def annotate_ir(ir: FileIR) -> None:
    """Append PROTOCOL nodes and SPEAKS_PROTOCOL edges for every design unit in *ir*.

    Pass-1 and per-file: reads only the unit's own PORT (and, for an SV
    interface, SIGNAL and MODPORT) children via the IR's DECLARES edges.
    Deterministic: groups are emitted in (family, prefix, role) order with ids
    built by :func:`hdl_kgraph.ids.decl_node_id`.
    """
    by_id = {n.id: n for n in ir.nodes}
    children: dict[str, list[Node]] = defaultdict(list)
    for e in ir.local_edges:
        if e.kind is EdgeKind.DECLARES and e.dst in by_id:
            children[e.src].append(by_id[e.dst])
    new_nodes: list[Node] = []
    new_edges: list[Edge] = []
    for unit in list(ir.nodes):
        if unit.kind not in _UNIT_KINDS:
            continue
        kids = children.get(unit.id, [])
        is_if = unit.kind is NodeKind.INTERFACE
        member_kinds = {NodeKind.PORT, NodeKind.SIGNAL} if is_if else {NodeKind.PORT}
        decls = [n for n in kids if n.kind in member_kinds]
        if not decls:
            continue
        # Ports first (by index), then signals in declaration order.
        decls.sort(
            key=lambda n: (
                n.kind is not NodeKind.PORT,
                n.attrs.get("index", 0) if n.kind is NodeKind.PORT else 0,
                n.line_span,
            )
        )
        sigs = [
            _Sig(
                name=n.name,
                base=_base(n.name),
                direction=None if is_if else _norm_direction(n.attrs.get("direction")),
                order=i,
                span=n.line_span,
            )
            for i, n in enumerate(decls)
        ]
        groups = _recognise_sigs(sigs)
        if is_if:
            modports = [
                (
                    mp.name,
                    {
                        str(p.get("name", "")).lower(): _norm_direction(p.get("direction"))
                        for p in mp.attrs.get("ports") or []
                    },
                )
                for mp in kids
                if mp.kind is NodeKind.MODPORT
            ]
            groups = [_confirm_with_modports(g, modports) for g in groups]
            for g in groups:
                g.role = "interface"
        for g, name in zip(groups, _node_names(groups), strict=True):
            qualified = f"{unit.qualified_name or unit.name}.{name}"
            spans = [s.span for s in g.members.values()]
            evidence = "modport" if g.modports else "name"
            attrs: dict[str, Any] = {
                "family": g.family,
                "role": g.role,
                "prefix": g.prefix,
                "ports": [s.name for s in g.members.values()],
                "port_count": len(g.members),
                "complete": g.complete,
                "missing": g.missing,
                "confidence": g.confidence,
                "evidence": evidence,
            }
            if g.modports:
                attrs["modports"] = g.modports
            node = Node(
                id=decl_node_id(unit.file, NodeKind.PROTOCOL, qualified),
                kind=NodeKind.PROTOCOL,
                name=name,
                qualified_name=qualified,
                file=unit.file,
                line_span=(min(s[0] for s in spans), max(s[1] for s in spans)),
                language=unit.language,
                attrs=attrs,
            )
            new_nodes.append(node)
            new_edges.append(
                Edge(
                    src=unit.id,
                    dst=node.id,
                    kind=EdgeKind.SPEAKS_PROTOCOL,
                    confidence=g.confidence,
                    attrs={"evidence": evidence},
                )
            )
    ir.nodes.extend(new_nodes)
    ir.local_edges.extend(new_edges)


# -- whole-design report ----------------------------------------------------------


@dataclass
class Protocol:
    """One PROTOCOL node as the ``protocols`` report presents it."""

    unit: str
    unit_kind: str
    name: str
    family: str
    role: str
    prefix: str
    confidence: float
    evidence: str
    complete: bool
    ports: list[str]
    missing: list[str]
    modports: dict[str, str]
    file: str
    line: int


def protocols(g: nx.MultiDiGraph) -> list[Protocol]:
    """Every PROTOCOL node with the unit that speaks it, sorted by (unit, name).

    Reads only PROTOCOL nodes and their incoming SPEAKS_PROTOCOL edges, so the
    SQL fallback can hydrate exactly that subgraph and call this unchanged.
    """
    out: list[Protocol] = []
    for node_id, data in g.nodes(data=True):
        if data.get("kind") is not NodeKind.PROTOCOL:
            continue
        attrs = data["attrs"]
        unit_label, unit_kind = "", ""
        for src, _dst, edge in g.in_edges(node_id, data=True):
            if edge["kind"] is EdgeKind.SPEAKS_PROTOCOL:
                src_data = g.nodes[src]
                unit_label = src_data.get("qualified_name") or src_data.get("name") or src
                kind = src_data.get("kind")
                unit_kind = kind.value if isinstance(kind, NodeKind) else ""
                break
        out.append(
            Protocol(
                unit=unit_label,
                unit_kind=unit_kind,
                name=data["name"],
                family=attrs.get("family", ""),
                role=attrs.get("role", "unknown"),
                prefix=attrs.get("prefix", ""),
                confidence=float(attrs.get("confidence", CONFIDENCE_PARTIAL)),
                evidence=attrs.get("evidence", "name"),
                complete=bool(attrs.get("complete", False)),
                ports=list(attrs.get("ports") or []),
                missing=list(attrs.get("missing") or []),
                modports=dict(attrs.get("modports") or {}),
                file=data["file"],
                line=data["line_span"][0],
            )
        )
    return sorted(out, key=lambda p: (p.unit, p.name, p.file, p.line))
