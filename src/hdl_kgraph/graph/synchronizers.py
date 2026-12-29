"""CDC synchronizer recognition (#190).

:func:`hdl_kgraph.graph.clocks.cdc_crossings` reports every signal driven in
one clock domain and read in another. Most of those, on a real design, already
go through a proper synchronizer. This module **classifies** each crossing
instead of dropping any, so a misclassified real bug stays visible: a suspect
gains ``synchronizer: {kind, stages, confidence, evidence}`` or ``None``.

It reads the same per-process edges as the crossing core (DRIVES / READS /
CLOCKED_BY, per instance copy when #180 expanded a module) plus the
register-transfer facts the SystemVerilog parser records on each PROCESS
(``attrs["assigns"]``: ``[lhs, op, data roots, index roots]`` with ``op`` one
of ``copy`` / ``gray`` / ``logic`` / ``invert`` / ``not``, and
``attrs["cond_reads"]``: names read only in conditions, resets excluded). It
is shared verbatim by the NetworkX and SQL paths, which differ only in how they
look those facts up (:class:`Facts`).

Recognized structure (evidence ``structure``; confidence = the minimum of the
CLOCKED_BY / READS / DRIVES edges the chain rests on):

* **N-flop** (``n_flop``): the reader process copies the crossing net into a
  register (no operator, no non-constant select), that register is copied into
  another register in the same domain, and so on. Each register before the
  second stage must feed **only** the next stage: read by no other process and
  by no logic or condition in its own process. From the second stage on, a
  register that feeds anything else ends the chain there, complete (#253). A
  register that shifts into itself (an array or
  vector shift register, ``sync_q[i] <= sync_q[i-1]``) counts as two stages; its
  element-level fan-out cannot be seen at root granularity (documented limit).
  One that only holds (``else q <= q;``, #621) is one stage:
  ``attrs["holds"]`` tells the two apart (:mod:`hdl_kgraph.parser.holds`).
  Stages are chained through processes and through plain continuous-assign
  buffers, up to :data:`MAX_SYNC_STAGES`. The parser resolves blocking
  assignments of an edge-sensitive process in statement order (#261):
  ``m1 = a; m2 <= m1;`` is recorded as ``m2 copy [a]``, one stage, and the
  register ``m1``, which nothing then reads (``attrs["blocking"]`` names it,
  :meth:`_Classifier._dead`), is no branch of the chain. What reads another bit
  of a vector than a stage drives is no reader of that stage (#685,
  :mod:`hdl_kgraph.graph.bit_reach`).
* **Gray** (``gray``): a multi-bit crossing into an n-flop synchronizer whose
  source register is loaded from a binary-to-gray conversion (``b ^ (b >> 1)``,
  in its own process or in the combinational next-state that feeds it). A
  ``*gray*`` name alone is name evidence (capped).
* **Multi-bit n-flop** (``multi_bit_n_flop``): a multi-bit crossing (a packed
  range other than ``[k:k]``, more than one element of an unpacked array
  (#509), a parametric width, a non-scalar type) into an n-flop with no gray
  evidence. One constant bit of the net (``assign w = q[1];``) is an n-flop
  where no other bit of it reaches the capture clock (#548,
  :mod:`hdl_kgraph.graph.elements`). The same holds where each bit goes through
  a synchronizer module of one bit of its own (#570,
  :mod:`hdl_kgraph.graph.bus_bits`). Each bit is synchronized, but the bits
  can resolve in different cycles, so this counts as **unsynchronized**
  (:func:`is_unsynchronized`).

Disqualified (``None``, no hint can override): the crossing net, or a register
before the second stage, is used in logic or in a condition — the
"combinational logic between the flops" case.

An inverter is no such logic (#606): it has one input, which changes once per
launch edge, so it cannot glitch. ``assign n = ~a_q;`` in front of the
synchronizer, ``m <= ~a_q;`` or ``q <= ~m;`` in it count as copies, but only
for this verdict, in a pass of its own (:meth:`_Classifier.inverted`) over the
crossings nothing else recognizes. An inverted net is another value: everything
else here (gray pointers, handshakes, FIFOs, reset synchronizers) reads
``invert`` as logic. ``not`` (``!a``) is an inverter of one bit and a reduction
of several. A register loaded with its own inverse (``t <= ~t``) is a toggle.

Hints (evidence ``attribute`` / ``name``, confidence capped at
:data:`SYNC_HINT_CAP`, ``stages`` ``None``): only when the structure is
*inconclusive*, not when it disqualifies — a first-stage register that fans out
to several flops, none of which uses it in logic (#685), or a process with no
register-transfer facts (a VHDL process that is not understood, #796; the
SystemVerilog facts are always recorded, so an SV process without them is a
stale pre-#190 IR and gets no hint, which keeps a stale summary conservative).
An ``ASYNC_REG``-style attribute (``(* ASYNC_REG = "TRUE" *)``, any
``*sync*`` / ``*cdc*`` attribute) on a first-stage register, then a
``*sync*`` / ``*meta*`` / ``*_ffN`` name.

* **Handshake** (``handshake``, second pass): a crossing the reader only
  *copies*, in a process whose condition reads — directly or through one
  combinational net — a net another crossing from the same launch domain
  synchronized into this one (req/ack, mux-recirculation) — or, #235, through
  a register of this domain loaded straight from a single-bit one (a
  registered edge detect, ``start_q <= req_m & ~req_d``). ``via`` names the
  request's synchronizer. Stability of the data while the control is in
  flight is a protocol property and is not checked.

* **Async FIFO** (``async_fifo``, second pass, #218): data read out of a
  gray-pointer FIFO's memory, recognized from the memory rather than from the
  reader. The launching process is the only writer of a net it writes only at
  an index computed from write-domain registers; the crossing net is that net,
  or combinational logic of it (any depth) with no other write-domain register
  in the cone, and every read of the memory is at an index computed from
  read-domain registers; each write-index register is the pointer (binary or
  gray) a ``gray`` crossing carries into the read domain, and each read-index
  register one a ``gray`` crossing carries back. Logic after the read belongs
  to the read domain, so neither a registered ``empty`` nor the reader using
  the data in logic changes the verdict. That the reader only reads while the
  FIFO is not empty is not checked. See :meth:`_Classifier.async_fifo`.

Disqualifying also: logic or a mux between the launching register and the
crossing net (it can glitch); see :meth:`_Classifier.source`. Every ``None``
verdict says why (:class:`Unsynchronized`, #203).

Before classifying, :func:`refine_crossings` checks each crossing against the
assignment facts (#224): the combinational bridge is process-grained, so a
net one ``always_comb`` assigns only from its own domain's state still
"inherits" every domain the process reads. A crossing whose net no
assignment chain links to a register of the launch domain is dropped; one
whose bridge launcher is not on such a chain gets the nearest register that
is. A cone through a process without facts is left as the bridge reported it.

Not recognized: pulse/toggle synchronizers as such (their single-bit leg is an
ordinary ``n_flop``), a FIFO memory whose pointers are not both recognized as
``gray`` (binary pointers), and the clock edge (a negedge/posedge pair of one
clock is one domain here).
"""

from __future__ import annotations

import dataclasses
import functools
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from hdl_kgraph.graph.bus_bits import BusBits
from hdl_kgraph.graph.elements import ElementReads, is_cut, is_output

if TYPE_CHECKING:
    from hdl_kgraph.graph.bit_reach import BitReach

#: Confidence cap for attribute- or name-only evidence.
SYNC_HINT_CAP = 0.6
#: Stages counted past this are not chased (the verdict is already ``n_flop``).
MAX_SYNC_STAGES = 8
#: Combinational levels :meth:`_Classifier.async_fifo` follows (cone and index).
MAX_FIFO_CONE = 64
#: Kinds that still count as unsynchronized (``unsynchronized_count``).
UNSAFE_KINDS = frozenset({"multi_bit_n_flop"})

_SYNC_NAME_RE = re.compile(r"sync|meta|_ff\d+(?:_|$)", re.IGNORECASE)
_SYNC_ATTR_RE = re.compile(r"^async_reg$|sync|cdc", re.IGNORECASE)
_GRAY_NAME_RE = re.compile(r"gr[ae]y|gry", re.IGNORECASE)
_FALSE_VALUES = frozenset({"false", "0", "no", "off"})
#: Id prefix of a name no declaration resolved (:func:`hdl_kgraph.ids.stub_node_id`).
_UNRESOLVED = "unresolved:"
_HDL_WITH_FACTS = frozenset({"systemverilog", "verilog"})
#: One bracketed dimension of a declaration.
_DIM_RE = re.compile(r"\[([^\]]*)\]")
#: Type words that leave a net one bit wide (SV and VHDL).
_SCALAR_WORDS = frozenset(
    {
        "input",
        "output",
        "inout",
        "ref",
        "var",
        "logic",
        "wire",
        "reg",
        "bit",
        "signed",
        "unsigned",
        "tri",
        "tri0",
        "tri1",
        "triand",
        "trior",
        "wand",
        "wor",
        "uwire",
        "supply0",
        "supply1",
        "std_logic",
        "std_ulogic",
        "boolean",
        "in",
        "out",
        "buffer",
        "signal",
    }
)


@dataclass(frozen=True)
class Synchronizer:
    """A recognized synchronizer on a CDC suspect. ``stages`` is a lower bound
    (``None`` for hint-only evidence).

    ``via`` (#235) is set on a ``handshake`` only: the synchronizer of the
    request that qualifies the capture — the first-stage process of that
    request's crossing; its node id from the classifier, its qualified name
    (``cdc_sync.always@114``) once :meth:`labelled` for the payload, where it
    is present only when set.

    ``read_by`` names the units that read a stage before the last by a
    hierarchical name and that nothing instantiates (#571): a testbench does not
    make the synchronizer unsafe, but logic that is built would.
    """

    kind: str
    stages: int | None
    confidence: float
    evidence: str
    via: str | None = None
    read_by: tuple[str, ...] = ()

    def labelled(self, label: Callable[[str], str]) -> Synchronizer:
        """This verdict with ``via`` mapped through *label* (an id -> qualified name)."""
        if self.via is None:
            return self
        return dataclasses.replace(self, via=label(self.via))


#: Why a crossing has no synchronizer (#203); see :class:`Unsynchronized`.
UNSYNC_REASONS = ("logic_before_sync", "logic_in_chain", "no_synchronizer", "unknown")


@dataclass(frozen=True)
class Unsynchronized:
    """Why a crossing's ``synchronizer`` is ``None`` (#203).

    ``reason`` is one of :data:`UNSYNC_REASONS`; the first check that fails
    decides, in the order the classifier makes them:

    * ``logic_in_chain`` — the reader uses the crossing net in logic, a mux
      select or a condition; or a register before the second stage does, feeds
      logic, or fans out to several processes (the first stage must feed only
      the next one).
    * ``logic_before_sync`` — the capture side is fine or inconclusive, but the
      crossing net is not a plain copy of the launching register: logic, a mux
      or a second register drives it, and that can glitch. ``via`` is the
      process that does, e.g. the ``assign`` computing the net: its node id
      from the classifier, its qualified name (``timer.assign@230``) once
      :meth:`labelled` for the payload.
    * ``unknown`` — the walk reached a process without register-transfer
      facts (an IR built before #190, or a VHDL process that is not understood), so
      no verdict can be given.
    * ``no_synchronizer`` — none of the above: no second register stage
      follows the capture (a single flop, or the net is not registered at all).

    A ``multi_bit_n_flop`` verdict has a kind and no reason: its kind says why
    it still counts as unsynchronized.
    """

    reason: str
    via: str | None = None

    def labelled(self, label: Callable[[str], str]) -> Unsynchronized:
        """This reason with ``via`` mapped through *label* (an id -> qualified name)."""
        return self if self.via is None else Unsynchronized(self.reason, label(self.via))


def is_unsynchronized(sync: Synchronizer | Mapping[str, Any] | None) -> bool:
    """True for a suspect with no synchronizer, or an unsafe one."""
    if sync is None:
        return True
    kind = sync["kind"] if isinstance(sync, Mapping) else sync.kind
    return kind in UNSAFE_KINDS


