"""Graph builder: pass-2 linker (M1).

Consumes per-file IRs from the parser backends and produces the global
knowledge graph as a NetworkX ``MultiDiGraph`` (persisted via
:mod:`hdl_kgraph.storage.sqlite_store`).

Resolution and confidence (see :mod:`hdl_kgraph.schema`):

* a candidate in the same file resolves at 1.0; a unique cross-file match at
  0.8; multiple candidates get one 0.6 edge each — unless exactly one is in
  the referring file, or (both-branches mode) exactly one is outside a
  non-selected ``\\`ifdef`` arm, in which case it wins at full confidence
* a name with no definition gets a stub node (``attrs["unresolved"] = True``)
  shared by every referrer. The *edge* to a stub keeps confidence 1.0 — the
  reference itself is syntactically certain; the stub node carries the
  uncertainty.
* CONNECTS/PARAMETERIZES resolve against the target's PORT/PARAMETER children
  (positional bindings via declaration-order ``attrs["index"]``, those of a
  skipped `` `ifdef `` branch apart from the others:
  :func:`bind_positional`) at the instantiation confidence; bindings that
  match no declared child of a resolved target fall back to an edge to the
  target itself at <= 0.6 so the mismatch stays visible.

Graph conventions: nodes are keyed by :class:`~hdl_kgraph.schema.Node` id and
carry ``kind``/``name``/``qualified_name``/``file``/``line_span``/
``language``/``attrs`` as data; edges carry ``kind``/``confidence``/``attrs``.

M3 — VHDL and mixed-language linking:

* Same-language candidates are tried first under the existing rules. When a
  name finds none, a **case-insensitive cross-language fallback** runs (VHDL
  instantiation → SV MODULE; SV instantiation → VHDL ENTITY) capped at
  ``CONFIDENCE_UNIQUE_MATCH`` (0.8) — a name match across languages is never
  syntactic, even within one file. Vendor tools may bind cross-language names
  differently (case folding, library prefixes, extended/escaped
  identifiers); the ≤0.8 confidence is the honest contract.
* VHDL→VHDL resolution prefers candidates whose ``attrs["library"]`` matches
  the reference's library (``work`` resolves to the *referrer's* library).
* BINDS refs resolve **first**: each CONFIGURATION's component bindings are
  recorded, then a component-style instantiation inside a configured
  entity/architecture resolves through the matching binding (specific label
  beats ``all`` beats ``others``) with ``attrs["bound_by"]`` naming the
  configuration. Without a binding, default binding applies: a like-named
  entity, then the cross-language fallback. Direct-entity instantiation
  resolves normally; configuration instantiation resolves to the named
  CONFIGURATION's configured entity (``attrs["via_configuration"]``). A
  configuration specification in the architecture binds as well (#686):
  :mod:`hdl_kgraph.graph.vhdl_bindings` has the rules.
* CONNECTS/PARAMETERIZES port and generic names match case-insensitively
  when either side is VHDL.

* CONSTRAINS refs (SDC object names) reach no INSTANCE (#401) and no SIGNAL
  (#476) declared in a generate block by a name that leaves the block out
  (``_unscoped``): pass 1 records the blocks in the ``generate`` attr. A net
  or register is named with its blocks (:mod:`hdl_kgraph.graph.block_paths`).

M5 — dataflow, clocks, and verification refs:

* DRIVES/READS/CLOCKED_BY/RESETS/ASSERTS_ON/COVERS refs are **scoped**: the
  name resolves against the referring node's *enclosing design unit's*
  PORT/SIGNAL children (an ARCHITECTURE also searches its entity's ports),
  never by global name. A unique match in scope resolves at 1.0 (× the ref's
  own evidence confidence); multiple matches follow the global ambiguity
  contract (non-``conditional`` declaration wins, a PORT wins over a SIGNAL
  of its name, a genuine tie emits every candidate at 0.6). Pass 1 folds a
  non-ANSI port's redeclaration (``output q; reg q;``) into the PORT (#450),
  so the PORT/SIGNAL tie is left for a generate-block net named like a port
  and for parse results stored before that. Names matching a
  PARAMETER/ENUM_MEMBER (or any other non-signal child) are dropped —
  constants are not dataflow. Unmatched names become SIGNAL stub children
  of the unit at ≤ 0.6, so implicit nets and typos stay visible. ASSERTS_ON
  prefers a sibling PROPERTY/SEQUENCE (``assert property (p_handshake)``)
  before falling back to signals. A ref with no enclosing unit (e.g. a
  covergroup inside a class) is dropped.
* Resolved CONNECTS bindings additionally derive instance-level dataflow
  from the formal port's direction: ``INSTANCE --READS--> actual`` for
  inputs, ``--DRIVES-->`` for outputs/buffers, both (≤ 0.6) for inouts.
  Actual-expression identifiers are re-lexed from ``expr_text`` (a regex
  word lexer — the honest approximation); a multi-identifier actual caps at
  0.6. Edge attrs carry ``via_port``/``derived``/``expr_text``. The edge onto
  the base net of a constant or genvar select actual (``x[3]``, ``x[s]`` with
  ``s`` a generate-loop variable the parser listed in ``genvars``,
  ``x[i*W +: W]`` with ``W`` a constant) also carries ``select: "static"``
  (#224); the clock view runs it as a directed link.
"""

from __future__ import annotations

import os
import re
from collections import defaultdict
from collections.abc import Callable, Collection, Container, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from functools import partial
from itertools import pairwise, product, repeat
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, TypeVar

import networkx as nx

from hdl_kgraph.graph.bound_instances import place_bound
from hdl_kgraph.graph.clocks import (
    MAX_ELEMENT_STEPS,
    MAX_FLAT_LISTED,
    REGISTER_QUERY,
    apply_sdc_clock_evidence,
    drop_bit_select,
    names_several,
    register_any_case,
    register_cell,
    register_net,
    register_of_vector,
    register_pin_first,
    register_role,
    sdc_flat_name_matches,
    sdc_step_matches,
    split_sdc_path,
    unindexed_array_step,
    without_indexes,
)
from hdl_kgraph.graph.const_expr import (
    array_element_count,
    eval_const_int,
    eval_loop_range,
    parse_array_dims,
    split_array_dims,
    sv_type_width,
)
from hdl_kgraph.graph.header_copies import split_header_copies
from hdl_kgraph.graph.hier_names import HierNames, NamesElsewhere, link_names
from hdl_kgraph.graph.name_globs import (
    CellGlob,
    every_bit,
    every_dc_bit,
    register_glob,
    without_any_bit,
)
from hdl_kgraph.graph.provenance import (
    EdgeKey,
    ProvenancePlan,
    best_edges,
    best_producers,
    declaring_scope,
    node_unit,
    node_weakness,
    plan_provenance,
    superseded_refs,
)
from hdl_kgraph.graph.selects import (
    UNKNOWN,
    moved_parts,
    nets_in,
    read_net_expr,
    vhdl_net_text,
    vhdl_select,
)
from hdl_kgraph.graph.synchronizers import multi_bit
from hdl_kgraph.graph.uvm import derive_test_covers
from hdl_kgraph.graph.vhdl_bindings import Binding, Target, added, covered, governing
from hdl_kgraph.graph.vhdl_generics import component_generics, generic_values, handed_on
from hdl_kgraph.ids import (
    file_node_id,
    is_named,
    is_placeholder,
    package_net_id,
    parse_node_id,
    stub_node_id,
)
from hdl_kgraph.names import (
    EXTENDED_ID,
    external_path,
    hier_name,
    hier_steps,
    is_extended,
    is_hier_name,
    plain_name,
    plain_names,
    vhdl_identifiers,
    vhdl_name,
)
from hdl_kgraph.parser.base import SCOPED_KINDS, FileIR, UnresolvedRef, within_root
from hdl_kgraph.parser.positional import (
    Branches,
    bind_positional,
    covers_every_compile,
    declared_copies,
    is_skipped,
    read_branches,
    stored_branches,
)
from hdl_kgraph.parser.vhdl_alias import (
    alias_net,
    chained,
    index_range,
    unaliased,
    unaliased_facts,
)
from hdl_kgraph.schema import (
    CONFIDENCE_AMBIGUOUS,
    CONFIDENCE_RESOLVED,
    CONFIDENCE_UNIQUE_MATCH,
    Edge,
    EdgeKind,
    Language,
    Node,
    NodeKind,
)

if TYPE_CHECKING:
    from hdl_kgraph.graph.block_paths import BlockPaths

# Node kinds an INSTANTIATES target name may resolve to, per language family.
_SV_CONNECTABLE = (NodeKind.MODULE, NodeKind.INTERFACE, NodeKind.PROGRAM)
_SV_INSTANTIABLE = (*_SV_CONNECTABLE, NodeKind.PRIMITIVE)
_VHDL_INSTANTIABLE = (NodeKind.ENTITY,)

# (same-language kinds, cross-language fallback kinds) per edge kind, from
# the perspective of an SV/Verilog referrer; a VHDL referrer swaps the
# instantiable pair. Kinds with no cross-language meaning have an empty
# fallback.
_REF_TARGET_KINDS: dict[EdgeKind, tuple[tuple[NodeKind, ...], tuple[NodeKind, ...]]] = {
    EdgeKind.INSTANTIATES: (_SV_INSTANTIABLE, _VHDL_INSTANTIABLE),
    # An instance of a primitive has a PROCESS in place of these (#629).
    EdgeKind.CONNECTS: (_SV_CONNECTABLE, _VHDL_INSTANTIABLE),
    EdgeKind.PARAMETERIZES: (_SV_CONNECTABLE, _VHDL_INSTANTIABLE),
    EdgeKind.IMPORTS: ((NodeKind.PACKAGE,), ()),
    EdgeKind.EXTENDS: ((NodeKind.CLASS,), ()),
    EdgeKind.IMPLEMENTS: ((NodeKind.ENTITY,), ()),
    EdgeKind.USES_PACKAGE: ((NodeKind.VHDL_PACKAGE,), ()),
    EdgeKind.BINDS: ((NodeKind.ENTITY,), (NodeKind.MODULE,)),
    # DPI-C: an SV import/export name resolves to a FUNCTION/TASK; the
    # language filter in ``_resolve_target`` keeps a C definition (import) or
    # the SV subprogram (export) and discards same-named candidates of the
    # wrong side.
    EdgeKind.FOREIGN_BINDS: ((NodeKind.FUNCTION, NodeKind.TASK), ()),
}

_STUB_KIND: dict[EdgeKind, NodeKind] = {
    EdgeKind.INSTANTIATES: NodeKind.MODULE,
    EdgeKind.CONNECTS: NodeKind.MODULE,
    EdgeKind.PARAMETERIZES: NodeKind.MODULE,
    EdgeKind.IMPORTS: NodeKind.PACKAGE,
    EdgeKind.EXTENDS: NodeKind.CLASS,
    EdgeKind.IMPLEMENTS: NodeKind.ENTITY,
    EdgeKind.USES_PACKAGE: NodeKind.VHDL_PACKAGE,
    EdgeKind.BINDS: NodeKind.ENTITY,
    EdgeKind.FOREIGN_BINDS: NodeKind.FUNCTION,
}

_VHDL_DEFAULT_LIBRARY = "work"

#: Refs resolved against the enclosing unit's children, not by global name.
_SCOPED_REF_KINDS = frozenset(
    {
        EdgeKind.DRIVES,
        EdgeKind.READS,
        EdgeKind.CLOCKED_BY,
        EdgeKind.RESETS,
        EdgeKind.ASSERTS_ON,
        EdgeKind.COVERS,
    }
)

#: What a ref tells the link alone, and no edge: what a positional one binds to
#: (#579; the edges that derive from it have the branches, #639), and the
#: generate blocks that a called subroutine's names are looked up from (#476), and
#: the component configuration around a binding (#686).
_LINK_ONLY = frozenset(
    {"branches", "compile", "blocks", "call_blocks", "made_of", "net_bits", "outer"}
)

#: Unit kinds that own the port/signal namespace scoped refs resolve in.
_SCOPED_UNIT_KINDS = frozenset(
    {NodeKind.MODULE, NodeKind.INTERFACE, NodeKind.PROGRAM, NodeKind.ARCHITECTURE, NodeKind.ENTITY}
)

#: Edge kinds synthesized by pass-2 resolution (``link()`` / ``derive_test_covers``).
#: The incremental linker (issue #64) deletes and re-emits these by src-node
#: ownership; the rest come straight from a unit's IR (``local_edges``) and are
#: replaced wholesale when that unit is re-ingested.
_PASS2_EDGE_KINDS = frozenset(
    {
        EdgeKind.INSTANTIATES,
        EdgeKind.CONNECTS,
        EdgeKind.PARAMETERIZES,
        EdgeKind.IMPORTS,
        EdgeKind.EXTENDS,
        EdgeKind.IMPLEMENTS,
        EdgeKind.BINDS,
        EdgeKind.USES_PACKAGE,
        EdgeKind.DRIVES,
        EdgeKind.READS,
        EdgeKind.CLOCKED_BY,
        EdgeKind.RESETS,
        EdgeKind.ASSERTS_ON,
        EdgeKind.COVERS,
        EdgeKind.TEST_COVERS,
        EdgeKind.FOREIGN_BINDS,
        EdgeKind.CONSTRAINS,
        EdgeKind.REFERENCES_FILE,
        EdgeKind.GENERATED_FROM,
        EdgeKind.INVOKES,
        EdgeKind.REFERS_TO,
    }
)
#: Edge kinds that come directly from a unit's IR, not from resolution.
_PASS1_EDGE_KINDS = frozenset(
    {EdgeKind.DECLARES, EdgeKind.INCLUDES, EdgeKind.DEFINES_MACRO, EdgeKind.USES_MACRO}
)


@dataclass(frozen=True)
class RefRecord:
    """One pass-2 reference, persisted in the ``ref_index`` table so an
    incremental link can find which units reference a name without decoding
    their IRs. ``file`` is the unit (``ir.path``) whose re-parse regenerates
    this ref — the deletion key, mirroring ``file_irs``."""

    file: str
    src_id: str
    edge_kind: EdgeKind
    target_name: str
    scoped: bool


def ref_target_kinds(edge_kind: EdgeKind) -> frozenset[NodeKind]:
    """Every node kind a ref of *edge_kind* could resolve to, across both
    language perspectives (a superset — the safe basis for the reverse index)."""
    same, cross = _REF_TARGET_KINDS.get(edge_kind, ((), ()))
    return frozenset(same) | frozenset(cross)


#: Node kinds that global-name pass-2 resolution can target (a name whose
#: definition set among these changes can flip a clean ref's resolution).
DEFINITION_KINDS: frozenset[NodeKind] = frozenset(
    k for same, cross in _REF_TARGET_KINDS.values() for k in (*same, *cross)
)

_SIGNAL_KINDS = (NodeKind.PORT, NodeKind.SIGNAL)
_ASSERTABLE_KINDS = (NodeKind.PROPERTY, NodeKind.SEQUENCE)
_CONSTANT_KINDS = (NodeKind.PARAMETER, NodeKind.ENUM_MEMBER)

#: SDC ``get_*`` query kind → the design NodeKinds a CONSTRAINS ref may resolve
#: to (M10). ``pins`` and ``nets`` (#222) are best-effort: a hierarchical path
#: degrades to its leaf signal/port name (the CONSTRAINS edge keeps the full
#: ``pattern``; ``clocks.case_analysis_targets`` checks the instance path).
_CONSTRAINS_QUERY_KINDS: dict[str, tuple[NodeKind, ...]] = {
    "ports": (NodeKind.PORT,),
    "clocks": (NodeKind.CLOCK,),
    "cells": (NodeKind.INSTANCE,),
    "pins": (NodeKind.PORT, NodeKind.SIGNAL),
    "nets": (NodeKind.PORT, NodeKind.SIGNAL),
}
_CONSTRAINS_DEFAULT_KINDS = (NodeKind.PORT, NodeKind.SIGNAL, NodeKind.CLOCK, NodeKind.INSTANCE)


def _pin_leaf(pattern: str) -> str:
    """Leaf signal/port name of a hierarchical pin path (``u_counter/count[0]``
    → ``count``); a non-hierarchical name is its own leaf. A trailing bus
    bit select is dropped, a glob character class (``u/x[ab]``) kept (#298)."""
    return drop_bit_select(pattern.rsplit("/", 1)[-1])


def _port_name(pattern: str) -> str:
    """The port name of a ``get_ports`` pattern: a trailing bus bit select
    (``sw[*]``, ``led[3]``, ``bus[7:0]``, as a Vivado XDC names the bits of a
    bus port) is dropped (#281); a glob character class (``x[ab]``, matching
    ``xa`` / ``xb``) is kept (#298), and a pattern without either is
    returned unchanged."""
    return drop_bit_select(pattern)


def _is_glob(pattern: str) -> bool:
    """True if *pattern* carries an SDC/shell glob metacharacter."""
    return any(ch in pattern for ch in "*?[")


def _is_glob_name(name: str) -> bool:
    """:func:`_is_glob` for a name or path step that may hold an index
    (``u1[0]``), which is no glob class (#474)."""
    return _is_glob(without_indexes(name))


def _is_glob_step(name: str) -> bool:
    """:func:`_is_glob` for a step of an instance path, its index split off
    (:func:`_cell_steps`): the brackets of a VHDL extended identifier
    (``\\g[0]\\``, #436) are part of its name."""
    return any(ch in name for ch in ("*?" if is_extended(name) else "*?["))


def _every_copy(steps: Iterable[tuple[str, str]]) -> bool:
    """Whether an instance path (:func:`_cell_steps`) has a glob, a ``[*]``
    or a ``:*`` step, so an object names every instance it matches and not
    the one that must be told (#477)."""
    return any(_is_glob_step(name) or "*" in sel or "?" in sel for name, sel in steps)


def _leaf_glob(ref: UnresolvedRef, every: bool) -> dict[str, Any]:
    """The CONSTRAINS edge attr ``leaf_glob`` (#477) of the object *ref*,
    bound through an instance chain: its net, register or pin has a glob,
    and its instance path has none (*every*, :func:`_every_copy`)."""
    return {"leaf_glob": True} if not every and names_several(ref.target_name) else {}


#: A declared type that is more than one bit (#328): a packed or VHDL range,
#: or an integer type.
_VECTOR_TYPE_RE = re.compile(
    r"[\[(]|\b(?:int|integer|shortint|longint|byte|time|natural|positive)\b", re.IGNORECASE
)


#: The :func:`register_role` of the object of a ``set_case_analysis``.
CASE_ROLE = "case_analysis"


def _is_vector(attrs: Mapping[str, Any], role: str | None = None) -> bool:
    """Whether a SIGNAL / PORT with *attrs* is a vector or an array: what a
    Design Compiler bit (``a_q_reg_3_``, #328; ``a_q_3_``) may name. So is a net
    with unpacked dimensions, and one of a named type (``t a_q;``), whose width
    is not known (#589), but not for a ``set_case_analysis`` object (*role*
    :data:`CASE_ROLE`): a tie takes a select as one bit wide, so one bit of ``a_q``
    would tie all of ``if (a_q)``, and hide the crossings that it selects."""
    type_text = str(attrs.get("type_text") or "")
    if _VECTOR_TYPE_RE.search(type_text):
        return True
    return role != CASE_ROLE and (bool(attrs.get("unpacked_dims")) or multi_bit(type_text))


#: A net's name with Design Compiler's bits (``a_q_3_``, ``mem_1__2_``, #589).
_NET_BITS_RE = re.compile(r"(?<=[A-Za-z0-9$*?\]])((?:_\d+_)+)$")


def _net_bits(pattern: str) -> str | None:
    """The ``get_nets`` name *pattern* with its Design Compiler bits as selects
    (``u/mem_1__2_`` -> ``u/mem[1][2]``, #589; ``v_?_`` -> ``v[*]``, #705), or ``None``
    without any."""
    match = _NET_BITS_RE.search(pattern)
    if match is None:
        return every_dc_bit(pattern)
    selects = "".join(f"[{bit}]" for bit in re.findall(r"\d+", match[1]))
    return pattern[: match.start()] + selects


_SELECT_RE = re.compile(r"\[\s*(\d+|\*)\s*\]")


def _indexes_array(
    dims: object,
    selects: str,
    array_ranges: list[tuple[int, int] | None] | None = None,
) -> bool:
    """Whether the bit selects *selects* of a cell name (``[0]``, ``[1][*]``)
    index an element of an instance array with the dimensions *dims*
    (``[3:0]``, ``[4]``, the INSTANCE ``array`` attr, #328, #370): one select
    per dimension, each in range (``*``: any). Not an array: False. When
    *array_ranges* is given (resolved from parameters), each known dimension
    is checked against its range; an unknown dimension allows any index."""
    if not dims or not selects:
        return False
    dim_text = str(dims)
    found = _SELECT_RE.findall(selects)
    if "".join(f"[{s}]" for s in found) != selects.replace(" ", ""):
        return False
    ranges = array_ranges if array_ranges is not None else parse_array_dims(dim_text)
    if ranges is None:
        return False
    if len(found) != len(ranges):
        return False
    for select, rng in zip(found, ranges, strict=True):
        if select == "*" or rng is None:
            continue
        if not rng[0] <= int(select) <= rng[1]:
            return False
    return True


def _part_of_array(
    dims: object,
    selects: str,
    array_ranges: list[tuple[int, int] | None] | None = None,
) -> bool:
    """Whether the bit selects *selects* that index the instance array with
    dimensions *dims* (:func:`_indexes_array`) name only some of its
    elements: a select other than ``*`` on a dimension of more than one
    element, or of an unknown size (#370)."""
    found = _SELECT_RE.findall(selects)
    ranges = array_ranges if array_ranges is not None else parse_array_dims(dims)
    if ranges is None or len(ranges) != len(found):
        return any(s != "*" for s in found)
    return any(
        s != "*" and (rng is None or rng[1] - rng[0] + 1 > 1)
        for s, rng in zip(found, ranges, strict=True)
    )


#: The index of a generate loop's block in a cell path: one plain select.
_LOOP_SELECT_RE = re.compile(r"\[\s*(\d+|\*)\s*\]")
#: The same for a VHDL ``for ... generate`` (#352), which also takes the
#: VHDL path-name form ``gen_blk(0)`` (``'PATH_NAME``, simulators).
_VHDL_LOOP_SELECT_RE = re.compile(r"\[\s*(\d+|\*)\s*\]|\(\s*(\d+|\*)\s*\)")
#: A trailing VHDL-style loop index on a cell path step (``gen_blk(0)``,
#: ``gen_blk(*)``), split off as its selects like a ``[0]`` (#352).
_PAREN_SELECT_RE = re.compile(r"\(\s*(?:\d+|\*)\s*\)$")
#: An unnamed generate block's name in a cell path (LRM 27.6: ``genblk<n>``).
_UNNAMED_BLOCK_RE = re.compile(r"genblk\d+")


def _implicit_name(implicit: list[Any], at: int) -> str:
    """The IEEE 1800 §27.6 name (``genblk<n>``) the INSTANCE
    ``implicit_blocks`` attr *implicit* gives its generate scope *at*
    (#393), or ``""`` where the attr does not hold it: an IR from before
    #393, or a block pass 1 could not number (plain ``genblk``)."""
    name = str(implicit[at]) if at < len(implicit) and implicit[at] else ""
    return name if _UNNAMED_BLOCK_RE.fullmatch(name) else ""


#: Cap on the instance chains one ``get_cells`` path resolves to (#343);
#: past it, the rest are left out (the object waives less, never more).
#: It also caps the flattened readings of one name (#351).
MAX_CELL_PATHS = 256
#: Cap on the choices of `ifdef branches in which a name means one net (#476).
_MAX_WAYS = 16
#: A loop index or array element in a flattened netlist name (#351): Design
#: Compiler writes ``gen_blk[0].u_sync`` as ``gen_blk_0__u_sync`` and
#: ``u_arr[1]`` as ``u_arr_1_``. Other tools keep the brackets (#530):
#: ``gen_blk[0]_u_sync``, ``m_u_arr[1]``.
_FLAT_SELECT_RE = re.compile(r"_(\d+)_|\[\s*(\d+|\*)\s*\]")
#: A ``get_cells`` path step a flattening tool may have folded (#351): one
#: plain identifier (no generate dot or glob), with any indexes (#530).
_FLAT_TOKEN_RE = re.compile(
    rf"(?:[A-Za-z_]|{EXTENDED_ID})(?:[A-Za-z0-9_$]|{EXTENDED_ID}|\[\s*(?:\d+|\*)\s*\])*"
)
#: A ``get_cells`` path step with a glob that a flattening tool may have
#: folded (#373): identifier characters (or a whole VHDL extended
#: identifier, #436) plus shell-glob metacharacters.
_FLAT_GLOB_TOKEN_RE = re.compile(rf"(?:[A-Za-z0-9_$*?\[\]\-!^]|{EXTENDED_ID})+")
#: What a folded net name (#417) is split between: a VHDL extended identifier
#: and a glob class (``[ab_]``) are one piece.
_FOLD_PIECE_RE = re.compile(rf"{EXTENDED_ID}|\[[^\]]*\]|.", re.DOTALL)
#: The index of an element inside a flattened name (``m_u1[0]_a_q``, #530); a
#: digit between two ``_`` (``u_[0]__q``) is a glob class, as in ``_INDEX_RE``.
_FOLD_INDEX_RE = re.compile(rf"(?P<name>{EXTENDED_ID})|(?<=[A-Za-z0-9$\]])\[(\d+|\*)\]")
_GLOB_PIECE_RE = re.compile(rf"(?P<name>{EXTENDED_ID}|(?<=[A-Za-z0-9$\]])\[(?:\d+|\*)\])|[*?\[]")
#: Sentinel index probed against unknown-bound loops/arrays to detect wildcards
#: such as ``*`` that match arbitrary indices (#373).
_GLOB_WILD_SENTINEL = 99999

#: Instance chains whose flattened segments a link keeps
#: (:meth:`_Linker._flat_segments`): a bound on memory, not on what matches.
MAX_FLAT_SEGMENTS = 100_000


def _folds(name: str) -> list[tuple[str, str]]:
    """The ways the net name *name* splits at a ``_`` into the flattened name
    of an instance and a net below it (#417): ``m_u_a_q`` -> ``("m",
    "u_a_q")``, ``("m_u", "a_q")``, ``("m_u_a", "q")``. An index (``u[1]_a_q``)
    is one of the instance, so the split is after it (#530). None for a name
    with more than :data:`MAX_CELL_PATHS` of them, or with a character no
    flattened name holds."""
    if not _FLAT_GLOB_TOKEN_RE.fullmatch(name):
        return []
    indexes = [m.end() for m in _FOLD_INDEX_RE.finditer(name) if m["name"] is None]
    at = [m.start() for m in _FOLD_PIECE_RE.finditer(name) if m[0] == "_"]
    at = [pos for pos in at if max([1, *indexes]) <= pos < len(name) - 1]
    return [(name[:pos], name[pos + 1 :]) for pos in at] if len(at) <= MAX_CELL_PATHS else []


def _has_glob(name: str) -> bool:
    """:func:`_is_glob` for a flattened name, which may join several VHDL
    extended identifiers, whose brackets are part of the name (#436), and
    elements with their index (``m_u1[0]_u``, #530)."""
    return any(m["name"] is None for m in _GLOB_PIECE_RE.finditer(name))


class _FoldedNet(NamedTuple):
    """One reading of a net name with its instance path folded in (#417)."""

    #: The flattened name of the object's own path, where that is a glob.
    scope: str
    #: The instance path folded into the name.
    below: list[tuple[str, str]]
    #: The net's own name (or glob).
    leaf: str
    #: The whole instance path, as the ambiguity warning shows it.
    shown: str
    pairs: list[_NetPair]


def _flat_indexes(token: str) -> str:
    """The flattened glob *token* with its indexes as Design Compiler writes
    them, the spelling :meth:`_Linker._inst_flat_segments` gives the design's
    elements (#530): ``m_u*[0]`` -> ``m_u*_0_``."""
    if without_indexes(token) == token:
        return token
    return re.sub(r"(?<=[A-Za-z0-9$*?\]])\[(\d+)\](?=$|[_\[])", r"_\1_", token)


def _by_flat_name(names: Mapping[str, dict[_K, str]]) -> list[dict[_K, str]]:
    """*names* (:func:`_flat_spelling` ones) with the readings of every other
    name a ``#`` index of one matches: ``u_#__q`` is ``u_1__q`` too."""
    out = [dict(readings) for readings in names.values()]
    for name, readings in zip(names, out, strict=True):
        if "#" in name:
            rx = re.compile(re.escape(name).replace(r"\#", r"(?:\d+|\#)"))
            for other, more in names.items():
                if rx.fullmatch(other):
                    readings.update(more)
    return out


def _flat_spelling(steps: Iterable[tuple[str, str]]) -> str:
    """The flattened name of the instance path *steps* (#417): ``[("g",
    "[0]"), ("u", "")]`` -> ``g_0__u``, with ``#`` for a ``*`` index."""
    return "_".join(
        name + "".join(f"_{i.replace('*', '#')}_" for i in _SELECT_RE.findall(selects))
        for name, selects in steps
    )


def _glob_literal_suffix(token: str) -> str:
    """Literal tail of *token* after its rightmost glob metacharacter."""
    pos = max(token.rfind("*"), token.rfind("?"), token.rfind("]"), token.rfind("["))
    return token[pos + 1 :] if pos >= 0 else token


#: The element of an instance array or generate loop a ``get_cells`` path
#: names (#349): ``(key, label, ranges)``, *key* its indexes (``[0]``: the
#: loops outermost first, then the array dimensions; ``*`` for one not
#: named), *label* how it reads (``gen_blk[0].u_sync``, ``u_arr[1]``),
#: *ranges* the ``(low, high)`` index range of each index of the key when
#: they are all known (the loops' from the INSTANCE ``loop_ranges`` /
#: resolved ``loop_exprs``, an array's constant or resolved dimensions), else
#: empty. Recorded on the CONSTRAINS edge as its ``selects`` attr, one
#: ``[key, label, [[low, high], ...]]`` per instance of the chain (``None``
#: for an instance whose elements the path names all).
_Select = tuple[str, str, tuple[tuple[int, int], ...], tuple[tuple[int, ...], ...] | None]
_Selects = tuple["_Select | None", ...]
#: An instance chain a cell path names: ``(instance, via, selects)``.
_Chain = tuple[str, tuple[str, ...], _Selects]
#: A net an SDC object names under an instance chain: ``(net, *chain)``.
_NetPair = tuple[str, str, tuple[str, ...], _Selects]
#: Nets by their unit's name (:meth:`_Linker._by_unit`): ``(net, unit, VHDL)``.
_NetUnits = dict[str, list[tuple[str, str, bool]]]
_K = TypeVar("_K")
#: Whether an SDC object's leaf exists under some of the instance chains (#397).
_Binds = Callable[[list[_Chain]], bool]

#: ``(options, wild_steps, indexed, complete)`` of :meth:`_Linker._inst_flat_segments`.
_FlatSegments = tuple[
    list[tuple[str, list[tuple[str, str]], bool]], list[tuple[str, str]], bool, bool
]

#: ``(by_spelling, step_entries)`` of :meth:`_Linker._match_flat_glob`.
_FlatMatches = tuple[
    dict[str, set[tuple[str, tuple[str, ...], str]]],
    list[tuple[str, list[tuple[str, str]]]],
]


def _element_select(
    name: str,
    dims: object,
    selects: str,
    loops: list[str],
    blocks: list[str],
    bounds: list[tuple[int, int]] | None,
    array_ranges: list[tuple[int, int] | None] | None = None,
    valid: tuple[tuple[int, ...], ...] | None = None,
) -> _Select:
    """The :data:`_Select` of an instance *name* with array dimensions
    *dims* that a path names with *selects*, inside generate blocks named
    *blocks* with loop indexes *loops* (both innermost first) whose resolved
    ranges are *bounds* (outermost first; ``None`` when any loop bound is
    unknown) and whose resolved array dimensions are *array_ranges*. *valid*
    is the sorted tuple of active index tuples when nested ``if``/``case``-
    generate conditions filter iterations (#371)."""
    parts = split_array_dims(dims) or []
    rank = len(parts)
    found = _SELECT_RE.findall(selects) if selects else ["*"] * rank
    key = "".join(f"[{i}]" for i in [*reversed(loops), *found])
    label = ".".join([*reversed(blocks), name + "".join(f"[{i}]" for i in found)])
    ranges: tuple[tuple[int, int], ...] = ()
    resolved_arr = array_ranges if array_ranges is not None else (parse_array_dims(dims) or [])
    if (
        bounds is not None
        and len(resolved_arr) == rank
        and all(r is not None for r in resolved_arr)
    ):
        ranges = (
            *((int(lo), int(hi)) for lo, hi in bounds),
            *((int(r[0]), int(r[1])) for r in resolved_arr if r is not None),
        )
    return key, label, ranges, valid if ranges else None


def _element_attrs(sels: _Selects) -> dict[str, Any]:
    """The CONSTRAINS edge attrs of a chain whose path names only some
    elements of an instance (#343, #349, #371): ``element`` and ``selects``."""
    if not any(sels):
        return {}
    encoded: list[list[Any] | None] = []
    for s in sels:
        if not s:
            encoded.append(None)
        elif s[3] is not None:
            encoded.append([s[0], s[1], [list(r) for r in s[2]], [list(v) for v in s[3]]])
        else:
            encoded.append([s[0], s[1], [list(r) for r in s[2]]])
    return {"element": True, "selects": encoded}


def _shown_step(name: str, selects: str) -> str:
    """How a warning writes a :func:`_cell_steps` step: as an SDC object names
    it, so an SV name that holds a ``/`` with ``\\/`` (``m\\/u1``, #529)."""
    if "/" in name and not is_extended(name):
        name = name.removeprefix("\\").replace("/", "\\/")
    return name + selects


def _slash_name_selects(name: str, run: list[str], vhdl: bool) -> str | None:
    """The index after the name of the instance *name*, which holds a ``/``,
    in the ``/`` parts *run* of an SDC path (``""`` for none), or ``None`` when
    they do not spell it (#529, :meth:`GraphBuilder._slash_steps`)."""
    if not vhdl:
        name = name.removeprefix("\\")
        # Tcl may keep the backslash of ``m\/u1`` in braces.
        run = [run[0].removeprefix("\\"), *run[1:]]
        run = [*(part.removesuffix("\\") for part in run[:-1]), run[-1]]
    parts = name.split("/")
    if not all(map(sdc_step_matches, parts[:-1], run, repeat(False))):
        return None
    if sdc_step_matches(parts[-1], run[-1], False):
        return ""
    base = drop_bit_select(run[-1])
    if base != run[-1] and sdc_step_matches(parts[-1], base, False):
        return run[-1][len(base) :]
    return None