def counts_unsynchronized(
    sync: Synchronizer | Mapping[str, Any] | None, conditional: Mapping[str, Any] | None
) -> bool:
    """Whether a suspect counts toward ``unsynchronized_count`` (#190, #193).

    Unsynchronized (:func:`is_unsynchronized`), unless it is an `` `ifdef ``
    alternative whose crossing is synchronized in the selected branch
    (``conditional["alternative"]`` names that synchronizer's kind).
    """
    if not is_unsynchronized(sync):
        return False
    return conditional is None or conditional.get("alternative") is None


def branch_alternatives(
    crossings: Iterable[tuple[str, str, str, str, str, float]],
    syncs: Iterable[Synchronizer | None],
    facts: Facts,
    base_id: Callable[[str], str],
) -> list[dict[str, Any] | None]:
    """The ``conditional`` mark of each crossing, in order (#193).

    With no defines, both-branches mode keeps every `` `ifdef `` alternative
    and stamps the declarations of the non-selected branches
    ``attrs["conditional"]``. A crossing whose signal, driver or reader process
    is such a declaration exists only in one configuration of the design; it
    is marked ``{"alternative": <kind> | None}`` instead of ``None``.

    ``alternative`` names a recognized (safe) synchronizer on the **same
    crossing** in the selected branch: a non-conditional crossing with the same
    driver, the same launch and capture domains, and either the same signal
    (the alternative branch adds another reader of it) or the same reader
    process (the alternative branch feeds that process through another net).
    Such a suspect is not counted as unsynchronized
    (:func:`counts_unsynchronized`): the real synchronizer is in the other
    branch. ``None`` means no synchronizer was found for it on the selected
    side, so it still counts. Evidence is the preprocessor's branch stamp, not
    a macro name; with explicit defines nothing is stamped, so nothing changes.
    """
    crossings = list(crossings)
    syncs = list(syncs)

    def conditional(c: tuple[str, str, str, str, str, float]) -> bool:
        sig, driver, _root, proc, _rroot, _conf = c
        net = facts.net(base_id(sig))
        return bool(net and net.conditional) or any(
            bool((p := facts.proc(base_id(n))) and p.conditional) for n in (driver, proc)
        )

    marks = [conditional(c) for c in crossings]
    if not any(marks):
        return [None] * len(crossings)
    # (driver, launch, capture, signal | reader) -> safe kinds on the selected side.
    safe: dict[tuple[str, str, str, str, str], set[str]] = defaultdict(set)
    for c, sync, cond in zip(crossings, syncs, marks, strict=True):
        if cond or sync is None or is_unsynchronized(sync):
            continue
        sig, driver, root, proc, rroot, _conf = c
        safe[(driver, root, rroot, "sig", sig)].add(sync.kind)
        safe[(driver, root, rroot, "proc", proc)].add(sync.kind)
    out: list[dict[str, Any] | None] = []
    for c, cond in zip(crossings, marks, strict=True):
        if not cond:
            out.append(None)
            continue
        sig, driver, root, proc, rroot, _conf = c
        kinds = safe.get((driver, root, rroot, "sig", sig), set()) | safe.get(
            (driver, root, rroot, "proc", proc), set()
        )
        out.append({"alternative": min(kinds) if kinds else None})
    return out


@dataclass(frozen=True)
class ProcFacts:
    """A PROCESS node's register-transfer facts (``assigns`` ``None`` = unknown)."""

    language: str
    assigns: tuple[tuple[str, str, tuple[str, ...], tuple[str, ...]], ...] | None
    cond_reads: frozenset[str]
    #: What the variables of an edge-sensitive process are made of: no fact says
    #: where that goes (``attrs["local_reads"]``, #767).
    local_reads: frozenset[str] = field(default=frozenset(), kw_only=True)
    #: Declared in an `` `ifdef `` alternative that both-branches mode kept
    #: (``attrs["conditional"]``, #193); see :func:`branch_alternatives`.
    conditional: bool = False
    #: ``(select, value, names)``: the names the process no longer reads when
    #: the net *select* is tied to *value* (``attrs["select_drops"]``, #236).
    #: The value may be :data:`~hdl_kgraph.graph.selects.SOME_BIT` (#693).
    select_drops: tuple[tuple[str, str, tuple[str, ...]], ...] = ()
    #: The names an edge-sensitive process assigns with a blocking assignment
    #: (``attrs["blocking"]``, #261); ``assigns`` already resolves its reads.
    blocking: frozenset[str] = frozenset()
    #: name -> index texts, for a net the process reads only one
    #: constant-looking element of (``attrs["elements"]``, #548).
    elements: Mapping[str, tuple[str, ...]] = field(default_factory=dict, hash=False)
    #: The names a part of which is loaded from another part (``attrs["shifts"]``,
    #: #606).
    shifts: frozenset[str] = frozenset()
    #: ``(register, source)``: *source*, the register or a net it feeds, only
    #: brings the register's own value back (``attrs["holds"]``, #621).
    holds: frozenset[tuple[str, str]] = frozenset()
    #: The parts of nets the process reads (``r``) and writes (``w``), the edge
    #: terms (``e``) and assignments (``a``) it has (``attrs["parts"]``, #632), and
    #: the generate loops around it (``attrs["loops"]``, #661).
    parts: Mapping[str, Any] = field(default_factory=dict, hash=False)
    loops: Mapping[str, Any] = field(default_factory=dict, hash=False)
    #: The parts of the ``nets`` that the assignments of a process in generate ``loops``
    #: read or write, where the variable of a loop is still in an index of ``assigns``
    #: (``attrs["loop_parts"]``, #773).
    loop_parts: Mapping[str, Any] = field(default_factory=dict, hash=False)
    #: The variables of the ``for`` loops in it that ``parts`` names, each with its bounds
    #: (``attrs["inner_loops"]``, #797).
    inner_loops: Mapping[str, Any] = field(default_factory=dict, hash=False)
    #: It stands for a constant value in a declaration (``logic [1:0] v = 0;``).
    initial: bool = False
    #: ``(net, source, inverted)``: the nets it only copies or inverts another net
    #: to, of plain names (``attrs["net_aliases"]``, #198, ``attrs["moves"]``, #428).
    #: None of a process that some `ifdef or generate branch leaves out.
    moves: tuple[tuple[str, str, bool], ...] = ()
    #: ``(target, source)``: the text of each assignment of an ``assign`` or combinational
    #: process that copies or inverts nets or parts of them: ``attrs["copies"]`` (#664),
    #: or ``net_aliases``, ``part_copies`` and ``moves``.
    copies: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class NetFacts:
    name: str
    type_text: str
    attr_hints: tuple[str, ...]
    conditional: bool = False  # as :attr:`ProcFacts.conditional`
    #: A port (it has a direction): a net the design may read from outside.
    port: bool = False
    #: An output port: nothing outside its unit drives it.
    output: bool = False
    #: An ``inout`` port: driven from both sides.
    inout: bool = False
    unpacked_dims: str = ""
    #: The numbers of the generate blocks it is declared in (#476).
    blocks: tuple[int, ...] = ()
    #: No declaration was found, and it is no implicit net, which has one bit (#573).
    undeclared: bool = False

    @property
    def wide(self) -> bool:
        """Whether the net has more than one bit (unknown counts as wide)."""
        return self.undeclared or multi_bit(self.type_text) or many_elements(self.unpacked_dims)


#: What a process with ``attrs["cut"]`` (#664) says of one compile only.
_OF_ONE_COMPILE = (
    "parts",
    "loop_parts",
    "inner_loops",
    "net_aliases",
    "moves",
    "part_copies",
    "copies",
    "index_loops",
)


def proc_facts_from(language: str | None, attrs: Mapping[str, Any]) -> ProcFacts:
    if attrs.get("cut"):
        gone = (*_OF_ONE_COMPILE, *(("elements",) if is_cut(attrs) else ()))
        attrs = {key: value for key, value in attrs.items() if key not in gone}
    raw = attrs.get("assigns")
    assigns = (
        None
        if raw is None
        else tuple((str(a[0]), str(a[1]), tuple(a[2]), tuple(a[3])) for a in raw)
    )
    return ProcFacts(
        language=str(language or ""),
        assigns=assigns,
        cond_reads=frozenset(attrs.get("cond_reads") or ()),
        local_reads=frozenset(str(n) for n in attrs.get("local_reads") or ()),
        conditional=bool(attrs.get("conditional")),
        select_drops=tuple(
            (str(sel), str(value), tuple(str(n) for n in names))
            for sel, value, names in attrs.get("select_drops") or ()
        ),
        blocking=frozenset(str(n) for n in attrs.get("blocking") or ()),
        elements={
            str(name): tuple(str(i) for i in indices)
            for name, indices in (attrs.get("elements") or {}).items()
        },
        shifts=frozenset(str(n) for n in attrs.get("shifts") or ()),
        holds=frozenset((str(reg), str(src)) for reg, src in attrs.get("holds") or ()),
        parts=attrs.get("parts") or {},
        loops=attrs.get("loops") or attrs.get("index_loops") or {},
        loop_parts=attrs.get("loop_parts") or {},
        inner_loops=attrs.get("inner_loops") or {},
        initial=bool(attrs.get("decl_init"))
        and not any(data or index for _lhs, _op, data, index in attrs.get("assigns") or ()),
        moves=()
        if attrs.get("conditional") or attrs.get("cond_generate")
        else (
            *((str(lhs), str(rhs), False) for lhs, rhs in attrs.get("net_aliases") or ()),
            *((str(lhs), str(rhs), bool(inv)) for lhs, rhs, inv in attrs.get("moves") or ()),
        ),
        copies=tuple(
            (str(pair[0]), str(pair[1]))
            for key in (
                ["copies"] if "copies" in attrs else ["net_aliases", "part_copies", "moves"]
            )
            for pair in attrs.get(key) or ()
        ),
    )


def net_facts_from(name: str, attrs: Mapping[str, Any]) -> NetFacts:
    attributes = attrs.get("attributes") or {}
    hints = tuple(
        sorted(
            key
            for key, value in attributes.items()
            if _SYNC_ATTR_RE.search(key) and str(value).strip().lower() not in _FALSE_VALUES
        )
    )
    return NetFacts(
        name=name,
        type_text=str(attrs.get("type_text") or ""),
        attr_hints=hints,
        conditional=bool(attrs.get("conditional")),
        port=attrs.get("direction") is not None,
        output=str(attrs.get("direction")).lower() in ("output", "out", "buffer"),
        inout=str(attrs.get("direction")).lower() == "inout",
        unpacked_dims=str(attrs.get("unpacked_dims") or ""),
        undeclared=bool(attrs.get("undeclared")) or is_cut(attrs),
        blocks=tuple(attrs.get("blocks") or ()),
    )


def multi_bit(type_text: str) -> bool:
    """Whether a declared type is wider than one bit (unknown counts as wide)."""
    text = type_text.lower()
    dims = _DIM_RE.findall(text)
    if dims:
        return any(not _one_index(dim) for dim in dims)
    if "vector" in text or "(" in text:
        return True
    return not set(re.findall(r"[a-z_][a-z0-9_]*", text)) <= _SCALAR_WORDS


def many_elements(unpacked_dims: str) -> bool:
    """Whether an array of these unpacked dimensions (``[7:0]``, ``[8]``; empty
    for no array) has more than one element (#509). Unlike a packed range,
    ``[1]`` is a size: one element. An unknown size (a parameter, a queue, a
    dynamic or associative array) counts as many."""
    return any(dim.strip() != "1" and not _one_index(dim) for dim in _DIM_RE.findall(unpacked_dims))


def _one_index(dim: str) -> bool:
    """Whether the range *dim* has one index: ``k:k``."""
    low, colon, high = dim.partition(":")
    return bool(colon) and low.strip() == high.strip()


class Facts(Protocol):
    """Node lookups the classifier needs, by **real** node id."""

    def proc(self, node_id: str) -> ProcFacts | None: ...
    def net(self, node_id: str) -> NetFacts | None: ...


class MappingFacts:
    """:class:`Facts` over two lookups returning ``(language|name, attrs)``."""

    def __init__(
        self,
        proc_of: Callable[[str], tuple[str, Mapping[str, Any]] | None],
        net_of: Callable[[str], tuple[str, Mapping[str, Any]] | None],
    ) -> None:
        self._proc_of = proc_of
        self._net_of = net_of
        self._procs: dict[str, ProcFacts | None] = {}
        self._nets: dict[str, NetFacts | None] = {}

    def proc(self, node_id: str) -> ProcFacts | None:
        if node_id not in self._procs:
            row = self._proc_of(node_id)
            self._procs[node_id] = None if row is None else proc_facts_from(*row)
        return self._procs[node_id]

    def net(self, node_id: str) -> NetFacts | None:
        if node_id not in self._nets:
            row = self._net_of(node_id)
            self._nets[node_id] = None if row is None else net_facts_from(*row)
        return self._nets[node_id]


@dataclass
class _Shape:
    """One process's register-transfer graph, in alias-root space."""

    edges: dict[str, set[str]]  # copy source root -> lhs roots
    logic: set[str]  # roots used in logic, a non-constant select or a condition
    cond: set[str]  # roots read in a condition (a subset of ``logic``)
    gray_lhs: set[str]  # roots loaded from ``b ^ (b >> 1)``
    logic_lhs: set[str]  # roots loaded from anything but a plain copy
    copy_srcs: dict[str, set[str]]  # lhs root -> copy source roots
    read_conf: dict[str, float]
    drive_conf: dict[str, float]
    drive_ids: dict[str, list[str]]  # lhs root -> driven net ids
    #: Every assignment in root space: ``(lhs, op, data roots, index roots)``.
    transfers: tuple[tuple[str, str, frozenset[str], frozenset[str]], ...] = ()
    #: Roots a blocking assignment sets (#261; :meth:`_Classifier._dead`).
    temps: frozenset[str] = frozenset()
    #: ``(source root, register root)`` of :attr:`ProcFacts.holds` (#621).
    holds: frozenset[tuple[str, str]] = frozenset()
    #: Roots of :attr:`ProcFacts.local_reads`, which may go anywhere (a subset of
    #: ``logic``, #767).
    local: frozenset[str] = frozenset()
    #: ``(select root, value, roots)`` of :attr:`ProcFacts.select_drops`: what the
    #: process no longer reads with the select at that value (#821).
    drops: tuple[tuple[str, str, frozenset[str]], ...] = ()


#: One process's reads of a cone: its assignments (``_Shape.transfers``) and
#: condition roots.
_Reads = tuple[Iterable[tuple[str, str, frozenset[str], frozenset[str]]], set[str]]

#: ``(stages, status, confidence)``; status ``ok`` (2+ stages), ``logic``
#: (disqualified) or ``unknown`` (inconclusive).
_Verdict = tuple[int, str, float]


#: What a verdict rests on (#656): a net's ``"drivers"`` or ``"readers"``, that
#: it has one reader (``"fanout"``), a process's ``"shape"``, or a ``"net"``
#: another crossing's verdict is about.
Question = tuple[str, str]


#: What feeds a net that joins several instances (:meth:`_Classifier._front`):
#: the ``(net, register)`` that launch it, whether some part of a wide net does,
#: and why not all of it comes straight from a register.
_Front = tuple[list[tuple[str, str]], bool, "Unsynchronized | None"]