def _cell_steps(pattern: str, sep: str = "/") -> list[tuple[str, str]] | None:
    """The steps of a hierarchical ``get_cells`` path (#343), each ``(name,
    selects)``: ``u_a/u_arr[1]/gen_blk[0].u_sync`` -> ``[("u_a", ""),
    ("u_arr", "[1]"), ("gen_blk", "[0]"), ("u_sync", "")]``; a VHDL loop
    index ``gen_blk(0)`` is a step's selects too (#352); Quartus ``:``
    (``gen_blk:0:u_sync``, ``u_top:u_sync``, ``u_arr:1``) and a configured
    hierarchy separator *sep* (``set_hierarchy_separator`` or ``[sdc]
    hierarchy_separator``, #373) are split outside ``[...]`` and ``(...)``.
    ``None`` for a name that is neither a path nor an indexed name, or has
    an empty step."""
    seps = {"/", ".", ":"}
    if sep and sep != "/":
        seps.add(sep)
    parts: list[tuple[str, str]] = []  # (leading_delim, token)
    buf: list[str] = []
    delim = ""
    bracket = paren = 0
    for ch in pattern:
        if ch == "[":
            bracket += 1
            buf.append(ch)
        elif ch == "]":
            bracket = max(0, bracket - 1)
            buf.append(ch)
        elif ch == "(":
            paren += 1
            buf.append(ch)
        elif ch == ")":
            paren = max(0, paren - 1)
            buf.append(ch)
        elif bracket == 0 and paren == 0 and ch in seps:
            parts.append((delim, "".join(buf)))
            buf = []
            delim = ch
        else:
            buf.append(ch)
    parts.append((delim, "".join(buf)))

    steps: list[tuple[str, str]] = []
    for leading, token in parts:
        # Quartus loop/array index ``gen_blk:0:u_sync`` / ``gen_blk:*:u_sync``
        # / ``u_arr:1`` folds onto the preceding step (#373).
        if leading == ":" and steps and (token.isdigit() or token == "*"):
            prev_name, prev_sel = steps[-1]
            steps[-1] = (prev_name, f"{prev_sel}[{token}]")
            continue
        paren_m = _PAREN_SELECT_RE.search(token)
        name = token[: paren_m.start()] if paren_m is not None else drop_bit_select(token)
        if not name:
            return None
        steps.append((name, token[len(name) :]))
    if len(steps) < 2 and not steps[0][1]:
        return None
    return steps


#: Port directions → derived instance dataflow ("buffer" is a VHDL output).
_PORT_DIRECTION_FLOW: dict[str, tuple[EdgeKind, ...]] = {
    "input": (EdgeKind.READS,),
    "in": (EdgeKind.READS,),
    "output": (EdgeKind.DRIVES,),
    "out": (EdgeKind.DRIVES,),
    "buffer": (EdgeKind.DRIVES,),
    "inout": (EdgeKind.READS, EdgeKind.DRIVES),
}

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
#: The same, one with its package (``work.pk.v``; ``pk::v``, ``$unit::v``) as one (#573).
_WORK_IDENT_RE = re.compile(r"(?:\bwork\.[A-Za-z]\w*\.)?[A-Za-z_][\w$]*", re.IGNORECASE)
_SCOPED_IDENT_RE = re.compile(r"(?:(?:\$unit|[A-Za-z_][\w$]*)\s*::\s*)*[A-Za-z_][\w$]*")
#: Sized/based literals and char/bit-string literals, stripped before lexing
#: identifiers out of an actual expression (``2'b00`` is not a read of b00).
_LITERAL_RE = re.compile(r"'s?[bBoOdDhH][0-9a-fA-FxXzZ?_]+|'.'?|\"[^\"]*\"")
_EXPR_KEYWORDS = frozenset(
    {
        # SV operators/keywords plausible inside a connection expression
        "posedge",
        "negedge",
        "signed",
        "unsigned",
        "inside",
        "with",
        # VHDL expression keywords (actuals are lowercased VHDL text)
        "open",
        "others",
        "null",
        "true",
        "false",
        "when",
        "else",
        "and",
        "or",
        "not",
        "xor",
        "nand",
        "nor",
        "xnor",
        "abs",
        "mod",
        "rem",
        "sll",
        "srl",
        "sla",
        "sra",
        "rol",
        "ror",
        "downto",
        "to",
    }
)


_SELECT_HEAD_RE = re.compile(r"\s*((?:\$?[A-Za-z_][\w$]*::)?[A-Za-z_][A-Za-z0-9_$]*)\s*\[")


def _select_shape(expr_text: str) -> tuple[str, str] | None:
    """``(base, index text)`` when *expr_text* is ``base[...]...``: one bare
    identifier followed only by bracketed selects (#224), else ``None``."""
    head = _SELECT_HEAD_RE.match(expr_text)
    if head is None:
        return None
    rest = expr_text[head.end() - 1 :].rstrip()
    depth = 0
    for ch in rest:
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth < 0:
                return None
        elif depth == 0 and not ch.isspace():
            return None  # ``x[3] & y``, ``x[3].f``: not a plain select
    if depth != 0:
        return None
    return head.group(1), rest


_VHDL_SELECT_RE = re.compile(rf"({EXTENDED_ID}|[A-Za-z]\w*)\s*(?=[(.])")
_VHDL_FIELD_RE = re.compile(rf"\s*\.\s*({EXTENDED_ID}|[A-Za-z]\w*)")
#: ``(q(0))`` behind the name of a function: the port, and what is behind it.
_PIECE_RE = re.compile(rf"\(\s*({EXTENDED_ID}|[A-Za-z]\w*)\s*((?:[(.].*)?)\)", re.DOTALL)
#: A select with numbers for one place of a vector, or a range of it.
_PLACE_RE = re.compile(r"\[(\d+)(?::(\d+))?\]")
#: The direction of the vector that a VHDL type says it is.
_DIRECTION_RE = re.compile(r"\s(downto|to)\s", re.IGNORECASE)
#: What needs no parentheses beside a ``&``.
_VHDL_TERM_RE = re.compile(rf"(?:{EXTENDED_ID}|[A-Za-z]\w*)(?:\([^()]*\)|\.\w+)*|'.'|\"[^\"]*\"")
#: One index: no range, no list, no attribute, nothing nested.
#: A name in the index of a VHDL net, with its library and package, and an attribute of it.
_VHDL_WORD_RE = re.compile(
    r"(?<![\w.'\"\\])((?:[a-z]\w*\.){0,2}[a-z]\w*)(?:\s*'\s*([a-z]\w*))?(?![\w.(\\])", re.IGNORECASE
)
#: A calculation with numbers only.
_VHDL_SUM_RE = re.compile(r"[\d\s()+*-]+")
#: The range of a declared vector of VHDL, in numbers.
_VHDL_RANGE_RE = re.compile(r"\(\s*(\d+)\s+(downto|to)\s+(\d+)\s*\)\s*$", re.IGNORECASE)
_VHDL_ELEMENT_RE = re.compile(
    r"\(((?:(?!\b(?:downto|to|range)\b)[^(),'])+)\)", re.IGNORECASE | re.DOTALL
)


def _path_select(expr_text: str) -> tuple[str, str] | None:
    """:func:`_select_shape` of a part of a net named by its path (``p.q[3]``, #571)."""
    steps = hier_steps(expr_text)
    if len(steps) < 2 or not steps[-1].selects:
        return None
    return hier_name(steps), " ".join(step.selects for step in steps)


def _own_path(expr_text: str, paths: Collection[str]) -> str:
    """*expr_text* with the path that it is alone, but for a select, as pass 1 names
    it: one of *paths*, without ``$root`` and the name of the unit (#571)."""
    steps = hier_steps(expr_text.strip().removeprefix("$root."))
    for at in range(len(steps)):
        if hier_name(steps[at:]) in paths:
            return hier_name(steps[at:]) + steps[-1].selects
    return expr_text


def _vhdl_select(expr_text: str) -> tuple[str, str] | None:
    """``(base, select)`` when the VHDL *expr_text* is ``base(...)...``: one name
    followed only by parentheses (#574) and fields (#664), else ``None``. A call and
    a type conversion look the same."""
    head = _VHDL_SELECT_RE.match(expr_text)
    if head is None:
        return None
    rest, depth = _LITERAL_RE.sub("0", expr_text[head.end() :]).rstrip(), 0
    for ch in _outside_fields(rest):
        depth += (ch == "(") - (ch == ")")
        if depth < 0 or (depth == 0 and ch != ")" and not ch.isspace()):
            return None  # ``q(1) and y``: not a plain select
    return (head.group(1), rest) if depth == 0 else None


def _concat_facts(
    text: str, is_part: Callable[[str, str], bool], genvars: set[str]
) -> dict[str, Any] | None:
    """The ``expr_facts`` of a VHDL connection to nets side by side, ``b & a(1)`` or ``(b,
    a(1))`` (#789), each of them a part that *is_part* knows. Without an ``op``: how many
    bits the port takes is not known here."""
    joined = vhdl_net_text(text)
    expr = UNKNOWN if joined is None else read_net_expr(joined)
    if expr[0] != "cat" or moved_parts(expr) is None:
        return None
    parts: dict[str, set[str]] = {}
    for name, select in nets_in(expr):
        if not is_part(name, select):
            return None
        parts.setdefault(name, set()).add(select)
    if not parts:
        return None
    known = {
        name: sorted(held)
        for name, held in sorted(parts.items())
        if "" not in held and genvars.isdisjoint(w for t in held for w in _lex_identifiers(t, True))
    }
    facts: dict[str, Any] = {"data": sorted(parts), "index": [], "text": joined}
    return {**facts, "parts": {"r": known}} if known else facts


def _outside_fields(select: str) -> str:
    """The VHDL *select* without the names of fields: ``(1)`` of ``(1).f``."""
    return _VHDL_FIELD_RE.sub("", select)


#: The units whose object aliases pass 1 may have read with a range it did not know.
_WITH_ALIASES = (NodeKind.ENTITY, NodeKind.VHDL_PACKAGE, NodeKind.ARCHITECTURE)


def _lex_identifiers(expr_text: str, vhdl: bool = False) -> list[str]:
    """Identifier-shaped tokens of an actual expression, in order, deduped. A
    VHDL extended identifier is one token (#436)."""
    seen: set[str] = set()
    out: list[str] = []
    if vhdl and "\\" in expr_text:
        tokens = vhdl_identifiers(expr_text)
    elif vhdl:
        tokens = _WORK_IDENT_RE.findall(_LITERAL_RE.sub(" ", expr_text))
    else:
        tokens = _IDENT_RE.findall(_LITERAL_RE.sub(" ", expr_text))
        if "::" in expr_text:
            scoped = _SCOPED_IDENT_RE.findall(_LITERAL_RE.sub(" ", expr_text))
            tokens = ["".join(token.split()) for token in scoped]
    for token in tokens:
        if token.lower() in _EXPR_KEYWORDS or token in seen:
            continue
        seen.add(token)
        out.append(token)
    return out


def _with_branches(some: Iterable[Branches], others: Iterable[Branches]) -> set[Branches]:
    """The `` `ifdef `` branches of the compiles that read one of *some* and one of
    *others*; none that need a condition both ways."""
    out: set[Branches] = set()
    for one, other in product(set(some), set(others)):
        tests = {t.condition or t: t for t in one}
        for test in other:
            held = tests.setdefault(test.condition or test, test)
            if held.holds != test.holds:
                break
        else:
            out.add(tuple(tests.values()))
    return out


def _none_of(branches: Branches) -> list[Branches]:
    """The compiles that do not read *branches*: the first test of each that fails."""
    return [(*branches[:n], test._replace(holds=not test.holds)) for n, test in enumerate(branches)]


def _may_hold(branches: Branches) -> bool:
    """Whether some compile reads *branches*: none of its decided tests fails."""
    return all(test.condition or test.default == test.holds for test in branches)


def _add_node(g: nx.MultiDiGraph, node: Node, unit: str = "") -> None:
    """Add (or overwrite) *node*; *unit* is its producing unit (#446), kept
    as the ``unit`` data key only when set."""
    data: dict[str, Any] = {
        "kind": node.kind,
        "name": node.name,
        "qualified_name": node.qualified_name,
        "file": node.file,
        "line_span": node.line_span,
        "language": node.language,
        "attrs": node.attrs,
    }
    if unit:
        data["unit"] = unit
    if node.id in g:
        current = g.nodes[node.id]
        current.clear()
        current.update(data)
    else:
        g.add_node(node.id, **data)


def _add_edge(g: nx.MultiDiGraph, edge: Edge, unit: str = "") -> None:
    """Add *edge*; *unit* is its producing unit (#446), for a pass-1 edge."""
    if unit:
        g.add_edge(
            edge.src,
            edge.dst,
            kind=edge.kind,
            confidence=edge.confidence,
            attrs=edge.attrs,
            unit=unit,
        )
    else:
        g.add_edge(edge.src, edge.dst, kind=edge.kind, confidence=edge.confidence, attrs=edge.attrs)


def ensure_node(g: nx.MultiDiGraph, node: Node) -> None:
    """Add *node* if absent, preserving the existing one otherwise.

    The public entry point for post-link stages (M7 enrichment) that add
    nodes the parsers never emitted, keeping the "no attribute-less networkx
    node" invariant — every node added through here carries the full data set.
    """
    if node.id not in g:
        _add_node(g, node)


def add_or_upgrade_edge(g: nx.MultiDiGraph, edge: Edge, *, upgrade: bool = True) -> bool:
    """Add *edge*, or (when *upgrade*) upgrade a matching existing edge in place.

    "Matching" is same ``(src, dst, kind)``. An upgrade raises the stored
    edge's ``confidence`` to ``edge.confidence`` (never lowers it) and merges
    ``edge.attrs`` over the existing attrs — the mechanism M7 uses to promote
    a heuristic edge to elaboration confidence and stamp its provenance.
    Endpoints must already exist (enrichment calls :func:`ensure_node` first);
    returns ``True`` when an existing edge was upgraded, ``False`` when a new
    edge was added.
    """
    if upgrade and g.has_edge(edge.src, edge.dst):
        for _key, data in g[edge.src][edge.dst].items():
            if data.get("kind") is edge.kind:
                data["confidence"] = max(data.get("confidence", 0.0), edge.confidence)
                data["attrs"] = {**data.get("attrs", {}), **edge.attrs}
                return True
    _add_edge(g, edge)
    return False


def canonical_file_target(target: str, root: Path | None) -> str:
    """Map a file-ref target onto the build-root relpath keyspace (#164).

    Relative targets are already normalized by the parser. An *absolute*
    target inside the build root is relativized so it binds to the real
    FILE node (whose id is ``file:{relpath}``); an out-of-tree absolute (or
    when no root is known) is returned verbatim, so it still resolves to an
    ``unresolved:file:`` stub — the prior behavior.

    Absoluteness is judged with the platform-native ``os.path.isabs`` so a
    Windows drive path (``D:/proj/top.v``) — which ``posixpath`` does not
    treat as absolute — is canonicalized too, not just POSIX ``/...`` paths.
    """
    if root is None or not os.path.isabs(target):
        return target
    path = Path(target)
    if within_root(path, root):
        return path.resolve().relative_to(root.resolve()).as_posix()
    return target


def _definition_items(
    definitions: Any, kinds: set[NodeKind]
) -> Iterable[tuple[tuple[NodeKind, str], list[str]]]:
    """``((kind, name), ids)`` for every definition of *kinds* — the glob scan.

    The memory-bounded linker (#119) backs ``definitions`` with a lazy SQL index
    that cannot be iterated whole; it exposes ``items_for_kinds`` instead.
    """
    if isinstance(definitions, dict):
        return [(key, ids) for key, ids in definitions.items() if key[0] in kinds]
    return definitions.items_for_kinds(kinds)


def file_constants(nodes: Iterable[Node]) -> set[str]:
    """The names of the parameters and enum members among *nodes*, those of one file,
    that no design unit declares: they are of ``$unit`` (#587)."""
    nodes = [n for n in nodes if n.language is not Language.VHDL]
    enums = {n.name for n in nodes if n.kind is NodeKind.ENUM and n.qualified_name == n.name}
    return {
        n.name
        for n in nodes
        if (n.kind is NodeKind.PARAMETER and n.qualified_name == n.name)
        or (n.kind is NodeKind.ENUM_MEMBER and n.qualified_name[: -len(n.name) - 1] in enums)
    }