class _Classifier:
    def __init__(
        self,
        index: Any,  # clocks.CdcIndex (kept untyped: clocks imports this module)
        facts: Facts,
        base_id: Callable[[str], str],
        elements: ElementReads | None = None,
        joined: frozenset[Question] = frozenset(),
        bits: BitReach | None = None,
        buses: BusBits | None = None,
    ) -> None:
        self._ix = index
        #: Tells a bus through one synchronizer per bit from one bit (#570).
        self._buses = buses
        #: Tells the readers of one bit of a net from those of another (#685).
        self._bits = bits
        self._elements = elements
        self._facts = facts
        self._base = base_id
        #: What the verdicts so far rest on, when recorded (#656).
        self.asked: set[Question] | None = set() if joined else None
        #: Those whose answer is one for several instances of a module that could
        #: not be told apart: the strictest verdict holds (:meth:`_strictest`).
        self._joined = joined
        #: The ends of the chain being walked, with fewer than two stages so far,
        #: each with the process that drives it there.
        self._short: set[tuple[str, str]] = set()
        #: Whether its first stage is read outside its process, too.
        self._branches = False
        self._fronts: dict[tuple[str, str, str, bool], _Front] = {}
        # Kept with the index: several classifiers read the same processes (#656).
        self._shapes: dict[str, _Shape | None]
        #: As :attr:`_shapes`, inverters being copies (#606).
        self._inverted: dict[str, _Shape | None]
        self._shapes, self._inverted = getattr(index, "shapes", None) or ({}, {})
        self._inverting = False
        #: Whether all that crosses comes through one net a select link feeds, as
        #: :meth:`source` found it; not the crossing net itself, a port that may
        #: merge several instances (#606).
        self._through = False
        #: The registers of the chain being walked.
        self._path: set[str] = set()
        #: Final-stage nets (and their plain buffers) of the chain being walked,
        #: each with the process that drives it there.
        self._finals: set[tuple[str, str]] = set()
        #: The walk reached an SV process with no transfer facts (a stale IR).
        self._stale = False
        #: The walk reached any process without transfer facts (see ``unknown``).
        self._no_facts = False
        #: A register before the second stage fed several processes.
        self._fanout = False
        #: The units that look at a register before the second stage (#571).
        self._lookers: set[str] = set()
        #: Why the last classified crossing has no synchronizer (#203).
        self.unsync: Unsynchronized | None = None
        #: The last :meth:`source` walk followed a select link (#224).
        self._linked = False
        #: Several iterations of a generate loop gave it a bit each, of a register of
        #: their own (#812).
        self._in_turns = False
        #: (launch root, capture root) -> synchronized nets in the capture domain,
        #: with that synchronizer's confidence; the handshake qualifiers.
        self.sync_out: dict[tuple[str, str], dict[str, float]] = {}
        #: (launch root, capture root) -> synchronized net -> the first-stage
        #: process of the synchronizer behind it (best confidence, then
        #: smallest id): a handshake's ``via`` (#235).
        self.sync_via: dict[tuple[str, str], dict[str, str]] = {}
        #: (launch root, capture root) -> the synchronized nets of single-bit
        #: (``n_flop``) verdicts: the requests a registered enable may load
        #: from (#235). A gray pointer is no request.
        self.sync_bits: dict[tuple[str, str], set[str]] = {}
        #: (launch root, capture root) -> ``(synchronized net, the process that drives
        #: it)``: the other drivers of a vector write bits that may not be (#685).
        self.sync_drivers: dict[tuple[str, str], set[tuple[str, str]]] = {}
        #: (launch root, capture root) -> launching registers of the ``gray``
        #: crossings between them, with that verdict's confidence; the
        #: pointers :meth:`async_fifo` looks for.
        self.gray_src: dict[tuple[str, str], dict[str, float]] = {}

    # -- what a verdict rests on (#656) -------------------------------------- #
    def ask(self, name: str, question: str) -> None:
        if self.asked is not None:
            self.asked.add((name, question))

    def _drivers(self, net: str) -> list[str]:
        self.ask(net, "drivers")
        found: list[str] = self._ix.drivers.get(net, [])
        return found

    def _readers(self, net: str) -> list[str]:
        self.ask(net, "readers")
        found: list[str] = self._ix.readers.get(net, [])
        return found

    def _readers_of(self, net: str, owner: str) -> list[str]:
        """The other processes that may read a bit of *net* that *owner* drives
        (#685): what reads another bit of a vector is behind another register."""
        return [
            reader
            for reader in self._readers(net)
            if reader != owner and (self._bits is None or self._bits.meets(owner, net, reader))
        ]

    def _drivers_of(self, net: str, reader: str) -> list[str]:
        """What may drive a bit of *net* that *reader* reads (#685)."""
        found = self._drivers(net)
        return found if self._bits is None else self._bits.sources(net, reader)

    # -- per-process shape -------------------------------------------------- #
    def _name(self, node_id: str) -> str | None:
        net = self._facts.net(self._base(node_id))
        return None if net is None else net.name

    def _declared(self, node_id: str) -> tuple[str, tuple[int, ...]]:
        """The scope and name of the net *node_id* in its unit, which nets of
        several generate blocks share (#476), and the blocks it is in."""
        base = self._base(node_id)
        net = self._facts.net(base)
        path = base.partition("::")[2].partition(":")[2].partition("@")[0]
        return path, () if net is None else net.blocks

    def shape(self, proc: str) -> _Shape | None:
        self.ask(proc, "shape")
        shapes = self._inverted if self._inverting else self._shapes
        if proc not in shapes:
            shapes[proc] = self._build_shape(proc)
        return shapes[proc]

    def _proc_facts(self, proc: str) -> ProcFacts | None:
        """The facts of *proc*, or of the expression on a port it is (#520)."""
        expressions: Mapping[str, ProcFacts | None] = getattr(self._ix, "expressions", {})
        return expressions[proc] if proc in expressions else self._facts.proc(self._base(proc))

    def _build_shape(self, proc: str) -> _Shape | None:
        link = getattr(self._ix, "links", {}).get(proc)
        if link is not None:
            return self._link_shape(proc, *link)
        facts = self._proc_facts(proc)
        if facts is None or facts.assigns is None:
            return None
        read_root: dict[str, str] = {}
        read_sig: dict[str, str] = {}
        drive_root: dict[str, str] = {}
        read_conf: dict[str, float] = {}
        drive_conf: dict[str, float] = {}
        drive_ids: dict[str, list[str]] = {}
        # A name that means the nets of several generate blocks here (#476): the
        # process's own and one that a function it calls sees, or a net of an `ifdef
        # branch and the one it hides. The facts do not tell which moves where.
        meant: dict[str, dict[tuple[int, ...], set[str]]] = defaultdict(lambda: defaultdict(set))
        for root, conf, sig in self._ix.reads.get(proc, []):
            name = self._name(sig)
            if name is not None:
                scope, blocks = self._declared(sig)
                meant[scope][blocks].add(root)
                read_root.setdefault(name, root)
                read_sig.setdefault(name, sig)
            read_conf[root] = max(conf, read_conf.get(root, conf))
        for root, conf, sig in self._ix.drives.get(proc, []):
            name = self._name(sig)
            if name is not None:
                scope, blocks = self._declared(sig)
                meant[scope][blocks].add(root)
                drive_root.setdefault(name, root)
            drive_conf[root] = max(conf, drive_conf.get(root, conf))
            ids = drive_ids.setdefault(root, [])
            if sig not in ids:
                ids.append(sig)

        def root_of(name: str) -> str | None:
            # Unresolved names (parameters, constants) are not nets.
            return read_root.get(name) or drive_root.get(name)

        edges: dict[str, set[str]] = {}
        copy_srcs: dict[str, set[str]] = {}
        unsure = {
            root
            for nets in meant.values()
            if len(nets) > 1
            for roots in nets.values()
            for root in roots
        }
        logic: set[str] = set(unsure)
        gray_lhs: set[str] = set()
        logic_lhs: set[str] = unsure.intersection(drive_conf)
        transfers: list[tuple[str, str, frozenset[str], frozenset[str]]] = []
        fixed = self._ix.fixed_genvars(proc) if facts.loop_parts else frozenset()
        for lhs, op, data, index in facts.assigns:
            lroot = drive_root.get(lhs)
            if lroot is None:
                continue
            srcs = {r for r in map(root_of, data) if r is not None}
            idx = {r for r in map(root_of, set(index) - fixed) if r is not None}
            transfers.append((lroot, op, frozenset(srcs), frozenset(idx)))
            moves = op == "copy" or (
                self._inverting
                and lroot not in srcs  # a toggle, no shift register
                and (op == "invert" or (op == "not" and self._is_bit(proc, data, read_sig)))
            )
            if self._inverting and moves and srcs == {lroot} and lhs not in facts.shifts:
                continue  # ``q <= q`` holds the value; ``s[1] <= s[0]`` is a stage
            if moves and not idx and lhs in data and (lhs, lhs) in facts.holds:
                srcs = {r for r in map(root_of, set(data) - {lhs}) if r is not None}
            if moves and not idx:
                for src in srcs:
                    edges.setdefault(src, set()).add(lroot)
                copy_srcs.setdefault(lroot, set()).update(srcs)
            else:
                logic |= srcs | idx
                logic_lhs.add(lroot)
                if op == "gray" and not idx:
                    gray_lhs.add(lroot)
        cond = {r for r in map(root_of, facts.cond_reads) if r is not None}
        local = frozenset(r for r in map(root_of, facts.local_reads) if r is not None)
        logic |= cond | local
        holds: set[tuple[str, str]] = set()
        for lhs, name in facts.holds:
            source, register = root_of(name), drive_root.get(lhs)
            if source is not None and register is not None:
                holds.add((source, register))
        drops = tuple(
            (sel_root, value, frozenset(r for r in map(root_of, names) if r is not None))
            for sel, value, names in facts.select_drops
            if (sel_root := root_of(sel)) is not None
        )
        return _Shape(
            edges,
            logic,
            cond,
            gray_lhs,
            logic_lhs,
            copy_srcs,
            read_conf,
            drive_conf,
            drive_ids,
            tuple(transfers),
            frozenset(r for r in map(drive_root.get, facts.blocking) if r is not None),
            frozenset(holds),
            local,
            drops,
        )

    def _is_bit(self, proc: str, data: tuple[str, ...], read: Mapping[str, str]) -> bool:
        """Whether the names *data* (*read*: name -> net id) are one bit in all,
        so that ``!`` inverts it: a scalar, or one element of a vector (#606)."""
        if len(data) != 1 or data[0] not in read:
            return False
        net = self._base(read[data[0]])
        facts = self._facts.net(net)
        if facts is None or net.startswith(_UNRESOLVED):
            return False
        if not facts.wide:
            return True
        element = self._element(proc, net)
        return (
            element is not None
            and self._elements is not None
            and self._elements.is_bit(net, element)
        )

    def _link_shape(self, proc: str, src: str, dst: str) -> _Shape:
        """A select link (#224, ``.q_o(x[s])``): a plain copy of *src* into *dst*."""
        read_conf = {root: conf for root, conf, _sig in self._ix.reads.get(proc, [])}
        drive_conf: dict[str, float] = {}
        drive_ids: dict[str, list[str]] = {}
        for root, conf, sig in self._ix.drives.get(proc, []):
            drive_conf[root] = conf
            drive_ids.setdefault(root, []).append(sig)
        return _Shape(
            {src: {dst}},
            set(),
            set(),
            set(),
            set(),
            {dst: {src}},
            read_conf,
            drive_conf,
            drive_ids,
            ((dst, "copy", frozenset({src}), frozenset()),),
        )

    # -- the stage walk ----------------------------------------------------- #
    def stage(self, src: str, proc: str, domain: str, acc: int, hops: int) -> _Verdict:
        """Stages from *src* into *proc* (and onward), *acc* stages so far."""
        held = self._ix.proc_domain.get(proc)
        if held is None or held[0] != domain or hops > MAX_SYNC_STAGES:
            return acc, "unknown", 1.0
        shape = self.shape(proc)
        if shape is None:
            facts = self._facts.proc(self._base(proc))
            self._stale = self._stale or facts is None or facts.language in _HDL_WITH_FACTS
            self._no_facts = True
            return acc, "unknown", 1.0
        if src in shape.logic:
            return acc, "logic", 1.0
        first = self._live(sorted(self._onward(src, proc, shape) - {src}), proc, shape)
        if not first:
            return acc, "unknown", 1.0
        conf = min(held[1], shape.read_conf.get(src, 1.0))
        verdicts = [self._walk(x, proc, shape, domain, acc, frozenset(), hops) for x in first]
        stages, status, vconf = _weakest(verdicts)
        return stages, status, min(conf, vconf)

    def _walk(
        self,
        reg: str,
        proc: str,
        shape: _Shape,
        domain: str,
        acc: int,
        seen: frozenset[str],
        hops: int,
    ) -> _Verdict:
        if reg in seen:
            return acc, "unknown", 1.0
        if reg in self._path:
            if self._inverting:  # a toggle, through nets or processes
                return acc, "logic", 1.0
            return self._stages(reg, proc, shape, domain, acc, seen, hops)
        self._path.add(reg)
        try:
            return self._stages(reg, proc, shape, domain, acc, seen, hops)
        finally:
            self._path.discard(reg)

    def _onward(self, src: str, proc: str, shape: _Shape) -> set[str]:
        """The registers *src* is copied into, less one it only brings its own
        value back to, and the blocking temporary that does so for *src* (#621)."""
        back = {reg for reg in self._path if (src, reg) in shape.holds}
        for net, reg in shape.holds:
            if reg == src and net != src and self._dead(net, proc, shape):
                back.add(net)
        return shape.edges.get(src, set()) - back

    def _stages(
        self,
        reg: str,
        proc: str,
        shape: _Shape,
        domain: str,
        acc: int,
        seen: frozenset[str],
        hops: int,
    ) -> _Verdict:
        """:meth:`_walk` for a register not walked yet."""
        self_loop = reg in shape.edges.get(reg, ())
        k = acc + (2 if self_loop else 1)
        conf = shape.drive_conf.get(reg, 1.0)
        succ = self._live(sorted(self._onward(reg, proc, shape) - {reg}), proc, shape)
        if not succ:
            if self_loop:
                # A shift register within one net: its elements are not
                # distinguishable at root granularity, so stop here.
                if k >= 2:
                    self._add_final(reg, proc)
                return k, ("ok" if k >= 2 else "unknown"), conf
            stages, status, vconf = self._continue(reg, proc, reg in shape.logic, domain, k, hops)
            return stages, status, min(conf, vconf)
        # A stage before the second must feed only the next one.
        if acc < 1 and not self_loop:
            self._lookers.update(self._ix.lookers.get(reg, {}).values())
        outside = not self_loop and bool(self._readers_of(reg, proc))
        self._branches = self._branches or outside
        fans = reg in shape.logic or outside
        if fans and acc >= 1:
            # #253: *reg* (its first element, for a shift vector) is the second
            # stage or later, so the synchronizer is complete here and the
            # logic comes after it, as when the next stage has a process of
            # its own (:meth:`_continue`): ``m1 <= req; m2 <= m1; m3 <= m2;``
            # with ``en = m2 & ~m3`` is a 2-flop.
            self._add_final(reg, proc)
            return k, "ok", conf
        if fans:
            return k, "logic", conf
        verdicts = [self._walk(y, proc, shape, domain, k, seen | {reg}, hops) for y in succ]
        stages, status, vconf = _weakest(verdicts)
        return stages, status, min(conf, vconf)

    def _live(self, regs: list[str], proc: str, shape: _Shape) -> list[str]:
        """*regs* without the dead blocking temporaries (#261), unless that
        leaves none: ``m1 = a; m2 <= m1;`` loads ``m2`` from ``a`` and leaves
        the register ``m1`` unread, so it is no branch of ``a``'s chain."""
        live = [r for r in regs if not self._dead(r, proc, shape)]
        return live or regs

    def _dead(self, reg: str, proc: str, shape: _Shape) -> bool:
        """A register a blocking assignment of *proc* sets that nothing reads:
        not *proc* (its reads see the assigned value), no other process, no
        port (a top's output is read outside the design)."""
        if reg not in shape.temps or shape.edges.get(reg) or reg in shape.logic:
            return False
        if any(r != proc for r in self._readers(reg)):
            self._branches = True
            return False
        return not any(
            (net := self._facts.net(self._base(i))) is None or net.port
            for i in shape.drive_ids.get(reg, [])
        )

    def _continue(
        self,
        reg: str,
        owner: str,
        used_in_logic: bool,
        domain: str,
        k: int,
        hops: int,
        behind_reg: str | None = None,
    ) -> _Verdict:
        """The last register of a process: does a further stage follow it? *behind_reg*:
        *reg* is a copy of a net that this register writes, and *owner* the copy."""
        if k >= 2:
            self._add_final(reg, owner)
        if k >= MAX_SYNC_STAGES or hops >= MAX_SYNC_STAGES:
            return k, ("ok" if k >= 2 else "unknown"), 1.0
        # Behind the second stage they matter only if a further one is counted.
        asked = self.asked
        if asked is not None and k >= 2:
            self.asked = set()
        readers = self._readers_of(reg, owner)
        if behind_reg is not None and self._bits is not None:
            # What reads a copy of another bit is no reader of this one (#664).
            readers = [r for r in readers if self._bits.takes(r, reg, behind_reg, domain)]
        stages: list[str] = []
        buffers: list[str] = []
        logic = used_in_logic
        for reader in readers:
            held = self._ix.proc_domain.get(reader)
            if held is not None:
                if held[0] == domain:
                    stages.append(reader)
                continue  # another domain: a further crossing, reported on its own
            if reader in self._ix.ambiguous:
                continue
            shape = self.shape(reader)
            if shape is not None and reg not in shape.logic and shape.edges.get(reg):
                buffers.append(reader)
            else:
                logic = True
        sole = len(readers) == 1 and not used_in_logic
        nxt: _Verdict | None = None
        if sole and stages:
            nxt = self.stage(reg, stages[0], domain, k, hops + 1)
        elif sole and buffers:
            buf = buffers[0]
            shape = self.shape(buf)
            assert shape is not None
            targets = sorted(shape.edges.get(reg, set()) - {reg})
            nxt = _weakest(
                [
                    _with_conf(
                        self._continue(
                            t, buf, t in shape.logic, domain, k, hops + 1, behind_reg or owner
                        ),
                        min(shape.read_conf.get(reg, 1.0), shape.drive_conf.get(t, 1.0)),
                    )
                    for t in targets
                ]
            )
        if k < 2:
            self._lookers.update(self._ix.lookers.get(reg, {}).values())
            self._short.add((reg, owner))
            if len(readers) == 1:
                self.ask(reg, "fanout")  # one process, of how many instances?
        if k < 2 and len(readers) > 1:
            self._fanout = True  # the first stage feeds several processes
        if k >= 2:
            # Already synchronized; a further clean stage only adds to the count.
            behind, self.asked = self.asked, asked
            # What not every instance has behind it is no stage, and no harm either.
            behind = behind or set()
            if (
                nxt is not None
                and nxt[1] == "ok"
                and nxt[0] > k
                and self._joined.isdisjoint(behind)
            ):
                if asked is not None:
                    asked |= behind
                return nxt
            return k, "ok", 1.0
        if logic:
            return k, "logic", 1.0
        if nxt is not None:
            return nxt
        return k, "unknown", 1.0

    def _add_final(self, reg: str, owner: str) -> None:
        """Record a synchronized net and the plain buffers it feeds directly. The
        verdict on this crossing does not rest on these: what uses one asks."""
        self._finals.add((reg, owner))
        asked, self.asked = self.asked, None
        for reader in self._readers_of(reg, owner):
            if reader in self._ix.proc_domain or reader in self._ix.ambiguous:
                continue
            shape = self.shape(reader)
            if shape is not None and reg not in shape.logic:
                self._finals |= {(net, reader) for net in shape.edges.get(reg, set()) - {reg}}
        self.asked = asked

    def handshake(self, sig: str, proc: str, launch: str, capture: str) -> Synchronizer | None:
        """Data captured under a synchronized control from its own domain.

        The reader copies *sig* (never uses it in logic) in a process whose
        condition — the capture enable — is derived from a net another
        crossing from *launch* synchronized into *capture* (the req/ack,
        mux-recirculation scheme): the synchronized net itself, or one reached
        back from the condition through at most one combinational process
        (``assign d_start = armed_q && req_m``, a comb edge detect
        ``req_m & ~req_d``) and at most one register of *capture* loaded
        straight from a single-bit one (#235: a registered edge detect,
        ``start_q <= req_m & ~req_d``; see :meth:`_enable_sources`). ``via`` is the request's
        synchronizer (:attr:`sync_via`). That the data is held stable while
        the control is in flight is a protocol property this does not check.
        """
        held = self._ix.proc_domain.get(proc)
        qualifiers = self.sync_out.get((launch, capture))
        if held is None or not qualifiers:
            return None
        shape = self.shape(proc)
        if shape is None:
            return None
        if sig in shape.logic or not shape.edges.get(sig):
            return None
        found: dict[str, float] = {}
        bits = self.sync_bits.get((launch, capture), set())
        by = self.sync_drivers.get((launch, capture), set())
        for cond in sorted(shape.cond):
            self._enable_sources(
                cond, proc, held[0], qualifiers, bits, by, False, found, 1, 1, frozenset()
            )
        if not found:
            for gate, select in self._gate_selects(sig, proc, held[0]):
                self._enable_sources(
                    select, gate, held[0], qualifiers, bits, by, False, found, 1, 1, frozenset()
                )
        if not found:
            return None
        names = self.sync_via.get((launch, capture), {})
        best = max(found.values())
        via = min(names.get(net, "") for net, conf in found.items() if conf == best)
        conf = min(held[1], shape.read_conf.get(sig, 1.0), best)
        # By declaration, like :attr:`Unsynchronized.via`: the copies of one
        # crossing under several instances and tops stay one reported entry.
        return Synchronizer("handshake", None, conf, "structure", self._base(via) if via else None)

    def _gate_selects(self, sig: str, reader: str, domain: str) -> list[tuple[str, str]]:
        """``(process, select)`` when *sig* is the output of one combinational process
        that a select gates (#821): a hold mux (``s2 ? data_a : dout``) or an AND
        (``s2 & pulse_a``), where one value of the select (``0`` / ``1``) leaves out
        every read of the process that registers of *domain* alone do not drive
        (:attr:`_Shape.drops`). The data then passes only with the select at the
        other value, as under a capture enable; :meth:`handshake` checks that the
        select is a synchronized control."""
        drivers = self._drivers_of(sig, reader)
        if len(drivers) != 1:
            return []
        gate = drivers[0]
        if gate in self._ix.ambiguous or gate in self._ix.proc_domain:
            return []
        shape = self.shape(gate)
        if shape is None or not shape.drops:
            return []
        reads = {root for root, _conf, _sig in self._ix.reads.get(gate, [])}

        def local(root: str) -> bool:
            found = self._drivers(root)
            return bool(found) and all(
                (self._ix.proc_domain.get(d) or ("",))[0] == domain for d in found
            )

        out: list[tuple[str, str]] = []
        for select, value, dropped in shape.drops:
            if value not in ("0", "1") or select not in reads:
                continue
            foreign = {r for r in reads - {select} if not local(r)}
            if foreign and foreign <= dropped:
                out.append((gate, select))
        return sorted(set(out))

    def _enable_sources(
        self,
        net: str,
        reader: str,
        domain: str,
        qualifiers: Mapping[str, float],
        bits: set[str],
        by: set[tuple[str, str]],
        behind: bool,
        found: dict[str, float],
        comb: int,
        regs: int,
        seen: frozenset[str],
    ) -> None:
        """The synchronized nets (*qualifiers*, driven by the processes in *by*) a
        capture enable *net* of *reader* is derived from, into *found*: *net*
        itself, or one reached back through at most *comb* combinational processes
        and *regs* registers of *domain*, with no combinational process behind a
        register. Behind a register (*behind*) only the single-bit requests in
        *bits* count; in front of one, any synchronized net. A bit that is a constant is
        no request, whatever stands beside it (#786)."""
        if self._bits is not None and self._bits.is_tied(reader, net):
            return
        if net in qualifiers and (not behind or net in bits) and self._drives_all(by, net, reader):
            self.ask(net, "net")
            found[net] = max(found.get(net, 0.0), qualifiers[net])
            return
        if net in seen:
            return
        seen = seen | {net}
        drivers = self._drivers_of(net, reader)
        parts: list[dict[str, float]] = []
        for drv in drivers:
            part: dict[str, float] = {}
            # The enable is one of the parts, not a function of all: each has to be one (#765).
            each = self._bits is not None and self._bits.is_unplaced_copy(drv, net, reader)
            for src, comb_left, regs_left in self._before_enable(
                net, reader, drv, domain, comb, regs
            ):
                late = behind or regs_left < regs
                one: dict[str, float] = {}
                self._enable_sources(
                    src, drv, domain, qualifiers, bits, by, late, one, comb_left, regs_left, seen
                )
                if each and not one:
                    part.clear()
                    break
                part.update({held: max(conf, part.get(held, 0.0)) for held, conf in one.items()})
            parts.append(part)
        if self._bits is not None and not all(parts):
            return  # *reader* may read the bit of a driver without a request (#685)
        for part in parts:
            for source, conf in part.items():
                found[source] = max(found.get(source, 0.0), conf)

    def _before_enable(
        self, net: str, reader: str, drv: str, domain: str, comb: int, regs: int
    ) -> list[tuple[str, int, int]]:
        """The nets that *drv* makes the enable *net* of *reader* of, each with the
        combinational processes and registers that may still come before it."""
        if drv in self._ix.ambiguous:
            return []
        clocked = self._ix.proc_domain.get(drv)
        if clocked is None:
            reads = self._ix.reads.get(drv, []) if comb >= 1 else []
            only = None if self._bits is None else self._bits.copied_from(drv, net, reader)
            return [
                (root, comb - 1, regs)
                for root, _conf, _sig in reads
                if only is None or root in only
            ]
        if clocked[0] != domain or regs < 1:
            return []
        # A register of the capture domain loaded straight from the
        # request: its data (``start_q <= req_m & ~req_d``), or, when it
        # only loads constants (``if (req_m && !req_d) start_q <= 1'b1``),
        # its process's conditions. No logic before it: a register
        # decoded from a synchronized word is not a request.
        shape = self.shape(drv)
        if shape is None:
            return []
        srcs: set[str] = set()
        for lhs, _op, data, index in shape.transfers:
            if lhs == net:
                srcs |= data | index
        if not srcs:
            srcs = set(shape.cond)
        return [(src, 0, regs - 1) for src in sorted(srcs - {net})]

    def _drives_all(self, by: set[tuple[str, str]], net: str, reader: str) -> bool:
        """Whether the synchronizers *by* drive each bit of *net* that *reader* may
        read (#685), also through a copy (#664), as far as the bits are looked at."""
        if self._bits is None:
            return True
        found = self._bits.sources(net, reader)
        return (
            bool(found)
            and all((net, driver) in by for driver in found)
            and all((b.net, b.writer) in by for b in self._bits.launched(reader, net))
        )

    # -- async FIFO memory (#218) ------------------------------------------- #
    def async_fifo(
        self,
        sig: str,
        driver: str,
        launch: str,
        proc: str,
        capture: str,
        cconf: float,
        fifos: frozenset[str] = frozenset(),
    ) -> Synchronizer | None:
        """Data read out of a gray-pointer async FIFO's memory (#218).

        Recognized from the memory, not from how the reader uses the data:

        * *driver* (in *launch*) is the only writer of a net it writes **only**
          at an index (``mem[wptr] <= d``; constant clears aside), never from
          itself, and every index traces back through combinational logic to
          registers in *launch*;
        * *sig* is that net or is computed from it by combinational logic only
          (any depth, no other register of *launch* in the cone), and every
          read of the net is indexed, the index tracing back to registers in
          *capture*;
        * each write-index register is the binary (or the gray) pointer a
          ``gray`` crossing from *launch* into *capture* carries, and each
          read-index register one carried back from *capture* into *launch*
          (:meth:`_pointer`).

        *fifos* are the writers of memories already recognized this way (#224):
        the cone may also hold another FIFO's read data (an AXI bridge's
        address and data FIFOs feeding one crossbar), whose own crossings carry
        their verdict; any other register of *launch* in the cone still
        disqualifies.

        Logic after the memory read then belongs to the read domain. That the
        reader only takes data while the FIFO is not empty is a protocol
        property this does not check.
        """
        fwd = self.gray_src.get((launch, capture))
        back = self.gray_src.get((capture, launch))
        held = self._ix.proc_domain.get(driver)
        if not fwd or not back or held is None or held[0] != launch:
            return None
        wshape = self.shape(driver)
        if wshape is None:
            return None
        cone = self._read_cone(sig, driver, launch, fifos)
        if cone is None:
            return None
        mems, reads = cone
        if sig in mems:
            pshape = self.shape(proc)
            if pshape is None:
                return None
            reads.append((pshape.transfers, pshape.cond | pshape.local))
        # Every read of the memory is indexed, and not by the memory itself.
        read_idx: set[str] = set()
        for transfers, cond in reads:
            if cond & mems:
                return None
            for _lhs, _op, data, idx in transfers:
                if idx & mems:
                    return None
                if data & mems:
                    if not idx:
                        return None
                    read_idx |= idx
        # Every write of the memory is indexed (or a constant clear).
        write_idx: set[str] = set()
        for mem in mems:
            if self._drivers(mem) != [driver]:
                return None
            writes = [t for t in wshape.transfers if t[0] == mem]
            if not any(idx for _l, _o, _d, idx in writes):
                return None
            for _lhs, _op, data, idx in wshape.transfers:
                if mem in data or mem in idx:
                    return None  # the array feeds itself: a shift register
            for _lhs, _op, data, idx in writes:
                if data and not idx:
                    return None
                write_idx |= idx
        if (wshape.cond | wshape.local) & mems:
            return None
        wregs = self._index_registers(write_idx, launch)
        rregs = self._index_registers(read_idx, capture)
        if not wregs or not rregs:
            return None
        confs = [cconf]
        for regs, ptrs in ((wregs, fwd), (rregs, back)):
            for reg in sorted(regs):
                conf = self._pointer(reg, ptrs)
                if conf is None:
                    return None
                confs.append(conf)
        return Synchronizer("async_fifo", None, min(confs), "structure")

    def launchers(self, sig: str) -> dict[str, dict[str, int]] | None:
        """Launch root -> register -> processes between it and *sig* (#224).

        Walks back from *sig* through the assignments of combinational
        processes (see :func:`refine_crossings`); ``None`` when a process on
        the way has no usable facts.
        """
        found: dict[str, dict[str, int]] = {}
        frontier, seen = {sig}, {sig}
        depth = 0
        while frontier:
            nxt: set[str] = set()
            for net in sorted(frontier):
                for p in self._drivers(net):
                    held = self._ix.proc_domain.get(p)
                    if held is not None:
                        found.setdefault(held[0], {}).setdefault(p, depth)
                        continue
                    if p in self._ix.ambiguous:
                        return None
                    shape = self.shape(p)
                    if shape is None:
                        return None
                    onto = [t for t in shape.transfers if t[0] == net]
                    if not onto:
                        return None
                    for _lhs, _op, data, idx in onto:
                        nxt |= data | idx
                    nxt |= shape.cond | self._unaccounted(p, shape)
            depth += 1
            frontier = nxt - seen
            seen |= nxt
        return found

    def registers(self, sig: str, root: str, reader: str) -> tuple[list[str], list[str]]:
        """The ``(source, destination)`` register net ids of a crossing on *sig*
        from the *root* domain into *reader* (#824), real ids, sorted.

        The sources are the nets the registers of *root* drive that reach *sig*
        back through combinational processes: through their assignments onto the
        net walked (:attr:`_Shape.transfers`, the conditions and any read no
        assignment names), or through every read of a process without them, so
        a register is never left out for want of facts. No net that hands no
        domain on (:attr:`CdcIndex.held_nets`) is passed. The destinations are
        the nets *reader* assigns from *sig* (through its blocking temporaries),
        or every net it drives when *sig* is a condition, a read no assignment
        names, or the process has no facts."""
        ix = self._ix
        sources: set[str] = set()
        frontier, seen = {sig}, {sig}
        while frontier:
            nxt: set[str] = set()
            for net in sorted(frontier):
                for proc in ix.drivers.get(net, []):
                    held = ix.proc_domain.get(proc)
                    if held is not None:
                        if held[0] == root:
                            sources |= {self._base(i) for r, _c, i in ix.drives[proc] if r == net}
                        continue
                    if proc in ix.ambiguous:
                        continue
                    link = ix.links.get(proc)
                    if link is not None:
                        nxt.add(link[0])
                        continue
                    shape = self.shape(proc)
                    onto = [] if shape is None else [t for t in shape.transfers if t[0] == net]
                    if shape is None or not onto:
                        nxt |= {r for r, _c, _s in ix.reads.get(proc, [])}
                        continue
                    for _lhs, _op, data, idx in onto:
                        nxt |= data | idx
                    nxt |= shape.cond | self._unaccounted(proc, shape)
            nxt -= ix.held_nets
            frontier = nxt - seen
            seen |= nxt
        driven = [(r, i) for r, _c, i in ix.drives.get(reader, [])]
        shape = self.shape(reader)
        loads: set[str] = set()
        if shape is None or sig in shape.cond or sig in self._unaccounted(reader, shape):
            loads = {r for r, _i in driven}
        else:
            taken = {sig}
            while True:  # through the blocking temporaries
                more = {
                    lhs
                    for lhs, _op, data, idx in shape.transfers
                    if (data | idx) & taken and lhs not in loads
                }
                if not more:
                    break
                loads |= more
                taken = more & shape.temps
            if loads - shape.temps:
                loads -= shape.temps
        return sorted(sources), sorted({self._base(i) for r, i in driven if r in loads})

    def _unaccounted(self, proc: str, shape: _Shape) -> set[str]:
        """Roots *proc* reads that none of its assignments or conditions name."""
        named = set(shape.cond)
        for _lhs, _op, data, idx in shape.transfers:
            named |= data | idx
        return {root for root, _c, _sig in self._ix.reads.get(proc, []) if root not in named}

    def _read_cone(
        self, sig: str, driver: str, launch: str, fifos: frozenset[str] = frozenset()
    ) -> tuple[set[str], list[_Reads]] | None:
        """``(memory nets, reading transfers)`` of the combinational cone of *sig*.

        Walks back from *sig* through combinational processes to the nets
        *driver* writes (the memory). Registers of other domains end the walk
        (the read domain's own, or another crossing reported on its own); any
        other register of *launch*, an ambiguous process or one without
        transfer facts gives ``None``. The second item lists, per
        combinational process in the cone, the assignments onto cone nets and
        its condition roots.
        """
        mems: set[str] = set()
        reads: list[_Reads] = []
        frontier, seen = {sig}, {sig}
        for _ in range(MAX_FIFO_CONE):
            nxt: set[str] = set()
            for net in sorted(frontier):
                for p in self._drivers(net):
                    if p == driver:
                        mems.add(net)
                        continue
                    held = self._ix.proc_domain.get(p)
                    if held is not None:
                        if held[0] == launch and p not in fifos:
                            return None
                        continue
                    if p in self._ix.ambiguous:
                        return None
                    shape = self.shape(p)
                    if shape is None:
                        return None
                    onto = [t for t in shape.transfers if t[0] == net]
                    reads.append((onto, shape.cond))
                    for _lhs, _op, data, idx in onto:
                        nxt |= data | idx
                    nxt |= shape.cond
            frontier = nxt - seen
            seen |= nxt
            if not frontier:
                break
        else:
            return None
        if not mems:
            return None
        return mems, reads

    def _index_registers(self, roots: Iterable[str], domain: str) -> set[str] | None:
        """The registers of *domain* an index is computed from, or ``None``.

        Follows combinational logic back from *roots*; a register of another
        domain, an undriven net (a port), an ambiguous process or one without
        facts gives ``None``.
        """
        regs: set[str] = set()
        frontier, seen = set(roots), set(roots)
        for _ in range(MAX_FIFO_CONE):
            nxt: set[str] = set()
            for net in sorted(frontier):
                drivers = self._drivers(net)
                if not drivers:
                    return None
                for p in drivers:
                    held = self._ix.proc_domain.get(p)
                    if held is not None:
                        if held[0] != domain:
                            return None
                        regs.add(net)
                        continue
                    if p in self._ix.ambiguous:
                        return None
                    shape = self.shape(p)
                    if shape is None:
                        return None
                    for lhs, _op, data, idx in shape.transfers:
                        if lhs == net:
                            nxt |= data | idx
                    nxt |= shape.cond
            frontier = nxt - seen
            seen |= nxt
            if not frontier:
                return regs or None
        return None

    def _pointer(self, reg: str, ptrs: Mapping[str, float]) -> float | None:
        """The confidence of the ``gray`` crossing that carries index *reg*.

        *reg* is a gray-crossing source itself, or it is loaded from the same
        binary value one of them is the gray code of: the pointer register
        pair ``bin_q <= bin_d; gray_q <= bin_d ^ (bin_d >> 1)`` (the
        conversion inline or in the next-state logic), or ``gray_q`` encoding
        ``bin_q`` directly.
        """
        if reg in ptrs:
            self.ask(reg, "net")
            return ptrs[reg]
        loaded = {reg}
        for p in self._drivers(reg):
            shape = self.shape(p)
            if shape is not None:
                loaded |= shape.copy_srcs.get(reg, set())
        best: float | None = None
        for ptr, conf in sorted(ptrs.items()):
            if loaded & self._gray_base(ptr):
                self.ask(ptr, "net")
                best = max(best or 0.0, conf)
        return best

    def _gray_base(self, ptr: str) -> set[str]:
        """The nets register *ptr* holds the gray code of (``b`` in ``b ^ (b >> 1)``)."""
        base: set[str] = set()
        for p in self._drivers(ptr):
            shape = self.shape(p)
            if shape is None:
                continue
            for lhs, op, data, _idx in shape.transfers:
                if lhs == ptr and op == "gray":
                    base |= data
            for src in shape.copy_srcs.get(ptr, set()):
                for comb in self._drivers(src):
                    if comb in self._ix.proc_domain:
                        continue
                    cshape = self.shape(comb)
                    if cshape is None:
                        continue
                    for lhs, op, data, _idx in cshape.transfers:
                        if lhs == src and op == "gray":
                            base |= data
        return base

    # -- gray source and hints ---------------------------------------------- #
    def gray(self, sig: str, driver: str) -> tuple[str, float] | None:
        """Gray-code evidence for the crossing net *sig* launched by *driver*;
        none for an inverted one."""
        if self._inverting:
            return None
        held = self._ix.proc_domain.get(driver)
        shape = self.shape(driver)
        if held is not None and shape is not None:
            dconf = min(held[1], shape.drive_conf.get(sig, 1.0))
            if sig in shape.gray_lhs:
                return "structure", dconf
            for src in sorted(shape.copy_srcs.get(sig, set())):
                for comb in self._drivers(src):
                    if comb in self._ix.proc_domain:
                        continue  # the conversion must be the next-state logic
                    cshape = self.shape(comb)
                    if cshape is not None and src in cshape.gray_lhs:
                        return "structure", min(
                            dconf,
                            shape.read_conf.get(src, 1.0),
                            cshape.drive_conf.get(src, 1.0),
                        )
        names = [self._name(sig)]
        if shape is not None:
            names += [
                self._name(i)
                for src in sorted(shape.copy_srcs.get(sig, set()))
                for i in shape.drive_ids.get(src, [])
            ]
        if any(n and _GRAY_NAME_RE.search(n) for n in names):
            return "name", SYNC_HINT_CAP
        return None

    def hint(self, sig: str, proc: str) -> str | None:
        """Attribute / name evidence on the first-stage registers (inconclusive only)."""
        shape = self.shape(proc)
        if shape is not None:
            regs = sorted(shape.edges.get(sig, set()) - {sig})
            ids = [i for r in regs for i in shape.drive_ids.get(r, [])]
        else:
            facts = self._facts.proc(self._base(proc))
            if facts is None or facts.language in _HDL_WITH_FACTS:
                return None  # a stale SV IR: no facts means no verdict
            ids = [sig_id for _root, _c, sig_id in self._ix.drives.get(proc, [])]
        nets = [n for n in (self._facts.net(self._base(i)) for i in ids) if n is not None]
        if any(n.attr_hints for n in nets):
            return "attribute"
        if any(_SYNC_NAME_RE.search(n.name) for n in nets):
            return "name"
        return None

    def source(
        self, sig: str, driver: str, reader: str | None = None
    ) -> tuple[str | None, Unsynchronized | None]:
        """The net *driver* registers that *sig* is a plain buffered copy of, as far
        as the bits go that *reader* takes (#751).

        A crossing reported on a combinational buffer of the launching
        register (``assign stage0_d = d_i``) carries that register's width
        and gray encoding; follow plain copies back, a few levels, to it.
        ``None`` when *sig* is not such a copy: combinational logic (an
        operator, a mux, a condition) sits between the launching register and
        the crossing, and that can glitch; the second item then says why
        (``logic_before_sync`` naming the offending process, or ``unknown``).
        """
        self._linked = False
        self._through = False
        self._in_turns = False
        if driver in self._drivers(sig):
            return sig, None
        links: dict[str, tuple[str, str]] = getattr(self._ix, "links", {})
        found: set[str] = set()
        chain, links_met = True, False
        frontier, seen = {sig}, {sig}
        bits = self._bits if reader is not None else None
        wanted: dict[str, set[Any]] = defaultdict(set)
        judged: dict[str, set[Any]] = {}
        given: dict[str, tuple[str, str]] = {}
        narrowed = beside = False
        if bits is not None and reader is not None:
            wanted[sig] = bits.demands(reader, sig)
        for _ in range(4):
            nxt: set[str] = set()
            chain = chain and len(frontier) == 1
            for net in sorted(frontier):
                # What drives another bit of a vector is not in front of this one (#751).
                made = bits.sources_of(net, wanted[net]) if bits and wanted[net] else None
                judged[net] = set(wanted[net])
                for proc in self._drivers(net):
                    if made is not None and proc != driver:
                        if proc not in made:
                            narrowed = True
                            continue
                        for source, parts in made[proc].items():
                            wanted[source] |= parts
                    if proc == driver:
                        found.add(net)
                        continue
                    link = links.get(proc)
                    if link is not None:
                        # A select link (#224) carries one bit or slice: the
                        # links into a net are side by side, not a mux, so
                        # only one that carries *driver*'s data is followed.
                        if link[0] not in seen and self._carries(link[0], driver):
                            nxt.add(link[0])
                            self._linked = True
                            if chain and net != sig and not found and not links_met:
                                self._through = True
                            links_met = True
                        elif link[0] not in seen and made is not None:
                            beside = True
                        continue
                    if proc in self._ix.proc_domain or proc in self._ix.ambiguous:
                        # another register drives it too
                        return None, Unsynchronized("logic_before_sync", self._base(proc))
                    shape = self.shape(proc)
                    if shape is None:
                        return None, Unsynchronized("unknown")
                    if net in shape.logic_lhs or shape.cond:
                        return None, Unsynchronized("logic_before_sync", self._base(proc))
                    held = shape.copy_srcs.get(net, set())
                    copied = held - seen
                    if made is not None and not copied <= made[proc].keys():
                        narrowed = True
                        copied = copied & made[proc].keys()
                    nxt |= copied
                    # The output of a module that two ways lead to may be that of two
                    # instances, a bit of a bus each (#812).
                    for source in held if made is None else held & made[proc].keys():
                        if given.setdefault(source, (net, proc)) != (net, proc):
                            self.ask(source, "net")
                    if bits is not None and not self._in_turns:
                        self._in_turns = bits.in_turns(proc, held)
                    if proc in self._ix.expressions and is_output(proc):
                        self._linked = True  # ``q => w(1)`` is ``.q(w[1])``, a select link
            seen |= nxt
            # A net that a second way asks for more bits of is judged again.
            frontier = nxt | {net for net in judged if wanted[net] - judged[net]}
        # The bits beside may make it a synchronizer only if every bit that is taken is
        # known to come from *driver*: none by a link of another net, none out of the bound.
        if narrowed and (beside or frontier):
            return None, Unsynchronized("logic_before_sync" if found else "unknown")
        if len(found) == 1:
            return next(iter(found)), None
        # Several launching nets reach it, or none within the bound.
        return None, Unsynchronized("logic_before_sync" if found else "unknown")

    def _carries(self, net: str, driver: str) -> bool:
        """Whether *driver* drives *net* through unclocked processes only, within
        the bound :meth:`source` walks (#224): the select link into *net*'s
        consumer carries that register's data."""
        frontier, seen = {net}, {net}
        for _ in range(4):
            nxt: set[str] = set()
            for n in sorted(frontier):
                for proc in self._drivers(n):
                    if proc == driver:
                        return True
                    if proc in self._ix.proc_domain or proc in self._ix.ambiguous:
                        continue
                    for root, _conf, _sig in self._ix.reads.get(proc, []):
                        if root not in seen:
                            seen.add(root)
                            nxt.add(root)
            frontier = nxt
        return False

    def classify(self, crossing: tuple[str, str, str, str, str, float]) -> Synchronizer | None:
        sig, driver, launch, proc, capture, cconf = crossing
        self._finals = set()
        sync = self._judge(sig, driver, launch, proc, capture, cconf)
        if sync is not None and not is_unsynchronized(sync) and sync.kind != "handshake":
            out = self.sync_out.setdefault((launch, capture), {})
            via = self.sync_via.setdefault((launch, capture), {})
            finals = {net for net, _owner in self._finals}
            self.sync_drivers.setdefault((launch, capture), set()).update(self._finals)
            if sync.kind == "n_flop":
                self.sync_bits.setdefault((launch, capture), set()).update(finals)
            for net in finals:
                held = out.get(net)
                if (
                    held is None
                    or sync.confidence > held
                    or (sync.confidence == held and proc < via[net])
                ):
                    via[net] = proc
                out[net] = max(out.get(net, 0.0), sync.confidence)
        if sync is not None and sync.kind == "gray":
            src, _why = self.source(sig, driver, proc)
            if src is not None:
                ptrs = self.gray_src.setdefault((launch, capture), {})
                ptrs[src] = max(ptrs.get(src, 0.0), sync.confidence)
        return sync

    def inverted(self, crossing: tuple[str, str, str, str, str, float]) -> Synchronizer | None:
        """The verdict on a crossing without a synchronizer when an inverter is
        a copy (#606), and :attr:`unsync` with it. It qualifies nothing else:
        the synchronized net has the other polarity. Stricter than for copies
        where those may pass too much: no hint counts, a register that holds or
        toggles is no further stage, and a select link narrows what crosses only
        if all of it comes through a net behind the link."""
        self._inverting = True
        try:
            return self._judge(*crossing)
        finally:
            self._inverting = False

    def _judge(
        self, sig: str, driver: str, launch: str, proc: str, capture: str, cconf: float
    ) -> Synchronizer | None:
        """The verdict of the stage walk, and :attr:`unsync` with it."""
        self._stale = self._no_facts = self._fanout = False
        self._short = set()
        self._lookers = set()
        self._branches = False
        self.unsync = None
        before, self.asked = self.asked, None if self.asked is None else set()
        stages, status, conf = self.stage(sig, proc, capture, 0, 0)
        ends = sorted(self._short)
        sync = self._classify(sig, driver, launch, proc, capture, stages, status, conf, cconf)
        if before is not None and self.asked is not None and not self._joined:
            if (
                status != "ok"
                and not self._branches
                and self.hint(sig, proc) is None
                and not any(self._any_stage(*end, capture, 1) for end in ends)
            ):
                # No instance has a further stage: unsafe for each, whatever is
                # in front of it, and no reason to tell them apart. A net before
                # *sig* is another matter: a buffer that several nets share says
                # which of them reach this reader at all.
                self.asked = {q for q in self.asked if q[1] == "shape" or self._before(q, sig)}
            self.asked |= before
        if sync is None or is_unsynchronized(sync):
            return sync
        if self.mixes():
            return self._strictest(sync, sig, launch, proc, capture)
        if self._lookers:
            return dataclasses.replace(sync, read_by=tuple(sorted(self._lookers)))
        return sync

    @staticmethod
    def _before(question: Question, sig: str) -> bool:
        return question[1] == "drivers" and question[0] != sig

    # -- instances that cannot be told apart (#656) -------------------------- #
    def mixes(self) -> bool:
        """Whether the last verdict rests on several instances' connections."""
        return bool(self._joined) and not self._joined.isdisjoint(self.asked or ())

    def _strictest(
        self, sync: Synchronizer, sig: str, launch: str, proc: str, capture: str
    ) -> Synchronizer | None:
        """*sync* where every instance has one; else what the worst of them has:
        logic in front, no further stage behind, or a bus."""
        asked = set(self.asked or ())
        nets, part_wide, why = self._front(sig, launch, capture)
        if why is not None:
            self.unsync = why
            return None
        ends = [
            (reg, owner)
            for reg, owner in sorted(self._short)
            if not self._joined.isdisjoint({(reg, "readers"), (reg, "fanout")})
        ]
        if any(q in self._joined for q in asked if q[1] == "shape") or (ends and sync.stages):
            self.unsync = Unsynchronized("no_synchronizer")
            return None
        # A hint counts for each instance, unless logic follows its first stage.
        if any(self._into_logic(*end, capture, 1) for end in ends):
            self.unsync = Unsynchronized("logic_in_chain")
            return None
        wide = []
        for net, driver in nets:
            driven = (n for root, _c, n in self._ix.drives.get(driver, ()) if root == net)
            facts = [self._facts.net(self._base(n)) for n in driven]
            if any(f is None or f.wide for f in facts):
                wide.append((net, driver))
        self._linked = part_wide
        if part_wide or any(
            self.gray(net, driver) is None and not self._one_bit(net, launch, capture)
            for net, driver in wide
        ):
            return dataclasses.replace(sync, kind="multi_bit_n_flop")
        if self._buses is not None and any(
            self._is_bus(net, launch, capture) and self.gray(net, driver) is None
            for net, driver in sorted(self._buses.registers(proc, sig, launch))
        ):
            return dataclasses.replace(sync, kind="multi_bit_n_flop")
        return sync

    def _into_logic(self, reg: str, owner: str, domain: str, hops: int) -> bool:
        """Whether one of the readers of *reg*, which *owner* drives, uses it in
        logic of *domain*, as :meth:`_continue` finds for a sole one."""
        return self._any_reader(reg, owner, domain, "logic", hops)

    def _any_stage(self, reg: str, owner: str, domain: str, hops: int) -> bool:
        """Whether one of the readers of *reg* is a further clean stage."""
        return self._any_reader(reg, owner, domain, "ok", hops)

    def _any_reader(self, reg: str, owner: str, domain: str, status: str, hops: int) -> bool:
        for reader in self._readers_of(reg, owner):
            if reader in self._ix.proc_domain:
                if self.stage(reg, reader, domain, 1, hops)[1] == status:
                    return True
            elif reader not in self._ix.ambiguous and hops < MAX_SYNC_STAGES:
                shape = self.shape(reader)
                if shape is None:
                    continue
                if status == "logic" and reg in shape.logic:
                    return True
                nets = sorted(shape.edges.get(reg, set()) - {reg})
                if any(self._any_reader(net, reader, domain, status, hops + 1) for net in nets):
                    return True
        return False

    def _front(self, sig: str, launch: str, capture: str) -> _Front:
        """:meth:`source` for every register of *launch* that reaches *sig*,
        which joins the nets of several instances: each is a copy of one."""
        key = (sig, launch, capture, self._inverting)
        if key not in self._fronts:
            self._fronts[key] = self._find_front(sig, launch)
        return self._fronts[key]

    def _find_front(self, sig: str, launch: str) -> _Front:
        links: dict[str, tuple[str, str]] = getattr(self._ix, "links", {})
        found: set[tuple[str, str]] = set()
        part_wide = False
        frontier, seen = {sig}, {sig}
        for _ in range(4):
            nxt: set[str] = set()
            for net in sorted(frontier):
                drivers = self._drivers(net)
                for proc in drivers:
                    held = self._ix.proc_domain.get(proc)
                    if held is not None:
                        if held[0] == launch:
                            found.add((net, proc))
                        continue
                    if proc in links:
                        src = links[proc][0]
                        if self._reached([src], launch):
                            ports = [n for _r, _c, n in self._ix.drives.get(proc, ())]
                            facts = [self._facts.net(self._base(n)) for n in ports]
                            part_wide = part_wide or any(f is None or f.wide for f in facts)
                        continue
                    shape = None if proc in self._ix.ambiguous else self.shape(proc)
                    if (shape is None or net in shape.logic_lhs or shape.cond) and self._reached(
                        (r for r, _c, _n in self._ix.reads.get(proc, ())), launch
                    ):
                        return [], False, Unsynchronized("logic_before_sync", self._base(proc))
                    if shape is not None:
                        nxt |= shape.copy_srcs.get(net, set()) - seen
            seen |= nxt
            frontier = nxt
            if not frontier:
                break
        else:
            if self._reached(frontier, launch):
                return [], False, Unsynchronized("unknown")
        return sorted(found), part_wide, None

    def _reached(self, nets: Iterable[str], launch: str) -> bool:
        """Whether a register of *launch* reaches one of *nets*, as far as known."""
        for net in nets:
            found = self.launchers(net)
            if found is None or launch in found:
                return True
        return False

    def _classify(
        self,
        sig: str,
        driver: str,
        launch: str,
        proc: str,
        capture: str,
        stages: int,
        status: str,
        conf: float,
        cconf: float,
    ) -> Synchronizer | None:
        if status == "logic":
            self.unsync = Unsynchronized("logic_in_chain")
            return None
        src, why = self.source(sig, driver, proc)
        if src is None:
            # Combinational logic between the launching register and the
            # synchronizer can glitch: not a clean synchronizer.
            self.unsync = why
            return None
        # Through a select link (#224) only a slice of the source crosses: judge
        # the width on the net the synchronizer reads, not on the source bus.
        # Behind an inverter only if all comes through a net the link feeds.
        narrowed = self._through if self._inverting else self._linked
        net = self._facts.net(self._base(sig if narrowed else src))
        sig = src
        wide = net is None or net.wide
        if not wide and (narrowed or (self._bits is not None and self._bits.is_shared_out(src))):
            wide = self._is_bus(src, launch, capture)
        wide = wide or self._in_turns
        if status == "ok":
            if not wide:
                return Synchronizer("n_flop", stages, conf, "structure")
            gray = self.gray(sig, driver)
            if gray is None:
                one = self._one_bit(src, launch, capture)
                kind = "n_flop" if one else "multi_bit_n_flop"
                return Synchronizer(kind, stages, conf, "structure")
            evidence, gconf = gray
            return Synchronizer("gray", stages, min(conf, gconf), evidence)
        # A stale (pre-#190) SV IR anywhere on the walk: no hint either, so an
        # old IR never reads as more synchronized than a fresh build would.
        hint = None if self._stale or self._inverting else self.hint(sig, proc)
        if hint is None:
            reason = (
                "unknown"
                if self._no_facts
                else "logic_in_chain"
                if self._fanout
                else "no_synchronizer"
            )
            self.unsync = Unsynchronized(reason)
            return None
        if any(self._into_logic(*end, capture, 1) for end in sorted(self._short)):
            # Several processes read the first stage, one of them in logic (#685).
            self.unsync = Unsynchronized("logic_in_chain")
            return None
        kind = "n_flop"
        if wide and self.gray(sig, driver) is not None:
            kind = "gray"
        elif wide and not self._one_bit(src, launch, capture):
            kind = "multi_bit_n_flop"
        return Synchronizer(kind, None, min(cconf, SYNC_HINT_CAP), hint)

    def _is_bus(self, register: str, launch: str, capture: str) -> bool:
        """Whether *register* is wide, and other bits of it than those behind one
        select link cross into *capture* too, each through its own (#570)."""
        if self._buses is None:
            return False
        nets = (
            n for p in self._drivers(register) for r, _c, n in self._ix.drives[p] if r == register
        )
        facts = [self._facts.net(self._base(net)) for net in nets]
        return any(f is None or f.wide for f in facts) and self._buses.several(
            register, launch, capture
        )

    def _one_bit(self, register: str, launch: str, capture: str) -> bool:
        """Whether all of the wide *register* that crosses into *capture* is
        one constant element of one bit (#548), or one bit through copies, part
        selects and ports with known bounds (#752). Also whether a *register* of one
        bit is all that crosses of the bus it is a bit of on its way (#811)."""
        self._readers(register)
        if self._elements is None:
            return False
        held = self._facts.net(self._base(register))
        single = held is not None and not held.wide
        if (
            self._buses is not None
            and self._buses.one_bit(register, launch, capture, single)
            and self._elements.sees_all(register, capture)
        ):
            return True
        # Not through a select link: a port's own bits may be any of the bus's.
        if self._linked:
            return False
        return self._elements.one_bit(register, capture, self._element)

    def _element(self, proc: str, net: str) -> tuple[str, ...] | None:
        if proc in getattr(self._ix, "links", {}):
            return None if self._bits is None else self._bits.link_element(proc)
        facts, held = self._proc_facts(proc), self._facts.net(net)
        return None if facts is None or held is None else facts.elements.get(held.name)


def _with_conf(verdict: _Verdict, conf: float) -> _Verdict:
    return verdict[0], verdict[1], min(verdict[2], conf)


def _weakest(verdicts: Iterable[_Verdict]) -> _Verdict:
    """Branches of one chain: the weakest decides (logic > unknown > ok)."""
    items = list(verdicts)
    if not items:
        return 0, "unknown", 1.0
    stages = min(v[0] for v in items)
    conf = min(v[2] for v in items)
    statuses = {v[1] for v in items}
    status = "logic" if "logic" in statuses else "unknown" if "unknown" in statuses else "ok"
    return stages, status, conf


def launch_cones(
    index: Any, facts: Facts, base_id: Callable[[str], str]
) -> Callable[[str], dict[str, dict[str, int]] | None]:
    """:meth:`_Classifier.launchers` of *index* (#517)."""
    return _Classifier(index, facts, base_id).launchers


def crossing_registers(
    index: Any, facts: Facts, base_id: Callable[[str], str]
) -> Callable[[str, str, str], tuple[list[str], list[str]]]:
    """:meth:`_Classifier.registers` of *index* (#824): ``(net, launch root,
    reader) -> (source, destination)`` register net ids. Shared by both
    builders."""
    return _Classifier(index, facts, base_id).registers


def condition_roots(
    index: Any, facts: Facts, base_id: Callable[[str], str]
) -> Callable[[str], frozenset[str] | None]:
    """Process -> the roots it reads in a condition (:attr:`_Shape.cond`), or
    ``None`` without transfer facts (#823). Shared by both builders."""
    classifier = _Classifier(index, facts, base_id)

    def of(proc: str) -> frozenset[str] | None:
        shape = classifier.shape(proc)
        return None if shape is None else frozenset(shape.cond)

    return of