class _Linker:
    def __init__(
        self,
        file_irs: list[FileIR],
        root: Path | None = None,
        hierarchy_separator: str = "/",
    ) -> None:
        # The build root (the dir relpaths are taken against), so a script's
        # in-tree *absolute* file-ref can be canonicalized onto the relpath
        # keyspace before lookup (#164). None preserves the legacy behavior:
        # an absolute target stays verbatim and resolves to an out-of-tree stub.
        self.root: Path | None = root
        # Default SDC hierarchy separator from `[sdc] hierarchy_separator` (#373);
        # overridden per constraint by a file's `set_hierarchy_separator`.
        self.hierarchy_separator: str = hierarchy_separator or "/"
        self.graph = nx.MultiDiGraph()
        # (kind, name) -> definition node ids, across all files
        self.definitions: defaultdict[tuple[NodeKind, str], list[str]] = defaultdict(list)
        # (kind, lowercased name) -> ids, for the cross-language fallback only
        self.definitions_ci: defaultdict[tuple[NodeKind, str], list[str]] = defaultdict(list)
        # parent id -> child nodes, for PORT/PARAMETER lookup under a target
        self.children: defaultdict[str, list[Node]] = defaultdict(list)
        self.parent: dict[str, str] = {}  # child id -> declaring scope id
        self.node_file: dict[str, str] = {}
        self.node_obj: dict[str, Node] = {}
        # (library, entity, component) -> the bindings of that component in the
        # architectures of the entity, recorded from the BINDS refs (which run
        # first), and the memo of _bindings_of.
        self.bindings: defaultdict[tuple[str, str, str], list[Binding]] = defaultdict(list)
        self._bound: dict[str, list[tuple[Binding, Target] | None]] = {}
        #: As ``bindings``, those that only add maps to another one (#697).
        self._added_maps: defaultdict[tuple[str, str, str], list[Binding]] = defaultdict(list)
        # The same header spliced into several compilation units duplicates
        # its refs across IRs; emitted-edge identity keeps one of each.
        self._emitted: set[tuple[str, str, EdgeKind, float, tuple[tuple[str, str], ...]]] = set()
        # unit id -> name -> child nodes, built lazily for scoped resolution
        self._scope_indices: dict[str, dict[str, list[Node]]] = {}
        # Edge endpoints no parser emitted as nodes (materialized as stubs).
        self.warnings: list[str] = []
        # Instance names and generate labels, by name and lowercased name,
        # built on first use for reading flattened cell names (#351).
        self._step_names: tuple[frozenset[str], frozenset[str]] | None = None
        self._slash_names: dict[int, list[tuple[str, bool]]] | None = None
        # Memo of _block_labels (#424).
        self._labels: list[tuple[str, bool]] | None = None
        self._blocks: BlockPaths | None = None
        # Memo of _nets_called (#417).
        self._net_units: dict[tuple[tuple[NodeKind, ...], str], _NetUnits] = {}
        # The flattened cell names already warned about as ambiguous (#351).
        self._flat_warned: set[tuple[str, str]] = set()
        self._object_edges: list[bool] = []  # of the SDC object being resolved (#589)
        # (file, genblk<n> step) pairs already warned about as naming an
        # unnamed block whose §27.6 name the IR does not hold (#419).
        self._unnamed_warned: set[tuple[str, str]] = set()
        # Ambiguous flattened readings recorded per TIMING_CONSTRAINT (#372):
        # a list of instance paths, or ``{"paths": [...], "instance": false}``
        # for a net, pin or register object's readings (#396).
        self.flat_ambiguous: defaultdict[str, dict[str, Any]] = defaultdict(dict)
        # Unit parameter environments, built lazily for resolving parameter-bounded
        # loops and arrays (#370).
        self._param_envs: dict[tuple[str, bool], dict[str, int]] = {}
        # Memo of _inst_flat_segments: (instance, chain above it) -> segments.
        self._flat_segment_cache: dict[tuple[str, tuple[str, ...]], _FlatSegments] = {}
        # Memo of _match_flat_glob without binds: token -> matches.
        self._flat_glob_cache: dict[str, _FlatMatches] = {}
        # Memo of _instances_bound_to (#418).
        self._insts_by_unit: dict[str, list[tuple[str, str]]] | None = None
        self._param_visiting: set[str] = set()
        # id(positional CONNECTS / PARAMETERIZES ref) -> the refs of its list, in
        # order (#487), and the last list matched: (first ref, target, matches, the
        # branches of the skipped connections that are the same as one) (#639).
        self._positional: dict[int, list[UnresolvedRef]] = {}
        #: The connections by name of each instance that has a ``.*``, too (#720).
        self._named: dict[str, list[UnresolvedRef]] = {}
        self._last_match: (
            tuple[UnresolvedRef, str, dict[int, str | None], dict[int, list[Any]]] | None
        ) = None
        # Net -> the `ifdef branches in which the last names looked up mean it, any of
        # them, for names that mean different nets by the compile (_seen_from, #476).
        self._meant_in: dict[str, set[Branches]] = {}
        # One record per pass-2 ref, keyed by owning unit, for the ref_index.
        self.ref_records: list[RefRecord] = []
        #: Whether an object alias of VHDL is of interest to another file (#691).
        self._any_alias = any(
            "aliases" in n.attrs or "alias_ranges" in n.attrs for ir in file_irs for n in ir.nodes
        )
        #: VHDL instance -> the declaration of its component and the package that holds
        #: it, if one does; ``None`` where the build has no declaration (#696, #697).
        self._components: dict[str, tuple[dict[str, Any], str | None] | None] = {}
        #: VHDL unit -> ``(package, library, symbol)`` of its ``use`` clauses.
        self._used_packages: defaultdict[str, list[tuple[str, str | None, str]]] = defaultdict(list)
        #: SV scope -> ``(package, symbol)`` of its imports, ``*`` for all (#573).
        self._imports: defaultdict[str, list[tuple[str, str]]] = defaultdict(list)
        #: File -> name -> the nets declared in its ``$unit``.
        self._unit_nets: dict[str, dict[str, list[str]]] = {}
        #: The parameters and enum members of the ``$unit`` of each file (#587).
        self._unit_constants: dict[str, set[str]] = {}
        #: What resolves the references that name a net by its path (#571), once all
        #: others are; ``None`` in the link of a part of the design.
        self._waiting: list[Callable[[HierNames], None]] | None = None
        #: The packages that are not in the build -> the first ``pk::x`` that needs it.
        self._missing_packages: dict[str, str] = {}
        # The same header spliced into several compilation units (or a FILE node
        # emitted by both the parser and the preprocessor/filelist adapters): the
        # first occurrence wins, but one of selected code over one of a skipped
        # branch (#537).
        for ir, node in best_producers(file_irs).values():
            _add_node(self.graph, node, node_unit(node, ir.path))
            self.node_obj[node.id] = node
            self.node_file[node.id] = ir.path
            if node.attrs.get("shared"):
                continue
            self.definitions[(node.kind, node.name)].append(node.id)
            self.definitions_ci[(node.kind, vhdl_name(node.name))].append(node.id)
        for ir, edge in best_edges(file_irs).values():
            self._ensure_endpoint(edge.src, edge.kind, edge.dst, ir.path)
            self._ensure_endpoint(edge.dst, edge.kind, edge.src, ir.path)
            _add_edge(self.graph, edge, ir.path)
            if edge.kind is EdgeKind.DECLARES:
                self.children[edge.src].append(self.node_obj[edge.dst])
                self.parent[edge.dst] = edge.src

    def _ensure_endpoint(
        self, node_id: str, edge_kind: EdgeKind, other: str, source: str = ""
    ) -> None:
        """Materialize a stub for an edge endpoint no parser emitted as a node.

        ``MultiDiGraph.add_edge`` would otherwise auto-create the endpoint as
        an attribute-less node, and every ``data["kind"]`` consumer downstream
        would crash on it. The warning names the id so the emitting parser
        gap can be found and closed.
        """
        if node_id in self.node_obj:
            return
        parsed = parse_node_id(node_id)
        attrs: dict[str, Any] = {"unresolved": True, "dangling": True}
        if parsed is None:
            kind, name = NodeKind.SIGNAL, node_id
            attrs["kind_unknown"] = True
        else:
            kind, name = parsed
        stub = Node(id=node_id, kind=kind, name=name, qualified_name=node_id, attrs=attrs)
        _add_node(self.graph, stub)
        self.node_obj[node_id] = stub
        origin = f" in {source}" if source else ""
        self.warnings.append(
            f"dangling edge endpoint '{node_id}' ({edge_kind.value} edge with '{other}'"
            f"{origin}) materialized as unresolved stub"
        )

    def note_packages(self, file_irs: Iterable[FileIR]) -> None:
        """Record what a name that a unit of *file_irs* does not declare can mean
        (#573): the packages each scope uses, and the nets of ``$unit``."""
        for ir in file_irs:
            for ref in ir.unresolved_refs:
                if ref.edge_kind is EdgeKind.USES_PACKAGE:
                    self._used_packages[ref.src_id].append(
                        (
                            ref.target_name,
                            ref.attrs.get("library"),
                            str(ref.attrs.get("symbol") or ""),
                        )
                    )
                elif ref.edge_kind is EdgeKind.IMPORTS:
                    symbol = str(ref.attrs.get("symbol") or "*")
                    self._imports[ref.src_id].append((ref.target_name, symbol))
            for node in ir.nodes:
                if node.attrs.get("shared") == "unit":
                    nets = self._unit_nets.setdefault(ir.path, {})
                    nets.setdefault(node.name, []).append(node.id)
            if constants := file_constants(ir.nodes):
                self._unit_constants[ir.path] = constants

    def note_positional(self, file_irs: Iterable[FileIR]) -> None:
        """Record the positional lists of *file_irs*, whose refs resolve next:
        what a connection binds to depends on the others of its list (#487), and
        what a ``.*`` does on those by name (#720)."""
        for ir in file_irs:
            wild = {ref.src_id for ref in ir.unresolved_refs if ref.attrs.get("wildcard")}
            for inst in wild:
                self._named[inst] = []
            lists: dict[tuple[str, EdgeKind], list[UnresolvedRef]] = {}
            for ref in ir.unresolved_refs:
                if ref.attrs.get("position") is not None:
                    refs = lists.setdefault((ref.src_id, ref.edge_kind), [])
                    refs.append(ref)
                    self._positional[id(ref)] = refs
                elif ref.src_id in wild and ref.attrs.get("port_name") is not None:
                    self._named[ref.src_id].append(ref)

    def link(self, file_irs: list[FileIR]) -> None:
        self._waiting = []
        self.note_positional(file_irs)
        self.note_packages(file_irs)
        # BINDS first: configuration bindings must be on record before the
        # component instantiations they override resolve.
        deferred: list[UnresolvedRef] = []
        inner: list[UnresolvedRef] = []
        superseded = superseded_refs(file_irs)
        for ir in file_irs:
            for ref in ir.unresolved_refs:
                self.ref_records.append(
                    RefRecord(
                        file=ir.path,
                        src_id=ref.src_id,
                        edge_kind=ref.edge_kind,
                        target_name=ref.target_name,
                        scoped=ref.edge_kind in _SCOPED_REF_KINDS,
                    )
                )
                if id(ref) in superseded:
                    continue
                if ref.edge_kind is not EdgeKind.BINDS:
                    deferred.append(ref)
                    continue
                if ref.attrs.get("role") == "bind":
                    continue  # its instance is in its unit already (#578)
                self._resolve(ref)
                if ref.attrs.get("role") == "binding":
                    if "outer" in ref.attrs:
                        inner.append(ref)
                    else:
                        self._record_binding(ref)
        # Those inside the configuration of an instance (#686) are for the unit it
        # is bound to, which the others may decide.
        for ref in inner:
            self._record_binding(ref)
        if self._any_alias:
            self._unalias_processes()
        self._set_generics()
        self._drop_bus_directions()
        for ref in deferred:
            self._resolve(ref)
        for node in list(self.node_obj.values()):
            if calls := node.attrs.get("outer_calls"):
                self._wait(partial(HierNames.calls, unit=node.id, calls=calls))
        link_names(self, self._waiting)
        self.check_alias_ranges()
        for src, by_pat in self.flat_ambiguous.items():
            if src in self.graph:
                self.graph.nodes[src]["attrs"]["flat_ambiguous"] = dict(sorted(by_pat.items()))

    # -- language helpers ------------------------------------------------------

    def _src_language(self, ref: UnresolvedRef) -> Language:
        src = self.node_obj.get(ref.src_id)
        return src.language if src is not None else Language.UNKNOWN

    def _referrer_library(self, src_id: str) -> str:
        """The VHDL library the referring node's file compiles into."""
        relpath = self.node_file.get(src_id, "")
        file_node = self.node_obj.get(file_node_id(relpath))
        if file_node is not None:
            return str(file_node.attrs.get("library", _VHDL_DEFAULT_LIBRARY))
        return _VHDL_DEFAULT_LIBRARY

    def _filter_foreign(self, ref: UnresolvedRef, candidates: list[str]) -> list[str]:
        """Pick the right side of a DPI-C binding (M8).

        An ``import`` binds to a C/C++ function — drop same-named SV candidates
        (including the import prototype itself) and prefer a definition over a
        header prototype. An ``export`` binds to the SV subprogram it names, so
        keep only the SV/Verilog candidates.
        """
        if ref.attrs.get("dpi_export"):
            langs = (Language.SYSTEMVERILOG, Language.VERILOG)
            return [c for c in candidates if self.node_obj[c].language in langs]
        foreign = [c for c in candidates if self.node_obj[c].language in (Language.C, Language.CPP)]
        defs = [c for c in foreign if self.node_obj[c].attrs.get("is_definition")]
        return defs or foreign

    def _filter_library(self, candidates: list[str], library: str | None, src_id: str) -> list[str]:
        """Narrow ambiguous VHDL candidates to the named library, if that helps."""
        if library is None or len(candidates) <= 1:
            return candidates
        if library == _VHDL_DEFAULT_LIBRARY:
            library = self._referrer_library(src_id)
        filtered = [
            c for c in candidates if self.node_obj[c].attrs.get("library", library) == library
        ]
        return filtered or candidates

    # -- target resolution ---------------------------------------------------

    def _resolutions(
        self, ref: UnresolvedRef
    ) -> list[tuple[list[str], float, dict[str, Any], Binding | None]]:
        """:meth:`_resolve_target` of *ref*, once per unit that the instance it is of
        may be bound to, each with the binding, whose maps count (#686)."""
        src = self.node_obj.get(ref.src_id)
        if (
            src is not None
            and src.kind is NodeKind.INSTANCE
            and src.language is Language.VHDL
            and ref.edge_kind in (EdgeKind.INSTANTIATES, EdgeKind.CONNECTS, EdgeKind.PARAMETERIZES)
        ):
            return self._resolve_vhdl_instance(ref, src)
        return [(*self._resolve_target(ref), None)]

    def _resolve_target(self, ref: UnresolvedRef) -> tuple[list[str], float, dict[str, Any]]:
        """Return (target ids, confidence, extra edge attrs); stubs if unresolved."""
        src = self.node_obj.get(ref.src_id)
        src_lang = src.language if src is not None else Language.UNKNOWN
        same_kinds, cross_kinds = _REF_TARGET_KINDS[ref.edge_kind]
        if ref.attrs.get("aspect") == "configuration":  # ``use configuration`` (#686)
            same_kinds, cross_kinds = (NodeKind.CONFIGURATION,), ()
        if src_lang is Language.VHDL and cross_kinds:
            same_kinds, cross_kinds = _VHDL_INSTANTIABLE, _SV_INSTANTIABLE

        candidates: list[str] = []
        for kind in same_kinds:
            candidates.extend(self.definitions.get((kind, ref.target_name), ()))
        if ref.edge_kind is EdgeKind.EXTENDS and ref.attrs.get("package"):
            # Prefer a class declared inside the named package.
            prefix = f"{ref.attrs['package']}."
            scoped = [c for c in candidates if self.node_obj[c].qualified_name.startswith(prefix)]
            if scoped:
                candidates = scoped
        if ref.edge_kind in (EdgeKind.USES_PACKAGE, EdgeKind.BINDS, EdgeKind.IMPLEMENTS):
            candidates = self._filter_library(candidates, ref.attrs.get("library"), ref.src_id)
        if ref.edge_kind is EdgeKind.FOREIGN_BINDS:
            candidates = self._filter_foreign(ref, candidates)
        if candidates:
            return (*self._score(candidates, ref.src_id), {})
        cross = self._cross_language(cross_kinds, ref.target_name)
        if cross is not None:
            return (*cross, {})
        if NodeKind.CONFIGURATION in same_kinds:
            name = ref.target_name
            return [self._ensure_stub(NodeKind.CONFIGURATION, name, name)], CONFIDENCE_RESOLVED, {}
        return [self._stub(ref)], CONFIDENCE_RESOLVED, {}

    def _score(self, candidates: list[str], src_id: str) -> tuple[list[str], float]:
        """The M1 same-language confidence rules."""
        ref_file = self.node_file.get(src_id, "")
        if len(candidates) == 1:
            same_file = self.node_obj[candidates[0]].file == ref_file
            return candidates, CONFIDENCE_RESOLVED if same_file else CONFIDENCE_UNIQUE_MATCH
        local = [c for c in candidates if self.node_obj[c].file == ref_file]
        if len(local) == 1:
            return local, CONFIDENCE_RESOLVED
        # Both-branches mode can define the same unit in several arms of an
        # undefined `ifdef. The arm normal evaluation selects is not stamped
        # `conditional`; when it is the only such candidate it wins at full
        # confidence instead of dragging every reference down to 0.6.
        selected = [
            c for c in (local or candidates) if not self.node_obj[c].attrs.get("conditional")
        ]
        if len(selected) == 1:
            same_file = self.node_obj[selected[0]].file == ref_file
            return selected, CONFIDENCE_RESOLVED if same_file else CONFIDENCE_UNIQUE_MATCH
        return candidates, CONFIDENCE_AMBIGUOUS

    def _cross_language(
        self, kinds: tuple[NodeKind, ...], name: str
    ) -> tuple[list[str], float] | None:
        """Case-insensitive cross-language name match, capped at 0.8; a VHDL
        extended name matches only itself (#436)."""
        candidates: list[str] = []
        for kind in kinds:
            candidates.extend(self.definitions_ci.get((kind, vhdl_name(name)), ()))
        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates, CONFIDENCE_UNIQUE_MATCH
        return candidates, CONFIDENCE_AMBIGUOUS

    # -- VHDL instantiation styles ---------------------------------------------

    def _resolve_vhdl_instance(
        self, ref: UnresolvedRef, inst: Node
    ) -> list[tuple[list[str], float, dict[str, Any], Binding | None]]:
        style = inst.attrs.get("style", "component")
        library = inst.attrs.get("library")
        if style == "configuration":
            return [(*self._resolve_via_configuration(ref, library), None)]
        if style != "component":
            return [(*self._resolve_entity_name(ref.target_name, ref, library), {}, None)]
        out: list[tuple[list[str], float, dict[str, Any], Binding | None]] = []
        for found in self._bindings_of(inst):
            if found is None:
                # A component's default binding: a like-named entity, then the
                # cross-language fallback.
                out.append((*self._resolve_entity_name(ref.target_name, ref, library), {}, None))
                continue
            binding, target = found
            extra: dict[str, Any] = {"bound_by": binding.by}
            if target.missing is not None:
                kind = NodeKind.CONFIGURATION if target.missing != "open" else NodeKind.ENTITY
                stub = self._ensure_stub(kind, target.name, target.name)
                out.append(([stub], CONFIDENCE_RESOLVED, extra, None))
                continue
            if target.architecture is not None:
                extra["architecture"] = target.architecture
            if target.via is not None:
                extra["via_configuration"] = target.via
            ids, confidence = self._resolve_entity_name(target.name, ref, target.library)
            out.append((ids, confidence, extra, binding))
        if len({unit for ids, _c, _e, _m in out for unit in ids}) > 1:
            out = [(ids, min(c, CONFIDENCE_AMBIGUOUS), e, m) for ids, c, e, m in out]
        return out

    def _resolve_entity_name(
        self, name: str, ref: UnresolvedRef, library: str | None
    ) -> tuple[list[str], float]:
        candidates = list(self.definitions.get((NodeKind.ENTITY, name), ()))
        candidates = self._filter_library(candidates, library, ref.src_id)
        if candidates:
            return self._score(candidates, ref.src_id)
        cross = self._cross_language(_SV_INSTANTIABLE, name)
        if cross is not None:
            return cross
        return [self._ensure_stub(NodeKind.ENTITY, name, name)], CONFIDENCE_RESOLVED

    def _resolve_via_configuration(
        self, ref: UnresolvedRef, library: str | None
    ) -> tuple[list[str], float, dict[str, Any]]:
        """``u : configuration work.cfg`` resolves to cfg's configured entity."""
        configs = list(self.definitions.get((NodeKind.CONFIGURATION, ref.target_name), ()))
        configs = self._filter_library(configs, library, ref.src_id)
        if len(configs) == 1:
            cfg = self.node_obj[configs[0]]
            entity_name = cfg.attrs.get("of_entity")
            if entity_name:
                targets, confidence = self._resolve_entity_name(
                    str(entity_name), ref, cfg.attrs.get("library")
                )
                return targets, confidence, {"via_configuration": cfg.id}
            return configs, CONFIDENCE_RESOLVED, {}
        if configs:  # ambiguous configuration name: edges to each, 0.6
            return configs, CONFIDENCE_AMBIGUOUS, {}
        stub = self._ensure_stub(NodeKind.CONFIGURATION, ref.target_name, ref.target_name)
        return [stub], CONFIDENCE_RESOLVED, {}

    def _bindings_of(self, inst: Node) -> list[tuple[Binding, Target] | None]:
        """What binds the component instance *inst* (:func:`governing`): a binding
        and what it binds to, ``None`` for the default binding."""
        found = self._bound.get(inst.id)
        if found is None:
            arch = self.node_obj.get(self.parent.get(inst.id, ""))
            component = str(inst.attrs.get("target") or "")
            rows: list[Binding] = []
            more: list[Binding] = []
            if arch is not None and arch.kind is NodeKind.ARCHITECTURE:
                unit = self._library_unit(str(arch.attrs.get("of_entity") or ""), None, arch.id)
                rows, more = (
                    [
                        row
                        for row in held.get((*unit, component), ())
                        if row.block in (arch.name, None)
                    ]
                    for held in (self.bindings, self._added_maps)
                )
            default = self.definitions.get((NodeKind.ENTITY, component)) or self._cross_language(
                _SV_INSTANTIABLE, component
            )
            found = governing(inst, rows, bool(default)) if rows else [None]
            if more:
                library, name = self._library_unit(component, None, inst.id)
                found = added(found, more, inst, Target(name, library))
            self._bound[inst.id] = found
        return found

    def _library_unit(self, entity: str, library: str | None, src_id: str) -> tuple[str, str]:
        """``(library, entity)`` of the entity that the node *src_id* names so. A
        library that holds no such entity counts as the one that does, if there is
        one: the files of a library that no option maps are in ``work``."""
        if library is None or library == _VHDL_DEFAULT_LIBRARY:
            library = self._referrer_library(src_id)
        held = {
            str(self.node_obj[e].attrs.get("library", library))
            for e in self.definitions.get((NodeKind.ENTITY, entity), ())
        }
        return (library if library in held or len(held) != 1 else held.pop()), entity

    def _targets_of(self, attrs: Mapping[str, Any], name: str, src_id: str) -> tuple[Target, ...]:
        """What a binding of *src_id* with the attrs *attrs* binds to, by *name*."""
        aspect = attrs.get("aspect")
        library = attrs.get("library")
        if aspect == "open":
            return (Target(name, missing="open"),)
        if aspect is None:
            library, name = self._library_unit(name, library, src_id)
            return (Target(name, library, attrs.get("architecture")),)
        configs = list(self.definitions.get((NodeKind.CONFIGURATION, name), ()))
        out: list[Target] = []
        for config in self._filter_library(configs, library, src_id):
            held = self.node_obj[config].attrs
            if held.get("of_entity"):
                lib, entity = self._library_unit(str(held["of_entity"]), None, config)
                out.append(Target(entity, lib, held.get("of_architecture"), via=config))
        return tuple(out) or (Target(name, missing="configuration"),)

    def _units_bound(self, attrs: Mapping[str, Any], src_id: str) -> list[tuple[str, str]]:
        """``(library, entity)`` of the units whose architectures the binding *attrs*
        is for: that of its configuration, or of the instances it is inside the
        configuration of (its ``outer``)."""
        outer = attrs.get("outer")
        if outer is None:
            entity = str(attrs.get("of_entity") or "")
            return [self._library_unit(entity, attrs.get("of_library"), src_id)]
        found: dict[tuple[str, str], None] = {}
        if "target" in outer:
            targets = self._targets_of(outer, str(outer["target"]), src_id)
            return [(str(t.library), t.name) for t in targets if t.missing is None]
        units = self._units_bound(outer, src_id)
        row = self._binding(outer, (), src_id)
        for _key, ids in _definition_items(self.definitions, {NodeKind.INSTANCE}):
            for inst_id in ids:
                inst = self.node_obj[inst_id]
                arch = self.node_obj.get(self.parent.get(inst_id, ""))
                if (
                    inst.attrs.get("style", "component") != "component"
                    or inst.attrs.get("target") != outer["component"]
                    or arch is None
                    or arch.name != row.block
                    or row.rank(inst) is None
                    or covered(row, inst, len(inst.attrs.get("generate") or ())) is None
                ):
                    continue
                unit = self._library_unit(str(arch.attrs.get("of_entity") or ""), None, arch.id)
                if unit not in units:
                    continue
                for bound in self._bindings_of(inst):
                    if bound is None:
                        found[self._library_unit(str(outer["component"]), None, inst_id)] = None
                    elif bound[1].missing is None:
                        found[(str(bound[1].library), bound[1].name)] = None
        return list(found)

    def _binding(
        self, attrs: Mapping[str, Any], targets: tuple[Target, ...], src_id: str
    ) -> Binding:
        specification = self.node_obj[src_id].kind is NodeKind.ARCHITECTURE
        return Binding(
            by=src_id,
            instances=attrs["instances"],
            block=attrs.get("block"),
            scopes=tuple((label, index) for label, index in attrs.get("scopes") or ()),
            blocks=tuple(attrs.get("blocks") or ()) if specification else None,
            targets=targets,
            port_map=attrs.get("port_map"),
            generic_map=attrs.get("generic_map"),
        )

    def _record_binding(self, ref: UnresolvedRef) -> None:
        adds = ref.attrs.get("aspect") == "incremental"
        targets = () if adds else self._targets_of(ref.attrs, ref.target_name, ref.src_id)
        binding = self._binding(ref.attrs, targets, ref.src_id)
        for unit in self._units_bound(ref.attrs, ref.src_id):
            held = self._added_maps if adds else self.bindings
            held[(*unit, str(ref.attrs["component"]))].append(binding)
        self._bound.clear()

    def _stub(self, ref: UnresolvedRef) -> str:
        kind = _STUB_KIND[ref.edge_kind]
        qualified = ref.target_name
        if ref.edge_kind is EdgeKind.USES_PACKAGE:
            # Qualify by library so e.g. two libraries' like-named packages
            # never merge; ieee/std packages stay stubs by design.
            library = ref.attrs.get("library") or self._referrer_library(ref.src_id)
            qualified = f"{library}.{ref.target_name}"
        return self._ensure_stub(kind, qualified, ref.target_name)

    def _stub_child(self, parent_id: str, kind: NodeKind, name: str) -> str:
        parent_name = self.node_obj[parent_id].name
        stub_id = self._ensure_stub(kind, f"{parent_name}.{name}", name)
        if not self.graph.has_edge(parent_id, stub_id):
            _add_edge(self.graph, Edge(src=parent_id, dst=stub_id, kind=EdgeKind.DECLARES))
            self.children[parent_id].append(self.node_obj[stub_id])
        return stub_id

    def _ensure_stub(self, kind: NodeKind, qualified: str, name: str) -> str:
        stub_id = stub_node_id(kind, qualified)
        if stub_id not in self.graph:
            stub = Node(
                id=stub_id,
                kind=kind,
                name=name,
                qualified_name=qualified,
                attrs={"unresolved": True},
            )
            _add_node(self.graph, stub)
            self.node_obj[stub_id] = stub
        return stub_id

    # -- scoped (dataflow) resolution --------------------------------------------

    def _enclosing_unit_id(self, node_id: str) -> str | None:
        """Climb DECLARES parents to the design unit that scopes *node_id*."""
        seen: set[str] = set()
        current: str | None = node_id
        while current is not None and current not in seen:
            seen.add(current)
            node = self.node_obj.get(current)
            if node is not None and node.kind in _SCOPED_UNIT_KINDS:
                return current
            current = self.parent.get(current)
        return None

    def _scope_index_for(self, unit_id: str) -> dict[str, list[Node]]:
        """name -> declared children visible to scoped refs inside *unit_id*
        (an ARCHITECTURE sees its entity's ports/generics; ENUM members are
        flattened into the unit's namespace, as in both languages).

        The stub of an undeclared net is no declaration, though a graph stored
        before may hold it as a child: each reference to it is ambiguous (#496)."""
        index = self._scope_indices.get(unit_id)
        if index is not None:
            return index
        index = defaultdict(list)
        scopes = [unit_id]
        unit = self.node_obj[unit_id]
        if unit.kind is NodeKind.ARCHITECTURE:
            entity_name = unit.attrs.get("of_entity")
            if entity_name:
                candidates = self._filter_library(
                    list(self.definitions.get((NodeKind.ENTITY, str(entity_name)), ())),
                    unit.attrs.get("library"),
                    unit_id,
                )
                scopes.extend(candidates)
        for scope in scopes:
            for child in self.children.get(scope, []):
                if child.kind is NodeKind.SIGNAL and is_placeholder(child.attrs):
                    continue
                index[child.name].append(child)
                if child.kind is NodeKind.ENUM:
                    for member in self.children.get(child.id, []):
                        index[member.name].append(member)
        self._scope_indices[unit_id] = dict(index)
        return self._scope_indices[unit_id]

    def _seen_from(
        self, unit_id: str, signals: list[Node], src_id: str, blocks: list[int] | None, line: int
    ) -> tuple[list[Node], bool]:
        """Those of *signals*, of one name in *unit_id*, that the name can mean
        for the reference of *src_id* in *line* (#476), and whether that is not
        certain. *blocks* are the generate blocks it is looked up from, if not
        those of *src_id*.

        The innermost declaration hides the others, unless a compile has the
        reference without it: one of an `` `ifdef `` branch that *src_id* is not in,
        or one that only follows the reference. Then the next one out counts as well.
        One of a branch that no compile with *src_id* has does not count, nor do those
        further out where each compile has one. :attr:`_meant_in` gets the branches that
        go with each net, if they alone decide. Each scope's
        does where the blocks are not known: of a kind of node that does not say
        them, in a unit with a syntax error, and if no declaration is visible
        (a hierarchical name)."""
        if not any("blocks" in n.attrs for n in signals):
            return signals, False
        src = self.node_obj[src_id]
        known = not self.node_obj[unit_id].attrs.get("blocks_unsure")
        if blocks is not None:
            line = 0  # that of the call, not of what the subroutine says
        elif src.kind in SCOPED_KINDS:
            blocks = list(src.attrs.get("blocks") or ())
        else:
            known, blocks = False, []
        scopes: dict[tuple[int, ...], list[Node]] = defaultdict(list)
        for node in signals:
            scopes[tuple(node.attrs.get("blocks") or ())].append(node)
        visible = [s for s in scopes if list(s) == blocks[: len(s)]] if known else []
        # The conditions of the `ifdef branches around the reference; one that a
        # `define has decided is not written there, and says nothing.
        around = src.attrs.get("in_branches") if src.attrs.get("blocks") else None
        here = {t.condition: t.holds for t in read_branches(around)}
        here.pop("", None)

        def tests(node: Node) -> list[bool | None]:
            """Of each branch *node* depends on: whether it is there, if known."""
            held = read_branches(node.attrs.get("branch_only"))
            return [here[t.condition] == t.holds if t.condition in here else None for t in held]

        def certain(node: Node) -> bool:
            """Whether only the branches *node* depends on can take it away."""
            return not node.attrs.get("conditional") or bool(here or node.attrs.get("branch_only"))

        def follows(node: Node) -> bool:
            return bool(
                line and node.file == src.file and node.line_span and node.line_span[0] > line
            )

        if visible and here:
            there = {s: [n for n in scopes[s] if False not in tests(n)] for s in visible}
            if any(there.values()):
                scopes.update(there)
                visible = [s for s in visible if there[s]]
        found: list[list[Node]] = []
        # The compiles that have none of the declarations met so far, and those in
        # which the name means each of them; None: not only the branches decide.
        without: set[Branches] = {()}
        meant: dict[str, set[Branches]] | None = {}
        for scope in sorted(visible, key=len, reverse=True) or sorted(scopes):
            sure = [
                n
                for n in scopes[scope]
                if not n.attrs.get("conditional") or (visible and here and all(tests(n)))
            ]
            found.append(sure or scopes[scope])
            if not visible:
                continue
            left = without
            for node in scopes[scope]:
                held = read_branches(node.attrs.get("branch_only"))
                told = zip(held, tests(node), strict=True)
                open_ = tuple(test for test, holds in told if holds is None)
                if follows(node) or not certain(node) or len(left) > _MAX_WAYS:
                    meant = None
                    continue
                if meant is not None:
                    meant[node.id] = _with_branches(without, {open_})
                left = _with_branches(left, _none_of(open_))
            without = left
            if not without:
                break
        several = len(found) > 1
        if several and visible and meant is not None:
            for net, ways in meant.items():
                self._meant_in.setdefault(net, set()).update(ways)
        return [n for nodes in found for n in nodes], several

    def _scoped_signal_target(
        self, unit_id: str, name: str, ref: UnresolvedRef, blocks: list[int] | None = None
    ) -> tuple[list[str], float]:
        """(target ids, confidence) for *name* in *unit_id*'s namespace.

        ([], 0) means the name is a constant or some other non-signal
        declaration — not dataflow. An undeclared name gets a SIGNAL stub
        child (implicit nets / typos) at ≤ 0.6. A name declared more than once
        is that of the innermost generate block around *ref* that declares it
        (:meth:`_seen_from`; *blocks* where a called subroutine says it). Of
        several matches left, the same confidence contract holds as for global
        resolution: the declaration the
        preprocessor did not stamp ``conditional`` (the `ifdef arm normal
        evaluation selects) wins at 1.0, a PORT wins over SIGNALs of its name
        in the same scope (a non-ANSI redeclaration ``output y; wire
        y;`` stored before pass 1 merged them, #450) and a genuine tie emits
        every candidate at 0.6.
        """
        matches = self._scope_index_for(unit_id).get(name, [])
        signals = [n for n in matches if n.kind in _SIGNAL_KINDS]
        if signals:
            if len(signals) > 1:
                line = ref.line_span[0] if ref.line_span else 0
                signals, several = self._seen_from(unit_id, signals, ref.src_id, blocks, line)
                if several:
                    return [n.id for n in signals], CONFIDENCE_AMBIGUOUS
            selected = [n for n in signals if not n.attrs.get("conditional")] or signals
            if len(selected) == 1:
                return [selected[0].id], CONFIDENCE_RESOLVED
            ports = [n for n in selected if n.kind is NodeKind.PORT]
            if len(ports) == 1:
                return [ports[0].id], CONFIDENCE_RESOLVED
            return [n.id for n in selected], CONFIDENCE_AMBIGUOUS
        if matches:
            return [], 0.0
        if "::" in name:
            return self._package_net(unit_id, name)
        if name.startswith("work."):
            nets = self._used_nets(unit_id, name)
            return self._of_nets(nets) if nets else ([], 0.0)
        if nets := self._shared_nets(unit_id, name):
            return self._of_nets(nets)
        if self._is_shared_constant(unit_id, name):
            return [], 0.0
        called = (ref.attrs.get("expr_facts") or {}).get("called", ())
        if (ref.attrs.get("role") == "call" or name in called) and not self._misses_a_package(
            unit_id
        ):
            return [], 0.0  # a constant that a subroutine reads (#704)
        return [self._stub_child(unit_id, NodeKind.SIGNAL, name)], CONFIDENCE_AMBIGUOUS

    # -- nets of packages and of $unit (#573) ------------------------------------

    def _of_nets(self, nets: list[Node]) -> tuple[list[str], float]:
        """(ids, confidence) of the like-named *nets* of one scope of the design."""
        nets = [n for n in nets if not n.attrs.get("conditional")] or nets
        return [n.id for n in nets], (
            CONFIDENCE_RESOLVED if len(nets) == 1 else CONFIDENCE_AMBIGUOUS
        )

    def _package_net(self, unit_id: str, name: str) -> tuple[list[str], float]:
        """The net of *unit_id* that stands for ``pk::v`` or ``$unit::v``: a node with
        that name, as the facts of a process know a net by its name, that a
        ``REFERS_TO`` edge ties to the package's own. ([], 0) for what is no net."""
        package, _, item = name.partition("::")
        if package == "$unit":
            nets = self._file_nets(unit_id, item)
        else:
            nets = self._items_of(package, item, unit_id)
            if not any(
                self.definitions.get((kind, package)) for kind in (NodeKind.PACKAGE, NodeKind.CLASS)
            ):
                self._missing_packages.setdefault(package, name)
        nets = [n for n in nets if n.kind is NodeKind.SIGNAL]
        if not nets:
            return [], 0.0
        ids, confidence = self._of_nets(nets)
        net = package_net_id(unit_id, name)
        first = self.node_obj[ids[0]]
        self.add_named_net(
            unit_id,
            net,
            name,
            {k: first.attrs[k] for k in ("type_text", "unpacked_dims") if k in first.attrs}
            | {"refers_to": first.qualified_name},
        )
        for target in ids:
            if not self.graph.has_edge(net, target):
                self._emit_edge(net, target, EdgeKind.REFERS_TO, confidence, {})
        return [net], confidence

    def add_named_net(self, unit_id: str, net: str, name: str, attrs: dict[str, Any]) -> None:
        """The net *net* of *unit_id*, if it is not there yet, that stands for one that
        the unit names but does not declare (#571, #573)."""
        if net not in self.graph:
            node = Node(
                id=net,
                kind=NodeKind.SIGNAL,
                name=name,
                qualified_name=f"{self.node_obj[unit_id].qualified_name}.{name}",
                language=self.node_obj[unit_id].language,
                attrs=attrs,
            )
            _add_node(self.graph, node)
            self.node_obj[net] = node
        if not self.graph.has_edge(unit_id, net):
            _add_edge(self.graph, Edge(src=unit_id, dst=net, kind=EdgeKind.DECLARES))

    def _by_path(self, unit_id: str, name: str) -> bool:
        """Whether *name* in *unit_id* names a net by its path (``p.q``, #571)."""
        if self.node_obj[unit_id].language is Language.VHDL:
            return external_path(name) is not None
        return is_hier_name(name) and name not in self._scope_index_for(unit_id)

    def _wait(self, resolve: Callable[[HierNames], None]) -> None:
        """Have *resolve* called when the instances are linked."""
        if self._waiting is None:
            raise NamesElsewhere
        self._waiting.append(resolve)

    def _path_target(
        self, names: HierNames, unit_id: str, name: str, src_id: str
    ) -> tuple[list[str], float]:
        """:meth:`_scoped_signal_target` of the net of the path *name*. Its first step
        may be a variable of a package (``s.a``), which is one net."""
        if (path := external_path(name)) is not None:
            return names.external(unit_id, name, path, src_id)
        shared = self._shared_items(unit_id, hier_steps(name)[0].name)
        if not shared or names.starts(unit_id, name, src_id):
            return names.resolve(unit_id, name, src_id)
        nets = [item for item in shared if item.kind is NodeKind.SIGNAL]
        if not nets:
            return [], 0.0  # a member of a constant
        ids, confidence = self._of_nets(nets)
        return names.member(unit_id, name, ids, confidence)

    def _items_of(
        self, package: str, name: str, src_id: str, seen: frozenset[str] = frozenset()
    ) -> list[Node]:
        """What the SV *package* has under *name*: its own, else what it exports."""
        found = list(self.definitions.get((NodeKind.PACKAGE, package), ()))
        if len(found) > 1:
            found, _confidence = self._score(found, src_id)
        items = [n for pkg in found for n in self._scope_index_for(pkg).get(name, ())]
        if items or package in seen:
            return items
        return [
            item
            for pkg in found
            for other, symbol in self.node_obj[pkg].attrs.get("exports") or ()
            if symbol in ("*", name)
            for item in self._items_of(other, name, src_id, seen | {package})
        ]

    def _file_nets(self, unit_id: str, name: str) -> list[Node]:
        """The nets called *name* of the ``$unit`` that *unit_id* is compiled in."""
        nets = self._unit_nets.get(self.node_file.get(unit_id, ""), {})
        return [self.node_obj[net] for net in nets.get(name, ())]

    def _shared_nets(self, unit_id: str, name: str) -> list[Node]:
        """The nets that *name*, which *unit_id* does not declare, means
        (:meth:`_shared_items`); none if it means something else."""
        return [n for n in self._shared_items(unit_id, name) if n.kind is NodeKind.SIGNAL]

    def _shared_items(self, unit_id: str, name: str) -> list[Node]:
        """What *name*, which *unit_id* does not declare, means: an item of a package
        it uses, else a net of ``$unit``. The innermost scope that knows the name
        decides, an import of the name before one of all."""
        unit = self.node_obj[unit_id]
        if unit.language is Language.VHDL:
            return self._used_nets(unit_id, name)
        file_scope = file_node_id(self.node_file.get(unit_id, ""))
        for scope in self._import_scopes(unit_id):
            if scope == file_scope and (nets := self._file_nets(unit_id, name)):
                return nets
            held = self._imports.get(scope, ())
            for wanted in (name, "*"):
                items = {
                    item.id: item
                    for package, symbol in held
                    if symbol == wanted
                    for item in self._items_of(package, name, unit_id)
                }
                if items:
                    return list(items.values())
        return []

    def _is_shared_constant(self, unit_id: str, name: str) -> bool:
        """Whether *name*, which the SV unit *unit_id* does not declare, is a parameter
        or an enum member of a package it imports or of ``$unit`` (#587). Not when two
        packages have the name, or when one that may have it is not in the build.

        In a VHDL unit, a constant of it, of its entity or of a package it uses, or such a
        package itself (``pk.K``) if it declares no signal (#796)."""
        if self.node_obj[unit_id].language is Language.VHDL:
            seen = [*self._vhdl_scopes(unit_id), *self._packages_with(unit_id, name)]
            if any(name in (self.node_obj[s].attrs.get("constants") or {}) for s in seen):
                return True
            itself = {
                found
                for used in self._vhdl_scopes(unit_id)
                for package, library, _symbol in self._used_packages.get(used, ())
                if package == name
                for found in self._filter_library(
                    list(self.definitions.get((NodeKind.VHDL_PACKAGE, package), ())), library, used
                )
            }
            return bool(itself) and not any(
                child.kind is NodeKind.SIGNAL for p in itself for child in self.children.get(p, [])
            )
        file_scope = file_node_id(self.node_file.get(unit_id, ""))
        for scope in self._import_scopes(unit_id):
            if scope == file_scope and name in self._unit_constants.get(
                self.node_file.get(unit_id, ""), ()
            ):
                return True
            for wanted in (name, "*"):
                packages = {p for p, symbol in self._imports.get(scope, ()) if symbol == wanted}
                items = {
                    item.id: item
                    for package in packages
                    for item in self._items_of(package, name, unit_id)
                }
                if items:
                    return (
                        all(item.kind in _CONSTANT_KINDS for item in items.values())
                        and len({self._unit_of(item) for item in items}) == 1
                    )
                if any(not self.definitions.get((NodeKind.PACKAGE, p)) for p in packages):
                    return False
        return False

    def _is_scoped_constant(self, unit_id: str, name: str) -> bool:
        """Whether ``pk::K`` or ``$unit::K`` in *unit_id* is a constant of the build."""
        package, _, item = name.partition("::")
        if package == "$unit":
            return item in self._unit_constants.get(self.node_file.get(unit_id, ""), ())
        items = self._items_of(package, item, unit_id)
        return bool(items) and all(i.kind in _CONSTANT_KINDS for i in items)

    def _unit_of(self, node_id: str) -> str | None:
        """The design unit that declares *node_id*, an enum member in its enum."""
        above = self.parent.get(node_id)
        if above is not None and self.node_obj[above].kind is NodeKind.ENUM:
            above = self.parent.get(above)
        return above

    def _import_scopes(self, unit_id: str) -> list[str]:
        """Where the SV unit *unit_id* may import: itself, what is around it, its file."""
        file_scope = file_node_id(self.node_file.get(unit_id, ""))
        scopes = [unit_id]
        while (above := self.parent.get(scopes[-1])) is not None and above not in scopes:
            scopes.append(above)
        return [s for s in scopes if s != file_scope] + [file_scope]

    def _misses_a_package(self, unit_id: str) -> bool:
        """Whether *unit_id* imports a package that is not in the build."""
        return any(
            not self.definitions.get((NodeKind.PACKAGE, package))
            for scope in self._import_scopes(unit_id)
            for package, _symbol in self._imports.get(scope, ())
        )

    def _used_nets(self, unit_id: str, name: str) -> list[Node]:
        """The signals called *name* of the packages that the VHDL unit *unit_id*, or
        its entity, uses; the one that ``work.pk.v`` names."""
        if name.startswith("work."):
            _work, package, name = name.split(".")
            packages = self._filter_library(
                list(self.definitions.get((NodeKind.VHDL_PACKAGE, package), ())),
                _VHDL_DEFAULT_LIBRARY,
                unit_id,
            )
        else:
            packages = self._packages_with(unit_id, name)
        found = {
            child.id: child
            for package in packages
            for child in self.children.get(package, [])
            if child.kind is NodeKind.SIGNAL and child.name == name
        }
        return list(found.values())

    def warn_missing_packages(self) -> None:
        """Say which packages ``pk::x`` names that the build does not hold: a variable
        of one has no net (#573)."""
        for package, name in sorted(self._missing_packages.items()):
            self.warnings.append(
                f"package '{package}' (of `{name}`) is not in the build: a crossing "
                "through a variable of it is not listed"
            )

    def _resolve_scoped(self, ref: UnresolvedRef) -> None:
        unit_id = self._enclosing_unit_id(ref.src_id)
        if unit_id is None:
            return  # e.g. a covergroup in a class: no design-unit namespace
        if self._any_alias and (alias := self._alias_of(unit_id, ref.target_name)):
            net = alias_net(alias)
            part = vhdl_select(str(alias["text"])[len(net) :])
            if part and ref.edge_kind is EdgeKind.CLOCKED_BY:
                self._add_clock_part(ref.src_id, net, part)
            ref = replace(ref, target_name=net)
        if ref.edge_kind is EdgeKind.ASSERTS_ON:
            matches = self._scope_index_for(unit_id).get(ref.target_name, [])
            assertables = [n for n in matches if n.kind in _ASSERTABLE_KINDS]
            if assertables:
                self._emit(ref, assertables[0].id, CONFIDENCE_RESOLVED)
                return
        if ref.attrs.get("library_name"):
            if not self._declares_net(unit_id, ref.target_name):
                return
            ref = replace(ref, attrs={k: v for k, v in ref.attrs.items() if k != "library_name"})
        if self._by_path(unit_id, ref.target_name):

            def resolve(names: HierNames) -> None:
                nets, conf = self._path_target(names, unit_id, ref.target_name, ref.src_id)
                for net in nets:
                    self._emit(ref, net, conf)

            self._wait(resolve)
            return
        targets, confidence = self._scoped_signal_target(
            unit_id, ref.target_name, ref, ref.attrs.get("blocks")
        )
        for target in targets:
            self._emit(ref, target, confidence)

    def _alias_of(
        self, unit_id: str, name: str, seen: frozenset[str] = frozenset()
    ) -> dict[str, Any] | None:
        """The object alias *name* of the entity of *unit_id*, or of a package that either
        uses, which another file declares (#691): pass 1 has replaced those it sees."""
        declared = self._scope_index_for(unit_id)
        if name in declared or name in seen:
            return None
        for scope in (*self._vhdl_scopes(unit_id), *self._packages_with(unit_id, name)):
            package = self.node_obj[scope]
            found = (package.attrs.get("aliases") or {}).get(name)
            if found is None:
                continue
            net = alias_net(found)
            if any(n.name == net for n in self.children.get(scope, ())) and (
                package.kind is NodeKind.VHDL_PACKAGE
                and (net in declared or scope not in self._packages_with(unit_id, net))
            ):
                # The name alone means another net here, or none: as pass 1 writes it.
                before = f"work.{package.name}."
                return {**found, **{k: before + found[k] for k in ("text", "part_of")}}
            # It may be an alias of one that a third file declares.
            inner = self._alias_of(unit_id, net, seen | {name})
            return dict(found) if inner is None else chained(found, inner)
        return None

    def _unalias_processes(self) -> None:
        """Name the nets in the facts of each VHDL process that knows one by an alias of
        another file (#691). The IR keeps what the file says."""
        for (kind, _name), ids in self.definitions.items():
            for proc_id in ids if kind is NodeKind.PROCESS else ():
                proc = self.node_obj[proc_id]
                unit_id = self._enclosing_unit_id(proc_id)
                if proc.language is not Language.VHDL or unit_id is None:
                    continue
                attrs = unaliased_facts(proc.attrs, partial(self._alias_of, unit_id))
                if attrs != proc.attrs:
                    self.node_obj[proc_id] = replace(proc, attrs=attrs)
                    self.graph.nodes[proc_id]["attrs"] = attrs

    def _add_clock_part(self, proc_id: str, net: str, part: str) -> None:
        """Say in ``parts`` (#661) that the process waits for an edge of *part* of *net*,
        if it does not say which."""
        proc = self.node_obj[proc_id]
        parts = proc.attrs.get("parts") or {}
        clocks = {net: [part], **(parts.get("c") or {})}
        attrs = {**proc.attrs, "parts": {**parts, "c": dict(sorted(clocks.items()))}}
        self.node_obj[proc_id] = replace(proc, attrs=attrs)
        self.graph.nodes[proc_id]["attrs"] = attrs

    def _unaliased(self, ref: UnresolvedRef) -> UnresolvedRef:
        """The VHDL connection *ref* with each alias of another file (#691) in it replaced
        by what it names."""
        unit_id = self._enclosing_unit_id(ref.src_id)
        text = str(ref.attrs.get("expr_text") or "")
        if unit_id is None or self._src_language(ref) is not Language.VHDL:
            return ref
        genvars = ref.attrs.get("genvars") or ()
        out = unaliased(text, lambda n: None if n in genvars else self._alias_of(unit_id, n))
        if out == text:
            return ref
        attrs = {**ref.attrs, "expr_text": out}
        if made := attrs.get("made_of"):

            def net(name: str) -> str:
                alias = None if name in genvars else self._alias_of(unit_id, name)
                return name if alias is None else alias_net(alias)

            attrs["made_of"] = {
                "op": made["op"],
                "hidden": made["hidden"],
                **{key: sorted({net(name) for name in made[key]}) for key in ("data", "index")},
            }
        return replace(ref, attrs=attrs)

    def check_alias_ranges(self) -> None:
        """Warn of the elements of an alias that may be others: pass 1 takes the range of
        an alias for that of its object where another file declares that (#691)."""
        if not self._any_alias:
            return
        for (kind, _name), ids in self.definitions.items():
            for unit_id in ids if kind in _WITH_ALIASES else ():
                unit = self.node_obj[unit_id]
                for net, taken in unit.attrs.get("alias_ranges") or ():
                    if (alias := self._alias_of(unit_id, net)) is not None:
                        ranges = {" ".join(alias.get("range") or ())}
                    else:
                        nets = self._scope_index_for(unit_id).get(net) or [
                            child
                            for package in self._packages_with(unit_id, net)
                            for child in self.children.get(package, ())
                            if child.name == net and child.kind is NodeKind.SIGNAL
                        ]
                        ranges = {index_range(str(n.attrs.get("type_text"))) or "" for n in nets}
                    if ranges and ranges != {taken}:
                        self.warnings.append(
                            f"{unit.file}: an alias of `{net}` is `({taken})`, but the object "
                            f"has {' or '.join(sorted(ranges - {''})) or 'an unknown range'}: "
                            "its elements may be others"
                        )

    def _vhdl_scopes(self, unit_id: str) -> list[str]:
        """The VHDL unit *unit_id*, and the entity of an architecture."""
        unit = self.node_obj[unit_id]
        if unit.kind is not NodeKind.ARCHITECTURE:
            return [unit_id]
        entities = self.definitions.get((NodeKind.ENTITY, str(unit.attrs.get("of_entity"))), ())
        return [
            unit_id,
            *self._filter_library(list(entities), unit.attrs.get("library"), unit_id),
        ]

    def _packages_with(self, unit_id: str, name: str) -> list[str]:
        """The packages that make *name* visible in *unit_id*, if they declare it."""
        return [
            found
            for used in self._vhdl_scopes(unit_id)
            for package, library, symbol in self._used_packages.get(used, ())
            if symbol in ("all", name)
            for found in self._filter_library(
                list(self.definitions.get((NodeKind.VHDL_PACKAGE, package), ())), library, used
            )
        ]

    def _declares_net(self, unit_id: str, name: str) -> bool:
        """Whether the VHDL unit *unit_id* sees a declared net called *name*,
        which is a word of a standard library as well (#624): one of its own,
        of its entity, or of a package either uses."""
        matches = self._scope_index_for(unit_id).get(name)
        if matches:
            return any(n.kind in _SIGNAL_KINDS for n in matches)
        return bool(self._used_nets(unit_id, name))

    # -- cocotb (M8): resolve against the heuristically-chosen DUT module ---------

    def _modules_named(self, name: str) -> list[str]:
        """MODULE/ENTITY definitions matching *name* (exact, then case-insensitive)."""
        exact = list(self.definitions.get((NodeKind.MODULE, name), ())) + list(
            self.definitions.get((NodeKind.ENTITY, name), ())
        )
        if exact:
            return exact
        lowered = vhdl_name(name)
        return list(self.definitions_ci.get((NodeKind.MODULE, lowered), ())) + list(
            self.definitions_ci.get((NodeKind.ENTITY, lowered), ())
        )

    def _resolve_cocotb(self, ref: UnresolvedRef) -> None:
        """Resolve a cocotb ref against the DUT module (chosen by config top or
        filename heuristic in the parser). Unresolved DUT/signal names are
        skipped, not stubbed — the DUT is a name guess, so a miss should not
        invent module/signal nodes."""
        if ref.edge_kind is EdgeKind.TEST_COVERS:
            for module_id in self._modules_named(ref.target_name):
                if not self.node_obj[module_id].attrs.get("unresolved"):
                    self._emit(ref, module_id, ref.confidence)
            return
        # READS / DRIVES: resolve dut.<signal> against the DUT module's namespace,
        # collapsing the same ambiguities the scoped resolver does (a both-branches
        # arm wins over its alternatives; a PORT wins over a SIGNAL of its name —
        # not two edges).
        dut_name = str(ref.attrs.get("dut_module", ""))
        for module_id in self._modules_named(dut_name):
            if self.node_obj[module_id].attrs.get("unresolved"):
                continue
            matches = self._scope_index_for(module_id).get(ref.target_name, [])
            signals = [n for n in matches if n.kind in _SIGNAL_KINDS]
            if not signals:
                continue
            selected = [n for n in signals if not n.attrs.get("conditional")] or signals
            ports = [n for n in selected if n.kind is NodeKind.PORT]
            if len(ports) == 1:
                selected = ports
            for sig in selected:
                self._emit(ref, sig.id, ref.confidence)

    def _resolve_sln(self, ref: UnresolvedRef) -> None:
        """Resolve an SLN action invocation (M10), skip-don't-stub.

        INVOKES binds to a same-file ACTION; TEST_COVERS binds to a design
        MODULE/ENTITY/INSTANCE the invoked name matches (the coverage signal).
        Most invoked names are testbench sequences matching neither — kept only
        on the action's ``attrs["invokes"]`` — so they resolve to no edge.
        """
        name = ref.target_name
        if ref.edge_kind is EdgeKind.INVOKES:
            src_file = self.node_file.get(ref.src_id)
            for action_id in self.definitions.get((NodeKind.ACTION, name), ()):
                if action_id != ref.src_id and self.node_file.get(action_id) == src_file:
                    self._emit(ref, action_id, CONFIDENCE_RESOLVED)
            return
        # TEST_COVERS: a design module/entity (reuse _modules_named) or instance.
        # Cross-file name match, so score it by the normal contract (unique 0.8,
        # ambiguous 0.6) rather than forcing full confidence.
        targets = [
            t
            for t in self._modules_named(name)
            + list(self.definitions.get((NodeKind.INSTANCE, name), ()))
            if not self.node_obj[t].attrs.get("unresolved")
        ]
        if not targets:
            return
        scored, confidence = self._score(targets, ref.src_id)
        for target in scored:
            self._emit(ref, target, confidence)

    # -- SDC/XDC constraints (M10): resolve get_ports/pins/cells/clocks ----------

    def _glob_targets(self, kinds: tuple[NodeKind, ...], pattern: str) -> list[str]:
        """Definition ids of *kinds* whose name matches the SDC glob *pattern*,
        a VHDL one in any case (:func:`sdc_step_matches`, #423)."""
        out: list[str] = []
        for (_kind, name), ids in _definition_items(self.definitions, set(kinds)):
            exact = sdc_step_matches(name, pattern, False)
            if exact == sdc_step_matches(name, pattern, True):
                out.extend(ids if exact else ())
            else:  # one of the two: a VHDL name or any other
                out.extend(i for i in ids if self._is_vhdl(i) is not exact)
        return out

    def _is_vhdl(self, node_id: str) -> bool:
        """Whether *node_id* was extracted from VHDL, so an SDC path step
        naming it matches in any case (#423)."""
        node = self.node_obj.get(node_id)
        return node is not None and node.language is Language.VHDL

    def _defined(self, kinds: tuple[NodeKind, ...], name: str) -> list[str]:
        """Definition ids of *kinds* the exact SDC step or leaf *name* names:
        its exact match, and a VHDL one in any case (:func:`sdc_step_matches`,
        #423: the one pass 1 stores *name* as, :func:`vhdl_name`), and for one
        with an index the SV escaped name that holds it (``\\u1[0]``, #474).
        Kind by kind, exact matches first."""
        low = vhdl_name(name)
        escaped = f"\\{name}" if without_indexes(name) != name else ""
        out: list[str] = []
        for kind in kinds:
            exact = list(self.definitions.get((kind, name), ()))
            out.extend(exact)
            if escaped:
                out.extend(
                    t for t in self.definitions.get((kind, escaped), ()) if not self._is_vhdl(t)
                )
            if low != name:
                out.extend(
                    t
                    for t in self.definitions.get((kind, low), ())
                    if t not in exact and self._is_vhdl(t)
                )
        return out

    def _ref_sep(self, ref: UnresolvedRef) -> str:
        """Effective SDC hierarchy separator for *ref* (#373): the file's
        ``set_hierarchy_separator`` when set, else ``[sdc] hierarchy_separator``."""
        return str(ref.attrs.get("hierarchy_separator") or self.hierarchy_separator)

    def _resolve_register(self, ref: UnresolvedRef, query: str) -> bool:
        """Resolve a ``set_false_path`` object naming a synthesized register
        (``get_cells a_q_reg``, ``get_pins u0/a_q_reg/D``, ``get_cells
        a_q_reg_3_``, :func:`register_net`, #316, #328) to the net ``a_q``,
        unless the name is an instance's (an exact match wins): one called
        as the cell, or an instance array the cell's bit selects index
        (``w_reg[0]`` names an element of ``w_reg[3:0]``, not of a lone
        ``w_reg``, #328). Only an instance the name can reach from its scope
        counts (#415): one in a generate block is named with its scope
        (``g.a_q_reg``, #401), so beside it ``a_q_reg`` is the register, and
        under a path (``u/a_q_reg``) the instances the path names decide; a
        glob path (``u*/a_q_reg``) names the register of one unit and the
        instance of another (#418). A Design Compiler bit
        (``a_q_reg_3_``) names a vector only. A glob stem (``a_*_reg``)
        names every signal it matches; a cell glob also matches its
        instances, as before. The edge's ``query`` is
        :data:`REGISTER_QUERY`, so the analyses match the object at the
        flop's end of a crossing and read its instance path.
        True when the object is in that form and no instance has its name,
        whether or not the net exists (one that does not is left unresolved,
        and warned about as before)."""
        src = self.node_obj.get(ref.src_id)
        if src is None:
            return False
        # A net-tying set_case_analysis or a clock's object names a register
        # by its output pin only (#403, register_role).
        role = self._object_role(ref)
        if role is None:
            return False
        sep = self._ref_sep(ref)
        net = register_net(query, ref.target_name, role, sep=sep)
        if net is None:
            return self._resolve_register_glob(ref, query, role, sep)
        parts = split_sdc_path(ref.target_name, sep)
        above = parts[: -1 if query == "cells" else -2]
        cell = parts[len(above)]
        cell_path = ref.target_name
        if query == "pins":
            cell_path = cell_path[: -(len(parts[-1]) + 1)]
        namesakes = self._cells_called(cell)
        own = self._unscoped(namesakes)
        if own and not above:
            return False  # an instance (or an instance array's element) of that name
        leaf = net.rsplit("/", 1)[-1]
        match = register_cell(cell)
        assert match is not None  # register_net read it
        if query == "pins":
            pin = parts[-1]
            if not register_pin_first(pin) and self._names_real_pin(ref, cell_path, pin, sep):
                return False  # a net, port or pin really called ``d`` (#437)
        if self._ends_in_slash_name(cell_path):
            return False  # an instance ``\\m/s_reg`` (#529)
        candidates = self._unshadowed(self._register_signals(leaf, match, role), own)
        # A cell glob matches the instances it names too (#328).
        both = _is_glob(leaf) and query == "cells"
        glob_path = False
        if namesakes:
            steps = _cell_steps(cell_path, sep=sep) or [(cell_path, "")]
            glob_path = any(_is_glob_step(name) for name, _selects in steps[:-1])
            real = bool(self._path_chains(steps))
            if glob_path and self._holds_net(above, steps[:-1], candidates):
                both = both or real  # u1's register and u2's instance (#418)
            elif real or self._reads_flat_instance(ref, cell_path):
                return False
        if self._names_entity_instance(cell_path, cell, sep):
            return not both  # Quartus's name of an instance (#412, #478)
        by_path = self._resolve_register_path(ref, query, leaf, candidates, sep=sep)
        if by_path:
            return not both
        if not candidates and not own and not glob_path:
            folded = self._resolve_folded_register(ref, query, cell_path, cell, match, sep=sep)
            if folded is None:
                return False  # a flattened name of an instance (#415)
            if folded:
                return not both
        if namesakes and above and not self._held_by_name(above, candidates):
            # The path reaches no instance called as the cell and no such
            # register (``g/s_reg`` with no index on the loop ``g``): not
            # read by its leaf name, as before #415.
            return False
        if not candidates and register_any_case(match):
            return False  # ``N_REG`` names no VHDL register: read as before (#423)
        has_non_slash_path = bool(above) and (
            (sep != "/" and sep in ref.target_name) or ":" in ref.target_name
        )
        if has_non_slash_path or by_path is None:
            # A hierarchical path using a non-`/` separator failed to match any
            # instance chain, or a flattened one names no single register
            # (#397); never fall back to bare-leaf edges without `via`.
            return not both
        glob = _is_glob(leaf) or (query == "pins" and _is_glob(parts[-1]))  # ``[dD]``
        if len(candidates) == 1:
            confidence = CONFIDENCE_UNIQUE_MATCH if glob else CONFIDENCE_RESOLVED
        else:
            confidence = CONFIDENCE_AMBIGUOUS
        for target in candidates:
            self._emit(ref, target, confidence, extra={"query": REGISTER_QUERY})
        return not both

    def _resolve_register_glob(self, ref: UnresolvedRef, query: str, role: str, sep: str) -> bool:
        """Resolve a ``set_false_path``, clock or ``set_case_analysis`` object whose
        register cell is a glob that :func:`register_net` does not read (``ab_reg*``,
        ``u/a*``, ``v_reg_*_/Q``, #705) to the nets of which some flop may have a name
        that fits; the analyses read which bits do (:mod:`name_globs`). A clock is on
        the whole register, so its object names only one that fits as a whole.

        A glob also names what it named before, so this returns True only when
        nothing else is to be looked for: ``u_v_reg*`` that is the register ``v`` of
        ``u`` in a flattened netlist."""
        glob = register_glob(query, ref.target_name, role, sep)
        if glob is None:
            return False
        parts = split_sdc_path(ref.target_name, sep)
        pin = parts.pop() if query == "pins" else ""
        cell_path = ref.target_name[: -len(pin) - 1] if pin else ref.target_name
        cell, above = parts[-1], parts[:-1]
        if pin and not register_pin_first(pin) and self._names_real_pin(ref, cell_path, pin, sep):
            return False  # as a glob path does (#437)
        if self._ends_in_slash_name(cell_path):
            return False  # an instance ``\\m/s_reg`` (#529)
        candidates = self._unscoped(self._registers_fitting(glob))
        short = without_any_bit(cell)
        if not candidates:
            match = register_cell(short) if short else None
            if short is None or match is None:
                return False
            path = cell_path[: -len(cell)] + short
            return bool(self._resolve_folded_register(ref, query, path, short, match, sep=sep))
        if self._names_entity_instance(cell_path, cell, sep):
            return False  # Quartus's name of an instance (#412, #478)
        by_path = self._resolve_register_path(ref, query, cell, candidates, sep=sep)
        slash_path = not above or ((sep == "/" or sep not in cell_path) and ":" not in cell_path)
        if by_path is False and slash_path:
            single = len(candidates) == 1
            confidence = CONFIDENCE_UNIQUE_MATCH if single else CONFIDENCE_AMBIGUOUS
            for target in candidates:
                self._emit(ref, target, confidence, extra={"query": REGISTER_QUERY})
        return False

    def _registers_fitting(self, glob: CellGlob) -> list[str]:
        """The nets of whose register *glob* may fit a flop."""
        out: list[str] = []
        for (_kind, name), ids in _definition_items(self.definitions, set(_SIGNAL_KINDS)):
            # The name decides for most nets, so each is only asked for those that may fit.
            whole = {vhdl: glob.fits(f"{name}_reg", vhdl) for vhdl in (False, True)}
            bits = {vhdl: glob.may_fit_bits(name, vhdl) for vhdl in (False, True)}
            if any(whole.values()) or any(bits.values()):
                out.extend(
                    net
                    for net in ids
                    if whole[vhdl := self._is_vhdl(net)]
                    or (bits[vhdl] and _is_vector(self.node_obj[net].attrs))
                )
        return out

    def _cells_called(self, cell: str) -> list[str]:
        """The instances the register cell name *cell* (its last path step)
        is also the name of, in any scope: those called *cell*, and the
        instance arrays its bit selects index (#328), written ``[0]`` or, as
        Design Compiler and a flattening tool do, ``_0_`` (#475)."""
        out = self._defined((NodeKind.INSTANCE,), cell)
        base = drop_bit_select(cell)
        selects = cell[len(base) :]
        match = register_cell(cell)
        if match and match["dc"]:
            base = cell[: match.start("dc")]
            selects = "".join(f"[{bit}]" for bit in re.findall(r"\d+", match["dc"]))
        if selects:
            out.extend(
                i
                for i in self._defined((NodeKind.INSTANCE,), base)
                if _indexes_array(
                    self.node_obj[i].attrs.get("array"), selects, self._array_ranges_of(i)
                )
            )
        return out

    def _names_real_pin(self, ref: UnresolvedRef, cell_path: str, pin: str, sep: str) -> bool:
        """Whether the register pin path *cell_path* + *pin* of *ref* names a
        net or port called *pin* in a unit the instance path *cell_path*
        reaches (``*_reg/d``, ``u*/q_reg/d`` where an instance ``x_reg`` has
        a port ``d``), or a black-box cell, whose pins only the analyses know
        (#271): by its names, through generate scopes, indexes or Quartus
        ``:`` steps, or flattened. Such a path named that net before register
        pins were read in any case (#437), and keeps naming it alone. Records
        no ambiguity: the name is not resolved here."""
        signals = self._leaf_signals(_CONSTRAINS_QUERY_KINDS["pins"], pin)

        def holds(chains: list[_Chain]) -> bool:
            return bool(self._bind_register_chains(chains, signals)) or any(
                self._is_black_box(inst) for inst, _via, _selects in chains
            )

        if self._path_chains(_cell_steps(cell_path, sep=sep) or [(cell_path, "")], holds):
            return True
        if (sep != "/" and sep in ref.target_name) or ":" in ref.target_name:
            return False  # read by its steps only (:meth:`_resolve_sep_pin_path`)
        names = cell_path.split("/")
        boxes = [i for i in self._instances_named(names[-1]) if self._is_black_box(i)]
        if self._held_by_name(names, signals, boxes):
            return True
        if len(names) == 1:
            flat = self._flat_readings(cell_path)
            if _is_glob_name(cell_path) and _FLAT_GLOB_TOKEN_RE.fullmatch(cell_path):
                flat = [entry for _name, entry in self._flat_glob_token_matches(cell_path)[1]]
            return any(self._path_chains(reading, holds) for reading in flat)
        found = False

        def probe(chains: list[_Chain]) -> bool:
            nonlocal found
            found = found or holds(chains)
            return False  # no reading is taken here, so none is ambiguous

        self._flat_lookup(ref, cell_path, binds=probe)
        return found

    def _names_instance_too(self, cell_path: str, pin: str, sep: str) -> bool:
        """Whether the Quartus register path *cell_path* (#412) with the pin
        *pin* (``""`` for a ``get_cells`` cell) also names a real instance,
        which it keeps naming alone: one a glob matches (``{[uv]:s_reg}``
        where ``v`` holds an instance ``s_reg``, with that pin)."""
        chains = self._path_chains(_cell_steps(cell_path, sep=sep) or [(cell_path, "")])
        if not pin:
            return bool(chains)
        pins = self._leaf_signals(_CONSTRAINS_QUERY_KINDS["pins"], pin)
        return bool(self._bind_register_chains(chains, pins)) or any(
            self._is_black_box(inst) for inst, _via, _selects in chains
        )

    def _names_entity_instance(self, cell_path: str, cell: str, sep: str) -> bool:
        """Whether *cell_path*, whose last step is *cell*, is Quartus's
        ``entity:instance`` name of an instance (``leaf:s_reg`` for ``leaf
        s_reg (...)``, #412), at any depth (#478): it then names no register
        or net of an instance called ``leaf``. Below a path (``m:leaf:s_reg``)
        only an instance declared in a scope that path may name counts, in
        any reading of it; one with too many readings to try counts."""
        above_cell = cell_path[: -len(cell) - 1]
        if not above_cell or cell_path[len(above_cell)] != ":":
            return False
        *above, (entity, selects) = _cell_steps(above_cell, sep=sep) or [(above_cell, "")]
        if selects:
            return False  # an element of an instance
        called = self._cells_called(cell)
        for name in (cell, drop_bit_select(cell)):  # an instance array's index
            if _is_glob(name):
                called = sorted({*called, *self._instances_named(name)})
        called = [inst for inst in called if self._instantiates(inst, entity)]
        if not above or not called:
            return bool(called)
        readings = self._scope_readings(above, above_cell)
        return len(readings) >= MAX_CELL_PATHS or any(
            self._declared_under(inst, steps) for inst in called for steps in readings
        )

    def _has_entity_step(self, path: str, sep: str = "/") -> bool:
        """Whether some step of the instance path *path* is Quartus's
        ``entity:instance`` name of an instance (#513: ``leaf:p`` in
        ``leaf:p:q_reg`` for ``leaf p (...)``), as
        :meth:`_names_entity_instance` finds for the last one. Only a ``:``
        joins such a pair; an index after one (``u:1``) is no instance, and a
        bare ``*`` before it (``*:p``) stands for any instance (#477)."""
        at = -1
        for step in split_sdc_path(path, sep):
            left, at = path[: max(at, 0)], at + len(step) + 1
            if not left or path[len(left)] != ":" or step.isdigit() or step in ("", "*"):
                continue
            above = _cell_steps(left, sep=sep) or [(left, "")]
            if above[-1][0] != "*" and self._names_entity_instance(f"{left}:{step}", step, sep):
                return True
        return False

    def _reads_as_entity(self, ref: UnresolvedRef, query: str, sep: str) -> bool:
        """Whether the object *ref* has an ``entity:instance`` step in its
        instance path (:meth:`_has_entity_step`), and so another reading than
        that of its steps as instances: it then names nothing (#513). A glob
        register cell (``leaf:*_reg``) also names instances, so its own step
        is left to :meth:`_resolve_register`."""
        if ":" not in ref.target_name or query not in ("cells", "pins", "nets"):
            return False
        last = split_sdc_path(ref.target_name, sep)[-1]
        whole = query == "cells" and not (_is_glob(last) and register_cell(last))
        path = ref.target_name if whole else ref.target_name[: -len(last) - 1]
        return self._has_entity_step(path, sep)

    def _instantiates(self, inst: str, entity: str) -> bool:
        """Whether the SDC step *entity* matches the unit of INSTANCE *inst*."""
        return any(
            sdc_step_matches(unit, entity, self._is_vhdl(inst))
            for unit in self._bound_units(self.node_obj[inst])
        )

    def _scope_readings(
        self, steps: list[tuple[str, str]], path: str
    ) -> list[list[tuple[str, str]]]:
        """Every way the path *steps* above a Quartus ``entity:instance`` name
        in *path* may read (#478): each step as written, as the flattened
        names it is or matches (#351, #373), and left out where it is itself
        the entity of the instance after it (``mid:m``). At most
        :data:`MAX_CELL_PATHS`."""
        readings: list[list[tuple[str, str]]] = [[]]
        for (name, selects), (below, _s) in zip(steps, [*steps[1:], ("", "")], strict=True):
            token = name + selects
            options = [[(name, selects)]]
            if _is_glob_name(token) and _FLAT_GLOB_TOKEN_RE.fullmatch(token):
                options += [flat for _name, flat in self._flat_glob_token_matches(token)[1]]
            elif _FLAT_TOKEN_RE.fullmatch(token):
                options += [f for f in self._flat_steps(token) if f != options[0]]
            if f"{token}:{below}" in path and any(
                self._instantiates(inst, token) for inst in self._instances_named(below)
            ):
                options.append([])
            readings = [[*r, *o] for r in readings for o in options][:MAX_CELL_PATHS]
        return readings

    def _declared_under(self, inst: str, steps: list[tuple[str, str]]) -> bool:
        """Whether the path *steps* names the scope INSTANCE *inst* is
        declared in (#478): an instance of its unit, whatever generate blocks
        of that unit *inst* is in, or some of those blocks from the outermost
        (one whose name the IR does not hold may be any)."""
        node = self.node_obj[inst]
        unit, vhdl = self._unit_name(inst)
        parents = set(self._instances_bound_to(unit, vhdl))
        implicit = list(node.attrs.get("implicit_blocks") or ())
        labels = [
            str(scope).removesuffix("[]") or _implicit_name(implicit, at)
            for at, scope in enumerate(node.attrs.get("generate") or ())
        ]
        for blocks in range(min(len(labels), len(steps)) + 1):
            at = len(steps) - blocks
            if not all(
                not label or sdc_step_matches(label, name, vhdl)
                for label, (name, _selects) in zip(labels, steps[at:], strict=False)
            ):
                continue
            if at == 0 or self._path_chains(steps[:at], lambda c: c[0][0] in parents):
                return True
        return False

    def _holds_net(
        self, names: list[str], steps: list[tuple[str, str]], signals: list[str]
    ) -> bool:
        """Whether a real instance path that the glob path *names* (*steps*,
        as :func:`_cell_steps` reads it) matches ends in an instance of a unit
        declaring one of *signals*, by name or through its chain (#418)."""
        return self._held_by_name(names, signals) or bool(
            self._path_chains(steps, lambda c: bool(self._bind_register_chains(c, signals)))
        )

    def _reads_flat_instance(self, ref: UnresolvedRef, cell_path: str) -> bool:
        """Whether the cell path *cell_path* of the register object *ref*
        names an instance with flattened steps (``u_x_y/s_reg``, #351, #415).
        Records no ambiguity: the name is not resolved here."""
        if "/" not in cell_path:
            return any(self._path_chains(steps) for steps in self._flat_readings(cell_path))
        reached: list[_Chain] = []

        def probe(chains: list[_Chain]) -> bool:
            reached.extend(chains)
            return False  # no reading is taken here, so none is ambiguous

        self._flat_lookup(ref, cell_path, binds=probe)
        return bool(reached)

    def _unshadowed(self, signals: list[str], own: list[str]) -> list[str]:
        """*signals* less those declared in a unit that also declares, in its
        own scope, one of the instances *own* called as their register cell
        (#415): there the name is the instance's (#316)."""
        if not own:
            return signals

        def unit(node_id: str) -> str:
            name, vhdl = self._unit_name(node_id)
            return vhdl_name(name) if vhdl else name

        units = {unit(inst) for inst in own}
        return [signal for signal in signals if unit(signal) not in units]

    def _object_role(self, ref: UnresolvedRef) -> str | None:
        """The :func:`register_role` of the SDC object *ref*."""
        src = self.node_obj.get(ref.src_id)
        if src is None:
            return None
        return register_role(src.kind, src.attrs, str(ref.attrs.get("role", "")))

    def _register_signals(self, leaf: str, match: re.Match[str], role: str | None) -> list[str]:
        """The nets a register cell *match* (:func:`register_cell`) of the
        signal *leaf* can name: a vector for some bits (:func:`register_of_vector`, #328),
        a VHDL net for a ``_REG`` suffix in another case (#423)."""
        signals = self._leaf_signals(_SIGNAL_KINDS, leaf)
        if register_of_vector(match):
            signals = [t for t in signals if _is_vector(self.node_obj[t].attrs, role)]
        if register_any_case(match):
            signals = [t for t in signals if self._is_vhdl(t)]
        return signals

    def _emit_register_pairs(
        self,
        ref: UnresolvedRef,
        pairs: list[tuple[str, str, tuple[str, ...], _Selects]],
        glob: bool,
        every: bool,
    ) -> None:
        """Emit ``REGISTER_QUERY`` edges for resolved ``(sig, inst, via, sels)``
        pairs; *every* as in :meth:`_emit_pairs`."""
        if len(pairs) == 1:
            confidence = CONFIDENCE_UNIQUE_MATCH if glob else CONFIDENCE_RESOLVED
        else:
            confidence = CONFIDENCE_AMBIGUOUS
        for sig, inst, via, sels in pairs:
            extra: dict[str, Any] = {"query": REGISTER_QUERY, "via": [*via, inst]}
            extra.update(_element_attrs(sels))
            extra.update(_leaf_glob(ref, every))
            self._emit(ref, sig, confidence, extra=extra)

    def _bind_register_chains(
        self,
        found: list[tuple[str, tuple[str, ...], _Selects]],
        signals: list[str],
    ) -> list[tuple[str, str, tuple[str, ...], _Selects]]:
        """Pair resolved instance chains with matching signals declared in each
        instance's target unit."""
        return self._bind_units(found, self._by_unit(signals))

    def _by_unit(self, signals: list[str]) -> _NetUnits:
        """*signals* by the VHDL form of the name of the unit declaring them."""
        out: _NetUnits = defaultdict(list)
        for sig in signals:
            unit, vhdl = self._unit_name(sig)
            if unit:
                out[vhdl_name(unit)].append((sig, unit, vhdl))
        return out

    def _bind_units(self, found: list[_Chain], units: _NetUnits) -> list[_NetPair]:
        """:meth:`_bind_register_chains` for signals :meth:`_by_unit` sorted."""
        pairs: list[_NetPair] = []
        for inst, via, sels in found[:MAX_CELL_PATHS]:
            for target in self._bound_units(self.node_obj[inst]):  # #480
                for sig, unit, vhdl in units.get(vhdl_name(target), ()):
                    if vhdl or unit == target:
                        pairs.append((sig, inst, via, sels))
        return pairs

    def _resolve_folded_register(
        self,
        ref: UnresolvedRef,
        query: str,
        cell_path: str,
        cell: str,
        match: re.Match[str],
        sep: str = "/",
    ) -> bool | None:
        """Resolve a register folded into its instance's flattened name (#373):
        ``u_top_u_sync_q_reg``, ``gen_blk_0__u_sync_q_reg``, ``u_arr_0__q_reg``,
        ``u_g/g_on_u_h_q_reg``, and their pin/bit forms. Splits ``match['stem']``
        at ``_`` into an instance path and a signal name in the instantiated unit,
        routing through the same ``REGISTER_QUERY`` + ``via`` + ``element`` edges
        as :meth:`_resolve_register_path`.

        The flattened name of an instance called as a register cell
        (``u_s_reg`` for ``u/s_reg``) is the instance's there too (#415):
        ``None`` when *cell_path* reads as instances only, to be resolved as
        such; one that reads as an instance and as another register names
        neither, with the ambiguity warning."""
        stem = match["stem"]
        # The instances the flattened name is one of; a glob stem names both.
        cells = [] if _is_glob(stem) else self._flat_readings(cell_path)
        cells = [steps for steps in cells if self._path_chains(steps)]
        if "_" not in stem:
            return None if cells else False
        # The instance paths under which the cell is an instance of the scope.
        shadowed = {
            (via[-1], via[:-1])
            for steps in cells
            for inst, via, _sels in self._path_chains(steps)
            if via and self._unscoped([inst])
        }
        parts = split_sdc_path(ref.target_name, sep)
        prefix = "/".join(parts[: -1 if query == "cells" else -2])
        pin_suffix = f"/{parts[-1]}" if query == "pins" else ""
        reg_suffix = cell[len(stem) :]
        matched_readings: dict[frozenset[tuple[str, str, tuple[str, ...], _Selects]], str] = {}
        matched_pairs: list[tuple[str, str, tuple[str, ...], _Selects]] = []
        matched_glob = matched_every = False
        ambig_paths: set[str] = set()

        for pos, ch in enumerate(stem):
            if ch != "_" or pos == 0 or pos + 1 >= len(stem):
                continue
            inst_token = stem[:pos]
            sig_leaf = stem[pos + 1 :]
            leaf_glob = _is_glob(sig_leaf)
            signals = self._register_signals(sig_leaf, match, self._object_role(ref))
            if not signals:
                continue
            inst_path = f"{prefix}/{inst_token}" if prefix else inst_token
            # Candidate (display_steps, chains) readings for inst_path.
            if (
                "/" not in inst_path
                and _is_glob_name(inst_path)
                and _FLAT_GLOB_TOKEN_RE.fullmatch(inst_path)
            ):
                by_sp, step_entries = self._flat_glob_token_matches(inst_path)
                colliding = [
                    entries
                    for entries in by_sp.values()
                    if len({(i, v) for i, v, _ in entries}) > 1
                ]
                if colliding:
                    for entries in colliding:
                        for inst, via, disp in entries:
                            if self._bind_register_chains([(inst, via, ())], signals):
                                ambig_paths.add(f"{disp}/{sig_leaf}{reg_suffix}{pin_suffix}")
                    continue
                chains_all: list[tuple[str, tuple[str, ...], _Selects]] = []
                seen_c: set[tuple[str, tuple[str, ...], _Selects]] = set()
                for _rep, steps in step_entries:
                    for c in self._path_chains(steps):
                        if c not in seen_c:
                            seen_c.add(c)
                            chains_all.append(c)
                pairs = self._bind_register_chains(chains_all, signals)
                if pairs:
                    disp = f"{inst_path}/{sig_leaf}{reg_suffix}{pin_suffix}"
                    key = frozenset(pairs)
                    if key not in matched_readings:
                        matched_readings[key] = disp
                        matched_pairs = pairs
                        matched_glob = matched_every = True
                continue
            cand_steps: list[list[tuple[str, str]]] = []
            direct = _cell_steps(inst_path, sep=sep) or [(inst_path, "")]
            cand_steps.append(direct)
            cand_steps.extend(self._flat_readings(inst_path))
            for steps in cand_steps:
                # Where the cell is an instance, that wins (#316).
                chains = [c for c in self._path_chains(steps) if c[:2] not in shadowed]
                if not chains:
                    continue
                pairs = self._bind_register_chains(chains, signals)
                if not pairs:
                    continue
                key = frozenset(pairs)
                if key not in matched_readings:
                    inst_disp = "/".join(_shown_step(*step) for step in steps)
                    matched_readings[key] = f"{inst_disp}/{sig_leaf}{reg_suffix}{pin_suffix}"
                    matched_pairs = pairs
                    matched_glob = leaf_glob or _is_glob(inst_path.replace("[*]", ""))
                    matched_every = _every_copy(steps)

        if cells:
            if not (ambig_paths or matched_readings):
                return None
            ambig_paths.update(
                "/".join(n + sel for n, sel in steps) + pin_suffix for steps in cells
            )
        if ambig_paths or len(matched_readings) > 1:
            paths = sorted(ambig_paths | set(matched_readings.values()))
            self._record_flat_ambiguous(ref, ref.target_name, paths, instance=False)
            return True
        if not matched_readings:
            return False
        glob = matched_glob or _is_glob(pin_suffix)
        self._emit_register_pairs(ref, matched_pairs, glob, matched_every)
        return True

    def _resolve_register_path(
        self, ref: UnresolvedRef, query: str, leaf: str, signals: list[str], sep: str = "/"
    ) -> bool | None:
        """Resolve a register name whose instance path only #343's reading
        of a ``get_cells`` path matches (#350): one with an indexed step
        (``u_arr[1]/q_reg``, ``u_arr[*]/q_reg``), a generate scope
        (``gen_blk[0].u_sync/q_reg``, ``gen_if/u_sync/q_reg``), a step that
        names no instance or a separator other than ``/``, of any number of
        steps (Quartus ``p1:q_reg``, ``p1:q_reg:D``, ``p1/q_reg:D``, #412).
        Each instance chain :meth:`_cell_chains` finds
        for it binds the *signals* named *leaf* (``q``) declared in the unit
        that instance instantiates, one edge each, with ``via`` the chain's
        instances down to and including that one (outermost first) and
        ``element`` when a step names only some elements of an array or
        iterations of a loop, as an instance object's edge does. False
        (nothing emitted) for a plain instance path, read by name as before
        (#316), and when no chain or signal matches, so the object is read
        and warned about as before. ``None`` (nothing emitted) for a
        flattened instance path under none or several of whose readings
        the register exists (#397), an indexed path nothing matches
        (:meth:`_indexes_nothing`, #474: ``u1[5]/q_reg`` past the end of
        ``u1``), a glob under none of whose readings it does
        (:meth:`_glob_path_chains`, #418), or a path with a step that names
        nothing (:meth:`_names_nothing`, #424): it names no register, so it
        is not read again by its leaf name."""
        parts = split_sdc_path(ref.target_name, sep)
        cell_part = parts[-1 if query == "cells" else -2]
        raw_parts = parts[: -1 if query == "cells" else -2]
        if not raw_parts:
            return False  # no path
        # Preserve original separator in inst_path so Quartus `gen_blk:0:u_sync`
        # retains its `:` delimiter for `_cell_steps`.
        tail_len = len(cell_part) + (len(parts[-1]) + 1 if query == "pins" else 0)
        inst_path = ref.target_name[: -(tail_len + 1)]
        if not inst_path:
            return False
        steps = _cell_steps(inst_path, sep=sep)
        if steps is None:
            steps = [(inst_path, "")]
        non_slash = (sep != "/" and sep in ref.target_name) or ":" in inst_path
        indexed = self._indexes_nothing(inst_path, steps)
        plain = (
            not non_slash
            and "." not in inst_path
            and not any(selects for _name, selects in steps)
            and all(self._instances_named(name) for name, _selects in steps)
            and not self._only_slash_name(inst_path, steps)
        )
        glob_path = any(_is_glob_step(name) for name, _selects in steps)
        bound = False
        if plain:
            # A `:` before the cell or its pin (`p1:q_reg`, `p1/q_reg:D`, #412):
            # the analyses match names split at `/` only, so it is bound here.
            cell_path, pin = ref.target_name, ""
            if query == "pins":
                pin = parts[-1]
                cell_path = cell_path[: -(len(pin) + 1)]
            bound = ":" in ref.target_name[len(inst_path) :] and not self._names_instance_too(
                cell_path, pin, sep
            )
        if plain and not glob_path and not bound:
            return False  # a plain instance path: matched by name (#316)
        found: list[_Chain] | None
        if glob_path:
            found = self._glob_path_chains(ref, inst_path, steps, signals, plain and not bound)
            if not found:
                return None if indexed or found is not None else False
        elif bound:  # its steps name instances: no flattened name (#351)
            found = self._path_chains(steps)
            if not found:
                return False
        elif len(steps) > 1 or steps[0][1] or non_slash:
            found = self._path_chains(steps)
        else:
            found = []
        if not found:  # a flattened name (#351), warned about as the object (#392)
            found, tried = self._flat_lookup(
                ref,
                inst_path,
                ref.target_name[len(inst_path) :],
                lambda chains: bool(self._bind_register_chains(chains, signals)),
            )
            if not found:
                # No reading holds the register, or several do (#397), or a
                # step of the path names nothing (#424, #474).
                missed = indexed or tried or self._names_nothing(ref, inst_path, steps)
                return None if missed else False
        pairs = self._bind_register_chains(found, signals)
        if not pairs:
            return None if indexed else False
        glob = _is_glob(leaf) or _is_glob(inst_path.replace("[*]", ""))
        glob = glob or (query == "pins" and _is_glob(parts[-1]))
        self._emit_register_pairs(ref, pairs, glob, _every_copy(steps))
        return True

    def _glob_path_chains(
        self,
        ref: UnresolvedRef,
        inst_path: str,
        steps: list[tuple[str, str]],
        signals: list[str],
        plain: bool,
    ) -> list[_Chain] | None:
        """The instance chains the glob instance path *inst_path* (*steps*,
        as :func:`_cell_steps` reads it) of the net, pin or register object
        *ref* names (#418), *signals* the nets its leaf matches. A glob is a
        set of names, so a real instance it matches does not decide alone,
        as one an exact name spells does (#351): only the readings that hold
        the object count (#397). The real ones come first:

        - ``None``, to be read by its names as before (#222, #316), when a
          real instance path it matches holds the object
          (:meth:`_held_by_name`): it names every one that does, and no
          flattened reading besides;
        - else the chains through generate scopes and indexes that hold it
          (:meth:`_path_chains`);
        - else those of its flattened readings that do (:meth:`_flat_lookup`),
          none with a warning when one flattened name reads several ways;
        - else ``[]``: it names no net, so it is not read by its leaf name.

        *plain* when every step is a bare name or glob some instance has."""
        names = inst_path.split("/")
        by_name = all(map(self._instances_named, names)) and self._held_by_name(names, signals)
        if plain and by_name:
            return None

        def binds(chains: list[_Chain]) -> bool:
            return bool(self._bind_register_chains(chains, signals))

        found = self._path_chains(steps, binds)
        if found:
            return found
        if ref.attrs.get("query") in ("pins", "nets"):
            # The pins of a black-box cell, which both queries name, are known
            # to the analyses only (#271): one of a cell the path really names
            # may be the object.
            real = self._path_chains(steps)
            cells = [i for i in self._instances_named(names[-1]) if self._is_black_box(i)]
            if any(self._is_black_box(inst) for inst, _via, _selects in real) or (
                cells and self._held_by_name(names, [], cells)
            ):
                return None
        if signals:
            suffix = ref.target_name[len(inst_path) :]
            found, _tried = self._flat_lookup(ref, inst_path, suffix, binds)
        if found:
            return found
        return None if by_name else []

    def _held_by_name(
        self, names: list[str], signals: list[str], cells: Iterable[str] = ()
    ) -> bool:
        """Whether an instance path the steps *names* match by name alone, as
        the analyses compare one (``clocks._SdcChains._named``), ends in an
        instance of a unit declaring one of *signals*, or in one of *cells*
        (#418)."""

        def named(inst: str, k: int) -> bool:
            node = self.node_obj[inst]
            if (
                node.attrs.get("generate")  # named with its scope (#401)
                or unindexed_array_step(names[k], bool(node.attrs.get("array")))
                or not sdc_step_matches(node.name, names[k], self._is_vhdl(inst))
            ):
                return False
            return not k or any(
                named(above, k - 1) for above in self._instances_bound_to(*self._unit_name(inst))
            )

        last = len(names) - 1
        units = sorted({self._unit_name(signal) for signal in signals})
        return any(named(inst, last) for inst in cells) or any(
            named(inst, last) for unit in units for inst in self._instances_bound_to(*unit)
        )

    def _bound_units(self, inst: Node) -> tuple[str, ...]:
        """The name of the unit INSTANCE *inst* instantiates: its ``target``, or the
        entity a VHDL configuration binds it to, one per binding (#686); none for a
        component that is left open."""
        target = str(inst.attrs.get("target") or "")
        if inst.language is not Language.VHDL:
            return (target,)
        if inst.attrs.get("style") == "configuration":
            configs = self.definitions.get((NodeKind.CONFIGURATION, target), ())
            entities = [str(self.node_obj[c].attrs.get("of_entity") or "") for c in configs]
            return (next(filter(None, entities), target),)
        if inst.attrs.get("style", "component") != "component":
            return (target,)
        names = (
            target if found is None else found[1].name
            for found in self._bindings_of(inst)
            if found is None or found[1].missing != "open"
        )
        return tuple(dict.fromkeys(names))

    def _instances_bound_to(self, unit: str, vhdl: bool) -> list[str]:
        """The INSTANCE ids that instantiate the unit named *unit*, a VHDL
        one or a VHDL instance's in any case (:meth:`_bound_units`)."""
        if self._insts_by_unit is None:
            self._insts_by_unit = defaultdict(list)
            for _key, ids in _definition_items(self.definitions, {NodeKind.INSTANCE}):
                for inst in ids:
                    for bound in self._bound_units(self.node_obj[inst]):
                        self._insts_by_unit[vhdl_name(bound)].append((inst, bound))
        return [
            inst
            for inst, bound in self._insts_by_unit.get(vhdl_name(unit), ())
            if unit and (bound == unit or vhdl or self._is_vhdl(inst))
        ]

    def _is_black_box(self, inst: str) -> bool:
        """Whether no unit the INSTANCE *inst* may instantiate is parsed."""
        units = [vhdl_name(unit) for unit in self._bound_units(self.node_obj[inst])]
        kinds = (*_SV_INSTANTIABLE, *_VHDL_INSTANTIABLE)
        return not any(self.definitions_ci.get((kind, u)) for u in units for kind in kinds)

    def _names_nothing(
        self, ref: UnresolvedRef, inst_path: str, steps: list[tuple[str, str]]
    ) -> bool:
        """Whether some step of the instance path *inst_path* (*steps*, as
        :func:`_cell_steps` reads it) of the object *ref* names no instance,
        generate label or flattened name of the design (#424: ``nosuch/a_q``,
        ``g/s_reg/q_reg`` where no ``s_reg`` is instantiated). Only asked of
        a path no instance chain matches. The object then names no net: bound
        by its leaf name, it would constrain every net of that name, which
        the analyses, matching each ``/`` step to an instance name, never
        act on. A path whose ``/`` steps all match an instance name as
        written (an escaped ``a.b``) is theirs to read, so it is kept. A
        glob path is :meth:`_glob_path_chains`'s (#418).

        The objects a clock is defined on are no exception: with an edge by
        its leaf name, one that names nothing would still back the clock of
        every net of that name (``clocks.sdc_backed_clocks``)."""
        if all(self._instances_named(token) for token in inst_path.split("/")):
            return False
        return not all(self._step_is_known(name) for name, _selects in steps)

    def _indexes_nothing(self, inst_path: str, steps: list[tuple[str, str]]) -> bool:
        """Whether the instance path *inst_path* (*steps*) that no instance
        chain matches has an index, so it names nothing: an index past an
        array's end or of no array (#388, #474), not an instance whose name
        a glob reading of ``[1]`` happens to match. Not one whose ``/`` steps
        are all instance names as written (an escaped ``g[0].u``), which the
        analyses read, as :meth:`_names_nothing` keeps it."""
        return any(selects for _name, selects in steps) and not all(
            self._instances_named(token) for token in inst_path.split("/")
        )

    def _step_is_known(self, name: str) -> bool:
        """Whether the SDC path step *name* (no glob) names an instance or a
        generate block around one (an unnamed block by its §27.6 name,
        #419), or reads as several of those flattened into one name (#351)."""
        if self._instances_named(name):
            return True
        for label, vhdl in self._block_labels():
            if sdc_step_matches(label, name, vhdl) if label else _UNNAMED_BLOCK_RE.fullmatch(name):
                return True
        return any(reading != [(name, "")] for reading in self._flat_steps(name))

    def _block_labels(self) -> list[tuple[str, bool]]:
        """The ``(label, VHDL)`` of every generate block around an instance,
        an unnamed one by its §27.6 name: ``""`` where the IR holds none (a
        blob from before #393), so any ``genblk<n>`` may name it."""
        if self._labels is None:
            found: set[tuple[str, bool]] = set()
            for _key, ids in _definition_items(self.definitions, {NodeKind.INSTANCE}):
                for inst in ids:
                    node = self.node_obj.get(inst)
                    if node is None:
                        continue
                    implicit = list(node.attrs.get("implicit_blocks") or ())
                    for at, scope in enumerate(node.attrs.get("generate") or ()):
                        label = str(scope).removesuffix("[]") or _implicit_name(implicit, at)
                        found.add((label, self._is_vhdl(inst)))
            self._labels = sorted(found)
        return self._labels

    def _instances_named(self, name: str) -> list[str]:
        """INSTANCE ids whose name matches the SDC path step *name* (a glob
        or exact), a VHDL instance in any case (#423)."""
        return sorted(set(self._leaf_signals((NodeKind.INSTANCE,), name)))

    def _instances_at(self, step: tuple[str, str]) -> list[str]:
        """:meth:`_instances_named` for the :func:`_cell_steps` step *step*:
        the instances its name matches, whose elements its index names, and
        those whose own name holds the index (SV ``\\u1[0]``, #474)."""
        name, selects = step
        named = self._instances_named(name)
        if not selects:
            return named
        return sorted({*named, *self._instances_named(name + selects)})

    def _unit_name(self, inst_id: str) -> tuple[str, bool]:
        """The name of the design unit declaring *inst_id* (an architecture's
        entity), and whether it is VHDL (case-insensitive); ``""`` if none."""
        unit_id = self._enclosing_unit_id(inst_id)
        unit = self.node_obj.get(unit_id) if unit_id is not None else None
        if unit is None:
            return "", False
        name = unit.name
        if unit.kind is NodeKind.ARCHITECTURE:
            name = str(unit.attrs.get("of_entity") or "")
        return name, unit.language is Language.VHDL

    def _unit_params(self, unit_id: str) -> list[Node]:
        """PARAMETER nodes declared in *unit_id* (and in its entity for a VHDL
        architecture, #370)."""
        params = [c for c in self.children.get(unit_id, ()) if c.kind is NodeKind.PARAMETER]
        unit = self.node_obj.get(unit_id)
        if unit is not None and unit.kind is NodeKind.ARCHITECTURE:
            ent_name = str(unit.attrs.get("of_entity") or "")
            if ent_name:
                for ent_id in self.definitions_ci.get((NodeKind.ENTITY, vhdl_name(ent_name)), ()):
                    params.extend(
                        c for c in self.children.get(ent_id, ()) if c.kind is NodeKind.PARAMETER
                    )
        return params

    def _eval_overrides(
        self,
        inst_id: str,
        target_params: list[Node],
        caller_env: Mapping[str, int],
        vhdl: bool,
        selected: bool = False,
    ) -> dict[str, int | None]:
        """Evaluate *inst_id*'s ``param_overrides`` in *caller_env* against
        *target_params* (#370): ``param_key -> int`` when constant, or ``None``
        when explicitly overridden to an unknown expression, or to a value that is
        not the same in every compile (#760). *selected*: as the compile without
        defines has it."""
        raw = self.node_obj[inst_id].attrs.get("param_overrides") or ()
        if not raw:
            return {}
        entries = [e for e in raw if isinstance(e, list) and len(e) in (2, 3)]
        # The third element: the `ifdef branches it is in (#487, #579, #539).
        branches = [read_branches(e[2]) if len(e) == 3 else () for e in entries]
        positional = [
            (here, str(e[1])) for here, e in zip(branches, entries, strict=True) if e[0] is None
        ]
        params = [
            p
            for p in target_params
            if isinstance(p.attrs.get("index"), int) and not p.attrs.get("is_localparam")
        ]
        params.sort(key=lambda p: int(p.attrs["index"]))
        matches = iter(bind_positional(positional, declared_copies([p.attrs for p in params])))
        given: dict[str, list[tuple[Branches, int | None]]] = defaultdict(list)
        for here, entry in zip(branches, entries, strict=True):
            name = entry[0]
            if name is None:
                at = next(matches)
                name = params[at].name if at is not None else None
            if name is not None:
                key = vhdl_name(str(name)) if vhdl else str(name)
                given[key].append((here, eval_const_int(str(entry[1]), caller_env, ci=vhdl)))
        # A parameter of a branch, too: no other compile has it (#539).
        own = {p.name for p in params if p.attrs.get("conditional")}
        out: dict[str, int | None] = {}
        for key, held in given.items():
            if selected:
                read = [value for here, value in held if not is_skipped(here)]
                if read or key in own:
                    out[key] = read[-1] if read else held[-1][1]
            else:
                values = {value for _here, value in held}
                sure = key in own or covers_every_compile([here for here, _value in held])
                out[key] = values.pop() if sure and len(values) == 1 else None
        return out

    def _unit_param_env(
        self,
        unit_id: str,
        overrides: Mapping[str, int | None] | None = None,
        selected: bool = False,
    ) -> dict[str, int]:
        """Constant integer values of *unit_id*'s parameters and localparams
        (#370), applying *overrides* when given or unanimous instantiation
        overrides otherwise, with *selected* those of the compile without defines."""
        if overrides is None and (unit_id, selected) in self._param_envs:
            return self._param_envs[unit_id, selected]
        if unit_id in self._param_visiting:
            return {}
        unit = self.node_obj.get(unit_id)
        if unit is None:
            return {}
        vhdl = unit.language is Language.VHDL
        params = self._unit_params(unit_id)
        if not params:
            if overrides is None:
                self._param_envs[unit_id, selected] = {}
            return {}
        self._param_visiting.add(unit_id)
        try:
            eff_overrides: dict[str, int | None] = {}
            if overrides is not None:
                eff_overrides.update(overrides)
            else:
                uname = (
                    str(unit.attrs.get("of_entity") or "")
                    if unit.kind is NodeKind.ARCHITECTURE
                    else unit.name
                )
                insts = self._instances_bound_to(uname, vhdl) if uname else []
                if insts:
                    per_param: dict[str, list[int | None]] = defaultdict(list)
                    has_non_override: set[str] = set()
                    for inst in insts:
                        parent_unit = self._enclosing_unit_id(inst)
                        caller_env = (
                            self._unit_param_env(parent_unit, selected=selected)
                            if parent_unit is not None
                            else {}
                        )
                        ov = self._eval_overrides(inst, params, caller_env, vhdl, selected)
                        for p in params:
                            if p.attrs.get("is_localparam"):
                                continue
                            key = vhdl_name(p.name) if vhdl else p.name
                            if key in ov:
                                per_param[key].append(ov[key])
                            else:
                                has_non_override.add(key)
                    for key, vals in per_param.items():
                        if key in has_non_override:
                            # Some instances override this parameter, others use default.
                            eff_overrides[key] = None
                        elif len(set(vals)) == 1:
                            eff_overrides[key] = vals[0]
                        else:
                            eff_overrides[key] = None
            env: dict[str, int] = {k: v for k, v in eff_overrides.items() if v is not None}
            blocked = {k for k, v in eff_overrides.items() if v is None}
            if not selected:  # one that `ifdef branches declare with other values (#760)
                defaults: dict[str, set[str]] = defaultdict(set)
                for p in params:
                    key = vhdl_name(p.name) if vhdl else p.name
                    defaults[key].add(str(p.attrs.get("default")))
                blocked |= {k for k, v in defaults.items() if len(v) > 1 and k not in env}
            for _ in range(len(params) + 1):
                changed = False
                for p in params:
                    key = vhdl_name(p.name) if vhdl else p.name
                    if key in env or key in blocked:
                        continue
                    default = p.attrs.get("default")
                    if default is None:
                        continue
                    val = eval_const_int(str(default), env, ci=vhdl)
                    if val is not None:
                        env[key] = val
                        changed = True
                if not changed:
                    break
            if overrides is None:
                self._param_envs[unit_id, selected] = env
            return env
        finally:
            self._param_visiting.discard(unit_id)

    def _chain_env(self, unit_id: str | None, via: tuple[str, ...]) -> dict[str, int]:
        """Constant integer parameter environment of *unit_id* when reached
        through the parent instance chain *via* (outermost first, #370)."""
        if unit_id is None:
            return {}
        if not via:
            return self._unit_param_env(unit_id)
        top_unit = self._enclosing_unit_id(via[0])
        env = self._unit_param_env(top_unit) if top_unit is not None else {}
        for idx, parent_inst in enumerate(via):
            next_unit = self._enclosing_unit_id(via[idx + 1]) if idx + 1 < len(via) else unit_id
            if next_unit is None:
                return {}
            target_node = self.node_obj.get(next_unit)
            if target_node is None:
                return {}
            vhdl = target_node.language is Language.VHDL
            ov = self._eval_overrides(parent_inst, self._unit_params(next_unit), env, vhdl)
            env = self._unit_param_env(next_unit, overrides=ov)
        return env

    def _array_ranges_of(
        self, inst_id: str, env: Mapping[str, int] | None = None
    ) -> list[tuple[int, int] | None] | None:
        """Resolved array dimensions of INSTANCE *inst_id* (#370)."""
        node = self.node_obj[inst_id]
        dims = node.attrs.get("array")
        if not dims:
            return None
        vhdl = node.language is Language.VHDL
        if env is None:
            unit_id = self._enclosing_unit_id(inst_id)
            env = self._unit_param_env(unit_id) if unit_id is not None else {}
        return parse_array_dims(dims, env, ci=vhdl)

    def _resolve_loop_bounds(
        self, node: Node, loop_count: int, env: Mapping[str, int], vhdl: bool
    ) -> list[tuple[int, int] | None]:
        """Resolved ``(lo, hi)`` bounds (outermost first) for the enclosing
        generate ``for`` loops of *node*, combining literal ``loop_ranges``
        with parameter-evaluated ``loop_exprs`` (#370)."""
        lit = list(node.attrs.get("loop_ranges") or ())
        exprs = list(node.attrs.get("loop_exprs") or ())
        out: list[tuple[int, int] | None] = []
        for idx in range(loop_count):
            bound: tuple[int, int] | None = None
            if idx < len(lit) and lit[idx] is not None:
                bound = (int(lit[idx][0]), int(lit[idx][1]))
            elif idx < len(exprs) and exprs[idx] is not None:
                bound = eval_loop_range(exprs[idx], env, ci=vhdl)
            out.append(bound)
        return out

    def _cell_chains(
        self, inst_id: str, steps: list[tuple[str, str]], k: int
    ) -> list[tuple[tuple[str, ...], _Selects]]:
        """How the instance *inst_id*, named by ``steps[k]``, and the steps
        above it match a design path (#343): one ``(via, selects)`` per way,
        *via* the instances above it (outermost first), *selects* one
        :data:`_Select` per instance of the chain (*via*, then *inst_id*):
        the element the path names where it selects only some elements of
        an instance array or some iterations of a generate loop (#349),
        ``None`` where it names them all. The generate blocks enclosing an
        instance in its unit (its ``generate`` attr) are steps of the path;
        the path's first step is an instance or block of any unit (SDC
        paths are relative to the current design, as
        :class:`~hdl_kgraph.graph.clocks.SdcObjects` reads one)."""
        node = self.node_obj[inst_id]
        _name, selects = steps[k]
        dims = node.attrs.get("array")
        if selects and not dims and sdc_step_matches(node.name, _name + selects, False):
            selects = ""  # a name that holds the index (``\\u1[0]``), as written (#474)
        if selects and not _indexes_array(dims, selects):
            return []
        if not selects and (
            unindexed_array_step(_name, bool(dims))
            # The brackets are the array's own name's (``\\m/u1[0] [1:0]``, #529).
            or (dims and "/" in _name and _name == node.name)
        ):
            return []  # an array's elements are named with an index (#427)
        unit_id = self._enclosing_unit_id(inst_id)
        unit, vhdl = self._unit_name(inst_id)
        inside = self._match_blocks(node, steps, k - 1, vhdl)
        if inside is None:
            return []
        j, blocks, loops, loop_part = inside
        candidates = self._parent_chains(unit, vhdl, steps, j)
        out: list[tuple[tuple[str, ...], _Selects]] = []
        for via, above in candidates:
            env = self._chain_env(unit_id, via)
            array_ranges = parse_array_dims(dims, env, ci=vhdl) if dims else None
            if selects and not _indexes_array(dims, selects, array_ranges):
                continue
            part = loop_part or (_part_of_array(dims, selects, array_ranges) if selects else False)
            resolved_bounds = self._resolve_loop_bounds(node, len(loops), env, vhdl)
            in_range = True
            for idx, at in enumerate(loops):
                rb = resolved_bounds[-1 - idx]
                if rb is not None and at != "*" and not rb[0] <= int(at) <= rb[1]:
                    in_range = False
                    break
            if not in_range:
                continue
            cond_status, valid_tuples = self._eval_loop_conds(
                node, resolved_bounds, list(reversed(loops)), array_ranges, env, vhdl
            )
            if cond_status == "absent":
                continue
            if part:
                concrete_bounds: list[tuple[int, int]] | None = (
                    [b for b in resolved_bounds if b is not None]
                    if cond_status != "unknown"
                    and len(resolved_bounds) == len(loops)
                    and all(b is not None for b in resolved_bounds)
                    else None
                )
                mine: _Select | None = _element_select(
                    node.name,
                    dims,
                    selects,
                    loops,
                    blocks,
                    concrete_bounds,
                    array_ranges,
                    valid_tuples,
                )
            else:
                mine = None
            out.append((via, (*above, mine)))
            if len(out) >= MAX_CELL_PATHS:
                return out
        return out

    def _match_blocks(
        self, node: Node, steps: list[tuple[str, str]], j: int, vhdl: bool
    ) -> tuple[int, list[str], list[str], bool] | None:
        """How the steps ending with ``steps[j]`` name the generate blocks around
        *node* in its unit (its ``generate`` attr): the step before them (-1 for
        none), the blocks' labels with their index, innermost first (#349), the
        loop indexes named, innermost first, and whether they are only some
        iterations of a loop; ``None`` when they do not."""
        # VHDL (#352): labels match as every VHDL name (sdc_step_matches),
        # and a loop index may be written gen_blk(0).
        loop_select = _VHDL_LOOP_SELECT_RE if vhdl else _LOOP_SELECT_RE
        blocks: list[str] = []
        loops: list[str] = []
        lit_bounds = list(node.attrs.get("loop_ranges") or ())  # outermost first
        loop_part = False
        scopes = list(node.attrs.get("generate") or ())
        # The §27.6 names of the unnamed blocks (#393): a path names an
        # unnamed block by that name only, as a named one by its label (#419).
        implicit = list(node.attrs.get("implicit_blocks") or ())
        for at_scope in range(len(scopes) - 1, -1, -1):
            scope = scopes[at_scope]
            if j < 0:
                return None  # the path starts inside a generate block
            label = str(scope).removesuffix("[]")
            block, block_selects = steps[j]
            shown = label or _implicit_name(implicit, at_scope)
            if not shown:
                # An unnamed block whose §27.6 name the IR does not hold (a
                # blob from before #393): no step is known to name it, so it
                # matches none, and a genblk<n> step says why (#419).
                if _UNNAMED_BLOCK_RE.fullmatch(block):
                    self._warn_unnamed_unknown(node, block)
                return None
            if not sdc_step_matches(shown, block, vhdl):
                return None
            if str(scope).endswith("[]"):
                index = loop_select.fullmatch(block_selects) if block_selects else None
                if block_selects and index is None:
                    return None
                if not block_selects and unindexed_array_step(block, True):
                    return None  # a loop's iterations are named with an index too (#427)
                at = (index.group(1) or index.group(index.lastindex or 1)) if index else "*"
                bound = lit_bounds[-1 - len(loops)] if len(lit_bounds) > len(loops) else None
                if bound and at != "*" and not int(bound[0]) <= int(at) <= int(bound[1]):
                    return None  # past the loop's literal bounds (#349)
                loop_part = loop_part or at != "*"
                loops.append(at)
                blocks.append(f"{shown}[{at}]")
            else:
                if block_selects:
                    return None
                blocks.append(shown)
            j -= 1
        return j, blocks, loops, loop_part

    def _parent_chains(
        self, unit: str, vhdl: bool, steps: list[tuple[str, str]], j: int
    ) -> list[tuple[tuple[str, ...], _Selects]]:
        """The instance chains down to the design unit *unit* that the steps up
        to ``steps[j]`` name, each with the elements it selects
        (:meth:`_cell_chains`); one empty chain without a step (*j* -1)."""
        if j < 0:
            return [((), ())]
        found: list[tuple[tuple[str, ...], _Selects]] = []
        for parent in self._instances_at(steps[j]):
            targets = self._bound_units(self.node_obj[parent])  # #480
            same = unit in targets or (vhdl and vhdl_name(unit) in map(vhdl_name, targets))
            if not unit or not same:
                continue
            for via, above in self._cell_chains(parent, steps, j):
                found.append(((*via, parent), above))
                if len(found) >= MAX_CELL_PATHS:
                    return found
        return found

    def _warn_unnamed_unknown(self, node: Node, step: str) -> None:
        """Warn, once per file and step, that the SDC path step *step*
        (``genblk<n>``) reached the unnamed generate block around
        *node*, whose IEEE 1800 §27.6 name its IR does not hold (#419): the
        step matches no block there, so the object waives (or ties) nothing
        through it, rather than every unnamed block as before."""
        key = (node.file, step)
        if key in self._unnamed_warned:
            return
        self._unnamed_warned.add(key)
        self.warnings.append(
            f"SDC path step {step!r} may name an unnamed generate block in {node.file}, "
            "whose IEEE 1800 §27.6 name the graph does not record (an older hdl-kgraph "
            "parsed the file, or the block could not be numbered): it matches no block "
            "there; run `hdl-kgraph build` to re-parse the file"
        )

    @staticmethod
    def _eval_loop_conds(
        node: Node,
        resolved_bounds: list[tuple[int, int] | None],
        loop_ats: list[str],
        array_ranges: list[tuple[int, int] | None] | None,
        env: Mapping[str, int],
        vhdl: bool,
    ) -> tuple[str, tuple[tuple[int, ...], ...] | None]:
        """Evaluate nested ``if``/``case``-generate conditions on *node* across
        its enclosing ``for``-generate iterations (#371).

        Returns ``(status, valid_tuples)`` where *status* is:
        - ``"all"``: no conditions, or every iteration satisfies every condition;
        - ``"filtered"``: *valid_tuples* lists the exact active index tuples
          (loop indexes + any array indexes) and at least one matches *loop_ats*;
        - ``"absent"``: no active iteration matches *loop_ats* (skip chain);
        - ``"unknown"``: some condition or bound could not be evaluated (leave
          element expansion undecided so no phantom copy is waived).
        """
        conds = node.attrs.get("loop_conds")
        loop_vars = node.attrs.get("loop_vars")
        if not conds or not loop_vars or len(loop_vars) != len(loop_ats):
            return "all", None
        var_names = [vhdl_name(str(v)) if vhdl else str(v) for v in loop_vars]
        if any(not v for v in var_names):
            return "unknown", None
        base_env = {vhdl_name(k) if vhdl else k: val for k, val in env.items()}

        def _holds(idx_vals: tuple[int, ...]) -> bool | None:
            iter_env = {**base_env, **dict(zip(var_names, idx_vals, strict=True))}
            unknown = False
            for expr in conds:
                res = eval_const_int(str(expr), iter_env, ci=vhdl)
                if res is None:
                    unknown = True
                elif res == 0:
                    return False
            return None if unknown else True

        if all(b is not None for b in resolved_bounds):
            bounds = [b for b in resolved_bounds if b is not None]
            total = 1
            for lo, hi in bounds:
                total *= hi - lo + 1
            if total <= MAX_ELEMENT_STEPS:
                active: list[tuple[int, ...]] = []
                any_unknown = False
                for tup in product(*(range(lo, hi + 1) for lo, hi in bounds)):
                    verdict = _holds(tup)
                    if verdict is None:
                        any_unknown = True
                    elif verdict:
                        active.append(tup)
                if not any_unknown:
                    matches = [
                        t
                        for t in active
                        if all(
                            at == "*" or int(at) == val for at, val in zip(loop_ats, t, strict=True)
                        )
                    ]
                    if not matches:
                        return "absent", None
                    if len(active) == total:
                        return "all", None
                    if array_ranges:
                        if any(r is None for r in array_ranges):
                            return "unknown", None
                        arr_dims = [r for r in array_ranges if r is not None]
                        arr_size = 1
                        for lo, hi in arr_dims:
                            arr_size *= hi - lo + 1
                        if len(active) * arr_size > MAX_ELEMENT_STEPS:
                            return "unknown", None
                        full = tuple(
                            (*t, *a)
                            for t in active
                            for a in product(*(range(lo, hi + 1) for lo, hi in arr_dims))
                        )
                        return "filtered", full
                    return "filtered", tuple(active)
        # Bounds unknown, past cap, or some iteration's condition was unknown:
        # still reject an explicitly named iteration whose condition is False.
        if all(at != "*" for at in loop_ats) and _holds(tuple(int(at) for at in loop_ats)) is False:
            return "absent", None
        return "unknown", None

    def _path_chains(
        self, steps: list[tuple[str, str]], binds: _Binds | None = None
    ) -> list[tuple[str, tuple[str, ...], _Selects]]:
        """``(instance, via, selects)`` for each instance chain the cell
        path *steps* names (:meth:`_cell_chains`), at most
        :data:`MAX_CELL_PATHS`; with *binds*, only those it is true for
        (#418)."""
        found: list[tuple[str, tuple[str, ...], _Selects]] = []
        for inst in self._instances_at(steps[-1]):
            if binds is not None and not binds([(inst, (), ())]):
                continue
            for via, sels in self._cell_chains(inst, steps, len(steps) - 1):
                found.append((inst, via, sels))
            if len(found) >= MAX_CELL_PATHS:
                break
        return found[:MAX_CELL_PATHS]

    def _known_steps(self) -> tuple[frozenset[str], frozenset[str]]:
        """Every instance name and generate-block label of the design, for
        reading a flattened cell name (#351): those of the VHDL units, as
        pass 1 stores them (:func:`vhdl_name`, #352), and all others, whose
        case counts (#479)."""
        if self._step_names is None:
            names: tuple[set[str], set[str]] = (set(), set())
            for (_kind, name), ids in _definition_items(self.definitions, {NodeKind.INSTANCE}):
                for inst in ids:
                    known = names[self._is_vhdl(inst)]
                    known.add(name)
                    node = self.node_obj.get(inst)
                    for scope in (node.attrs.get("generate") or ()) if node else ():
                        label = str(scope).removesuffix("[]")
                        if label:
                            known.add(label)
            others, vhdl = names
            self._step_names = frozenset(others), frozenset(map(vhdl_name, vhdl))
        return self._step_names

    def _flat_steps(
        self, token: str, names: tuple[frozenset[str], frozenset[str]] | None = None
    ) -> list[list[tuple[str, str]]]:
        """The ways the flattened name *token* splits into cell path steps
        (#351): each step an instance name or generate label of the design
        (or an unnamed ``genblk<n>``), followed by any loop indices
        ``_<n>_`` (``[n]``), the steps joined by ``_``. ``gen_blk_0__u_sync``
        -> ``[("gen_blk", "[0]"), ("u_sync", "")]``; ``u_top_u_sync`` ->
        ``[("u_top", ""), ("u_sync", "")]`` (and ``[("u_top_u_sync", "")]``
        where an instance has that name). At most :data:`MAX_CELL_PATHS`.
        A piece names a VHDL instance or label in any case and any other
        exactly (:func:`sdc_step_matches`, #423, #479), and a step keeps the
        case *token* writes it in, for :meth:`_path_chains` to match: ``m_u``
        does not name ``M/U`` of an SV design. *names* are those a step may have,
        if not :meth:`_known_steps`."""
        known, known_vhdl = names or self._known_steps()
        lowered = vhdl_name(token)
        out: list[list[tuple[str, str]]] = []
        dead: set[int] = set()  # where no split of the rest starts (#417)

        def walk(start: int, above: list[tuple[str, str]]) -> None:
            if start in dead:
                return
            before = len(out)
            for end in range(start + 1, len(token) + 1):
                text = token[start:end]
                if not (
                    text in known
                    or lowered[start:end] in known_vhdl
                    or _UNNAMED_BLOCK_RE.fullmatch(text)
                ):
                    continue
                at, selects = end, ""
                while len(out) < MAX_CELL_PATHS:
                    if at == len(token):
                        out.append([*above, (text, selects)])
                    elif token[at] == "_":
                        walk(at + 1, [*above, (text, selects)])
                    index = _FLAT_SELECT_RE.match(token, at)
                    if index is None:
                        break
                    at, selects = index.end(), f"{selects}[{index[1] or index[2]}]"
            if len(out) == before < MAX_CELL_PATHS:
                dead.add(start)

        walk(0, [])
        return out[:MAX_CELL_PATHS]

    def _flat_readings(self, path: str) -> list[list[tuple[str, str]]]:
        """The cell path steps *path* may stand for when a flattening tool
        folded some of its ``/`` steps (#351): each plain step is read by
        :meth:`_flat_steps`, any other as :func:`_cell_steps` reads it, and
        several may be the one name of an instance (:meth:`_slash_steps`,
        #529). The plain reading (every step one name, as :func:`_cell_steps`
        gives it) is left out: it is tried first. At most
        :data:`MAX_CELL_PATHS`."""
        tokens = path.split("/")
        if not all(tokens):
            return []
        # The readings of the first n tokens.
        upto: list[list[list[tuple[str, str]]]] = [[[]], *([] for _ in tokens)]
        slashed = self._slash_steps(tokens)
        for at, token in enumerate(tokens):
            if _FLAT_TOKEN_RE.fullmatch(token):
                options = self._flat_steps(token)
            else:
                options = [_cell_steps(token) or [(token, "")]]
            ends = [(at + 1, option) for option in options]
            for end, option in [*ends, *slashed.get(at, ())]:
                upto[end] = [*upto[end], *([*r, *option] for r in upto[at])][:MAX_CELL_PATHS]
        plain = [(token, "") for token in tokens]
        return [r for r in upto[-1] if r not in (plain, _cell_steps(path))]

    def _slash_steps(self, tokens: list[str]) -> dict[int, list[tuple[int, list[tuple[str, str]]]]]:
        """Where several of the ``/`` *tokens* of an instance path are the one
        name of an instance that holds the ``/`` (#529), such as ``\\m/u1[0]``,
        which a flattening tool writes for the element ``u1[0]`` of ``m``: by
        the first of them, the end of each such run and the steps it is. The
        backslash is no part of an SV name (IEEE 1800 §5.6.1), so ``m/u1[0]``
        names it, as ``\\m/u1[0]`` and ``m\\/u1[0]`` do; a VHDL extended
        identifier (``\\m/u1\\``) is matched as written (#436). A path with a
        ``\\/`` marks each ``/`` of a name so: ``a\\/b/c`` is ``c`` of
        ``\\a/b``, not ``\\a/b/c``. An index after
        the name is an element's (``\\m/u1`` of ``leaf \\m/u1 [1:0]``). A glob
        matches part by part, so its ``*`` is no ``/``. The first token may
        begin with generate scopes (``g[0].m/u1``)."""
        if self._slash_names is None:
            self._slash_names = defaultdict(list)
            for (_kind, name), ids in _definition_items(self.definitions, {NodeKind.INSTANCE}):
                if "/" in name:
                    for vhdl in sorted({self._is_vhdl(inst) for inst in ids}):
                        self._slash_names[name.count("/") + 1].append((name, vhdl))
        out: dict[int, list[tuple[int, list[tuple[str, str]]]]] = defaultdict(list)
        # The ends of VHDL's extended identifiers are no marks.
        marked = any(t.endswith("\\") and not _FLAT_TOKEN_RE.fullmatch(t) for t in tokens[:-1])
        for count, names in sorted(self._slash_names.items()):
            for at in range(len(tokens) - count + 1):
                labels = tokens[at].split(".")  # or a name that holds the ``.``
                for cut in range(len(labels)):
                    scope = ".".join(labels[:cut])
                    above = (_cell_steps(scope) or [(scope, "")]) if cut else []
                    run = [".".join(labels[cut:]), *tokens[at + 1 : at + count]]
                    for name, vhdl in names:
                        if marked and not vhdl and not all(p.endswith("\\") for p in run[:-1]):
                            continue
                        selects = _slash_name_selects(name, run, vhdl)
                        if selects is not None:
                            out[at].append((at + count, [*above, (name, selects)]))
        return out

    def _ends_in_slash_name(self, path: str) -> bool:
        """Whether the cell path *path* names an instance by a name that holds
        a ``/`` (:meth:`_slash_steps`, #529) and ends like a register's."""
        tokens = path.split("/")
        ends = (
            end == len(tokens) for runs in self._slash_steps(tokens).values() for end, _s in runs
        )
        return any(ends) and any(
            "/" in steps[-1][0] and self._path_chains(steps) for steps in self._flat_readings(path)
        )

    def _slash_glob_chains(self, path: str, binds: _Binds | None) -> list[_Chain]:
        """The instance chains the glob instance *path* names by a name that
        holds a ``/`` (:meth:`_slash_steps`, #529), those *binds* is true for:
        every name it matches is one of the set."""
        if not self._slash_steps(path.split("/")):
            return []
        readings = [r for r in self._flat_readings(path) if any("/" in name for name, _s in r)]
        found = {chain: None for steps in readings for chain in self._path_chains(steps, binds)}
        return list(found)[:MAX_CELL_PATHS]

    def _only_slash_name(self, path: str, steps: list[tuple[str, str]]) -> bool:
        """Whether the plain instance path *path* (*steps*) names no instance
        step by step, though each step is the name of some instance, but does
        by the name of one that holds a ``/`` (#529)."""
        return (
            bool(self._slash_steps(path.split("/")))
            and not self._path_chains(steps)
            and any(map(self._path_chains, self._flat_readings(path)))
        )

    def _record_flat_ambiguous(
        self, ref: UnresolvedRef, path: str, paths: list[str], *, instance: bool = True
    ) -> None:
        """Record an ambiguous flattened name on both warnings (#351) and the
        constraint's (or clock's) ``flat_ambiguous`` attr (#372), keyed by
        the object *path* the constraint names, as its CONSTRAINS edges and
        ``unmatched_names`` see it. The warning names the object's own query
        (``get_cells`` / ``get_pins`` / ``get_nets``) and says "instance
        paths" when the readings name instances, else "paths" (a net, pin
        or register under one, #392). The attr keeps a list for instance
        readings, as since #372, and ``{"paths": [...], "instance": false}``
        for the others, so the ``query cdc`` note says the same (#396)."""
        path = str(ref.attrs.get("net_bits") or path)  # as the command has it (#589)
        key = (ref.src_id, path)
        if key not in self._flat_warned:
            self._flat_warned.add(key)
            node = self.node_obj.get(ref.src_id)
            where = f"{node.file if node else ''}:{ref.line_span[0]}"
            self.flat_ambiguous[ref.src_id][path] = (
                paths if instance else {"paths": paths, "instance": False}
            )
            listed = ", ".join(paths[:MAX_FLAT_LISTED])
            if len(paths) > MAX_FLAT_LISTED:
                listed += f", +{len(paths) - MAX_FLAT_LISTED} more"
            query = str(ref.attrs.get("query", "")) or "cells"
            what = "instance paths" if instance else "paths"
            self.warnings.append(
                f"SDC get_{query} name {path!r} ({where}) reads as {len(paths)} flattened "
                f"{what} ({listed}); it names none of them, so name one by its path"
            )

    def _flat_segments(self, inst_id: str, via: tuple[str, ...]) -> _FlatSegments:
        """:meth:`_inst_flat_segments`, kept: every flattened glob asks for
        those of all instance chains, and a chain for those of its parents.
        Callers share the lists and must not change them."""
        key = (inst_id, via)
        found = self._flat_segment_cache.get(key)
        if found is None:
            if len(self._flat_segment_cache) >= MAX_FLAT_SEGMENTS:
                self._flat_segment_cache.clear()
            found = self._flat_segment_cache[key] = self._inst_flat_segments(inst_id, via)
        return found

    def _inst_flat_segments(self, inst_id: str, via: tuple[str, ...]) -> _FlatSegments:
        """Flattened spelling options for one instance *inst_id* under *via*
        (#373): ``(options, wild_steps, indexed, complete)``. Each option is
        ``(flat_str, steps, is_sentinel)``."""
        node = self.node_obj[inst_id]
        unit_id = self._enclosing_unit_id(inst_id)
        _unit, vhdl = self._unit_name(inst_id)
        env = self._chain_env(unit_id, via)
        gen = [str(s) for s in (node.attrs.get("generate") or ())]
        # An unnamed block is spelt by its §27.6 name (#419).
        implicit = list(node.attrs.get("implicit_blocks") or ())
        names = [s.removesuffix("[]") or _implicit_name(implicit, at) for at, s in enumerate(gen)]
        dims = node.attrs.get("array")
        arr_parts = split_array_dims(dims) or []
        arr_ranges = parse_array_dims(dims, env, ci=vhdl) if dims else None
        loop_count = sum(1 for s in gen if s.endswith("[]"))
        wild_steps: list[tuple[str, str]] = []
        for scope, label in zip(gen, names, strict=True):
            wild_steps.append((label, "[*]" if scope.endswith("[]") else ""))
        wild_steps.append((node.name, "[*]" * len(arr_parts) if arr_parts else ""))
        if loop_count == 0 and not arr_parts:
            seg = "_".join(n for n, _ in wild_steps if n)
            return [(seg, wild_steps, False)], wild_steps, False, True

        resolved_bounds = self._resolve_loop_bounds(node, loop_count, env, vhdl)
        # Collect active (loop_tup, arr_tup, is_sentinel) combinations.
        all_known = all(b is not None for b in resolved_bounds) and (
            arr_ranges is None or all(r is not None for r in arr_ranges)
        )
        combos: list[tuple[tuple[int, ...], tuple[int, ...], bool]] = []
        complete = False
        if all_known:
            loop_b = [b for b in resolved_bounds if b is not None]
            arr_b = [r for r in (arr_ranges or ()) if r is not None]
            total = 1
            for lo, hi in (*loop_b, *arr_b):
                total *= max(0, hi - lo + 1)
            if total <= MAX_ELEMENT_STEPS:
                cond_status, valid_tuples = self._eval_loop_conds(
                    node, resolved_bounds, ["*"] * loop_count, arr_ranges, env, vhdl
                )
                if cond_status == "absent":
                    return [], wild_steps, True, True
                if cond_status == "filtered" and valid_tuples is not None:
                    for tup in valid_tuples:
                        combos.append((tup[:loop_count], tup[loop_count:], False))
                    complete = True
                else:
                    loop_tups = (
                        list(product(*(range(lo, hi + 1) for lo, hi in loop_b))) if loop_b else [()]
                    )
                    arr_tups = (
                        list(product(*(range(lo, hi + 1) for lo, hi in arr_b))) if arr_b else [()]
                    )
                    for lt in loop_tups:
                        for at in arr_tups:
                            combos.append((lt, at, False))
                    complete = cond_status != "unknown"
        if not complete and not combos:
            n_dims = loop_count + len(arr_parts)
            probe_vals = (
                (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, _GLOB_WILD_SENTINEL)
                if n_dims == 1
                else (0, 1, _GLOB_WILD_SENTINEL)
            )
            dim_vals: list[tuple[int, ...]] = []
            for b in (*resolved_bounds, *(arr_ranges or ())):
                if b is not None and b[1] - b[0] + 1 <= 10:
                    dim_vals.append(tuple(range(b[0], b[1] + 1)))
                else:
                    dim_vals.append(probe_vals)
            for tup in product(*dim_vals):
                if len(combos) >= MAX_ELEMENT_STEPS:
                    break
                is_sent = _GLOB_WILD_SENTINEL in tup
                combos.append((tup[:loop_count], tup[loop_count:], is_sent))

        options: list[tuple[str, list[tuple[str, str]], bool]] = []
        for lt, at, is_sent in combos:
            parts: list[str] = []
            steps: list[tuple[str, str]] = []
            li = 0
            for scope, label in zip(gen, names, strict=True):
                if scope.endswith("[]"):
                    v = lt[li]
                    li += 1
                    parts.append(f"{label}_{v}_")
                    steps.append((label, f"[{v}]"))
                else:
                    if label:
                        parts.append(label)
                    steps.append((label, ""))
            if at:
                parts.append(node.name + "".join(f"_{v}_" for v in at))
                steps.append((node.name, "".join(f"[{v}]" for v in at)))
            else:
                parts.append(node.name)
                steps.append((node.name, ""))
            options.append(("_".join(parts), steps, is_sent))
        return options, wild_steps, True, complete

    def _flat_glob_token_matches(self, token: str, binds: _Binds | None = None) -> _FlatMatches:
        """:meth:`_match_flat_glob`, kept for a *token* without *binds*: the
        same name often stands in the SDC of several blocks or corners.
        Callers share the result and must not change it."""
        if binds is not None:
            return self._match_flat_glob(token, binds)
        found = self._flat_glob_cache.get(token)
        if found is None:
            found = self._flat_glob_cache[token] = self._match_flat_glob(token, None)
        return found

    def _match_flat_glob(self, token: str, binds: _Binds | None) -> _FlatMatches:
        """Match a flattened glob *token* (e.g. ``gen_blk_*__u_sync``) against
        design instance chains (#373). Returns ``(by_spelling, step_entries)``,
        where *by_spelling* maps each matched concrete flattened spelling to
        the ``(inst_id, via, display_path)`` chains that spell it, and
        *step_entries* are ``(flat_str, steps)`` pairs (collapsed to ``[*]``
        when every element of an indexed step matched), capped at
        :data:`MAX_CELL_PATHS`. With *binds*, only the chains it is true for
        (#397)."""
        suffix = _glob_literal_suffix(token)
        suffix_low = suffix.lower()
        spelt = dict.fromkeys((token, _flat_indexes(token)))
        by_spelling: dict[str, set[tuple[str, tuple[str, ...], str]]] = defaultdict(set)
        step_entries: list[tuple[str, list[tuple[str, str]]]] = []
        seen_steps: set[tuple[tuple[str, str], ...]] = set()

        all_insts: list[str] = []
        for _key, ids in _definition_items(self.definitions, {NodeKind.INSTANCE}):
            all_insts.extend(ids)
        for inst_id in sorted(set(all_insts)):
            if len(step_entries) >= MAX_CELL_PATHS:
                break
            node = self.node_obj.get(inst_id)
            if node is None or (binds is not None and not binds([(inst_id, (), ())])):
                continue
            unit, vhdl = self._unit_name(inst_id)
            dims = node.attrs.get("array")
            if suffix and not dims:
                nm = vhdl_name(node.name) if vhdl else node.name
                sf = suffix_low if vhdl else suffix
                if "\\" not in nm and not (nm.endswith(sf) or sf.endswith(nm)):
                    continue
            # Climb parent chains (BFS, outermost first in via, depth <= 12).
            vias: list[tuple[str, ...]] = [()]
            frontier: list[tuple[tuple[str, ...], str, bool]] = [((), unit, vhdl)]
            for _depth in range(12):
                if not frontier or len(vias) >= MAX_CELL_PATHS:
                    break
                nxt: list[tuple[tuple[str, ...], str, bool]] = []
                for via, cur_unit, cur_vhdl in frontier:
                    if not cur_unit:
                        continue
                    for parent in sorted(set(self._instances_bound_to(cur_unit, cur_vhdl))):
                        if parent == inst_id or parent in via:
                            continue
                        new_via = (parent, *via)
                        vias.append(new_via)
                        p_unit, p_vhdl = self._unit_name(parent)
                        nxt.append((new_via, p_unit, p_vhdl))
                        if len(vias) >= MAX_CELL_PATHS:
                            break
                frontier = nxt

            for via in vias:
                if len(step_entries) >= MAX_CELL_PATHS:
                    break
                if not via and not node.attrs.get("generate") and not dims:
                    continue  # bare leaf instance: handled by _glob_targets
                chain = (*via, inst_id)
                langs = [self._is_vhdl(m) for m in chain]
                per_inst = [self._flat_segments(m, chain[:idx]) for idx, m in enumerate(chain)]
                if any(not opts for opts, _w, _ix, _c in per_inst):
                    continue
                any_indexed = any(ix for _o, _w, ix, _c in per_inst)
                all_complete = all(c for _o, _w, _ix, c in per_inst)
                wild_all = [step for _o, w, _ix, _c in per_inst for step in w]
                concrete_total = 0
                concrete_matched: list[tuple[str, list[tuple[str, str]]]] = []
                sentinel_matched = False
                for combo in product(*(opts for opts, _w, _ix, _c in per_inst)):
                    flat_str = "_".join(seg for seg, _st, _s in combo)
                    is_sent = any(s for _seg, _st, s in combo)
                    if not is_sent:
                        concrete_total += 1
                    segs = [seg for seg, _st, _s in combo]
                    if any(sdc_flat_name_matches(segs, langs, text) for text in spelt):
                        if is_sent:
                            sentinel_matched = True
                        else:
                            full_steps = [step for _seg, st, _s in combo for step in st]
                            concrete_matched.append((flat_str, full_steps))
                            disp = "/".join(n + sel for n, sel in full_steps)
                            by_spelling[flat_str].add((inst_id, via, disp))
                    if len(concrete_matched) >= MAX_CELL_PATHS:
                        break
                if not concrete_matched and not sentinel_matched:
                    continue
                if any_indexed and (
                    sentinel_matched
                    or (
                        all_complete
                        and concrete_total > 0
                        and len(concrete_matched) == concrete_total
                    )
                ):
                    key = tuple(wild_all)
                    if key not in seen_steps:
                        seen_steps.add(key)
                        rep = concrete_matched[0][0] if concrete_matched else token
                        step_entries.append((rep, wild_all))
                else:
                    for flat_str, full_steps in concrete_matched:
                        key = tuple(full_steps)
                        if key not in seen_steps:
                            seen_steps.add(key)
                            step_entries.append((flat_str, full_steps))
                            if len(step_entries) >= MAX_CELL_PATHS:
                                break
        return by_spelling, step_entries[:MAX_CELL_PATHS]

    def _flat_glob_chains(
        self,
        ref: UnresolvedRef,
        path: str,
        suffix: str = "",
        binds: _Binds | None = None,
    ) -> tuple[list[_Chain], bool]:
        """Resolve a flattened ``get_cells`` *path* containing at least one
        glob token (#373); *suffix*, *binds* and the result as
        :meth:`_flat_lookup` takes and gives them."""
        tokens = path.split("/")
        if len(tokens) == 1:
            by_spelling, step_entries = self._flat_glob_token_matches(tokens[0], binds)
            tried = bool(step_entries) or (
                binds is not None and bool(self._flat_glob_token_matches(tokens[0])[1])
            )
            colliding = [
                entries
                for entries in by_spelling.values()
                if len({(i, v) for i, v, _ in entries}) > 1
            ]
            if colliding:
                paths = sorted({disp for entries in colliding for _i, _v, disp in entries})
                self._record_flat_object(ref, path, suffix, paths)
                return [], True
            out: list[_Chain] = []
            seen: set[_Chain] = set()
            for _rep, steps in step_entries:
                for ch in self._path_chains(steps, binds):
                    if ch not in seen:
                        seen.add(ch)
                        out.append(ch)
                        if len(out) >= MAX_CELL_PATHS:
                            return out, tried
            return out, tried

        # Multi-step `/` path where at least one step is a flattened glob.
        if not all(tokens):
            return [], False
        if binds is None:
            return self._flat_glob_steps(ref, path, suffix, binds, None)
        # The real instances a glob step of a net's, pin's or register's path
        # matches count too (#418): at once where every step names some, else
        # when the flattened readings alone name nothing.
        named = all(map(self._instances_named, tokens))
        if not named:
            found, tried = self._flat_glob_steps(ref, path, suffix, binds, None)
            if found or (ref.src_id, path + suffix) in self._flat_warned:
                return found, tried
        return self._flat_glob_steps(ref, path, suffix, binds, named)

    def _flat_glob_steps(
        self,
        ref: UnresolvedRef,
        path: str,
        suffix: str,
        binds: _Binds | None,
        named: bool | None,
    ) -> tuple[list[_Chain], bool]:
        """:meth:`_flat_glob_chains` for a *path* of several ``/`` steps.
        Unless *named* is ``None``, a glob step also stands for the real
        instances and generate labels it matches (#418), and a name that
        reads both as a real instance and flattened is the real one's where
        that holds the object. With *named* true (every step names some
        instance) an exact step names its instance only (#351)."""
        # (spelling, steps, the positions read as flattened)
        readings: list[tuple[str, list[tuple[str, str]], frozenset[int]]]
        readings = [("", [], frozenset())]
        for at, token in enumerate(path.split("/")):
            flat = frozenset({at})
            opts: list[tuple[str, list[tuple[str, str]], frozenset[int]]]
            if _is_glob_name(token) and _FLAT_GLOB_TOKEN_RE.fullmatch(token):
                opts = [(op, os, flat) for op, os in self._flat_glob_token_matches(token)[1]]
                if named is not None:
                    shared = sorted({op for op, _os, _f in opts if self._instances_named(op)})
                    whole = _cell_steps(token) or [(token, "")]
                    real = [(token, whole), *((op, [(op, "")]) for op in shared)]
                    opts = [*((op, os, frozenset[int]()) for op, os in real), *opts]
            elif named:
                opts = [(token, [(token, "")], frozenset())]
            elif _FLAT_TOKEN_RE.fullmatch(token):
                opts = [(token, os, flat) for os in self._flat_steps(token)]
            else:
                opts = [(token, _cell_steps(token) or [(token, "")], flat)]
            readings = [
                (f"{rp}/{op}" if rp else op, [*rs, *os], rf | of)
                for rp, rs, rf in readings
                for op, os, of in opts
            ][:MAX_CELL_PATHS]
        # Per spelling, its readings: (display path, flattened positions, chains).
        by_flat: dict[str, dict[frozenset[_Chain], tuple[str, frozenset[int], list[_Chain]]]] = (
            defaultdict(dict)
        )
        tried = False
        for flat_key, steps, flats in readings:
            chains = self._path_chains(steps)
            if not chains:
                continue
            tried = True
            if binds is not None and not binds(chains):
                continue  # the object is not under this reading (#397)
            disp = "/".join(n + sel for n, sel in steps)
            by_flat[flat_key].setdefault(frozenset(chains), (disp, flats, chains))
        out: dict[_Chain, None] = {}
        paths: set[str] = set()
        for same in by_flat.values():
            # Of the readings of one name, a real one wins over the same with
            # more of its steps flattened.
            kept = [
                (disp, chains)
                for disp, flats, chains in same.values()
                if not any(other < flats for _disp, other, _chains in same.values())
            ]
            if len(kept) > 1:
                paths.update(disp for disp, _chains in kept)
            for _disp, chains in kept:
                out.update(dict.fromkeys(chains))
        if paths:
            self._record_flat_object(ref, path, suffix, sorted(paths))
            return [], True
        return list(out)[:MAX_CELL_PATHS], tried

    def _flat_chains(self, ref: UnresolvedRef, path: str) -> list[_Chain]:
        """The instance chains (:meth:`_path_chains`) the ``get_cells`` name
        *path* names when read as a flattened netlist name (#351, #373), when
        exactly one reading (:meth:`_flat_readings`) names any. A name more
        than one reading matches names none of them, with a warning listing
        the readings; ``[]`` then, and when none matches."""
        return self._flat_lookup(ref, path)[0]

    def _flat_lookup(
        self,
        ref: UnresolvedRef,
        path: str,
        suffix: str = "",
        binds: _Binds | None = None,
    ) -> tuple[list[_Chain], bool]:
        """:meth:`_flat_chains` for *path*, and whether any reading names an
        instance chain at all. *path* is the instance prefix of a net, pin
        or register object when *suffix* (the rest of the object, from its
        separator on: ``/n``, ``/q_reg/D``) is given; the warning and
        ``flat_ambiguous`` then name the whole object and its readings
        (#392). With *binds* (true for chains under which the object's net,
        pin, port or register exists), only those readings count (#397):
        exactly one is the object's, none names no object (no warning), and
        several are listed as the object's readings."""
        glob = any(_is_glob_name(t) and _FLAT_GLOB_TOKEN_RE.fullmatch(t) for t in path.split("/"))
        if glob and not _has_glob(path):
            # ``g[12]_u`` is a name with the index 12 before it is a glob (#530).
            glob = not any(map(self._path_chains, self._flat_readings(path)))
        if glob:
            named, tried = self._flat_glob_chains(ref, path, suffix, binds)
            if named or (ref.src_id, path + suffix) in self._flat_warned:
                return named, tried
            named = self._slash_glob_chains(path, binds)
            return named, tried or bool(named)
        matched: dict[frozenset[_Chain], list[tuple[str, str]]] = {}
        found: list[_Chain] = []
        tried = False
        for steps in self._flat_readings(path):
            chains = self._path_chains(steps)
            if not chains:
                continue
            tried = True
            if binds is not None and not binds(chains):
                continue  # the object is not under this reading (#397)
            if frozenset(chains) not in matched:
                matched[frozenset(chains)] = steps
                found = chains
        if len(matched) <= 1:
            return found, tried
        paths = sorted("/".join(_shown_step(*step) for step in steps) for steps in matched.values())
        self._record_flat_object(ref, path, suffix, paths)
        return [], True

    def _record_flat_object(
        self, ref: UnresolvedRef, path: str, suffix: str, paths: list[str]
    ) -> None:
        """:meth:`_record_flat_ambiguous` for the instance *path* readings
        *paths*, or, with a *suffix*, for the object below it (#392)."""
        if suffix:
            self._record_flat_ambiguous(
                ref, path + suffix, [p + suffix for p in paths], instance=False
            )
        else:
            self._record_flat_ambiguous(ref, path, paths)

    def _resolve_cell_path(self, ref: UnresolvedRef) -> bool:
        """Resolve a ``get_cells`` object that names an instance by a
        hierarchical path or an element (#343): ``u_top/u_sync``,
        ``u_a/u_b/u_sync`` (``-hierarchical`` too), ``u_arr[1]``,
        ``u_arr[1]/u_sync``, ``gen_blk[0].u_sync``, ``gen_blk[0]/u_sync``,
        Quartus ``gen_blk:0:u_sync``, or a path using ``set_hierarchy_separator``
        / ``[sdc] hierarchy_separator`` (#373).
        Each instance the path's last step names, whose generate blocks and
        parent instances (by the units they instantiate) match the steps
        above it, gets one edge per matching chain: ``via``, the parent
        instances (outermost first), when there are any, and ``element``
        when a step names only some elements of an array or loop. False for
        a path that matches nothing, which emits nothing, as before."""
        sep = self._ref_sep(ref)
        steps = _cell_steps(ref.target_name, sep=sep)
        found = self._path_chains(steps) if steps is not None else []
        if not found:
            found = self._flat_chains(ref, ref.target_name)  # a flattened name (#351)
        glob = _is_glob(ref.target_name.replace("[*]", "").replace("(*)", ""))
        if len(found) == 1:
            confidence = CONFIDENCE_UNIQUE_MATCH if glob else CONFIDENCE_RESOLVED
        else:
            confidence = CONFIDENCE_AMBIGUOUS
        for inst, via, sels in found[:MAX_CELL_PATHS]:
            extra: dict[str, Any] = {}
            if via:
                extra["via"] = list(via)
            extra.update(_element_attrs(sels))
            self._emit(ref, inst, confidence, extra=extra or None)
        return bool(found)

    def _resolve_sep_pin_path(
        self, ref: UnresolvedRef, kinds: tuple[NodeKind, ...], sep: str
    ) -> bool:
        """Resolve a ``get_pins`` / ``get_nets`` object written with a
        configured non-``/`` hierarchy separator or Quartus ``:`` (#373) by
        binding the leaf signal/port under the resolved instance chain ``via``.
        Where the steps name no instance, its path may be a flattened name
        (``w_x_y:s``, #417), as :meth:`_resolve_net_path` reads one."""
        parts = split_sdc_path(ref.target_name, sep)
        if len(parts) < 2:
            return False
        leaf_raw = parts[-1]
        inst_path = ref.target_name[: -(len(leaf_raw) + 1)]
        if not inst_path:
            return False
        steps = _cell_steps(inst_path, sep=sep) or [(inst_path, "")]
        leaf = _pin_leaf(leaf_raw)
        found = self._path_chains(steps)
        if not found:
            exact = not _has_glob(leaf) and not any(_is_glob_step(name) for name, _sel in steps)
            if exact and self._names_entity_instance(ref.target_name, leaf_raw, sep):
                return False  # no flattened name, but Quartus's of an instance (#478)
            nets = self._nets_called(kinds, leaf)
            found, _tried = self._flat_lookup(
                ref,
                inst_path,
                ref.target_name[len(inst_path) :],
                lambda chains: bool(self._bind_units(chains, nets)),
            )
        if not found:
            return False
        glob = _is_glob(leaf) or _is_glob(inst_path.replace("[*]", ""))
        return self._emit_net_pairs(ref, kinds, found, leaf, glob, _every_copy(steps))

    def _resolve_net_path(
        self, ref: UnresolvedRef, kinds: tuple[NodeKind, ...], sep: str
    ) -> bool | None:
        """Resolve a ``get_nets`` / ``get_pins`` object whose ``/`` instance
        path only #343's reading of a ``get_cells`` path matches (#388): an
        indexed step (``u[1]/a_q``, ``u[*]/a_q``), a generate scope
        (``g[2].on.u/a_q``, ``g[*].on.u/a_q``) or a flattened name
        (``g_2__on_u/a_q``, #351). The leaf binds the net (or pin) declared
        in the unit each matching chain's last instance instantiates, through
        :meth:`_emit_net_pairs`, as the Quartus ``u:1:a_q`` form does (#373,
        #387). False for a plain instance path (``u1/a_q``), read by its
        leaf name as before, and when no chain or net matches; ``None``
        (nothing emitted) for an indexed path no chain matches (an index out
        of range, an absent loop iteration), which names no net rather than
        an instance whose name a glob reading of ``[1]`` happens to match,
        and for a path with a step that names nothing
        (:meth:`_names_nothing`, #424) or a glob under none of whose readings
        the net exists (:meth:`_glob_path_chains`, #418)."""
        inst_path, _slash, leaf_raw = ref.target_name.rpartition("/")
        if not inst_path or not leaf_raw:
            return False
        steps = _cell_steps(inst_path, sep=sep) or [(inst_path, "")]
        indexed = any(selects for _name, selects in steps)
        plain = (
            "." not in inst_path
            and not indexed
            and all(self._instances_named(name) for name, _selects in steps)
            and not self._only_slash_name(inst_path, steps)
        )
        glob_path = any(_is_glob_step(name) for name, _selects in steps)
        if plain and not glob_path:
            return False  # a plain instance path: matched by its leaf (#222)
        misses = self._indexes_nothing(inst_path, steps)
        leaf = _pin_leaf(leaf_raw)
        found: list[_Chain] | None
        if glob_path:
            signals = self._leaf_signals(kinds, leaf)
            found = self._glob_path_chains(ref, inst_path, steps, signals, plain)
            if not found:
                return None if misses or found is not None else False
        else:
            found = self._path_chains(steps) if len(steps) > 1 or indexed else []
        if not found:  # a flattened name (#351), warned about as the object (#392)
            signals = self._leaf_signals(kinds, leaf)
            found, tried = self._flat_lookup(
                ref,
                inst_path,
                ref.target_name[len(inst_path) :],
                lambda chains: bool(self._bind_register_chains(chains, signals)),
            )
            if not found:
                # No reading holds the object, or several do (#397), or a
                # step of the path names nothing (#424): it names no net, so
                # it is not read again by its leaf name.
                missed = misses or tried or self._names_nothing(ref, inst_path, steps)
                return None if missed else False
        # A step's index is not a glob, a ``*`` element is, as Quartus
        # ``u:1`` / ``u:*`` read (#373).
        glob = _is_glob(leaf) or any(
            _is_glob(name) or "*" in selects or "?" in selects for name, selects in steps
        )
        if self._emit_net_pairs(ref, kinds, found, leaf, glob, _every_copy(steps)):
            return True
        return None if misses else False

    def _nets_called(self, kinds: tuple[NodeKind, ...], leaf: str) -> _NetUnits:
        """:meth:`_leaf_signals` by unit (:meth:`_by_unit`), memoised: the
        names of one SDC file share their leaves (#417)."""
        key = (kinds, leaf)
        if key not in self._net_units:
            self._net_units[key] = self._by_unit(self._leaf_signals(kinds, leaf))
        return self._net_units[key]

    def _resolve_folded_net(
        self, ref: UnresolvedRef, kinds: tuple[NodeKind, ...], sep: str
    ) -> bool:
        """Resolve a ``get_nets`` / ``get_pins`` object whose instance path is
        folded into the net's own name (#417), the net form of
        :meth:`_resolve_folded_register`: ``m_u_a_q``, ``m/u_a_q``,
        ``u_1__a_q`` and ``g_0__u_a_q`` for the net ``a_q`` of ``m/u``,
        ``u[1]`` and ``g[0].u``. The last step splits at each ``_``
        (:func:`_folds`) into an instance path :meth:`_flat_steps` reads,
        below the object's own path, and a net or port of the unit there.

        A real net, port or instance the name reaches as written wins
        (:meth:`_names_real_net`, #351), so this binds only a name that names
        nothing else. One reading that holds the net (#397) is bound, with
        the ``via`` and ``element`` of its chain; several are ambiguous, with
        the warning. A glob is a set of names (#418), so its readings are
        compared per flattened name. False (nothing emitted) when no reading
        holds the net: the object is read as before."""
        if (ref.src_id, ref.target_name) in self._flat_warned:
            return False  # its path is ambiguous already
        leaf_raw = split_sdc_path(ref.target_name, sep)[-1]
        prefix = ref.target_name[: -len(leaf_raw) - 1]
        name = _pin_leaf(leaf_raw)
        folds = _folds(name)
        if not folds:
            return False
        path = (_cell_steps(prefix, sep=sep) or [(prefix, "")]) if prefix else []
        glob_path = any(_is_glob_step(step) for step, _selects in path)
        glob = glob_path or _has_glob(name)
        readings: list[_FoldedNet] = []
        every = _every_copy(path)
        globbed: set[_NetPair] = set()  # those a glob instance path names (#477)
        for real, prefixes in self._folded_prefixes(prefix, path, glob_path):
            # The instances a real glob path names: each is a name of its own.
            tops = {(*via, inst) for inst, via, _s in self._path_chains(path)} if real else ()
            for head, leaf in folds:
                found = self._folded_readings(kinds, prefixes, head, leaf)
                if found is None:
                    return False
                readings += found
                if every or _has_glob(head) or "[*]" in head:
                    globbed.update(pair for reading in found for pair in reading.pairs)
            if readings:
                break
        if not readings or self._names_real_net(ref, kinds, prefix, name, sep, glob):
            return False
        # Per flattened name (one, for an exact object) its readings: the
        # nets each binds, and how it reads.
        names: dict[str, dict[frozenset[_NetPair], str]] = defaultdict(dict)
        refused: set[str] = set()
        for scope, below, leaf, shown, pairs in readings:
            if not glob:
                names[""].setdefault(frozenset(pairs), f"{shown}/{leaf}")
                continue
            held: dict[tuple[str, str], set[_NetPair]] = defaultdict(set)
            for pair in pairs:
                chain = (*pair[2], pair[1])
                top = next((chain[:n] for n in range(len(chain)) if chain[:n] in tops), ())
                net = self.node_obj[pair[0]].name
                spelt = f"{scope}/{_flat_spelling(below)}_{net}"
                held["\0".join((*top, spelt)), net].add(pair)
            for (spelt, net), same in held.items():
                names[spelt].setdefault(frozenset(same), f"{shown}/{net}")
                flat = len(below) > 1 or bool(below[0][1])
                if flat and not prefix and len({pair[1:3] for pair in same}) > 1:
                    refused.add(f"{shown}/{net}")  # as :meth:`_flat_glob_chains`
        for same_name in _by_flat_name(names):
            if len(same_name) > 1:
                refused.update(same_name.values())
        if refused:
            bits = leaf_raw[len(name) :]
            paths = sorted(shown + bits for shown in refused)
            self._record_flat_ambiguous(ref, ref.target_name, paths, instance=False)
            return True
        bound = {pair for reading in readings for pair in reading.pairs}
        self._emit_pairs(ref, sorted(bound, key=lambda pair: pair[:3]), glob or every, globbed)
        return True

    def _folded_readings(
        self,
        kinds: tuple[NodeKind, ...],
        prefixes: list[tuple[str, list[tuple[str, str]]]],
        head: str,
        leaf: str,
    ) -> list[_FoldedNet] | None:
        """The readings of a folded net (#417) split into the flattened name
        *head* and the net *leaf*, below each of *prefixes*
        (:meth:`_folded_prefixes`), that hold the net; ``None`` for an exact
        *head* that reads in more ways than are tried
        (:data:`MAX_CELL_PATHS`), so another may hold it too."""
        out: list[_FoldedNet] = []
        units = self._nets_called(kinds, leaf)
        if not units:
            return out  # before the path is read: most names end here

        def binds(chains: list[_Chain]) -> bool:
            return bool(self._bind_units(chains, units))

        heads = self._folded_heads(head, binds)
        if not _has_glob(head) and len(heads) * len(prefixes) >= MAX_CELL_PATHS:
            return None
        for (scope, above), below in product(prefixes, heads):
            steps = [*above, *below]
            pairs = self._bind_units(self._path_chains(steps, binds), units)
            if pairs:
                shown = "/".join(name + selects for name, selects in steps)
                out.append(_FoldedNet(scope, below, leaf, shown, pairs))
        return out

    def _folded_prefixes(
        self, prefix: str, path: list[tuple[str, str]], glob: bool
    ) -> Iterator[tuple[bool, list[tuple[str, list[tuple[str, str]]]]]]:
        """The readings of the instance path *prefix* (*path*, as
        :func:`_cell_steps` reads it) above a folded net (#417), as
        ``(real, [(flattened name, steps), ...])``, the real ones first: a
        path that names an instance is read so only (#351), but a *glob* one
        is read as the flattened names it matches too, when nothing real
        holds the net (#418)."""
        if not prefix:
            yield False, [("", [])]
            return
        if glob:
            yield True, [("", path)]
        elif self._path_chains(path):
            yield False, [("", path)]
            return
        else:
            # A generate scope (``g[0]/u_a_q``), or a flattened name.
            yield False, [("", steps) for steps in (path, *self._flat_readings(prefix))]
            return
        readings: list[tuple[str, list[tuple[str, str]]]] = [("", [])]
        for token in prefix.split("/"):
            if not _FLAT_GLOB_TOKEN_RE.fullmatch(token):
                options = [_cell_steps(token) or [(token, "")]]
            elif _has_glob(token):
                options = [steps for _name, steps in self._flat_glob_token_matches(token)[1]]
            elif self._instances_named(token):
                options = [[(token, "")]]
            else:
                options = self._flat_steps(token)
            readings = [
                (f"{name}/{_flat_spelling(steps)}", [*above, *steps])
                for name, above in readings
                for steps in options
            ][:MAX_CELL_PATHS]
        yield False, readings

    def _folded_heads(self, head: str, binds: _Binds) -> list[list[tuple[str, str]]]:
        """The instance paths the flattened name *head* of a folded net
        (#417) reads as; for a glob, those of the names it matches that hold
        the net (*binds*)."""
        if not _has_glob(head):
            return self._flat_steps(head)
        own = {
            self.node_obj[inst].name
            for inst in self._instances_named(head)
            if binds([(inst, (), ())])
        }
        matched = self._flat_glob_token_matches(head, binds)[1]
        return [*([(name, "")] for name in sorted(own)), *(steps for _name, steps in matched)]

    def _names_real_net(
        self,
        ref: UnresolvedRef,
        kinds: tuple[NodeKind, ...],
        prefix: str,
        name: str,
        sep: str,
        glob: bool,
    ) -> bool:
        """Whether the object *ref* (the net *name* under the instance path
        *prefix*) names a real net, port or instance as written, so its name
        is not read as a folded net (#417, #351): with no path, a net of that
        name in any module, as the object binds it; under one, a net of the
        units the path reaches, or a black-box cell, whose pins only the
        analyses know (:meth:`_names_real_pin`); and an instance the name
        reaches from its scope (#415), also by Quartus's ``entity:instance``
        name (#478). A *glob* names nets only (#418)."""
        if not prefix and self._leaf_signals(kinds, name):
            return True
        if not glob:
            steps = _cell_steps(ref.target_name, sep=sep) or [(ref.target_name, "")]
            if self._path_chains(steps):
                return True
            if self._names_entity_instance(
                ref.target_name, ref.target_name[len(prefix) + 1 :], sep
            ):
                return True
        return bool(prefix) and self._names_real_pin(ref, prefix, name, sep)

    def _leaf_signals(self, kinds: tuple[NodeKind, ...], leaf: str) -> list[str]:
        """The nodes of *kinds* named *leaf* (a glob matches), anywhere, a
        VHDL one in any case (:func:`sdc_step_matches`, #423); not a net in a
        generate block, which is named with its scope (:meth:`_unscoped`, #476)."""
        find = self._glob_targets if _is_glob_name(leaf) else self._defined
        found = find(kinds, leaf)
        return found if NodeKind.INSTANCE in kinds else self._unscoped(found)

    def _emit_net_pairs(
        self,
        ref: UnresolvedRef,
        kinds: tuple[NodeKind, ...],
        found: list[tuple[str, tuple[str, ...], _Selects]],
        leaf: str,
        glob: bool,
        every: bool,
    ) -> bool:
        """Bind the leaf *leaf* of a ``get_nets`` / ``get_pins`` path to
        the nets of *kinds* declared in the unit each instance chain in
        *found* instantiates, one edge each with ``via`` the chain down to
        that instance and ``element`` / ``selects`` when the path names only
        some elements (#373, #387, #388); *glob* when the path is a glob,
        for the confidence, and *every* when its instance path is
        (:func:`_every_copy`). False when none binds."""
        pairs = self._bind_register_chains(found, self._leaf_signals(kinds, leaf))
        if pairs:
            self._emit_pairs(ref, pairs, glob, set(pairs) if every else ())
        return bool(pairs)

    def _emit_pairs(
        self, ref: UnresolvedRef, pairs: list[_NetPair], glob: bool, every: Container[_NetPair]
    ) -> None:
        """Emit one edge per net of *pairs*, with the chain naming it;
        *every* holds those a glob in the instance path names, with every
        other instance it matches (:func:`_leaf_glob`)."""
        confidence = (
            (CONFIDENCE_UNIQUE_MATCH if glob else CONFIDENCE_RESOLVED)
            if len(pairs) == 1
            else CONFIDENCE_AMBIGUOUS
        )
        for pair in pairs:
            sig, inst, via, sels = pair
            extra: dict[str, Any] = {"via": [*via, inst]}
            extra.update(_element_attrs(sels))
            extra.update(_leaf_glob(ref, pair in every))
            self._emit(ref, sig, confidence, extra=extra)

    def _block_signals(self) -> list[str]:
        """The SIGNAL nodes in generate blocks, sorted."""
        if isinstance(self.definitions, dict):
            found = _definition_items(self.definitions, {NodeKind.SIGNAL})
            ids = {i for _key, nets in found for i in nets}
        else:
            ids = self.definitions.in_blocks()
        return sorted(i for i in ids if self.node_obj[i].attrs.get("blocks"))

    def _block_paths(self) -> BlockPaths:
        """The nets in generate blocks, as an SDC path names them (#476)."""
        if self._blocks is None:
            from hdl_kgraph.graph.block_paths import BlockPaths

            self._blocks = BlockPaths(self)
        return self._blocks

    def _resolve_constrains(self, ref: UnresolvedRef) -> None:
        """Resolve a CONSTRAINS ref (an SDC object query) to design nodes, as
        :meth:`_resolve_object` reads it. A false path's ``get_nets`` name that names
        nothing and ends in Design Compiler's bits (``a_q_3_``) is read once more as the
        bit of a vector or an array (``a_q[3]``, #589), as ``a_q_reg_3_`` is. Bits with a
        glob (``a_q[1?]``, ``a_q_reg_?_``, #705) are read as ``[*]``; the analyses read
        from the command which ones they are."""
        self._object_edges = []
        query = str(ref.attrs.get("query") or "")
        role = self._object_role(ref) if query in ("cells", "pins", "nets", "ports") else None
        if role in ("from", "through", "to", CASE_ROLE):
            name = every_bit(query, ref.target_name, str(role), self._ref_sep(ref))
            if name is not None:
                self._resolve_object(
                    replace(ref, target_name=name, attrs={**ref.attrs, "net_bits": ref.target_name})
                )
                return
        self._resolve_object(ref)
        name = _net_bits(ref.target_name) if ref.attrs.get("query") == "nets" else None
        if name is None or self._object_role(ref) not in ("from", "through", "to"):
            return  # no false path
        if (ref.src_id, ref.target_name) in self._flat_warned or self._net_as_written(ref):
            return
        self._resolve_object(
            replace(ref, target_name=name, attrs={**ref.attrs, "net_bits": ref.target_name})
        )

    def _net_as_written(self, ref: UnresolvedRef) -> bool:
        """Whether the ``get_nets`` object *ref*, just resolved, names a net as
        it is written. ``u/a_q_3_`` is matched by its leaf, so its edges can all
        lead to an ``a_q_3_`` of a unit that ``u`` is no instance of."""
        path, _slash, leaf = ref.target_name.rpartition("/")
        if not self._object_edges or not path or any(self._object_edges):
            return bool(self._object_edges)
        steps = _cell_steps(path, sep=self._ref_sep(ref)) or [(path, "")]
        signals = self._leaf_signals(_CONSTRAINS_QUERY_KINDS["nets"], leaf)
        return bool(self._bind_register_chains(self._path_chains(steps), signals))

    def _resolve_object(self, ref: UnresolvedRef) -> None:
        """Resolve the object name of a CONSTRAINS *ref* to design nodes.

        Exact unique match resolves at 1.0; a glob's unique match at 0.8 and a
        glob/exact tie at 0.6 (ROADMAP M10). An object the design never declares
        is skipped, not stubbed — a constraint may legitimately name a pin that
        this RTL slice does not contain, and inventing a node would mislead.
        """
        query = str(ref.attrs.get("query", ""))
        sep = self._ref_sep(ref)
        if self._reads_as_entity(ref, query, sep):
            return  # Quartus's name of another instance (#513)
        if self._block_paths().resolve(ref, query, sep):
            return  # a net or register in a generate block (#476)
        if self._resolve_register(ref, query):
            return
        kinds = _CONSTRAINS_QUERY_KINDS.get(query, _CONSTRAINS_DEFAULT_KINDS)
        if query in ("pins", "nets"):
            if (sep != "/" and sep in ref.target_name) or ":" in ref.target_name:
                if self._resolve_sep_pin_path(ref, kinds, sep):
                    return
                folded = self._resolve_folded_net(ref, kinds, sep)  # #417
                if folded or len(split_sdc_path(ref.target_name, sep)) >= 2:
                    return
            else:
                # An element, generate scope or flattened path (#388), or one
                # folded into the net's name (#417).
                done = self._resolve_net_path(ref, kinds, sep)
                if done or self._resolve_folded_net(ref, kinds, sep) or done is None:
                    return
            name = _pin_leaf(ref.target_name)
        elif query == "ports":
            name = _port_name(ref.target_name)
        else:
            name = ref.target_name
        indexed = query == "cells" and drop_bit_select(name) != name
        if indexed and self._resolve_cell_path(ref):
            return  # an element of an array, never a glob class (#474)
        if _is_glob_name(name):
            matches = self._unscoped(self._glob_targets(kinds, name))
            if not matches:
                if query == "cells" and not indexed:
                    self._resolve_cell_path(ref)  # #343
                return
            confidence = CONFIDENCE_UNIQUE_MATCH if len(matches) == 1 else CONFIDENCE_AMBIGUOUS
            for target in matches:
                self._emit(ref, target, confidence)
            return
        candidates = self._unarrayed(name, self._unscoped(self._defined(kinds, name)))
        if not candidates:
            if query == "cells" and not indexed:
                self._resolve_cell_path(ref)  # a hierarchical path (#343)
            return  # constraint names an object absent from this design: skip
        confidence = CONFIDENCE_RESOLVED if len(candidates) == 1 else CONFIDENCE_AMBIGUOUS
        for target in candidates:
            self._emit(ref, target, confidence)

    def _unscoped(self, ids: list[str]) -> list[str]:
        """*ids* less the instances (#401), nets and registers (#476) declared
        in a generate block of their unit: a plain name ``u`` names the
        instance ``u`` of the unit's own scope, as a timing tool reads it; one
        in a generate block is named with its scope (``g.u``, ``g/u``,
        ``g[0].u``, :meth:`_resolve_cell_path`, #343, #394). A database from
        before #476 records no scope for a net."""
        return [
            i
            for i in ids
            if not (
                (node := self.node_obj.get(i)) is not None
                and node.kind in (NodeKind.INSTANCE, NodeKind.SIGNAL)
                and node.attrs.get("generate")
            )
        ]

    def _unarrayed(self, name: str, ids: list[str]) -> list[str]:
        """*ids* less the instance arrays, for the plain name *name*
        (:func:`~hdl_kgraph.graph.clocks.unindexed_array_step`, #427):
        ``get_cells u`` names no element of ``leaf u [1:0]``, as a timing
        tool reads it; ``u[*]`` / ``u[1]`` (:meth:`_resolve_cell_path`) and a
        glob do."""
        return [
            i
            for i in ids
            if not (
                (node := self.node_obj.get(i)) is not None
                and node.kind is NodeKind.INSTANCE
                and unindexed_array_step(name, bool(node.attrs.get("array")))
            )
        ]

    def _canonical_file_target(self, target: str) -> str:
        """Map a file-ref target onto the build-root relpath keyspace (#164);
        see :func:`canonical_file_target`."""
        return canonical_file_target(target, self.root)

    def _resolve_file_ref(self, ref: UnresolvedRef) -> None:
        """Resolve a script file reference (M10) to a FILE node by relpath.

        ``target_name`` is normalized to the build-root POSIX relpath keyspace
        (an in-tree absolute path is canonicalized by
        :meth:`_canonical_file_target`, #164). It binds to the existing
        ``file:`` node when that file is part of the build; otherwise the script
        references a file outside the analyzed set (a generated or out-of-tree
        source), which materializes as an ``unresolved:file:`` stub — a distinct
        id, so it never shadows a real FILE node.

        ``REFERENCES_FILE`` points script → file. ``GENERATED_FROM`` points the
        *generated* file → its generator (the script), so it is emitted reversed.
        """
        rel = self._canonical_file_target(ref.target_name)
        file_id = file_node_id(rel)
        if file_id not in self.node_obj:
            file_id = self._ensure_stub(NodeKind.FILE, rel, rel.rsplit("/", 1)[-1])
        if ref.edge_kind is EdgeKind.GENERATED_FROM:
            attrs = {k: v for k, v in ref.attrs.items() if v is not None}
            attrs["line_span"] = ref.line_span
            self._emit_edge(file_id, ref.src_id, ref.edge_kind, CONFIDENCE_RESOLVED, attrs)
        else:
            self._emit(ref, file_id, CONFIDENCE_RESOLVED)

    def _derive_port_dataflow(
        self,
        ref: UnresolvedRef,
        port: Node,
        confidence: float,
        actual_text: str,
        names: HierNames | None = None,
        among: list[list[list[Any]]] | None = None,
    ) -> None:
        """Instance-level DRIVES/READS from a resolved CONNECTS binding; with *names*
        if the actual names a net by its path (#571). *among*: the `ifdef branches that
        make it, any of them, if not those of *ref* (#720)."""
        direction = str(port.attrs.get("direction", ""))
        flows = _PORT_DIRECTION_FLOW.get(direction)
        if flows is None or not actual_text or actual_text == ".*":
            return
        vhdl = self._src_language(ref) is Language.VHDL
        lexed = _lex_identifiers(actual_text, vhdl)
        plain = len(lexed) == 1 and lexed[0] == actual_text.strip()
        if vhdl and plain and not is_extended(lexed[0]):
            actual_text = lexed[0].rpartition(".")[2]  # ``work.pk.v`` is ``v`` (#573)
        # What the text does not name as such: an escaped name, a net that a
        # function called in it reads (#520).
        facts = ref.attrs.get("expr_facts") or {}
        said = {*facts.get("data", ()), *facts.get("index", ())}
        by_path = external_path if vhdl else is_hier_name
        paths = {name for name in (lexed if vhdl else said) if by_path(name)}
        given = actual_text
        if paths and not vhdl:  # the words of the text are not the names it holds
            lexed = []
            actual_text = _own_path(actual_text, paths)
        implied = said.difference(lexed)
        identifiers = [*lexed, *sorted(implied)]
        if not identifiers:
            return  # a constant actual: no dataflow
        unit_id = self._enclosing_unit_id(ref.src_id)
        if unit_id is None:
            return
        paths = {name for name in paths if self._by_path(unit_id, name)}
        if paths and names is None:
            last = self._last_match

            def resolve(names: HierNames) -> None:
                held, self._last_match = self._last_match, last
                self._derive_port_dataflow(ref, port, confidence, given, names)
                self._last_match = held

            self._wait(resolve)
            return
        base = confidence if len(identifiers) == 1 else min(confidence, CONFIDENCE_AMBIGUOUS)
        if len(flows) > 1:  # inout: direction is a guess either way
            base = min(base, CONFIDENCE_AMBIGUOUS)
        # Where a function called in it reads a name in other blocks (#476).
        called: dict[str, list[list[int] | None]] = ref.attrs.get("call_blocks") or {}
        self._meant_in = {}
        resolved = [
            (
                name,
                *(
                    self._path_target(names, unit_id, name, ref.src_id)
                    if names is not None and name in paths
                    else self._scoped_signal_target(
                        unit_id, vhdl_name(name) if vhdl else name, ref, blocks
                    )
                ),
            )
            for name in identifiers
            for blocks in called.get(name, [None])
        ]
        meant_in = self._meant_in
        static_base = (
            None if vhdl else self._static_select_base(unit_id, ref, actual_text, resolved)
        )
        array_sliced = (
            None
            if vhdl or static_base is not None
            else self._array_sliced_base(ref, port, unit_id, actual_text, resolved)
        )
        if paths and not vhdl and actual_text not in paths and not (static_base or array_sliced):
            actual_text = given  # ``top.p.q[i]``: the facts are found by the written text
        # The `ifdef branches that make the connection, any of them (#639).
        branches = [ref.attrs["branches"]] if ref.attrs.get("branches") else []
        if among is not None:
            branches = among
        elif branches and self._last_match is not None:
            branches += self._last_match[3].get(id(ref), [])
        for name, targets, cap in resolved:
            for target in targets:
                attrs: dict[str, Any] = {
                    "via_port": port.name,
                    "derived": "connects",
                    "expr_text": actual_text,
                    "line_span": ref.line_span,
                }
                if name == static_base or target == array_sliced:
                    attrs["select"] = "static"
                # ... with those in which the name means this net (#476).
                here = {read_branches(b) for b in branches} or {()}
                if target in meant_in:
                    here = _with_branches(here, meant_in[target])
                    attrs["branches"] = [stored_branches(b) for b in sorted(here)]
                elif branches:
                    attrs["branches"] = branches
                for kind in flows:
                    if name in implied and kind is EdgeKind.DRIVES and name not in facts["data"]:
                        continue
                    self._emit_edge(
                        ref.src_id, target, kind, min(base, cap, ref.confidence), dict(attrs)
                    )

    def _array_sliced_base(
        self,
        ref: UnresolvedRef,
        port: Node,
        unit_id: str,
        actual_text: str,
        resolved: list[tuple[str, list[str], float]],
    ) -> str | None:
        """The actual net id when an SV instance array port connection slices
        the actual per element (IEEE 1800 §23.3.3.5, #369): the instance has a
        known ``array`` element count ``N > 1``, the actual is a single bare
        signal/port whose resolved width equals ``N * formal_width``. Equal-
        width broadcasts (``actual_width == formal_width``) return ``None`` so
        they stay shared net aliases."""
        inst = self.node_obj.get(ref.src_id)
        if inst is None or not inst.attrs.get("array") or len(resolved) != 1:
            return None
        name, targets, _cap = resolved[0]
        if actual_text.strip() != name or len(targets) != 1:
            return None
        # Its edges are those of the compile without defines (#539).
        unit_env = self._unit_param_env(unit_id, selected=True)
        count = array_element_count(self._array_ranges_of(ref.src_id, unit_env))
        if count is None or count <= 1:
            return None
        target_unit = self._enclosing_unit_id(port.id)
        if target_unit is not None:
            ov = self._eval_overrides(
                ref.src_id, self._unit_params(target_unit), unit_env, False, True
            )
            port_env = self._unit_param_env(target_unit, overrides=ov, selected=True)
        else:
            port_env = {}
        formal_w = sv_type_width(
            port.attrs.get("type_text"), port_env, port.attrs.get("unpacked_dims")
        )
        actual_node = self.node_obj.get(targets[0])
        if formal_w is None or actual_node is None:
            return None
        actual_w = sv_type_width(
            actual_node.attrs.get("type_text"), unit_env, actual_node.attrs.get("unpacked_dims")
        )
        if actual_w is not None and actual_w == count * formal_w:
            return targets[0]
        return None

    def _static_select_base(
        self,
        unit_id: str,
        ref: UnresolvedRef,
        actual_text: str,
        resolved: list[tuple[str, list[str], float]],
    ) -> str | None:
        """The net a constant or genvar bit/part-select actual selects from (#224).

        ``x[3]``, ``x[3:0]``, ``x[s]`` and ``x[s*W +: W]`` with ``s`` a loop
        variable of an enclosing generate ``for`` (``attrs["genvars"]``, from the
        parser) and ``W`` a constant (a name resolving to no signal) name ``x``.
        A select with any other name in it — a run-time index, or a name the
        design does not declare — is dynamic: ``None``, as for any expression. So is
        one with a name of a package (``x[pk::K]``) unless the build has it as a
        constant (#587).
        """
        shape = _path_select(actual_text) or _select_shape(actual_text)
        if shape is None:
            return None
        base_name, index_text = shape
        genvars = {str(g) for g in ref.attrs.get("genvars") or ()}
        signals = {name: targets for name, targets, _cap in resolved}
        for name in _lex_identifiers(index_text):
            if name in genvars:
                continue
            if not self._is_scoped_constant(unit_id, name) if "::" in name else signals.get(name):
                return None  # a signal (or an undeclared name) in the index
        return base_name if signals.get(base_name) else None

    def _vhdl_select_facts(self, ref: UnresolvedRef) -> dict[str, Any] | None:
        """The ``expr_facts`` (#520) of a VHDL connection to a static part of a
        net (#574): ``q(1)``, ``q(K)``, ``q(i)`` in a ``for ... generate``,
        ``q(2 downto 1)``, a field ``r.a``. It copies ``q``; the parser cannot tell, as ``f(x)``
        looks the same.

        *q* has to be declared in the unit, and no name of the index may be a net
        or undeclared: ``None`` then, as for any other expression. One index
        without a loop parameter is the ``elements`` entry of ``q`` (#548)."""
        if ref.edge_kind is not EdgeKind.CONNECTS or self._src_language(ref) is not Language.VHDL:
            return None
        unit_id = self._enclosing_unit_id(ref.src_id)
        if unit_id is None:
            return None
        genvars = set(ref.attrs.get("genvars") or ())
        hidden = {*genvars, *((ref.attrs.get("made_of") or {}).get("hidden") or ())}
        text = self._in_numbers(unit_id, str(ref.attrs.get("expr_text") or "").strip(), hidden)
        shape = _vhdl_select(text)
        declared = self._scope_index_for(unit_id)

        def nets(name: str) -> list[Node]:
            found = [n for n in declared.get(name, []) if n.kind in _SIGNAL_KINDS]
            if name not in declared:
                return self._used_nets(unit_id, name)
            return self._seen_from(unit_id, found, ref.src_id, None, 0)[0]

        def is_part(net: str, select: str) -> bool:
            """Whether *net* is declared, and the *select* of it is static."""
            if not nets(net) or any(n.attrs.get("unresolved") for n in nets(net)):
                return False
            names = [vhdl_name(n) for n in _lex_identifiers(_outside_fields(select), vhdl=True)]
            return all(n in genvars or not nets(n) and declared.get(n) for n in names)

        if shape is None:
            return _concat_facts(text, is_part, genvars)
        base, index = vhdl_name(shape[0]), shape[1]
        if not is_part(base, index):
            return None
        names = [vhdl_name(n) for n in _lex_identifiers(_outside_fields(index), vhdl=True)]
        facts: dict[str, Any] = {"op": "copy", "data": [base], "index": []}
        if _outside_fields(index) != index:
            del facts["op"]  # how many bits a field has is not known
        one = _VHDL_ELEMENT_RE.fullmatch(index)
        if one is not None and genvars.isdisjoint(names):
            facts["elements"] = {base: [one.group(1).strip().lower()]}
        select = vhdl_select(index)
        facts["text"] = base + select
        if genvars.isdisjoint(names):
            facts["parts"] = {"r": {base: [select]}}
        return facts

    def _in_numbers(
        self, unit_id: str, text: str, hidden: set[str], within: frozenset[str] = frozenset()
    ) -> str:
        """The VHDL expression *text* with the constants of the unit *unit_id*, its entity and
        the packages it uses as numbers, and so the ends of the range of a net (``v'high``),
        where they are written as numbers (#803). What declares a name of *hidden* is nearer;
        *text* is the value of the constants *within*."""

        def in_number(match: re.Match[str]) -> str:
            name = vhdl_name(match[1])
            if hidden.intersection((name, name.split(".")[0])):
                return match[0]
            if match[2]:
                held = self._scope_index_for(unit_id).get(name, [])
                ends = {_VHDL_RANGE_RE.search(str(n.attrs.get("type_text") or "")) for n in held}
                found = ends.pop() if len(ends) == 1 else None
                if found is None:
                    return match[0]
                left, right = int(found[1]), int(found[3])
                values = {"left": left, "right": right}
                values |= {"high": max(left, right), "low": min(left, right)}
                return str(values.get(match[2].lower(), match[0]))
            regions = self._vhdl_scopes(unit_id)
            if self._scope_index_for(unit_id).get(name.split(".")[0]):
                return match[0]
            if "." in name:
                package, name = name.split(".")[-2:]
                regions = list(self.definitions.get((NodeKind.VHDL_PACKAGE, package), ()))
                if len(regions) != 1:
                    return match[0]
            elif not any(name in self._constants_of(region) for region in regions):
                regions = self._packages_with(unit_id, name)
                if len([r for r in regions if name in self._constants_of(r)]) > 1:
                    return match[0]  # neither is visible
            where = next((r for r in regions if name in self._constants_of(r)), None)
            if where is None or name in within:
                return match[0]
            value = str(self._constants_of(where)[name] or "").strip()
            value = self._in_numbers(where, value, set(), within | {name})
            number = eval_const_int(value) if _VHDL_SUM_RE.fullmatch(value) else None
            return match[0] if number is None or number < 0 else str(number)

        return _VHDL_WORD_RE.sub(in_number, text)

    def _constants_of(self, region: str) -> dict[str, str | None]:
        return self.node_obj[region].attrs.get("constants") or {}

    def _vhdl_actual_facts(self, ref: UnresolvedRef) -> dict[str, Any] | None:
        """The ``expr_facts`` of a VHDL actual that is no part of a net (#803),
        ``not a``, ``a and b``, ``to_x01(a)`` or ``v(i)``: what pass 1 says of it, with the
        names that are nets. A name that is none was called."""
        made = ref.attrs.get("made_of")
        unit_id = self._enclosing_unit_id(ref.src_id)
        if not made or unit_id is None or ref.edge_kind is not EdgeKind.CONNECTS:
            return None
        fixed = {*(ref.attrs.get("genvars") or ()), *made["hidden"]}

        def is_net(name: str) -> bool:
            if held := self._scope_index_for(unit_id).get(name):
                return any(n.kind in _SIGNAL_KINDS for n in held)
            return bool(self._used_nets(unit_id, name)) or external_path(name) is not None

        data = [name for name in made["data"] if is_net(name)]
        index = [name for name in made["index"] if name not in fixed and is_net(name)]
        if not data and not index:
            return None
        if len(data) < len(made["data"]):
            return {"op": "logic", "data": sorted({*data, *index}), "index": []}
        for name in set(made["index"]) - {*index, *fixed}:
            if not self._is_vhdl_constant(unit_id, name):
                return None  # nothing declares it
        facts = {"op": made["op"], "data": plain_names(data), "index": plain_names(index)}
        if len(facts["data"]) == len(data):  # else two nets of one name
            for key, held in (made.get("parts") or {}).items():
                facts["parts"] = {key: {plain_name(n): texts for n, texts in held.items()}}
            if elements := made.get("elements"):
                facts["elements"] = {plain_name(n): texts for n, texts in elements.items()}
        return facts

    def _is_vhdl_constant(self, unit_id: str, name: str) -> bool:
        """Whether *name*, which is no net of the VHDL unit *unit_id*, is a constant or a
        generic that it sees."""
        return (
            bool(self._scope_index_for(unit_id).get(name))
            or name.startswith("work.")
            or any(name in self._constants_of(scope) for scope in self._vhdl_scopes(unit_id))
            or self._is_shared_constant(unit_id, name)
        )

    def _emit_edge(
        self, src: str, dst: str, kind: EdgeKind, confidence: float, attrs: dict[str, Any]
    ) -> None:
        key = (src, dst, kind, confidence, tuple(sorted((k, str(v)) for k, v in attrs.items())))
        if key in self._emitted:
            return
        self._emitted.add(key)
        self._ensure_endpoint(src, kind, dst)
        self._ensure_endpoint(dst, kind, src)
        _add_edge(self.graph, Edge(src=src, dst=dst, kind=kind, confidence=confidence, attrs=attrs))

    # -- per-kind resolution ---------------------------------------------------

    def _resolve(self, ref: UnresolvedRef) -> None:
        if ref.attrs.get("cocotb"):
            self._resolve_cocotb(ref)
            return
        if ref.attrs.get("sln"):
            self._resolve_sln(ref)
            return
        if ref.edge_kind is EdgeKind.CONSTRAINS:
            self._resolve_constrains(ref)
            return
        if ref.attrs.get("file_ref"):
            self._resolve_file_ref(ref)
            return
        if ref.edge_kind in _SCOPED_REF_KINDS:
            self._resolve_scoped(ref)
            return
        if ref.attrs.get("aspect") in ("open", "incremental"):
            return  # a configuration's ``use open`` names no unit (#686)
        named = self._by_component(ref)
        for targets, confidence, extra, binding in self._resolutions(ref):
            if ref.edge_kind not in (EdgeKind.CONNECTS, EdgeKind.PARAMETERIZES):
                for target in targets:
                    self._emit(ref, target, confidence, extra=extra)
                continue
            child_kind = NodeKind.PORT if ref.edge_kind is EdgeKind.CONNECTS else NodeKind.PARAMETER
            for target in targets:
                for each in self._converted(ref, target):
                    by_name = named if each is ref else self._by_component(each)
                    for bound in self._mapped(each, by_name, target, binding):
                        self._resolve_binding(bound, target, confidence, child_kind, extra)

    def _component_of(self, inst: Node) -> tuple[dict[str, Any], str | None] | None:
        """The declaration of the component that *inst* names (#696), and the package that
        holds it, if one does: the innermost in its architecture, then that of the entity,
        then one of a package it names or uses. ``None`` if the build holds none."""
        if inst.id not in self._components:
            self._components[inst.id] = self._find_component(inst)
        return self._components[inst.id]

    def _find_component(self, inst: Node) -> tuple[dict[str, Any], str | None] | None:
        name = str(inst.attrs.get("target") or "")
        unit_id = self._enclosing_unit_id(inst.id)
        if inst.attrs.get("style", "component") != "component" or unit_id is None:
            return None
        if (named := inst.attrs.get("component_package")) is not None:
            library, package = named
            found = list(self.definitions.get((NodeKind.VHDL_PACKAGE, package), ()))
            scopes = self._filter_library(found, library, unit_id)
        else:
            scopes = [*self._vhdl_scopes(unit_id), *self._packages_with(unit_id, name)]
        blocks = list(inst.attrs.get("blocks") or ())
        for scope in scopes:
            seen = [
                held
                for held in (self.node_obj[scope].attrs.get("components") or {}).get(name, ())
                if held["blocks"] == blocks[: len(held["blocks"])]
            ]
            if seen:
                node = self.node_obj[scope]
                package = node.name if node.kind is NodeKind.VHDL_PACKAGE else None
                return max(seen, key=lambda held: len(held["blocks"])), package
        return None

    def _drop_bus_directions(self) -> None:
        """Take from each port of an interface type (``bif b``) the direction that pass 1
        gave it from the port before it, as it does for a ``typedef`` (#542). The IR keeps it."""
        for (kind, _name), ids in list(self.definitions.items()):
            for port_id in ids if kind is NodeKind.PORT else ():
                port = self.node_obj[port_id]
                if "inherited_direction" not in port.attrs:
                    continue
                if (NodeKind.INTERFACE, str(port.attrs["type_text"])) in self.definitions:
                    attrs = {k: v for k, v in port.attrs.items() if k != "direction"}
                    self.node_obj[port_id] = replace(port, attrs=attrs)
                    self.graph.nodes[port_id]["attrs"] = attrs

    def _set_generics(self) -> None:
        """Give each VHDL instance the generics of the unit it is bound to (#697): its
        ``param_overrides``, by which all that follows computes values. The IR keeps what
        the file says."""
        for (kind, _name), ids in self.definitions.items():
            for inst_id in ids if kind is NodeKind.INSTANCE else ():
                inst = self.node_obj[inst_id]
                if inst.language is not Language.VHDL:
                    continue
                before = inst.attrs.get("param_overrides")
                given = self._generics_given(inst, before or [])
                if given is None or given == (before or []):
                    continue
                attrs = {k: v for k, v in inst.attrs.items() if k != "param_overrides"}
                if given:
                    attrs["param_overrides"] = given
                self.node_obj[inst_id] = replace(inst, attrs=attrs)
                self.graph.nodes[inst_id]["attrs"] = attrs

    def _generics_given(self, inst: Node, given: list[Any]) -> list[Any] | None:
        """``[generic, expression]`` for each generic of the unit behind *inst* that does
        not keep its own default; ``None`` if the build holds no such unit. One that the
        bindings which may count do not agree on is not known (``c.n``)."""
        component = str(inst.attrs.get("target") or "")
        by_component = inst.attrs.get("style", "component") == "component"
        held = self._component_of(inst) if by_component else None
        defaults = component_generics(held[0].get("generics") or (), held[1]) if held else None
        values: dict[str, set[str | None]] = {}
        for unit, binding in self._units_behind(inst):
            kids = self._generics_in(unit)
            if by_component:
                maps = (binding.generic_map, binding.rebound) if binding else (None, ())
                found = generic_values(component, defaults, given, *maps, list(kids))
            elif self.node_obj[unit].language is Language.VHDL and all(e[0] for e in given):
                return None  # it is written that way
            else:
                found = generic_values(component, {}, given, given, (), list(kids))
            for name, kid in kids.items():
                values.setdefault(kid, set()).add(found.get(name))
        if not values:
            return None
        return [
            [name, next(iter(exprs)) if len(exprs) == 1 else f"{component}.{vhdl_name(name)}"]
            for name, exprs in values.items()
            if exprs != {None}
        ]

    def _generics_in(self, unit: str) -> dict[str, str]:
        """Compared name -> name of the generics or parameters of *unit*, in order."""
        kids = [
            kid
            for kid in self.children.get(unit, ())
            if kid.kind is NodeKind.PARAMETER and not kid.attrs.get("is_localparam")
        ]
        kids.sort(key=lambda kid: kid.attrs.get("index", 0))
        out: dict[str, str] = {}
        for kid in kids:
            out.setdefault(vhdl_name(kid.name), kid.name)
        return out

    def _units_behind(self, inst: Node) -> Iterator[tuple[str, Binding | None]]:
        """The entities and modules of the design that the VHDL instance *inst* may be of,
        each with the binding of a component."""
        name = str(inst.attrs.get("target") or "")
        library = inst.attrs.get("library")
        ref = UnresolvedRef(edge_kind=EdgeKind.INSTANTIATES, src_id=inst.id, target_name=name)
        if inst.attrs.get("style", "component") != "component":
            found: list[tuple[Binding, Target] | None] = [None]
            if inst.attrs.get("style") == "configuration":
                name = self._bound_units(inst)[0]
        else:
            found = self._bindings_of(inst)
        for row in found:
            binding, target = row or (None, Target(name, library))
            known = self.definitions.get((NodeKind.ENTITY, target.name)) or self._cross_language(
                _SV_INSTANTIABLE, target.name
            )
            if target.missing is None and known:
                for unit in self._resolve_entity_name(target.name, ref, target.library)[0]:
                    yield unit, binding

    def _generic_refs(
        self, ref: UnresolvedRef, target: str, binding: Binding | None
    ) -> list[UnresolvedRef]:
        """The override *ref* of a component's generic as those of the generics of
        *target* that get their value from it (#697)."""
        inst = self.node_obj[ref.src_id]
        held = self._component_of(inst)
        names = [str(generic[0]) for generic in held[0].get("generics") or ()] if held else None
        kids = self._generics_in(target)
        name, at = ref.attrs.get("param_name"), ref.attrs.get("position")
        if at is not None:
            order = names if names is not None else list(kids)
            name = order[at] if at < len(order) else None
        if name is None or not kids:
            return [ref]
        maps = (binding.generic_map, binding.rebound) if binding is not None else (None, ())
        value = str(ref.attrs.get("value_text") or "")
        given = handed_on(vhdl_name(name), value, *maps, list(kids))
        attrs = {**ref.attrs, "position": None}
        # One that no generic gets its value from is an override of the unit itself.
        found = [(kids[to], text) for to, text in given.items()] or [(name, value)]
        return [
            replace(ref, attrs={**attrs, "param_name": to, "value_text": text})
            for to, text in found
            if given or name not in kids
        ]

    def _converted(self, ref: UnresolvedRef, target: str) -> list[UnresolvedRef]:
        """The connection *ref* of the pieces of a port (``pieces``, #789), ``f(q) => v``,
        as those of the ports that a function converts, if ``f`` is no port."""
        pieces = ref.attrs.get("pieces")
        inst = self.node_obj.get(ref.src_id)
        if not pieces or inst is None:
            return [ref]
        held = self._component_of(inst)
        ports = {n.name for n in self.children.get(target, ()) if n.kind is NodeKind.PORT}
        names = {vhdl_name(str(name)) for name in (*ports, *(held[0]["ports"] if held else ()))}
        if ref.attrs["port_name"] in names:
            return [ref]
        found: dict[str, list[list[str]]] = {}
        for select, actual in pieces:
            inner = _PIECE_RE.fullmatch(select)
            if inner is None or vhdl_name(inner[1]) not in names:
                return [ref]
            found.setdefault(vhdl_name(inner[1]), []).append([inner[2].strip(), actual])
        out: list[UnresolvedRef] = []
        for port, held_by in found.items():
            attrs = {**ref.attrs, "port_name": port, "pieces": held_by}
            if held_by[0][0] == "":  # all of the port
                attrs["expr_text"] = held_by[0][1]
                del attrs["pieces"]
            out.append(replace(ref, attrs=attrs))
        return out

    def _joined(self, ref: UnresolvedRef, port: Node) -> tuple[UnresolvedRef, bool]:
        """The connection *ref* of the pieces of *port* (#789) as one of all of it, ``d(0) =>
        a, d(1) => b`` as ``b & a``, and whether they are in the order of its bits."""
        pieces = ref.attrs.get("pieces")
        if not pieces:
            return ref, True
        places = [_PLACE_RE.fullmatch(vhdl_select(select)) for select, _actual in pieces]
        head = _DIRECTION_RE.search(str(port.attrs.get("type_text") or ""))
        ordered = head is not None and None not in places
        if head is not None and ordered:
            falls = head[1].lower() == "downto"
            spans = [(int(m[1]), int(m[2] or m[1])) for m in places if m is not None]
            order = sorted(range(len(spans)), key=lambda n: -spans[n][0] if falls else spans[n][0])
            pieces = [pieces[n] for n in order]
            step = -1 if falls else 1
            ordered = all(spans[a][1] + step == spans[b][0] for a, b in pairwise(order))
        texts = [actual for _select, actual in pieces if actual]
        if len(texts) > 1:
            texts = [t if _VHDL_TERM_RE.fullmatch(t) else f"({t})" for t in texts]
        attrs = {k: v for k, v in ref.attrs.items() if k not in ("pieces", "made_of")}
        attrs["expr_text"] = " & ".join(texts)
        return replace(ref, attrs=attrs), ordered

    def _by_component(self, ref: UnresolvedRef) -> UnresolvedRef:
        """The connection *ref* of a VHDL component by position as one by the name of the
        component's port, whose order counts, not that of the entity (#696)."""
        position = ref.attrs.get("position")
        inst = self.node_obj.get(ref.src_id)
        if (
            ref.edge_kind is not EdgeKind.CONNECTS
            or position is None
            or inst is None
            or inst.language is not Language.VHDL
        ):
            return ref
        held = self._component_of(inst)
        ports = held[0]["ports"] if held is not None else []
        if position >= len(ports):
            return ref
        return replace(ref, attrs={**ref.attrs, "port_name": ports[position], "position": None})

    def _mapped(
        self,
        ref: UnresolvedRef,
        named: UnresolvedRef,
        target: str,
        binding: Binding | None,
    ) -> list[UnresolvedRef]:
        """The connection *ref* of a component's port, *named* by it (:meth:`_by_component`),
        as those of the ports of *target* that the port map of the *binding* maps it to
        (#686), or that has its name."""
        inst = self.node_obj.get(ref.src_id)
        if inst is None or inst.language is not Language.VHDL:
            return [ref]
        if ref.edge_kind is not EdgeKind.CONNECTS:
            style = inst.attrs.get("style", "component")
            return self._generic_refs(ref, target, binding) if style == "component" else [ref]
        name = named.attrs.get("port_name")
        port_map = binding.port_map if binding is not None else None
        if name is None:
            return [ref]
        if not port_map and named is ref:
            return [ref]
        kids = [n for n in self.children.get(target, ()) if n.kind is NodeKind.PORT]
        kids.sort(key=lambda n: n.attrs.get("index", 0))
        by_name = {vhdl_name(kid.name): kid.name for kid in kids}
        if not port_map:
            return [named if name in by_name else ref]
        ref = named
        ports: dict[str, None] = {}
        for formal, names in port_map:
            if name not in names:
                continue
            if isinstance(formal, int):
                formal = [kids[formal].name] if formal < len(kids) else []
            port = next((by_name[f] for f in map(vhdl_name, formal) if f in by_name), None)
            if port is not None:
                ports[port] = None
        if not ports:  # the port is left out: no port of the entity has the net
            self._emit(ref, target, CONFIDENCE_AMBIGUOUS)
        return [replace(ref, attrs={**ref.attrs, "port_name": port}) for port in ports]

    def _resolve_binding(
        self,
        ref: UnresolvedRef,
        target: str,
        confidence: float,
        child_kind: NodeKind,
        extra: dict[str, Any] | None = None,
    ) -> None:
        """Resolve one CONNECTS/PARAMETERIZES ref against one target's children."""
        target_node = self.node_obj[target]
        unresolved_target = target_node.attrs.get("unresolved", False)
        kids = [n for n in self.children.get(target, []) if n.kind is child_kind]
        if child_kind is NodeKind.PARAMETER:
            kids = [n for n in kids if not n.attrs.get("is_localparam")]
        kids.sort(key=lambda n: n.attrs.get("index", 0))

        if ref.attrs.get("wildcard"):
            # .* — connect every port of a resolved target that the instance does
            # not connect by name (#720); for a stub the port list is unknown, so
            # emit one marker edge to the target.
            if kids and not unresolved_target:
                left = self._left_to_wildcard(ref, target_node, kids)
                for kid in kids:
                    among = left.get(kid.id)
                    if among is not None and not among:
                        continue
                    sure = confidence
                    if among and all(map(is_skipped, among)):
                        sure = min(confidence, CONFIDENCE_AMBIGUOUS)
                    self._emit(ref, kid.id, sure, port_name=kid.name, extra=extra)
                    if ref.edge_kind is EdgeKind.CONNECTS:
                        # .* binds the like-named signal of the parent scope.
                        stored = None if among is None else [stored_branches(b) for b in among]
                        self._derive_port_dataflow(ref, kid, sure, kid.name, among=stored)
            else:
                self._emit(ref, target, confidence, extra=extra)
            return

        name = ref.attrs.get("port_name") or ref.attrs.get("param_name")
        dst: str | None = None
        if name is not None:
            dst = self._child_named(ref, target_node, kids, str(name))
            if dst is None and unresolved_target:
                dst = self._stub_child(target, child_kind, str(name))
        elif ref.attrs.get("position") is not None:
            dst = self._positional_child(ref, target, kids)
        if (
            dst is None
            and ref.edge_kind is EdgeKind.CONNECTS
            and ref.attrs.get("position") is not None
            and not ref.attrs.get("expr_text")
        ):
            return  # a blank without a port (#508): it connects nothing to nothing
        if dst is None:
            # Named binding matching no declared child of a resolved target,
            # or positional overflow: point at the target itself so the
            # mismatch stays visible in the graph.
            self._emit(ref, target, min(confidence, CONFIDENCE_AMBIGUOUS), extra=extra)
        else:
            if self._any_alias and ref.edge_kind is EdgeKind.CONNECTS:
                ref = self._unaliased(ref)
            ref, ordered = self._joined(ref, self.node_obj[dst])
            facts = self._vhdl_select_facts(ref) if ordered else None
            if facts is not None and "op" not in facts and (made := ref.attrs.get("made_of")):
                facts["op"] = made["op"]
            if facts is None:
                facts = self._vhdl_actual_facts(ref)
                if facts and self.node_obj[dst].attrs.get("direction") not in ("in", "input"):
                    facts = facts if facts["op"] == "copy" else None  # ``q => to_x01(x)``
            if facts:
                extra = {**(extra or {}), "expr_facts": facts}
            self._emit(ref, dst, confidence, extra=extra)
            port = self.node_obj.get(dst)
            if (
                ref.edge_kind is EdgeKind.CONNECTS
                and port is not None
                and (port.kind is NodeKind.PORT)
            ):
                self._derive_port_dataflow(
                    ref, port, confidence, str(ref.attrs.get("expr_text") or "")
                )

    def _child_named(
        self, ref: UnresolvedRef, target: Node, kids: list[Node], name: str
    ) -> str | None:
        """The one of *kids*, the ports or parameters of *target*, that *ref* calls *name*."""
        dst = next((k.id for k in kids if k.name == name), None)
        if dst is None and Language.VHDL in (self._src_language(ref), target.language):
            # A basic VHDL name is case-insensitive: a VHDL formal must
            # match an SV port (and vice versa) regardless of casing. An
            # extended one matches only itself (#436).
            lowered = vhdl_name(name)
            dst = next((k.id for k in kids if vhdl_name(k.name) == lowered), None)
        return dst

    def _left_to_wildcard(
        self, ref: UnresolvedRef, target: Node, kids: list[Node]
    ) -> dict[str, list[Branches]]:
        """The ports of *target* that the instance of the ``.*`` *ref* also connects by
        name, ``.port()`` included, which the ``.*`` leaves out (IEEE 1800 §23.3.2.4,
        #720): each with the `ifdef branches whose compiles have no such connection,
        in which the ``.*`` connects it. None: every compile connects it by name."""
        left: dict[str, set[Branches]] = {}
        for named in self._named.get(ref.src_id, ()):
            port = self._child_named(named, target, kids, str(named.attrs["port_name"]))
            if port is not None:
                held = left.get(port, {read_branches(ref.attrs.get("branches"))})
                others = _none_of(read_branches(named.attrs.get("branches")))
                left[port] = _with_branches(held, others)
        return {port: sorted(filter(_may_hold, held)) for port, held in left.items()}

    def _positional_child(self, ref: UnresolvedRef, target: str, kids: list[Node]) -> str | None:
        """The one of *kids*, the ports or parameters of *target* in order, that
        the positional *ref* binds to (:func:`bind_positional`, #487)."""
        refs = self._positional[id(ref)]
        last = self._last_match
        if last is None or last[0] is not refs[0] or last[1] != target:
            text = "expr_text" if ref.edge_kind is EdgeKind.CONNECTS else "value_text"
            connections = [
                (read_branches(r.attrs.get("branches")), str(r.attrs.get(text) or "")) for r in refs
            ]
            compiles = {
                here: r.attrs["compile"]
                for (here, _text), r in zip(connections, refs, strict=True)
                if "compile" in r.attrs
            }
            declared: list[dict[str, Any]] = [k.attrs for k in kids]
            if ref.edge_kind is EdgeKind.CONNECTS:
                held = dict(self.node_obj[target].attrs.get("port_branches") or ())
                declared = [{**a, "branches": held.get(a.get("index"))} for a in declared]
            twins: dict[int, int] = {}
            matches = bind_positional(connections, declared_copies(declared), compiles, twins)
            by_ref = {
                id(r): kids[at].id if at is not None else None
                for r, at in zip(refs, matches, strict=True)
            }
            also: dict[int, list[Any]] = defaultdict(list)
            for twin, port in twins.items():
                for at, (_here, text) in enumerate(connections):
                    if matches[at] == port and text == connections[twin][1]:
                        also[id(refs[at])].append(refs[twin].attrs["branches"])
            last = self._last_match = (refs[0], target, by_ref, also)
        return last[2][id(ref)]

    def _emit(
        self,
        ref: UnresolvedRef,
        dst: str,
        confidence: float,
        port_name: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        # Whether this one follows the path of an SDC object, not its leaf name.
        self._object_edges.append(bool(extra and ("via" in extra or "query" in extra)))
        node = self.node_obj[dst]
        if ref.attrs.get("net_bits") and node.kind in _SIGNAL_KINDS and not _is_vector(node.attrs):
            return  # ``a_q_3_`` names no bit of a one-bit net (#589)
        attrs: dict[str, object] = {
            k: v for k, v in ref.attrs.items() if v is not None and k not in _LINK_ONLY
        }
        if extra:
            attrs.update(extra)
        if port_name is not None:
            attrs["port_name"] = port_name
        attrs["line_span"] = ref.line_span
        # A reference from a non-selected both-branches region caps the edge
        # at the site's own confidence.
        effective = min(confidence, ref.confidence)
        key = (
            ref.src_id,
            dst,
            ref.edge_kind,
            effective,
            tuple(sorted((k, str(v)) for k, v in attrs.items())),
        )
        if key in self._emitted:
            return
        self._emitted.add(key)
        self._ensure_endpoint(ref.src_id, ref.edge_kind, dst)
        self._ensure_endpoint(dst, ref.edge_kind, ref.src_id)
        _add_edge(
            self.graph,
            Edge(src=ref.src_id, dst=dst, kind=ref.edge_kind, confidence=effective, attrs=attrs),
        )


def link_graph(
    file_irs: list[FileIR],
    warnings: list[str] | None = None,
    root: Path | None = None,
    tops: Iterable[str] = (),
    hierarchy_separator: str = "/",
) -> tuple[nx.MultiDiGraph, list[RefRecord]]:
    """Link per-file IRs into the global knowledge graph (pass 2).

    Returns the graph plus the per-unit pass-2 reference records (for the
    persisted ``ref_index``). *warnings* (when given) collects diagnostics for
    edge endpoints that no parser emitted as a node — each is materialized as
    an unresolved stub so the graph never carries attribute-less nodes. *root*
    is the build root, used to canonicalize in-tree absolute file-refs (#164).
    *tops* are the configured tops, which decide the SDC guards of the
    ``create_clock`` evidence (#295).

    A header that like-named modules of several files include has a copy of its
    nodes in each of them (#512). The incremental links below take IRs with those
    copies made (:mod:`hdl_kgraph.graph.header_copies`).
    """
    file_irs, unplaced = place_bound(split_header_copies(file_irs))
    linker = _Linker(file_irs, root, hierarchy_separator=hierarchy_separator)
    linker.warnings.extend(unplaced)
    linker.link(file_irs)
    linker.warn_missing_packages()
    _settle_implicit_nets(linker)
    for edge in derive_test_covers(linker.graph):
        # The guarded path, so a derived edge can never reintroduce the
        # attribute-less nodes networkx auto-creates for unknown endpoints.
        linker._emit_edge(edge.src, edge.dst, edge.kind, edge.confidence, edge.attrs)
    # SDC create_clock is authoritative clock evidence: promote the CLOCKED_BY
    # edges it backs to 1.0 once every CONSTRAINS edge is resolved (M10). A no-op
    # when no SDC clocks are present.
    apply_sdc_clock_evidence(linker.graph, tops)
    if warnings is not None:
        warnings.extend(linker.warnings)
    return linker.graph, linker.ref_records


def build_graph(
    file_irs: list[FileIR], warnings: list[str] | None = None, root: Path | None = None
) -> nx.MultiDiGraph:
    """Link per-file IRs into the global knowledge graph (pass 2).

    Thin wrapper over :func:`link_graph` that discards the ref records, for
    callers that only need the graph.
    """
    return link_graph(file_irs, warnings, root)[0]


def _node_from_data(node_id: str, data: Mapping[str, Any]) -> Node:
    """Reconstruct a :class:`Node` from a stored graph node's attribute dict."""
    return Node(
        id=node_id,
        kind=data["kind"],
        name=data["name"],
        qualified_name=data.get("qualified_name", ""),
        file=data.get("file", ""),
        line_span=data.get("line_span", (0, 0)),
        language=data["language"],
        attrs=dict(data["attrs"]),
    )


def link_incremental(
    file_irs: list[FileIR],
    prior_graph: nx.MultiDiGraph,
    dirty_files: set[str],
    affected_srcs: set[str],
    warnings: list[str] | None = None,
    root: Path | None = None,
    hierarchy_separator: str = "/",
) -> tuple[nx.MultiDiGraph, list[RefRecord]]:
    """Pass-2 link that re-resolves only the dirty closure + its neighborhood (#64).

    The *prior_graph* (the previous resolved graph, loaded once) is **mutated in
    place** rather than rebuilt: the clean units' nodes and reused pass-2 edges
    already live in it, so the only work is to drop what changed and re-resolve
    it. Concretely:

    1. drop every node and pass-1 edge a dirty/removed unit produced (#446:
       by its ``unit``, so a header's nodes spliced into it go too; their
       incident edges with them), every ``TEST_COVERS`` edge (re-derived
       globally below), and the pass-2 edges of each *affected* clean src
       (``affected_srcs`` — clean refs whose target name's definition set
       changed). :func:`~hdl_kgraph.graph.provenance.plan_provenance` settles
       which unit produces each such item now, so a node another includer
       still splices comes back as that includer's; ``affected_srcs`` gains
       the nodes whose refs must re-resolve (it is updated in place);
    2. seed the resolution indexes from the surviving (clean) nodes and splice
       the dirty units' fresh nodes/local edges back in;
    3. re-resolve only the *live* refs (those in a dirty unit or owned by an
       affected src) — every other src keeps its prior edges untouched;
    4. garbage-collect stubs left with no referrer, then re-derive TEST_COVERS.

    The result is byte-identical to :func:`link_graph` (the contract the #64-C
    equivalence matrix + fuzz pin). Candidate *ordering* in ``definitions`` need
    not match a full build: a multi-candidate name resolves to every candidate
    (set-keyed via ``_emitted``) or to its unique local/non-conditional one, so
    the emitted edge set is order-independent. Callers fall back to
    :func:`link_graph` for cases this does not model (VHDL, binds/config,
    enrichment).
    """
    linker = _Linker([], root, hierarchy_separator=hierarchy_separator)  # initialize indexes
    linker.graph = prior_graph  # ...then bind and mutate the prior graph in place

    # 1. Settle the producing unit of every node / pass-1 edge a dirty unit
    #    produced before or produces now (#446), then drop the changed surface:
    #    what a dirty/removed unit produced (a header's nodes spliced into it
    #    included), all TEST_COVERS, and the affected clean srcs' pass-2 edges.
    plan, removed, dirty_edges, kept_edges, kept_refs = _plan_in_memory(
        file_irs, prior_graph, dirty_files
    )
    removed_set = set(removed)
    prior_graph.remove_nodes_from(removed)
    prior_graph.remove_edges_from(dirty_edges)
    for unit_node in plan.nodes.values():
        _add_node(prior_graph, unit_node[1], unit_node[0])
    for ir in file_irs:
        if ir.path in dirty_files:
            for node in ir.nodes:
                # A pass-1 stub (unresolved macro / include) has no unit.
                if not node_unit(node, ir.path) and node.id not in prior_graph:
                    _add_node(prior_graph, node)
    # A node a dirty unit owned that is back (re-spliced, or now owned by a
    # clean unit still splicing its header), or that an earlier dirty unit
    # took over, gets every one of its refs re-resolved: a clean unit's copy
    # of the same ref may resolve it too, and its pass-2 edges went with it.
    clean_ref_srcs = {
        ref.src_id for ir in file_irs if ir.path not in dirty_files for ref in ir.unresolved_refs
    }
    affected_srcs |= plan.restored | set(plan.reowned)
    affected_srcs |= {n for n in removed_set if n in prior_graph and n in clean_ref_srcs}
    stale_edges = [
        (u, v, k)
        for u, v, k, d in prior_graph.edges(keys=True, data=True)
        if not d.get("unit")
        and (
            d["kind"] is EdgeKind.TEST_COVERS
            or (d["kind"] in _PASS2_EDGE_KINDS and u in affected_srcs)
            # GENERATED_FROM is emitted reversed (generated file -> script), so a
            # re-resolved script's edge is keyed by its *dst*; a stub generated-file
            # src is never in affected_srcs (#90).
            or (d["kind"] is EdgeKind.GENERATED_FROM and v in affected_srcs)
        )
    ]
    prior_graph.remove_edges_from(stale_edges)
    # A clean unit's own reference to a node that is back is not re-resolved
    # unless its src is affected: it stays as stored (#497).
    for src, dst, data in kept_refs:
        if src not in affected_srcs and dst in prior_graph:
            prior_graph.add_edge(src, dst, **data)

    # 2a. Seed the indexes from the surviving and re-owned nodes. Stubs
    #     (synthesized at resolution time) carry no definition, matching a full
    #     build's ``definitions`` (built only from parsed IR nodes).
    for node_id, data in prior_graph.nodes(data=True):
        node = _node_from_data(node_id, data)
        linker.node_obj[node_id] = node
        if is_named(node.attrs):
            linker.definitions[(node.kind, node.name)].append(node_id)
            linker.definitions_ci[(node.kind, vhdl_name(node.name))].append(node_id)
    for src, dst, data in prior_graph.edges(data=True):
        if data["kind"] is EdgeKind.DECLARES:
            linker.children[src].append(linker.node_obj[dst])
    # node_file maps a ref's src to its *owning compilation unit* (ir.path),
    # which _score()/_referrer_library() read for same-file/library context —
    # not the node's own `file` attr, which differs for a node declared in a
    # spliced include. Reconstruct it over the full IR set, exactly as
    # _Linker.__init__ does, so re-resolved refs match a full build
    # even when their src lives in an included header (#99 review).
    for node_id, (ir, _node) in best_producers(file_irs).items():
        linker.node_file.setdefault(node_id, ir.path)

    # 2b. Splice the planned pass-1 edges in (replacing a copy another unit
    #     produced before), then the clean ones the removed nodes took along.
    for (src, dst, kind), (unit, edge) in plan.edges.items():
        replaced = _remove_unit_edges(prior_graph, src, dst, kind)
        linker._ensure_endpoint(src, kind, dst, unit)
        linker._ensure_endpoint(dst, kind, src, unit)
        _add_edge(prior_graph, edge, unit)
        if kind is EdgeKind.DECLARES and not replaced:
            linker.children[src].append(linker.node_obj[dst])
    for src, dst, data in kept_edges:
        key = (src, dst, data["kind"])
        if key in plan.edges or key in plan.dropped_edges:
            continue
        linker._ensure_endpoint(src, data["kind"], dst, data["unit"])
        linker._ensure_endpoint(dst, data["kind"], src, data["unit"])
        prior_graph.add_edge(src, dst, **data)
        if data["kind"] is EdgeKind.DECLARES:
            linker.children[src].append(linker.node_obj[dst])
    # Every DECLARES edge is in now: of several scopes that declare a node, a
    # full build resolves its names in the last one compiled (#497).
    scopes: defaultdict[str, list[tuple[str, str]]] = defaultdict(list)
    for src, dst, data in prior_graph.edges(data=True):
        if data["kind"] is EdgeKind.DECLARES:
            scopes[dst].append((src, data.get("unit", "")))
    for dst, rows in scopes.items():
        scope = declaring_scope(rows, plan.order)
        if scope is not None:
            linker.parent[dst] = scope

    # 3. Record every ref for the ref_index; re-resolve only the live ones.
    for src in affected_srcs:
        if src in prior_graph and prior_graph.nodes[src]["kind"] in (
            NodeKind.TIMING_CONSTRAINT,
            NodeKind.CLOCK,  # a create_clock object's flat_ambiguous (#392)
        ):
            prior_graph.nodes[src]["attrs"].pop("flat_ambiguous", None)
    _drop_unbound_stub_children(linker)  # #836
    linker.note_positional(file_irs)
    linker.note_packages(file_irs)
    superseded = superseded_refs(file_irs)
    for ir in file_irs:
        live_unit = ir.path in dirty_files
        for ref in ir.unresolved_refs:
            linker.ref_records.append(
                RefRecord(
                    file=ir.path,
                    src_id=ref.src_id,
                    edge_kind=ref.edge_kind,
                    target_name=ref.target_name,
                    scoped=ref.edge_kind in _SCOPED_REF_KINDS,
                )
            )
            if id(ref) in superseded:
                continue
            if live_unit or ref.src_id in affected_srcs:
                linker._resolve(ref)
    for src, by_pat in linker.flat_ambiguous.items():
        if src in linker.graph:
            linker.graph.nodes[src]["attrs"]["flat_ambiguous"] = dict(sorted(by_pat.items()))

    # 4. Settle the undeclared nets, GC orphaned stubs, then re-derive
    #    TEST_COVERS over the spliced graph.
    linker.warn_missing_packages()
    _settle_implicit_nets(linker)
    _gc_orphan_stubs(prior_graph)
    for edge in derive_test_covers(linker.graph):
        linker._emit_edge(edge.src, edge.dst, edge.kind, edge.confidence, edge.attrs)
    if warnings is not None:
        warnings.extend(linker.warnings)
    return linker.graph, linker.ref_records


def _plan_in_memory(
    file_irs: list[FileIR], prior_graph: nx.MultiDiGraph, dirty_files: set[str]
) -> tuple[
    ProvenancePlan,
    list[str],
    list[tuple[str, str, int]],
    list[tuple[str, str, dict]],
    list[tuple[str, str, dict]],
]:
    """The #446 provenance plan over the prior graph and the full IR set.

    Returns the plan, the nodes to remove (a dirty unit produced them, or,
    without a unit, their file is dirty), the pass-1 edges a dirty unit
    produced, the clean pass-1 edges incident to a removed node (removing
    the node drops them; they come back when both ends do), and the resolved
    edges to a removed node from one that stays: a process in one header may
    read a signal another header declares, which a dirty unit splices too."""
    removed: list[str] = []
    contested_nodes: dict[str, tuple[str, float, str]] = {}
    for node_id, data in prior_graph.nodes(data=True):
        unit = data.get("unit", "")
        file = data.get("file", "")
        if unit in dirty_files or (not unit and file in dirty_files):
            removed.append(node_id)
            if unit:
                contested_nodes[node_id] = (unit, node_weakness(data["attrs"]), file)
    removed_set = set(removed)
    contested_edges: dict[EdgeKey, tuple[str, float, str]] = {}
    dirty_edges: list[tuple[str, str, int]] = []
    kept_edges: list[tuple[str, str, dict]] = []
    kept_refs: list[tuple[str, str, dict]] = []
    for u, v, k, data in prior_graph.edges(keys=True, data=True):
        unit = data.get("unit", "")
        if unit in dirty_files:
            file = prior_graph.nodes[u].get("file", "")
            contested_edges[(u, v, data["kind"])] = (unit, -data["confidence"], file)
            dirty_edges.append((u, v, k))
        elif unit and (u in removed_set or v in removed_set):
            kept_edges.append((u, v, dict(data)))
        elif v in removed_set and u not in removed_set and data["kind"] in _SCOPED_REF_KINDS:
            kept_refs.append((u, v, dict(data)))

    def stored_owner(ids: set[str]) -> dict[str, tuple[str, float]]:
        found = {i: prior_graph.nodes[i] for i in ids if i in prior_graph}
        return {i: (d.get("unit", ""), node_weakness(d["attrs"])) for i, d in found.items()}

    def stored_edge_owner(keys: set[EdgeKey]) -> dict[EdgeKey, tuple[str, float]]:
        owners: dict[EdgeKey, tuple[str, float]] = {}
        for src, dst, kind in keys:
            if prior_graph.has_edge(src, dst):
                for data in prior_graph[src][dst].values():
                    if data["kind"] is kind and data.get("unit"):
                        owners[(src, dst, kind)] = (data["unit"], -data["confidence"])
                        break
        return owners

    order: dict[str, int] = {}
    by_path: dict[str, FileIR] = {}
    for index, ir in enumerate(file_irs):
        order.setdefault(ir.path, index)
        by_path.setdefault(ir.path, ir)
    plan = plan_provenance(
        [ir for ir in file_irs if ir.path in dirty_files],
        dirty_files,
        contested_nodes,
        contested_edges,
        stored_owner,
        stored_edge_owner,
        order,
        None,
        by_path.get,
    )
    return plan, removed, dirty_edges, kept_edges, kept_refs


def _remove_unit_edges(graph: nx.MultiDiGraph, src: str, dst: str, kind: EdgeKind) -> bool:
    """Drop the pass-1 copies of ``(src, dst, kind)`` (#446); whether any was there."""
    if not graph.has_edge(src, dst):
        return False
    keys = [k for k, d in graph[src][dst].items() if d["kind"] is kind and d.get("unit")]
    for k in keys:
        graph.remove_edge(src, dst, k)
    return bool(keys)


def _makes_net(linker: _Linker, src: str, edge: Mapping[str, Any]) -> bool:
    """Whether the reference *edge* of *src* declares the undeclared net it names (LRM
    6.10): a connection, that of a gate too, or the target of a continuous assignment."""
    source = linker.node_obj.get(src)
    if source is None or source.language is Language.VHDL:
        return False
    if edge["attrs"].get("derived") == "connects":
        return True
    style = source.attrs.get("style")
    return style in ("gate", "primitive") or (
        edge["kind"] is EdgeKind.DRIVES and style == "continuous_assign"
    )


def _settle_implicit_nets(linker: _Linker) -> None:
    """Give each stub of an undeclared net a DECLARES edge from the scopes that
    refer to it, and from no other (#495).

    A stub is named by its module (``top.n``), so like-named modules of several
    files share it, and a reference that goes or comes changes which of them
    declare it. The references of the others are not re-resolved. With one
    declaring scope there is nothing to settle: the stub goes with its last
    reference (:func:`_gc_orphan_stubs`).

    One that no reference makes an implicit net, of one bit (LRM 6.10), is
    ``undeclared``: its width is not known (#573)."""
    graph = linker.graph
    for net, data in list(graph.nodes(data=True)):
        attrs = data.get("attrs", {})
        if (
            not attrs.get("unresolved")
            or attrs.get("dangling")
            or data["kind"] is not NodeKind.SIGNAL
        ):
            continue
        edges = list(graph.in_edges(net, keys=True, data=True))
        attrs.pop("undeclared", None)
        name = str(data["name"])  # ``p.q`` is no implicit net (#571)
        makes = not is_hier_name(name) and external_path(name) is None
        if not makes or not any(_makes_net(linker, src, d) for src, _, _, d in edges):
            attrs["undeclared"] = True
        declared = {src for src, _, _, d in edges if d["kind"] is EdgeKind.DECLARES}
        if len(declared) == 1:
            continue
        users = {src for src, _, _, d in edges if d["kind"] is not EdgeKind.DECLARES}
        scopes = {linker._enclosing_unit_id(src) for src in users} - {None}
        for src, _, key, d in edges:
            if d["kind"] is EdgeKind.DECLARES and src not in scopes:
                graph.remove_edge(src, net, key)
        for scope in sorted(str(s) for s in scopes - declared):
            _add_edge(graph, Edge(src=scope, dst=net, kind=EdgeKind.DECLARES))


def _stub_anchored(graph: nx.MultiDiGraph, node_id: str) -> bool:
    """Whether a ref still points at the stub *node_id*: an edge other than
    ``DECLARES`` / ``REFERS_TO``."""
    return any(
        d["kind"] not in (EdgeKind.DECLARES, EdgeKind.REFERS_TO)
        for _, _, d in (
            *graph.in_edges(node_id, data=True),
            *graph.out_edges(node_id, data=True),
        )
    )


def _drop_unbound_stub_children(linker: _Linker) -> None:
    """Remove, before the re-resolution, the stub children (ports, parameters) of
    stub modules that no surviving ref binds any more (#836).

    A full build makes a stub module's children in the order its refs first name
    them, and a positional connection to it binds by that order. The prior graph
    still holds the children the dirty refs made, in the old order, so a renamed
    pin (``.Q`` to ``.Z``) was appended after a stale ``Q`` and a positional
    connection kept binding ``Q``. Dropped here, they are made again in ref order
    by the refs that still name them."""
    graph = linker.graph
    stale = {
        child
        for parent, child, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.DECLARES
        and (graph.nodes[parent].get("attrs") or {}).get("unresolved")
        and (graph.nodes[child].get("attrs") or {}).get("unresolved")
        and not _stub_anchored(graph, child)
    }
    if not stale:
        return
    for parent in {u for child in stale for u, _v in graph.in_edges(child)}:
        if parent in linker.children:
            linker.children[parent] = [k for k in linker.children[parent] if k.id not in stale]
    for child in stale:
        linker.node_obj.pop(child, None)
        linker.parent.pop(child, None)
    graph.remove_nodes_from(stale)


def _gc_orphan_stubs(graph: nx.MultiDiGraph) -> None:
    """Remove unresolved stubs no surviving/re-emitted ref points at any more.

    A stub exists in a full build only because a ref resolved to it; after the
    incremental re-resolution some prior stubs (e.g. for a module that was just
    re-added, so its instances now resolve to the real node) are left with no
    non-``DECLARES`` edge. Such a stub — and the stub-child subtree it hosts —
    is dropped so the node set matches a full build exactly. So is the net that
    stands for ``pk::v`` in a unit (#573) with its last reference.
    """
    stubs = {n for n, d in graph.nodes(data=True) if is_placeholder(d["attrs"])}
    keep: set[str] = set()
    pending = [n for n in stubs if _stub_anchored(graph, n)]
    # A kept stub keeps its DECLARES *parent* (the hosting chain up to a stub
    # module), never its children: a full build only materializes a stub child
    # (``_stub_child``) for a ref that resolves to it, so a stub port whose last
    # binding went away must go even while its stub module is still instantiated.
    while pending:
        node_id = pending.pop()
        if node_id in keep:
            continue
        keep.add(node_id)
        for u, _v, d in graph.in_edges(node_id, data=True):
            if d["kind"] is EdgeKind.DECLARES and u in stubs and u not in keep:
                pending.append(u)
        # The nets a hierarchical name leads through (#571) are there for it alone.
        for _u, v, d in graph.out_edges(node_id, data=True):
            if d["kind"] is EdgeKind.REFERS_TO and v in stubs and v not in keep:
                pending.append(v)
    graph.remove_nodes_from(stubs - keep)