def refine_crossings(
    index: Any,
    crossings: Iterable[tuple[str, str, str, str, str, float]],
    facts: Facts,
    base_id: Callable[[str], str],
    bits: BitReach | None = None,
) -> list[tuple[str, str, str, str, str, float]]:
    """The crossings the assignment facts do not refute, in order (#224).

    The combinational bridge (:func:`hdl_kgraph.graph.clocks.cdc_analysis`) is
    process-grained: an ``always_comb`` that reads a net hands its domain to
    every net it drives. A crossbar's write engine reads the masters' write
    data (``_s_wdata = m_wdata[wsel]``) and drives ``_s_awvalid`` from its own
    state alone, so ``awvalid`` "inherits" the domain of every FIFO feeding
    ``m_wdata``. Once bit-select actuals are linked to their bus, such
    processes see the AXI bridge FIFOs' read data and report the crossbar's
    and the SRAM controllers' own control as crossings from the CPU clock.

    Each crossing net's cone is walked back through the assignments
    (:attr:`_Shape.transfers`: the data and index roots of the assignments
    onto the net, plus the process's condition roots and any read no
    assignment accounts for) to the registers that launch it:

    * the bridge's launcher is among them — kept as is;
    * another register of the launch domain is, and the bridge's is not —
      kept, with the nearest such register (fewest processes, then smallest
      id) as the launcher;
    * none of the launch domain is — dropped: the facts show no path.

    A cone that reaches an ambiguous process, a process without transfer facts
    (VHDL that is not understood, a stale IR) or one that drives a net it records no assignment onto
    proves nothing, and the crossing is kept as the bridge reported it.

    *bits* does the same for the bits of the net that the reader names (#632),
    first: no register of the launch domain writes one of them, or another one does.
    A reader that takes only bits of the net that are clocks reads no data (#688).
    """
    classifier = _Classifier(index, facts, base_id)
    cones: dict[str, dict[str, dict[str, int]] | None] = {}
    out: list[tuple[str, str, str, str, str, float]] = []
    for sig, driver, root, proc, reader_root, conf in crossings:
        if sig in index.clock_parts and (bits is None or not bits.reads_data(proc, sig)):
            continue
        held = None if bits is None else bits.reached(proc, sig, data=True)
        if held is not None:
            if root not in held:
                continue
            if driver not in held[root]:
                driver = min(held[root], key=lambda reg: (held[root][reg], reg))
        if sig not in cones:
            cones[sig] = classifier.launchers(sig)
        found = cones[sig]
        if found is None or driver in found.get(root, {}):
            out.append((sig, driver, root, proc, reader_root, conf))
            continue
        regs = found.get(root)
        if not regs:
            continue
        nearest = min(regs, key=lambda reg: (regs[reg], reg))
        out.append((sig, nearest, root, proc, reader_root, conf))
    return out


def classify_crossings(
    index: Any,
    crossings: Iterable[tuple[str, str, str, str, str, float]],
    facts: Facts,
    base_id: Callable[[str], str],
) -> list[Synchronizer | None]:
    """One :class:`Synchronizer` (or ``None``) per crossing, in order."""
    return classify_with_reasons(index, crossings, facts, base_id)[0]


def _is_fifo(sync: Synchronizer | None) -> bool:
    return sync is not None and sync.kind == "async_fifo"


def classify_with_reasons(
    index: Any,
    crossings: Iterable[tuple[str, str, str, str, str, float]],
    facts: Facts,
    base_id: Callable[[str], str],
    elements: ElementReads | None = None,
    joined: frozenset[Question] = frozenset(),
    bits: BitReach | None = None,
) -> tuple[list[Synchronizer | None], list[Unsynchronized | None]]:
    """:func:`classify_crossings` plus, for each ``None``, why (#203): an
    :class:`Unsynchronized` exactly where the synchronizer is ``None``.
    *elements* tells a wide register only one bit of which crosses (#548);
    without it every wide register counts whole. *joined* are the questions
    whose answer mixes instances that could not be told apart (#656,
    :func:`hdl_kgraph.graph.shared_cells.settle`): a verdict that rests on one
    is the strictest of any instance. *bits* tells the readers of the bits of a
    vector apart (#685)."""
    crossings = list(crossings)
    buses = None if bits is None else BusBits(crossings, bits)
    classifier = _Classifier(index, facts, base_id, elements, joined, bits, buses)

    def one_use(found: Callable[[], Synchronizer | None]) -> Synchronizer | None:
        """A verdict on how data is qualified, of one instance."""
        if joined:
            classifier.asked = set()
        sync = found()
        return None if sync is not None and classifier.mixes() else sync

    def qualified(c: tuple[str, str, str, str, str, float]) -> Synchronizer | None:
        return one_use(lambda: classifier.async_fifo(*c)) or one_use(
            lambda: classifier.handshake(c[0], c[3], c[2], c[4])
        )

    syncs: list[Synchronizer | None] = []
    reasons: list[Unsynchronized | None] = []
    for c in crossings:
        syncs.append(classifier.classify(c))
        reasons.append(classifier.unsync)
    # Second pass: data qualified by a control the first pass synchronized.
    final = [
        sync if sync is not None and not is_unsynchronized(sync) else qualified(c) or sync
        for c, sync in zip(crossings, syncs, strict=True)
    ]
    # Logic combining the read data of several recognized FIFOs (#224): retry
    # with the recognized writers allowed in the cone, until nothing changes.
    while True:
        fifos = frozenset(c[1] for c, sync in zip(crossings, final, strict=True) if _is_fifo(sync))
        changed = False
        for i, (c, sync) in enumerate(zip(crossings, final, strict=True)):
            if fifos and (sync is None or is_unsynchronized(sync)):
                again = one_use(functools.partial(classifier.async_fifo, *c, fifos=fifos))
                if again is not None:
                    final[i] = again
                    changed = True
        if not changed:
            break
    # What is left may only have an inverter in the way (#606).
    for i, c in enumerate(crossings):
        if final[i] is None:
            final[i] = classifier.inverted(c)
            if classifier.unsync is None or classifier.unsync.reason != "unknown":
                reasons[i] = classifier.unsync
    # Every ``None`` verdict records a reason above; ``unknown`` is only a
    # defensive fallback.
    out = [
        None if sync is not None else why or Unsynchronized("unknown")
        for sync, why in zip(final, reasons, strict=True)
    ]
    return final, out


def reset_sync_stages(
    index: Any,  # clocks.CdcIndex
    facts: Facts,
    base_id: Callable[[str], str],
    flops: Iterable[str],
) -> dict[str, int]:
    """The reset-synchronizer stages among *flops* (#225): net root -> stages.

    *flops* are the processes one asynchronous reset resets in one clock
    domain. A net is a stage when every assignment to it in those processes
    is a plain copy (no operator, no run-time select) of constants, of itself
    (a shift register, ``rst_n_q <= {rst_n_q[0], 1'b1}``, counted as two
    stages like an n-flop's self-shift) or of other stages, and only those
    processes drive it: the 2-flop async-assert / sync-deassert pattern
    (``q1 <= 1'b1; q2 <= q1;``, or ``sync_q[0] <= 1'b1`` and ``sync_q[g] <=
    sync_q[g-1]`` in a generate loop: an index the design declares no net
    for, a genvar or a parameter, is constant). A plain rename the aliasing
    folded into the net (``assign rst_n = s2;``, #252) is no second driver,
    as long as each name it reads is driven by those processes, directly or
    through other such renames. A process reading anything in a condition
    (other than its reset, which the facts exclude) has no stages.
    Stages count the registers from the constant: ``q1`` is 1, ``q2`` 2.
    Only the stages of a chain reaching two or more are returned.
    """
    classifier = _Classifier(index, facts, base_id)
    group = set(flops)
    into: dict[str, list[tuple[str, frozenset[str], frozenset[str]]]] = defaultdict(list)
    barred: set[str] = set()
    for proc in sorted(group):
        shape = classifier.shape(proc)
        if shape is None or shape.cond:
            # No facts, or a condition beside the reset: nothing it drives is a stage.
            barred.update(root for root, _c, _sig in index.drives.get(proc, []))
            continue
        for lhs, op, srcs, idx in shape.transfers:
            # A name the design does not declare (a genvar: ``sync_q[g]``)
            # is no run-time select.
            known = frozenset(i for i in idx if not base_id(i).startswith(_UNRESOLVED))
            into[lhs].append((op, srcs, known))

    def renames(proc: str, root: str) -> bool:
        """*proc* only copies *root* onto itself: a plain ``assign rst_n = s2;``
        whose two names the aliasing joined in *root* (#252)."""
        shape = classifier.shape(proc)
        return (
            shape is not None
            and not shape.cond
            and bool(shape.transfers)
            and all(
                lhs == root and op == "copy" and srcs == {root} and not idx
                for lhs, op, srcs, idx in shape.transfers
            )
            and {r for r, _c, _s in index.drives.get(proc, ())} == {root}
            and {r for r, _c, _s in index.reads.get(proc, ())} == {root}
        )

    def owns(root: str) -> bool:
        """Only *flops*, and renames of names they drive, drive *root*."""
        drivers = index.drivers.get(root, ())
        aliases = [p for p in drivers if p not in group]
        if not all(renames(p, root) for p in aliases):
            return False
        # Each rename must copy a name the flops drive, directly or through
        # earlier renames: one of a name nothing drives (an input port,
        # ``assign rst_n = s2; assign rst_n = scan_rst_n;``) is a second source.
        sourced = {s for p in drivers if p in group for _r, _c, s in index.drives.get(p, ())}
        pending = list(aliases)
        while pending:
            ready = [p for p in pending if all(s in sourced for _r, _c, s in index.reads[p])]
            if not ready:
                return False
            sourced.update(s for p in ready for _r, _c, s in index.drives[p])
            pending = [p for p in pending if p not in ready]
        return True

    owned = sorted(lhs for lhs in into if lhs not in barred and owns(lhs))
    stages: dict[str, int] = {}
    grew = True
    while grew:
        grew = False
        for lhs in owned:
            if lhs in stages:
                continue
            ts = into[lhs]
            srcs = frozenset().union(*(s for _op, s, _i in ts))
            if any(op != "copy" or idx for op, _s, idx in ts) or not srcs <= {lhs, *stages}:
                continue
            stages[lhs] = max((stages[s] for s in srcs - {lhs}), default=0) + (
                2 if lhs in srcs else 1
            )
            grew = True
    # Only the stages of a chain that reaches two: a lone flop loading a
    # constant beside a real synchronizer is no synchronizer itself.
    feeds: dict[str, set[str]] = defaultdict(set)
    for lhs in stages:
        for _op, srcs, _idx in into[lhs]:
            for src in srcs - {lhs}:
                feeds[src].add(lhs)
    reach: dict[str, int] = {}
    for lhs in sorted(stages, key=lambda n: -stages[n]):  # downstream first
        reach[lhs] = max([stages[lhs], *(reach[x] for x in feeds[lhs])])
    return {lhs: n for lhs, n in stages.items() if reach[lhs] >= 2}
