"""Clock-domain, reset-tree, and CDC analyses (M5).

Everything here is name-level and evidence-scored — no elaboration:

* **Aliasing.** A formal port and its actual signal are the same net when the
  connection's actual is a single identifier (``.clk(clk_b)`` merges
  ``sub.clk`` with ``top.clk_b``). Union-find over the instance dataflow
  edges the linker derived from resolved CONNECTS bindings gives every net a
  canonical id, so a two-clock design reports two domains, not one per
  module, and crossings are visible through the hierarchy.

  **Whole-net assigns (#198).** ``assign a = b;`` — both sides bare
  identifiers: no operator, select, concatenation or condition — is the same
  net too, when it lies on a clock path: one of its nets is (through ports or
  earlier copies) a CLOCKED_BY target (:func:`clock_copies`). Data copies are
  deliberately not followed, so data crossings keep being reported on the net
  the reader reads. A copy inside an ``if``/``case`` generate branch is never
  followed: generate conditions are not elaborated, and a stub PLL's
  ``assign core_clk = pll_clk;`` branch would merge a PLL output with its
  asynchronous reference. Nor is one in an `` `ifdef `` alternative kept by
  both-branches mode, nor one in a module that is *only* instantiated in such
  code — directly, or inside modules that are themselves only instantiated
  that way (:func:`followed_copies`, :class:`_ConditionalUnits`; a bounded
  upward climb). Port bindings in those branches are followed as before. A
  followed copy is corroborating evidence for #176 (one
  assign joins the same two nets in every instance of its module) and is
  re-keyed per instance path by the #180 expansion
  (:meth:`InstanceContexts.copy_pairs`). Its confidence is the lower of its
  DRIVES / READS resolutions, and caps the ``min_confidence`` of the domain it
  joins (1.0 for declared nets; an implicit net's stub is 0.6).

  **Bit- and part-select actuals (#224).** ``.q_o(x[s])`` — one identifier
  and only constant or genvar selects (``x[3]``, ``x[3:0]``, ``x[i*W +: W]``
  with ``i`` a generate-loop variable; the linker stamps the derived edge
  ``select: "static"``) — is a *directed link*, not an alias: the CDC core
  (:func:`cdc_analysis`) runs it as a plain combinational copy from the
  formal to ``x`` for an output (``x`` to the formal for an input; both for an
  inout). So a generate loop of synchronizers writing ``x[s]`` drives ``x``,
  which takes the domain of every bit's driver — synchronized only if every
  driver is — and the synchronizer classifier sees a plain buffer
  (:func:`select_links`). A union would be wrong here: binding
  ``.a(bus[0])`` and ``.b(bus[1])`` would make ``a`` and ``b`` one net, so a
  harness gathering every output of a SoC into one bus would merge all of
  them inside the SoC. A link touching a clock net (a CLOCKED_BY target's
  root) is not taken: ``.clk(clks[0])`` never carries a domain. One onto a
  reset is (#622), but it never joins two reset trees; none is taken
  by the reset view, the collapse detection or the instance confidences. A
  dynamic select (a run-time index, or a name the design does not declare)
  is no such link: which bit it drives is not known statically; nor is a VHDL
  ``x(i)`` actual (#574). Both, like any other expression, are run
  as a combinational process of their own instead (#520,
  :mod:`hdl_kgraph.graph.port_expressions`), also onto a reset, but not onto a
  clock. Links let a FIFO's read data reach
  the processes that also drive a crossbar's or a controller's own control,
  and the process-grained bridge would hand that control the FIFO's write
  domain: :func:`hdl_kgraph.graph.synchronizers.refine_crossings` checks each
  crossing against the assignment facts before it is classified.
* **Domains.** A domain is the alias-root of a CLOCKED_BY target. A process
  belongs to the unique domain its CLOCKED_BY edges name (multi-domain
  processes are skipped as ambiguous); a signal belongs to the domains of
  the processes driving it. Combinational processes (no CLOCKED_BY) bridge
  to a fixpoint (#213): a signal driven by one inherits the domains of the
  signals it reads, however many such processes are chained, so the depth of
  the logic never decides whether a crossing is seen. Clocked processes
  (ambiguous ones included) pass no domain on, and a reset net none into
  another (#641); a reset net, and a net of the clock network (one carrying a clock to a clock pin
  through logic: a gate's clock term, a mux's inputs, a PLL pass-through,
  :func:`clock_network`), takes one through one combinational process at
  most, as before. A clock gate's enable and an AND-OR clock mux's select
  are not clock network (#227): they take domains at any depth. Crossings
  the cap still cuts are counted (:attr:`CdcIndex.capped`); per (signal,
  domain) the strongest path is kept, then the shallowest, then the smaller
  launching-register id (:func:`_bridge_combinational`).
* **CDC suspects.** A READS edge from a process in domain B of a signal
  whose (bridged) domain is A ≠ B. Clock nets themselves are exempt.
  Confidence is the minimum along the evidence path. Every suspect is kept
  and classified by its synchronizer, if any (#190,
  :mod:`hdl_kgraph.graph.synchronizers`); SDC ``set_clock_groups`` /
  ``set_false_path`` suppression (M10) is a separate, constraint-level signal,
  which a domain-level declaration gives only synchronized crossings (#276,
  :func:`sdc_verdict`).

  **A module instantiated on two different clocks (#176, #180).** Aliasing
  is name-level, so a module has *one* node per formal port, shared by every
  instance of it. Instantiating that module twice with different actuals
  unions the two actuals with each other through the shared formal: a
  dual-clock FIFO instantiated as ``.wr_clk_i(a), .rd_clk_i(b)`` and again as
  ``.wr_clk_i(b), .rd_clk_i(a)`` merges ``a`` and ``b`` into one domain, and
  nothing "crosses" between them any more.

  :func:`alias_collapses` detects that (#176): a formal port binding nets no
  *single-actual* (unaggregated, therefore trustworthy) alias edge connects.
  :func:`instance_contexts` then recovers the domains (#180) by expanding,
  **per instance path**, exactly the modules that own such a port plus the
  sub-hierarchy instantiated inside them — never the whole elaborated design.
  Every node a context module declares is copied once per instance path
  (:func:`ctx_id`); each instance's bindings alias *its* copy of the formal to
  *its* actual, so ``u_fwd``'s ``wr_clk_i`` is ``a`` and ``u_rev``'s is ``b``,
  and the copies of the module's processes land in the right domains. The
  alias, domain and CDC analyses then run unchanged over the expanded edges.
  A crossing found inside a copy carries the instance path it occurred in,
  and its confidence is capped by the CONNECTS bindings of that path.

  A formal that binds different nets only under *different* top-level units
  (one DUT under several testbenches, each on its own clock) is not a
  collapse (:func:`coexisting_collapses`): no elaboration contains two of
  those nets, so the merge hides nothing, and expanding it would only copy
  the DUT once per testbench. That is judged over the whole merged root, not
  per formal: a testbench tying two clock formals together can chain two
  nets of *another* top into one root even though no single formal binds
  both.

  The detector is re-run over the expanded aliasing: whatever still collapses
  (the expansion hit :data:`MAX_CONTEXTS` / :data:`MAX_CONTEXT_DEPTH`, e.g. a
  recursive instantiation; or a site the per-instance view cannot separate)
  stays ``collapsed`` and the payload reports ``cdc_analysis: "degraded"``,
  which makes ``cdc_suspect_count`` a lower bound rather than a clean bill of
  health. ``"complete"`` therefore means every collapse site was resolved per
  instance. Note "collapsed"/"degraded" is a *net*-level fault, distinct from
  the "ambiguous" multi-domain *process* skipped just below.

  A module with a port that is a reset net in one instance and data in
  another is expanded, too (#651, :func:`reset_data_formals`): merged, the
  data would fall under the limit for reset nets and its crossings be hidden.
  Where the expansion cannot separate the two, the net counts as data
  (:attr:`AliasView.reset_data`).
  So is one with a clock port that carries data in another instance over a part
  of a net or an expression only (#658, :func:`clock_data_collapses`).
* **Reset tree.** RESETS edges grouped by alias-root: which nets reset which
  processes, async (1.0, from edge sensitivity) vs name-heuristic (0.4).
  Since #201 the reset aliasing is resolved exactly like the clock aliasing,
  through :func:`alias_view` with the RESETS targets as roots
  (:func:`reset_view`): collapses, the per-top check, the per-instance
  expansion and the whole-net copies on *reset* paths. The two views are
  separate, so a reset copy never merges clocks and vice versa.
* **SDC clock evidence.** A ``create_clock`` upgrades the CLOCKED_BY edges
  whose clock it backs, judged in the same resolved aliasing, per instance
  path (#223, :func:`sdc_backed_clocks`), so a shared formal never carries
  a constraint from one instance's net to another's.
"""

from __future__ import annotations

import fnmatch
import functools
import re
from collections import defaultdict
from collections.abc import Callable, Container, Hashable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import chain, combinations, product
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Generic, NamedTuple, Protocol, TypeVar

import networkx as nx

from hdl_kgraph.config import ASYNC_GROUPS_MODES as ASYNC_GROUPS_MODES  # #276
from hdl_kgraph.config import DEFAULT_ASYNC_GROUPS as DEFAULT_ASYNC_GROUPS
from hdl_kgraph.config import DEFAULT_RESET_READS as DEFAULT_RESET_READS
from hdl_kgraph.config import RESET_READS_MODES as RESET_READS_MODES  # #820
from hdl_kgraph.graph.bits import (
    COPY_ATTRS,
    ClockBits,
    PortRow,
    Refs,
    bit_id,
    clock_bits,
    split_bit_id,
    whole_net,
)
from hdl_kgraph.graph.branch_compiles import (
    Compile,
    Compiles,
    Connection,
    Flows,
    NetFlow,
    Sources,
    branch_compiles,
    driver_branches,
    moving_nets,
    upstream,
)
from hdl_kgraph.graph.branch_drivers import Drivers, Writer, is_target
from hdl_kgraph.graph.const_expr import split_array_dims
from hdl_kgraph.graph.elements import (
    UNSEEN_ATTRS,
    Decl,
    Design,
    ElementReads,
    PortRead,
    decl_from,
    decl_scope,
    odd_connection,
    overrides_of,
    port_read_from,
)
from hdl_kgraph.graph.lookups import edges_of as _edges
from hdl_kgraph.graph.lookups import kept, read_once
from hdl_kgraph.graph.pin_flops import PinNote, pin_direction_notes, pin_hint
from hdl_kgraph.graph.port_expressions import (
    EXPR_SEP,
    ExpressionLink,
    ExpressionRow,
    PortExpression,
    expression_links,
    is_expression,
    port_expressions,
)
from hdl_kgraph.graph.selects import SOME_BIT
from hdl_kgraph.ids import PACKAGE_NET, is_named
from hdl_kgraph.names import (
    EXTENDED_ID,
    is_extended,
    mixed_name_matches,
    vhdl_name,
    vhdl_name_matches,
)
from hdl_kgraph.parser.positional import Branches, read_branches
from hdl_kgraph.schema import CONFIDENCE_RESOLVED, EdgeKind, Language, NodeKind

if TYPE_CHECKING:
    from hdl_kgraph.graph.bit_reach import BitReach
    from hdl_kgraph.graph.cell_paths import CellPaths
    from hdl_kgraph.graph.path_bits import Named, ObjectBits, Parts, Path, PathBits, Spot
    from hdl_kgraph.graph.shapes import Shapes
    from hdl_kgraph.graph.synchronizers import Facts, ProcFacts, Synchronizer, Unsynchronized
    from hdl_kgraph.graph.ties import Naming

#: ``attrs["evidence"]`` stamped on a CLOCKED_BY edge an SDC ``create_clock`` upgraded.
SDC_CLOCK_EVIDENCE = "sdc_create_clock"


@dataclass(frozen=True)
class AliasCollapse:
    """Nets merged into one domain only because they share a formal port (#176)."""

    formal_id: str  # the shared formal PORT node that bridged them
    net_ids: tuple[str, ...]  # sorted ids of the conflicting actual nets


@dataclass
class ClockDomain:
    """One clock domain: a canonical clock net and everything on it."""

    clock_id: str  # alias-root node id of the clock net
    clock_names: list[str]  # every aliased name the net goes by
    process_ids: list[str] = field(default_factory=list)
    signal_ids: list[str] = field(default_factory=list)  # driven in this domain
    min_confidence: float = 1.0
    #: True when this domain's alias component was merged through a formal port
    #: whose instantiations bind nets nothing else in the design connects — the
    #: name-level artefact of one port node per module (#176). The membership
    #: counts and every CDC verdict touching this domain are then unreliable.
    collapsed: bool = False
    collapse_sites: list[AliasCollapse] = field(default_factory=list)
    #: The alias-root as analysed — a per-instance copy id when the net lives
    #: inside a module expanded per instance (#180), else equal to
    #: :attr:`clock_id`. Lets the payload qualify such a domain by its path.
    root_id: str = ""
    #: Clocks gated from this one, directly or through other gated clocks
    #: (#216): their processes are members of this domain, their names are not
    #: aliases. Sorted by id; see :class:`GatedClock`.
    gated: list[GatedClock] = field(default_factory=list)


@dataclass
class ResetGroup:
    """One reset net and the processes it resets."""

    reset_id: str
    reset_names: list[str]
    is_async: bool  # any 1.0-evidence async sensitivity term
    process_ids: list[str] = field(default_factory=list)
    min_confidence: float = 1.0
    #: Appended last so the field order the payload's key order mirrors stays
    #: stable. Same fault as :attr:`ClockDomain.collapsed` (#176): this group
    #: merges reset nets only a shared formal port connects, and the
    #: per-instance expansion (#180, #201) could not separate them.
    collapsed: bool = False
    #: The alias-root as analysed: a per-instance copy id when the reset net
    #: lives inside a module expanded per instance (#201), else equal to
    #: :attr:`reset_id`. Not part of the payload; it names the instance path.
    root_id: str = ""


@dataclass
class CdcSuspect:
    """A signal driven in one domain and read in another."""

    signal_id: str
    signal_name: str
    file: str
    line: int
    driver_id: str
    driver_domain: str  # representative clock name
    reader_id: str
    reader_domain: str
    confidence: float
    #: True when an SDC constraint (``set_clock_groups -asynchronous`` or a
    #: ``set_false_path`` covering the crossing) declares this crossing safe;
    #: the report suppresses these from the active suspect list (M10).
    declared_safe: bool = False
    #: Instance path (``async_axi_fifo.u_fwd``) of the copy the driver / reader
    #: process belongs to, when the crossing was recovered from a per-instance
    #: context (#180); ``None`` for an ordinary, instance-independent process.
    driver_instance: str | None = None
    reader_instance: str | None = None
    #: How the crossing is synchronized in the reader's domain (#190), or
    #: ``None`` when no synchronizer was recognized. See :mod:`hdl_kgraph.graph.synchronizers`.
    synchronizer: Synchronizer | None = None
    #: Why ``synchronizer`` is ``None`` (#203): ``{reason, via}`` with ``via``
    #: a process's qualified name, else ``None``; see
    #: :class:`hdl_kgraph.graph.synchronizers.Unsynchronized`.
    unsynchronized: Unsynchronized | None = None
    #: ``None``, or ``{"alternative": kind | None}`` when the crossing rests on
    #: an `` `ifdef `` alternative kept by both-branches mode (#193); see
    #: :func:`hdl_kgraph.graph.synchronizers.branch_alternatives`.
    conditional: dict[str, Any] | None = None
    #: The crossing named relative to the per-instance module it occurs in
    #: (#193), or ``None``; see :class:`CrossingSites`. Used to group the
    #: copies of one crossing under several tops into one reported entry.
    site: dict[str, Any] | None = None
    #: Where a per-instance crossing occurs and which clocks it really
    #: connects (#196/#197), or ``None``; see :meth:`CrossingSites.placement`.
    placement: dict[str, Any] | None = None
    #: True when the crossing is listed although an SDC domain-level
    #: declaration (``set_clock_groups`` or a clock-to-clock ``set_false_path``)
    #: covers it, because it has no recognized synchronizer (#276,
    #: :func:`sdc_verdict`); ``declared_safe`` is then ``False``.
    declared_async: bool = False
    #: The other registers of the launch clock that reach the crossing and that
    #: an SDC ``set_false_path`` waives (#517, :func:`timed_launchers`), named by
    #: :func:`launcher_label`: only their paths are not timed.
    waived_launchers: tuple[str, ...] = ()
    #: For a crossing into a module analysed per instance for the verdicts alone
    #: (#656, :attr:`CdcIndex.cells`), the net it is launched on: the equal
    #: safe uses of the module are one entry of the report.
    cell: str | None = None
    #: The clock nets on both sides and the signal, as analysed (#639).
    roots: tuple[str, str, str] = ("", "", "")
    #: The instance paths of the two processes, by id (#687).
    paths: tuple[InstancePath | None, InstancePath | None] = (None, None)
    #: True for an unsynchronized crossing on a ``[cdc] quasi_static`` net (#827):
    #: listed, not counted in ``unsynchronized_count``.
    quasi_static: bool = False
    #: The registers of the launch clock whose values reach the crossing and
    #: those the reader loads from it (#824), qualified names, sorted
    #: (:func:`~hdl_kgraph.graph.synchronizers.crossing_registers`).
    source_registers: tuple[str, ...] = ()
    destination_registers: tuple[str, ...] = ()


class _UnionFind:
    def __init__(self) -> None:
        self._parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        if x not in self._parent:
            return x
        root = x
        while self._parent.get(root, root) != root:
            root = self._parent[root]
        while self._parent.get(x, x) != x:  # path compression
            self._parent[x], x = root, self._parent[x]
        return root

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            # Deterministic root choice: lexicographically smaller id wins.
            # What stands for ``pk::v`` in a unit (#573) names no other net.
            if (PACKAGE_NET in rb, rb) < (PACKAGE_NET in ra, ra):
                ra, rb = rb, ra
            self._parent[rb] = ra

    def attach(self, child: str, parent: str) -> None:
        """Hang root *child* under root *parent*, whatever their order (#216):
        a gated clock's component joins its source's, which keeps its root."""
        self._parent[child] = parent

    def nodes(self) -> list[str]:
        """Every id joined to another."""
        return sorted({*self._parent, *self._parent.values()})


def process_edges(g: nx.MultiDiGraph, *kinds: EdgeKind) -> list[tuple[str, str, dict[str, Any]]]:
    """The edges of *kinds* from a process, without the reads of a variable that its own
    loop always sets first (``role: "loop"``, #750): no value reaches it over them. SQL
    twin: ``storage.summaries._process_edges``."""
    return [
        (u, v, d)
        for u, v, d in _edges(g, *kinds)
        if g.nodes[u]["kind"] is NodeKind.PROCESS and d["attrs"].get("role") != "loop"
    ]


#: The key of the :class:`SdcInactive` in the ``graph`` attrs of the view
#: :func:`sdc_active` gives.
_SDC_INACTIVE = "sdc_inactive"


def _read_attrs(
    g: nx.MultiDiGraph, ref: EdgeRef, attrs: Mapping[str, Any]
) -> list[Mapping[str, Any]]:
    """The *attrs* of the CONSTRAINS edge *ref* of *g* as its object is read
    (:meth:`SdcInactive.attrs`)."""
    inactive: SdcInactive | None = g.graph.get(_SDC_INACTIVE)
    return [attrs] if inactive is None else inactive.attrs(ref, attrs)


def _sdc_edges(
    g: nx.MultiDiGraph, src: str | None = None
) -> Iterator[tuple[str, str, Mapping[str, Any]]]:
    """``(SDC node, target, attrs)`` of the CONSTRAINS edges of *g*, or of those
    from *src*, as their objects are read (:func:`_read_attrs`)."""
    for node, target, key, found in _constrains_edges(g, src):
        for attrs in _read_attrs(g, (node, target, key), found):
            yield node, target, attrs


@read_once
def _constrains_edges(
    g: nx.MultiDiGraph, src: str | None
) -> list[tuple[str, str, str, dict[str, Any]]]:
    """``(SDC node, target, key, attrs)`` of the CONSTRAINS edges of *g*, or of those
    from *src*."""
    return [
        (node, target, key, data["attrs"])
        for node, target, key, data in g.edges(src, keys=True, data=True)
        if data["kind"] is EdgeKind.CONSTRAINS
    ]


#: ``(instance_id, formal_port_id, actual_id, confidence)`` — one port binding.
Binding = tuple[str, str, str, float]


def alias_pairs(g: nx.MultiDiGraph) -> list[tuple[str, str]]:
    """``(formal_port_id, actual_id)`` for every single-identifier port binding.

    Split out of :func:`net_aliases` so the pairs stay available to
    :func:`alias_collapses`, which needs to know *how many distinct actuals*
    each formal was bound to — information the union-find has already lost.
    ``storage.summaries._alias_pairs`` is the SQL twin of this function.
    """
    return [(formal, actual) for _inst, formal, actual, _conf in alias_bindings(g)]


@read_once
def alias_bindings(g: nx.MultiDiGraph) -> list[Binding]:
    """:func:`alias_pairs` with the binding instance and edge confidence kept.

    The per-instance expansion (#180) needs to know *which* instance bound a
    formal to an actual — the pair alone cannot say. ``""`` is none: a net of the
    unit that is one of a package, in every instance (#573). A hierarchical name is
    an implied port (#571, :func:`name_binding`). SQL twin:
    ``storage.summaries._alias_bindings``.
    """
    bindings: list[Binding] = []
    for inst_id, actual, data in _edges(g, EdgeKind.READS, EdgeKind.DRIVES):
        attrs = data["attrs"]
        if attrs.get("derived") != "connects" or attrs.get("select") == "static":
            continue
        expr = str(attrs.get("expr_text", "")).strip()
        actual_name = g.nodes[actual]["name"]
        if expr != actual_name and vhdl_name(expr) != actual_name:
            continue  # an expression actual is not a net alias
        for formal in _formal_ports(g, inst_id, str(attrs.get("via_port", ""))):
            bindings.append((inst_id, formal, actual, data["confidence"]))
    for net, target, data in _edges(g, EdgeKind.REFERS_TO):
        if not data["attrs"].get("apart"):
            bindings.append(name_binding(net, target, data["attrs"], data["confidence"]))
    return bindings


def name_binding(net: str, target: str, attrs: Mapping[str, Any], conf: float) -> Binding:
    """The binding of a REFERS_TO edge: *net* names *target*, in the module of the
    instance ``inst`` if ``down``, else out of it (#571); with no instance both are in
    one unit or *target* is one for all instances (#573). With ``elem`` it holds for that
    element of the instance (#727). An edge that is ``apart`` is no binding: the element
    of a net that it names is a net of its own."""
    inst = keyed_id(str(attrs.get("inst") or ""), str(attrs.get("elem") or ""))
    return (inst, target, net, conf) if attrs.get("down") else (inst, net, target, conf)


def named_twice(bindings: Iterable[Binding]) -> list[tuple[str, str]]:
    """The pairs of nets that are one in every instance although a port joins them:
    the port has both a connection and a name in one instance (``.x(w)`` and ``u.x``,
    #571). Evidence for :func:`alias_collapses`, as an assign between the two is."""
    bindings = list(bindings)
    named = {formal for _inst, formal, actual, _conf in bindings if PACKAGE_NET in actual}
    held: dict[str, dict[tuple[str, InstancePath | None], list[str]]] = defaultdict(dict)
    for inst, formal, actual, _conf in bindings:
        if formal in named:  # a name of one element is a second one of the instance
            held[formal].setdefault((step_id(inst), ctx_path(actual)), []).append(actual)
    out: list[tuple[str, str]] = []
    for formal, sites in held.items():
        # A member of a variable is the variable in every instance.
        for path in [site for site in sites if not site[0]]:
            out += [(formal, net) for net in sites.pop(path)]
        for actuals in sites.values():
            if any(PACKAGE_NET in net for net in actuals):
                out += [(actuals[0], other) for other in actuals[1:]]
        if len(sites) == 1:
            out.append((formal, next(iter(sites.values()))[0]))
    return out


class Looks(NamedTuple):
    """What the analysis must not take a hierarchical name for (#571). A testbench
    waits for any net and reads the inside of a synchronizer."""

    #: The nets that name one of another module: that one clocks or resets a process
    #: does not make it a clock or a reset.
    peeks: frozenset[str] = frozenset()
    #: Those in a unit nothing instantiates -> the name of the unit. A process that
    #: reads a net only so is no reader that a synchronizer must not have.
    outside: Mapping[str, str] = {}
    #: ``(instance, net)`` of the ports that such a net feeds (``.x(u_dut.q)``).
    ports: frozenset[tuple[str, str]] = frozenset()
    #: The interfaces that several instances of have nets named through (#572): each
    #: instance has its own.
    buses: frozenset[str] = frozenset()
    #: The instances whose elements have nets named one by one (#727) -> the index ranges
    #: and the elements, as in :attr:`~hdl_kgraph.graph.bits.ClockBits.elements`.
    elements: Mapping[str, Elements] = {}


#: The index ranges of an instance's elements, and the index tuples there are.
Elements = tuple[tuple[tuple[int, int], ...], tuple[tuple[int, ...], ...]]


def named_elements(held: Iterable[Mapping[str, Mapping[str, Any]]]) -> dict[str, Elements]:
    """:attr:`Looks.elements` of the ``inst_elements`` attrs *held*. Shared by both builders."""
    return {
        inst: (
            tuple((int(low), int(high)) for low, high in found["ranges"]),
            tuple(tuple(map(int, each)) for each in found["valid"]),
        )
        for attrs in held
        for inst, found in attrs.items()
    }


NO_LOOKS = Looks()


def graph_looks(g: nx.MultiDiGraph) -> Looks:
    """The :class:`Looks` of a materialised graph. SQL twin:
    ``storage.summaries._sql_looks``."""
    held = {n: d["attrs"] for n, d in g.nodes(data=True) if d["attrs"].get("peek")}
    outside = {n: str(attrs["outside"]) for n, attrs in held.items() if attrs.get("outside")}
    ports = {
        (inst, net)
        for net in outside
        for inst, _net, d in g.in_edges(net, data=True)
        if d["kind"] is EdgeKind.READS and d["attrs"].get("derived") == "connects"
    }
    buses = {
        unit
        for _n, d in g.nodes(data=True)
        if d["attrs"].get("hier")
        for unit in d["attrs"].get("buses", ())
    }
    elements = named_elements(
        d["attrs"]["inst_elements"]
        for _n, d in g.nodes(data=True)
        if d["attrs"].get("hier") and "inst_elements" in d["attrs"]
    )
    return Looks(frozenset(held), outside, frozenset(ports), frozenset(buses), elements)


class SplitLooks(NamedTuple):
    """What :func:`split_looks` makes of the bindings and assigns of a design."""

    bindings: list[Binding]
    copies: list[Copy]
    #: The ports that a net of the design feeds, which lead one way.
    links: list[SelectBinding]
    #: What gives a net of the design as clock to a process of the testbench: ports,
    #: and assigns.
    waits: list[Binding]
    assigned: list[Copy]


def split_looks(
    bindings: list[Binding],
    copies: Iterable[Copy],
    clocked: Iterable[tuple[str, str]],
    looks: Looks,
) -> SplitLooks:
    """*bindings* and *copies* without those by which a testbench takes a net of the
    design (``.x(u_dut.q)``, ``assign w = u_dut.q``): what it does with that says
    nothing about the net (#571). A clock of the design stays one net with the port or
    the assigned net."""
    copies = list(copies)
    ports = {b for b in bindings if (b[0], b[2]) in looks.ports}
    assigned = {c for c in copies if c[2] in looks.outside}
    if not ports and not assigned:
        return SplitLooks(bindings, copies, [], [], [])
    uf = alias_uf((b[1], b[2]) for b in bindings if b not in ports)
    pins = {uf.find(net) for _src, net in clocked if net not in looks.peeks}
    ports = {b for b in ports if uf.find(b[2]) not in pins}
    assigned = {c for c in assigned if uf.find(c[2]) not in pins}
    return SplitLooks(
        [b for b in bindings if b not in ports],
        [c for c in copies if c not in assigned],
        [(*b, False) for b in sorted(ports) if uf.find(b[1]) not in pins],
        [b for b in sorted(ports) if uf.find(b[1]) in pins],
        [c for c in sorted(assigned) if uf.find(c[1]) in pins],
    )


def waiting_formals(
    bindings: list[Binding], split: SplitLooks, clocked: Iterable[tuple[str, str]], looks: Looks
) -> list[str]:
    """The formal ports whose modules have to be analysed per instance, as they make one
    net of two that processes wait for by name (``u1.k`` and ``u2.k``, #571). For a net
    that is a clock otherwise, too, :func:`alias_collapses` finds them."""
    waited = {net for _src, net in clocked if net in looks.peeks}
    waited |= {b[2] for b in split.waits} | {c[2] for c in split.assigned}
    if not waited:
        return []
    assigned = [(lhs, rhs) for _proc, lhs, rhs, _conf in split.assigned]
    pairs = [(formal, actual) for _inst, formal, actual, _conf in bindings]
    uf = alias_uf([*pairs, *assigned])
    roots = {uf.find(net) for net in waited}
    same = [*named_twice(bindings), *assigned]
    by_formal: dict[str, set[str]] = defaultdict(set)
    for formal, actual in pairs:
        by_formal[formal].add(actual)
    apart = _corroborated(by_formal, same)
    held: dict[str, set[str]] = defaultdict(set)
    for net in {*waited, *(net for _src, net in clocked)}:
        if (root := uf.find(net)) in roots:
            held[root].add(apart.find(net))
    mixed = {root for root, nets in held.items() if len(nets) > 1}
    sites = alias_collapses(pairs, uf, mixed, same)
    return sorted({site.formal_id for found in sites.values() for site in found})


def join_waits(view: AliasView, split: SplitLooks, clocked: Iterable[tuple[str, str]]) -> None:
    """Make the clock pins that :func:`split_looks` cut off one net with what they wait
    for, last of all, so that nothing took it for a clock. What is on the pins is kept
    in :attr:`AliasView.waiting`. One that stands for several instances stays apart."""
    ctx = view.contexts
    several: dict[str, set[str]] = defaultdict(set)
    for inst, formal, _actual, _conf in [*split.bindings, *split.waits]:
        several[formal].add(inst)
    pairs = [(lhs, rhs) for _proc, lhs, rhs, _conf in split.assigned]
    if ctx is not None:
        pairs = ctx.copy_pairs(split.assigned)
    for b in split.waits:
        pairs += [
            (formal, actual)
            for formal, actual in ([(b[1], b[2])] if ctx is None else ctx.pairs([b]))
            if len(several[b[1]]) == 1 or ctx_path(formal) is not None
        ]
    if not pairs:
        return
    pins: dict[str, str] = {}
    for pin, net in sorted(pairs):
        pins.setdefault(view.find(pin), view.looks.outside[base_id(net)])
    nets = {c for _src, dst in clocked for c in ([dst] if ctx is None else ctx.copies(dst))}
    nets.update(view.uf.nodes())
    view.waiting = {net: pins[root] for net in nets if (root := view.find(net)) in pins}
    for pin, net in pairs:
        if (root := view.find(net)) != (own := view.find(pin)):
            view.uf.attach(own, root)
    view.target_roots = {view.find(root) for root in view.target_roots}


#: ``(instance_id, formal_port_id, actual_id, confidence, outward)`` — a port
#: bound to a constant / genvar select of a net (#224); *outward* when the
#: formal drives the net (an output, or the DRIVES half of an inout).
SelectBinding = tuple[str, str, str, float, bool]

#: ``(link_id, src_net, dst_net, confidence)`` — a select binding in the
#: direction data flows, per instance context; run as a copy process.
Link = tuple[str, str, str, float]

#: Separates the two nets in a link's pseudo-process id (:func:`link_id`).
LINK_SEP = "\x1d"


@read_once
def select_bindings(g: nx.MultiDiGraph) -> list[SelectBinding]:
    """Port bindings whose actual is a constant / genvar select of a net (#224).

    The derived READS / DRIVES edges the linker stamped ``select: "static"``
    (``.q_o(x[s])`` → ``x``). Kept apart from :func:`alias_bindings`: they
    are directed links, never aliases (:func:`select_links`). SQL twin:
    ``storage.summaries._select_bindings``.
    """
    bindings: list[SelectBinding] = []
    for inst_id, actual, data in _edges(g, EdgeKind.READS, EdgeKind.DRIVES):
        attrs = data["attrs"]
        if attrs.get("derived") != "connects" or attrs.get("select") != "static":
            continue
        outward = data["kind"] is EdgeKind.DRIVES
        for formal in _formal_ports(g, inst_id, str(attrs.get("via_port", ""))):
            bindings.append((inst_id, formal, actual, data["confidence"], outward))
    return bindings


@read_once
def expression_bindings(g: nx.MultiDiGraph) -> list[PortExpression]:
    """The port bindings whose actual is an expression (#520), neither an alias
    (:func:`alias_bindings`) nor a static select (:func:`select_bindings`): one
    :class:`~hdl_kgraph.graph.port_expressions.PortExpression` each. SQL twin:
    ``storage.summaries._expression_bindings``."""
    rows: list[ExpressionRow] = []
    for inst_id, actual, data in _edges(g, EdgeKind.READS, EdgeKind.DRIVES):
        attrs = data["attrs"]
        if attrs.get("derived") != "connects" or attrs.get("select") == "static":
            continue
        expr, name = str(attrs.get("expr_text", "")).strip(), g.nodes[actual]["name"]
        if not is_expression(expr, name, vhdl_name(expr)):
            continue
        port = str(attrs.get("via_port", ""))
        outward = data["kind"] is EdgeKind.DRIVES
        for formal in _formal_ports(g, inst_id, port):
            rows.append((inst_id, formal, port, actual, name, data["confidence"], outward, expr))
    recorded = {
        (inst_id, str(data["attrs"].get("expr_text", "")).strip()): {
            **facts,
            "cut": g.nodes[inst_id]["attrs"].get("cut"),
        }
        for inst_id, _port, data in _edges(g, EdgeKind.CONNECTS)
        if (facts := data["attrs"].get("expr_facts"))
    }
    return port_expressions(rows, recorded)


def link_id(src: str, dst: str) -> str:
    """The pseudo-process id of the link carrying *src* to *dst* (#224). Never
    a graph node; :func:`base_id` of it names none either."""
    return f"{dst}{LINK_SEP}{src}"


def _target_roots(view: AliasView, edges: Iterable[tuple[str, str]]) -> set[str]:
    """The alias roots of the targets of *edges* (``(src, dst)``), every
    per-instance copy included."""
    ctx = view.contexts
    if ctx is None:
        return {view.find(dst) for _src, dst in edges}
    return {view.find(d) for src, dst in edges for _s, d, _p in ctx.expand(src, dst)}


def select_links(
    view: AliasView,
    selects: Iterable[SelectBinding],
    guarded: Iterable[tuple[str, str]],
    unlinked: set[str] | None = None,
    clock_nets: Iterable[str] = (),
    data: Iterable[str] = (),
) -> list[Link]:
    """The select bindings as directed links, per instance context (#224).

    Each binding is re-keyed per instance path like a whole-net one
    (:meth:`InstanceContexts.pairs`) and oriented the way data flows: formal to
    actual for an output, actual to formal for an input. *guarded* are the
    ``(src, dst)`` edges whose targets must not take part (CLOCKED_BY; a reset
    may, #622): a link with either net in such a target's alias component is
    dropped, as is one inside a single component. Sorted, deduplicated (a
    binding through two candidate definitions, or both halves of an inout,
    can repeat), keeping the highest confidence. The sources of the dropped
    ones are added to *unlinked*. *clock_nets* are more alias-roots a link must not
    touch, *data* those it may after all (:meth:`AliasView.data_nets`, #688), also
    from a clock: the bit that it drives is one, and can be read as data in logic.
    """
    ctx = view.contexts
    data = set(data)
    hot = _target_roots(view, guarded).union(clock_nets) - data
    best: dict[tuple[str, str], float] = {}
    for inst, formal, actual, conf, outward in selects:
        pairs = [(formal, actual)] if ctx is None else ctx.pairs([(inst, formal, actual, conf)])
        for f, a in pairs:
            src, dst = (f, a) if outward else (a, f)
            rs, rd = view.find(src), view.find(dst)
            if rs == rd or rd in hot or (rs in hot and rd not in data):
                if unlinked is not None:
                    unlinked.add(src)
                continue
            best[(src, dst)] = max(conf, best.get((src, dst), conf))
    return [(link_id(src, dst), src, dst, conf) for (src, dst), conf in sorted(best.items())]


#: ``(process_id, lhs_id, rhs_id, confidence)`` — one whole-net continuous
#: assign (``assign a = b;``, #198), resolved to the two nets it copies between.
Copy = tuple[str, str, str, float]


def copies_of(
    proc_id: str,
    attrs: Mapping[str, Any],
    refs: Iterable[tuple[EdgeKind, str, str, float]],
    skipped: bool = False,
) -> list[Copy]:
    """The whole-net copies one PROCESS records, resolved through its edges (#198).

    *attrs* is the process's ``attrs``; *refs* its outgoing ``(kind, dst,
    dst name, confidence)`` DRIVES / READS edges. The parser stamps
    ``attrs["net_aliases"]`` (``[lhs, rhs]`` names) on an assign whose both
    sides are bare identifiers. A copy is taken only when its two names each
    resolve to exactly one net; an ambiguous resolution names no single net.

    Not taken at all (the copy may not exist in a given elaboration, and
    following it could merge asynchronous clocks): a process inside an
    ``if``/``case`` generate construct (``attrs["cond_generate"]``) or inside
    an `` `ifdef `` alternative kept by both-branches mode
    (``attrs["conditional"]``), or with *skipped* every other one: those are only for
    the compiles that have them (:meth:`Compile.copies`, #689). Shared by the NetworkX
    and SQL paths.
    """
    raw = attrs.get("net_aliases")
    if not raw or attrs.get("cond_generate") or bool(attrs.get("conditional")) is not skipped:
        return []
    drives: dict[str, list[tuple[str, float]]] = defaultdict(list)
    reads: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for kind, dst, name, conf in refs:
        if kind is EdgeKind.DRIVES:
            drives[name].append((dst, conf))
        elif kind is EdgeKind.READS:
            reads[name].append((dst, conf))
    out: list[Copy] = []
    for lhs, rhs in raw:
        lhs_nets, rhs_nets = drives.get(str(lhs), []), reads.get(str(rhs), [])
        if len(lhs_nets) == 1 and len(rhs_nets) == 1 and lhs_nets[0][0] != rhs_nets[0][0]:
            (lhs_id, lhs_conf), (rhs_id, rhs_conf) = lhs_nets[0], rhs_nets[0]
            out.append((proc_id, lhs_id, rhs_id, min(lhs_conf, rhs_conf)))
    return out


@read_once
def assign_copies(g: nx.MultiDiGraph, skipped: bool = False) -> list[Copy]:
    """Every whole-net copy in *g* (#198), or those in *skipped* `` `ifdef `` branches
    (#689); SQL twin ``storage.summaries._assign_copies``."""
    out: list[Copy] = []
    for proc, data in g.nodes(data=True):
        if data["kind"] is not NodeKind.PROCESS or not data["attrs"].get("net_aliases"):
            continue
        refs = [
            (d["kind"], v, g.nodes[v]["name"], d["confidence"])
            for _, v, d in g.out_edges(proc, data=True)
            if d["kind"] in (EdgeKind.DRIVES, EdgeKind.READS)
        ]
        out.extend(copies_of(proc, data["attrs"], refs, skipped))
    return sorted(out)


#: ``(process_id, lhs_id, term_ids, confidence)`` — one AND/OR/NOT gate of
#: bare identifiers (``assign gclk = clk & en;``, #216), resolved to its nets.
Gate = tuple[str, str, tuple[str, ...], float]


def gates_of(
    proc_id: str,
    attrs: Mapping[str, Any],
    refs: Iterable[tuple[EdgeKind, str, str, float]],
) -> list[Gate]:
    """The gates one PROCESS records (``attrs["gate_terms"]``, #216), resolved
    through its DRIVES / READS edges like :func:`copies_of`: the LHS and every
    term must each resolve to exactly one net, else the gate names no nets.

    Unlike a whole-net copy, a gate inside an ``if``/``case`` generate or an
    `` `ifdef `` alternative is kept: every alternative that drives the gated
    net must agree on its one source clock (:func:`gate_sources`), so a branch
    that clocks it from elsewhere cancels the gate instead of merging clocks.
    Shared by the NetworkX and SQL paths.
    """
    raw = attrs.get("gate_terms")
    if not raw:
        return []
    drives: dict[str, list[tuple[str, float]]] = defaultdict(list)
    reads: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for kind, dst, name, conf in refs:
        if kind is EdgeKind.DRIVES:
            drives[name].append((dst, conf))
        elif kind is EdgeKind.READS:
            reads[name].append((dst, conf))
    out: list[Gate] = []
    for lhs, terms in raw:
        lhs_nets = drives.get(str(lhs), [])
        if len(lhs_nets) != 1:
            continue
        lhs_id, conf = lhs_nets[0]
        ids: set[str] = set()
        for term in terms:
            nets = reads.get(str(term), [])
            if len(nets) != 1:
                break
            ids.add(nets[0][0])
            conf = min(conf, nets[0][1])
        else:
            if ids and lhs_id not in ids:
                out.append((proc_id, lhs_id, tuple(sorted(ids)), conf))
    return out


@read_once
def assign_gates(g: nx.MultiDiGraph) -> list[Gate]:
    """Every gate in *g* (#216); SQL twin ``storage.summaries._assign_gates``."""
    out: list[Gate] = []
    for proc, data in g.nodes(data=True):
        if data["kind"] is not NodeKind.PROCESS or not data["attrs"].get("gate_terms"):
            continue
        refs = [
            (d["kind"], v, g.nodes[v]["name"], d["confidence"])
            for _, v, d in g.out_edges(proc, data=True)
            if d["kind"] in (EdgeKind.DRIVES, EdgeKind.READS)
        ]
        out.extend(gates_of(proc, data["attrs"], refs))
    return sorted(out)


#: ``(process_id, lhs_id, select_id, value, picked_id, other_id, confidence)`` — a
#: ``?:`` of two bare identifiers (``assign gclk = scan_mode ? scan_clk : clk;``,
#: #819) resolved to its nets: a select tied to *value* passes *picked*, else *other*.
Mux = tuple[str, str, str, str, str, str, float]


def muxes_of(
    proc_id: str,
    attrs: Mapping[str, Any],
    refs: Iterable[tuple[EdgeKind, str, str, float]],
) -> list[Mux]:
    """The muxes one PROCESS records (``attrs["mux_terms"]``, #819), resolved
    through its DRIVES / READS edges like :func:`gates_of`: the LHS, the select
    and both operands must each resolve to exactly one net. Shared by the NetworkX
    and SQL paths."""
    raw = attrs.get("mux_terms")
    if not raw:
        return []
    drives: dict[str, list[tuple[str, float]]] = defaultdict(list)
    reads: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for kind, dst, name, conf in refs:
        if kind is EdgeKind.DRIVES:
            drives[name].append((dst, conf))
        elif kind is EdgeKind.READS:
            reads[name].append((dst, conf))
    out: list[Mux] = []
    for lhs, sel, value, picked, other in raw:
        found = [drives.get(str(lhs), []), *(reads.get(str(n), []) for n in (sel, picked, other))]
        if any(len(nets) != 1 for nets in found):
            continue
        (lhs_id, c0), (sel_id, c1), (picked_id, c2), (other_id, c3) = (n[0] for n in found)
        if len({lhs_id, sel_id, picked_id, other_id}) == 4:
            out.append(
                (proc_id, lhs_id, sel_id, str(value), picked_id, other_id, min(c0, c1, c2, c3))
            )
    return out


@read_once
def assign_muxes(g: nx.MultiDiGraph) -> list[Mux]:
    """Every mux in *g* (#819); SQL twin ``storage.summaries._assign_muxes``."""
    out: list[Mux] = []
    for proc, data in g.nodes(data=True):
        if data["kind"] is not NodeKind.PROCESS or not data["attrs"].get("mux_terms"):
            continue
        refs = [
            (d["kind"], v, g.nodes[v]["name"], d["confidence"])
            for _, v, d in g.out_edges(proc, data=True)
            if d["kind"] in (EdgeKind.DRIVES, EdgeKind.READS)
        ]
        out.extend(muxes_of(proc, data["attrs"], refs))
    return sorted(out)


def tied_muxes(view: AliasView, muxes: Iterable[Mux], tied: Mapping[str, str]) -> tuple[Gate, ...]:
    """The muxes of *muxes* whose select is tied, as the one-term gates they are
    (#819): ``scan_mode ? scan_clk : clk_n`` with ``scan_mode`` tied to 0 is
    ``clk_n``, so :func:`gate_sources` joins a clock it drives to ``clk_n``'s
    domain. *tied* maps the alias roots of *view* to their tie values
    (:attr:`~hdl_kgraph.graph.ties.TiedNets.roots`); a select counts as tied only
    when every copy of it is tied to one value, ``0`` or ``1``. A mux of a module
    analysed per instance (#180) is judged per instance path; one whose module
    is not stays a mux unless its select is tied in every instance. Shared by the
    NetworkX and SQL paths."""
    if view.contexts is not None:
        muxes = view.contexts.mux_instances(muxes)
    out: list[Gate] = []
    for proc, lhs, sel, value, picked, other, conf in muxes:
        values = {tied.get(root) for root in view.roots_of(sel)}
        if len(values) != 1 or (held := next(iter(values))) not in ("0", "1"):
            continue
        out.append((proc, lhs, (picked if held == value else other,), conf))
    return tuple(sorted(out))


#: One ``[cdc] clock_cells`` entry (#819): ``(cell, clock_in, clock_out)``, the
#: instances of a cell whose name matches the glob *cell* pass the clock on their
#: pin *clock_in* to their pin *clock_out*.
ClockCell = tuple[str, str, str]

#: ``(instance_id, cell, pin, net_id, confidence)``: one pin of an instance bound
#: to a net of its own module by name (:func:`cell_pins`); *net_id* is ``""`` when
#: the actual is not the bare name of exactly one net. A *pin* ``""`` stands for
#: the instance itself, so one with no pin bound by name is still counted.
CellPin = tuple[str, str, str, str, float]


def cell_matches(cell: str, pattern: str) -> bool:
    """Whether the cell (module) name *cell* matches the ``[cdc] clock_cells``
    glob *pattern* (#819): by its whole name, or its last dotted part (``work.icg``)."""
    return fnmatch.fnmatchcase(cell, pattern) or fnmatch.fnmatchcase(
        cell.rsplit(".", 1)[-1], pattern
    )


def cell_gates(
    cells: Sequence[ClockCell], pins: Iterable[CellPin]
) -> tuple[tuple[Gate, ...], list[tuple[int, int]]]:
    """The declared clock cells (#819, ``[cdc] clock_cells``) as the one-term
    gates they are, and the entries that pass no clock.

    An instance of a cell that an entry matches (:func:`cell_matches`) whose
    *clock_in* and *clock_out* pins are each bound to one net (*pins*,
    :func:`cell_pins`) is a gate of the *clock_out* net from the *clock_in* net,
    keyed by the instance, so :func:`join_gated` joins a clock it drives to the
    input clock's domain, as for an ICG with a body (#216). Its enables are not
    read: the declaration says the cell passes the clock. An instance with a pin
    unbound, bound by position or to an expression stays its own domain.

    The misses are ``(entry index, matched instances)`` for each entry that makes
    no gate, so :func:`unmatched_names` can say so. Shared by the NetworkX and
    SQL paths."""
    by_inst: dict[str, tuple[str, dict[str, list[tuple[str, float]]]]] = {}
    for inst, cell, pin, net, conf in pins:
        by_inst.setdefault(inst, (cell, defaultdict(list)))[1][pin].append((net, conf))
    gates: set[Gate] = set()
    misses: list[tuple[int, int]] = []
    for i, (pattern, clock_in, clock_out) in enumerate(cells):
        made = matched = 0
        for inst, (cell, bound) in sorted(by_inst.items()):
            if not cell_matches(cell, pattern):
                continue
            matched += 1
            ins, outs = bound.get(clock_in, []), bound.get(clock_out, [])
            if len(ins) != 1 or len(outs) != 1:
                continue
            (src, in_conf), (dst, out_conf) = ins[0], outs[0]
            if src and dst and src != dst:
                gates.add((inst, dst, (src,), min(in_conf, out_conf)))
                made += 1
        if not made:
            misses.append((i, matched))
    return tuple(sorted(gates)), misses


def cell_pins(g: nx.MultiDiGraph, cells: Sequence[ClockCell]) -> list[CellPin]:
    """The pins of the instances a ``[cdc] clock_cells`` entry may match (#819):
    each named binding (``.CK(clk)``; one by position only to a cell with a body),
    its actual resolved by name among the nets its module declares. SQL twin
    ``storage.summaries._cell_pins``."""
    if not cells:
        return []
    out: list[CellPin] = []

    @functools.cache
    def declared(scope: str) -> dict[str, list[str]]:
        found: dict[str, list[str]] = defaultdict(list)
        for _s, node, e in g.out_edges(scope, data=True):
            kind = g.nodes[node]["kind"]
            if e["kind"] is EdgeKind.DECLARES and kind in (NodeKind.SIGNAL, NodeKind.PORT):
                found[g.nodes[node]["name"]].append(node)
        return found

    for inst, data in g.nodes(data=True):
        if data["kind"] is not NodeKind.INSTANCE:
            continue
        cell = str(data["attrs"].get("target") or "")
        if not any(cell_matches(cell, c[0]) for c in cells):
            continue
        out.append((inst, cell, "", "", 1.0))  # the instance, with no pin
        nets: dict[str, list[str]] = defaultdict(list)
        for scope, _i, d in g.in_edges(inst, data=True):
            if d["kind"] is EdgeKind.DECLARES:
                for name, ids in declared(scope).items():
                    nets[name].extend(ids)
        for _i, port, d in g.out_edges(inst, data=True):
            if d["kind"] is not EdgeKind.CONNECTS:
                continue
            attrs, formal = d["attrs"], g.nodes[port]
            pin = attrs.get("port_name") or (
                "" if formal["attrs"].get("unresolved") else formal["name"]
            )
            found = nets.get(str(attrs.get("expr_text") or "").strip(), [])
            if pin:
                out.append(
                    (inst, cell, str(pin), found[0] if len(found) == 1 else "", d["confidence"])
                )
    return sorted(out)


def clock_copies(
    uf: _UnionFind, copies: Iterable[tuple[str, str]], clock_nets: Iterable[str]
) -> list[tuple[str, str]]:
    """Union into *uf* the copies that lie on a clock path; returns them (#198).

    A copy is followed only when one of its nets is (already, or through an
    earlier copy) aliased with a target in *clock_nets* — the CLOCKED_BY
    targets, or the RESETS targets for the reset view (#201): a chain
    ``assign a = b; assign clk = a;`` is followed to ``b``, but a data copy
    never merges two data nets, so the CDC report on data is unchanged. The
    result is the closure, independent of the order of *copies*.
    """
    hot = {uf.find(n) for n in clock_nets}
    pending = sorted(set(copies))
    taken: list[tuple[str, str]] = []
    while pending:
        rest: list[tuple[str, str]] = []
        for lhs, rhs in pending:
            if uf.find(lhs) in hot or uf.find(rhs) in hot:
                uf.union(lhs, rhs)
                hot.add(uf.find(lhs))
                taken.append((lhs, rhs))
            else:
                rest.append((lhs, rhs))
        if len(rest) == len(pending):
            break
        pending = rest
    return sorted(taken)


def followed_copies(
    pairs: list[tuple[str, str]],
    copies: list[Copy],
    clock_nets: list[str],
    hierarchy: Callable[[], Hierarchy],
) -> list[Copy]:
    """*copies* minus those of a module that is only instantiated conditionally (#198).

    A whole-net copy holds only where its module is elaborated. A passthrough
    module instantiated only inside an ``if``/``case`` generate branch (a stub
    PLL next to the real one) is absent from the other configuration, so its
    copy must not merge a PLL output with its reference
    (:class:`_ConditionalUnits`). Port bindings are unaffected. *hierarchy* is
    only called when some copy lies on a clock path, and only those copies'
    modules (and the modules above them) are looked up.
    """
    nets = [(lhs, rhs) for _p, lhs, rhs, _c in copies]
    on_clock = set(clock_copies(alias_uf(pairs), nets, clock_nets))
    candidates = [c for c in copies if (c[1], c[2]) in on_clock]
    if not candidates:
        return copies
    units = _ConditionalUnits(hierarchy())
    dropped = {c for c in candidates if units.of_node(c[0])}
    return [c for c in copies if c not in dropped]


def alias_uf(pairs: Iterable[tuple[str, str]]) -> _UnionFind:
    """Union-find over alias pairs; shared verbatim with the SQL path."""
    uf = _UnionFind()
    for formal, actual in pairs:
        uf.union(formal, actual)
    return uf


def net_aliases(g: nx.MultiDiGraph) -> _UnionFind:
    """Union-find merging formal ports with single-identifier actuals."""
    return alias_uf(alias_pairs(g))


def alias_collapses(
    pairs: Iterable[tuple[str, str]],
    uf: _UnionFind,
    domain_roots: Container[str],
    copies: Iterable[tuple[str, str]] = (),
) -> dict[str, list[AliasCollapse]]:
    """Alias-roots merged *only* through a shared formal port (#176).

    A formal port has one node per module, shared by every instantiation, so
    binding it to different actuals unions those actuals transitively with each
    other. That merge is *corroborated* when the actuals are also joined by
    single-actual alias edges — a formal bound to exactly one net aggregated
    nothing, so it is trustworthy evidence. When they are not, the only thing
    claiming those nets are one net is the shared formal, and the merge is a
    name-level artefact.

    Note a cut-vertex test does **not** work here: the motivating shape is a
    module instantiated twice with the clock actuals *swapped*, whose two clock
    formals and two actuals form a 4-cycle, so neither formal disconnects the
    actuals when removed.

    Restricted to roots in *domain_roots*: every data port of a multiply
    instantiated leaf is also a multi-actual formal, and none of those matter.

    *copies* are the whole-net assigns followed on clock paths (#198). They
    are not formal bindings (an output port assigned inside its module also
    has its outside actuals, which must not count as a second "actual"), but
    they are corroborating evidence: one assign, inside one module, joins the
    same two nets in every instance of it.
    """
    by_formal: dict[str, set[str]] = defaultdict(set)
    for formal, actual in pairs:
        by_formal[formal].add(actual)
    corroborated = _corroborated(by_formal, copies)
    out: dict[str, list[AliasCollapse]] = defaultdict(list)
    for formal, actuals in sorted(by_formal.items()):
        if len(actuals) < 2:
            continue
        root = uf.find(formal)
        if root not in domain_roots:
            continue
        if len({corroborated.find(a) for a in actuals}) < 2:
            continue  # joined by unaggregated evidence too: a real net
        out[root].append(AliasCollapse(formal_id=formal, net_ids=tuple(sorted(actuals))))
    return dict(out)


# --------------------------------------------------------------------------- #
# Per-instance contexts (#180)
# --------------------------------------------------------------------------- #
#: A copied node's id is ``CTX_MARK + path + CTX_SEP + node``. The mark is the
#: highest code point, so every copy sorts after every real id and an alias
#: component holding a real net keeps that net as its (lex-min) root.
CTX_MARK = "\U0010ffff"
CTX_SEP = "\x1e"
#: Separates the instance ids of a path inside a copied id. Greater than
#: :data:`CTX_SEP`, so a shallower path sorts before a deeper one and a copied
#: component is rooted at the copy nearest the top of its context.
PATH_SEP = "\x1f"

#: Bounds on the expansion, per root module. Past either, that root is not
#: expanded and its collapse stays reported as ``degraded`` — an honest
#: "unknown", never a guess.
MAX_CONTEXTS = 4096
MAX_CONTEXT_DEPTH = 16

InstancePath = tuple[str, ...]


#: Separates an instance id from an element of it (#349). An instance array
#: or an instance in a generate loop that an SDC object names one element of
#: (``u_arr[1]``, ``gen_blk[0].u_sync``) is expanded per element named: its
#: step in an instance path is ``inst + ELEM_SEP + key + ELEM_SEP + label``
#: (:func:`element_step`), *key* the element's indexes (``[1]``, loops
#: first, then array dimensions; ``*`` for one not named) or
#: :data:`OTHER_ELEMENTS`, *label* how it reads (``gen_blk[0].u_sync``).
#: An SDC object names an element by ``inst + ELEM_SEP + key``
#: (:func:`keyed_id`). Lower than every printable character.
ELEM_SEP = "\x1d"
#: The key of the step standing for every element no SDC object names (#349).
OTHER_ELEMENTS = "!"
#: Cap on the steps one instance is split into (#349); past it the instance
#: is not split and an object naming an element of it stays undecided.
MAX_ELEMENT_STEPS = 64
#: One index of an element key (#349): ``[1]``, ``[*]``.
_KEY_INDEX_RE = re.compile(r"\[([^\]]*)\]")


#: An element of an instance array or generate loop an SDC object names
#: (#349): ``(instance id, key, label, ranges)`` or, when nested
#: ``if``/``case``-generate conditions filter iterations (#371),
#: ``(instance id, key, label, ranges, valid)``.
ElementSelect = (
    tuple[str, str, str, tuple[tuple[int, int], ...]]
    | tuple[str, str, str, tuple[tuple[int, int], ...], tuple[tuple[int, ...], ...]]
)


def keyed_id(inst: str, key: str) -> str:
    """The id of the element *key* of the instance *inst* (#349); *inst*
    itself for an empty key (every element)."""
    return f"{inst}{ELEM_SEP}{key}" if key else inst


def element_step(inst: str, key: str, label: str) -> str:
    """The step of an instance path standing for the element *key* of the
    instance *inst*, read as *label* (#349)."""
    return f"{inst}{ELEM_SEP}{key}{ELEM_SEP}{label}"


def step_id(step: str) -> str:
    """The instance id an instance path step (or a keyed id) stands for."""
    return step.split(ELEM_SEP, 1)[0]


def step_name(
    step: str, name_of: Callable[[str], str], labels: Mapping[str, str] | None = None
) -> str:
    """How an instance path step reads: its instance's name, or the label of
    the element it stands for (``u_arr[1]``, ``gen_blk[others].u_sync``).
    With *labels* (:attr:`InstanceContexts.labels`, #393), a whole instance
    in a generate block reads with its blocks (``g1.u``, ``g[*].u``)."""
    held = labels.get(step) if labels else None
    if held is not None:
        return held
    parts = step.split(ELEM_SEP, 2)
    return parts[2] if len(parts) == 3 else name_of(step)


def generate_scope_names(generate: object, implicit: object = None) -> list[str]:
    """How the generate blocks of an INSTANCE's ``generate`` attr read in an
    instance path step (#393), outermost first: a named block by its label,
    an unnamed one by its IEEE 1800 §27.6 name (the ``implicit_blocks``
    attr; plain ``genblk`` in an IR from before #393), and a loop's block
    with ``[*]`` (the step stands for every iteration; an iteration an SDC
    object names has its own element step, ``g[0]``)."""
    scopes = [str(s) for s in generate] if isinstance(generate, list | tuple) else []
    names = [str(s) for s in implicit] if isinstance(implicit, list | tuple) else []
    out: list[str] = []
    for at, scope in enumerate(scopes):
        label = scope.removesuffix("[]") or (names[at] if at < len(names) else "") or "genblk"
        out.append(label + ("[*]" if scope.endswith("[]") else ""))
    return out


#: ``(name, qualified name, file, line, generate block names)`` of an
#: instance, for :func:`step_labels` (#393).
StepInfo = tuple[str, str, str, int, tuple[str, ...]]

#: Rounds of :func:`step_labels`' guard; each tells one more step apart.
_MAX_LABEL_ROUNDS = 8


def step_labels(paths: Iterable[InstancePath], infos: Mapping[str, StepInfo]) -> dict[str, str]:
    """How each step of *paths* reads where that differs from its
    instance's name (#393): a whole instance with its generate blocks
    (``g1.u``, ``genblk1[*].u``, from *infos*). Where two distinct paths
    would still read alike, the steps they first differ at are told apart
    as node ids are: each but the first (by line, then file) appends
    ``@<line>``, or ``@<file name>:<line>`` when it is in another file than
    the first: the two sides of an `` `ifdef `` (``u``, ``u@12``), or two
    definitions of one module (``u_core``, ``u_core@b.sv:24``); of several on
    one line, as its node id ends (``u@8``, ``u@8:94``, #420). An element
    step (#349) keeps its label unless told apart that way. Shared by both
    builders; empty when *infos* is."""
    if not infos:
        return {}
    out: dict[str, str] = {}
    for inst, (name, _qual, _file, _line, scopes) in infos.items():
        if scopes:
            out[inst] = ".".join([*scopes, name])

    def shown(step: str) -> str:
        held = out.get(step)
        if held is not None:
            return held
        parts = step.split(ELEM_SEP, 2)
        if len(parts) == 3:
            return parts[2]
        info = infos.get(step)
        return info[0] if info is not None else step

    def head(step: str) -> str:
        info = infos.get(step_id(step))
        if info is None:
            return ""
        name, qual = info[0], info[1]
        return qual[: -len(name)] if qual.endswith(name) else f"{qual}."

    unique = sorted(set(paths))
    told: set[str] = set()  # the steps given a suffix (each gets one)
    for _round in range(_MAX_LABEL_ROUNDS):
        groups: dict[tuple[str, ...], list[InstancePath]] = defaultdict(list)
        for path in unique:
            key = (head(path[0]), *(shown(step) for step in path))
            groups[key].append(path)
        clashes = [group for group in groups.values() if len(group) > 1]
        if not clashes:
            break
        for group in clashes:
            at = next(i for i in range(len(group[0])) if len({p[i] for p in group}) > 1)
            steps = sorted(
                {p[at] for p in group},
                key=lambda st: (infos.get(step_id(st), ("", "", "", 0, ()))[3], step_id(st), st),
            )
            first = infos.get(step_id(steps[0]))
            lines = set() if first is None else {first[2:4]}
            for step in steps[1:]:
                if step in told:
                    continue  # already told apart (by another clash this round)
                told.add(step)
                info = infos.get(step_id(step))
                if info is None or first is None:
                    out[step] = f"{shown(step)}@{step_id(step)}"
                    continue
                where = str(info[3])
                if info[2:4] in lines:
                    where = _id_suffix(step) or where
                lines.add(info[2:4])
                if info[2] != first[2]:
                    where = f"{info[2].rsplit('/', 1)[-1]}:{where}"
                out[step] = f"{shown(step)}@{where}"
    return {step: label for step, label in out.items() if label != shown_name(step, infos)}


def _id_suffix(step: str) -> str:
    """``8:94`` of the instance id ``t.sv::instance:top.u@8:94``, ``""`` without one."""
    return step_id(step).rsplit("::", 1)[-1].partition("@")[2]


def shown_name(step: str, infos: Mapping[str, StepInfo]) -> str:
    """How *step* reads with no label (:func:`step_name` without labels)."""
    parts = step.split(ELEM_SEP, 2)
    if len(parts) == 3:
        return parts[2]
    info = infos.get(step)
    return info[0] if info is not None else step


def _key_has(key: str, step_key: str) -> bool:
    """The element key *key* (``[1][*]``) names the step key *step_key*
    (``[1][0]``, or ``[1][*]`` itself): the same rank, every index equal or
    ``*`` in *key* (#349)."""
    if key == step_key:
        return True
    xs, ys = _KEY_INDEX_RE.findall(key), _KEY_INDEX_RE.findall(step_key)
    return len(xs) == len(ys) > 0 and all(x in (y, "*") for x, y in zip(xs, ys, strict=True))


def step_is(step: str, named: str) -> bool:
    """The instance path step *step* is the instance or keyed element *named*
    (#349): an element step is its instance, and is each keyed element whose
    key names its own (:func:`_key_has`); a whole instance step is no keyed
    element."""
    if step == named:
        return True
    inst, _sep, rest = step.partition(ELEM_SEP)
    if not rest:
        return False
    want, _sep, key = named.partition(ELEM_SEP)
    return inst == want and (not key or _key_has(key, rest.split(ELEM_SEP, 1)[0]))


def ctx_id(node_id: str, path: InstancePath) -> str:
    """The id of *node_id*'s copy in the instance context *path*."""
    return f"{CTX_MARK}{PATH_SEP.join(path)}{CTX_SEP}{node_id}"


def base_id(node_id: str) -> str:
    """The real node a (possibly copied) id stands for; the instance, for the
    process of an expression on one of its ports (#520)."""
    if EXPR_SEP in node_id:
        return node_id.split(EXPR_SEP, 1)[0]
    return whole_net(own_id(node_id))


def own_id(node_id: str) -> str:
    """*node_id* without the instance path of a copy: a node or a bit of one."""
    return node_id.split(CTX_SEP, 1)[1] if node_id.startswith(CTX_MARK) else node_id


def bit_label(node_id: str) -> str:
    """How the bit reads that a (possibly copied) id stands for (``[1]``, #661);
    ``""`` for a whole net."""
    return split_bit_id(own_id(node_id))[1]


def bit_name(name: str | None, node_id: str) -> str | None:
    """The *name* of a net for the bit of it that *node_id* stands for, if it is one."""
    return name and name + bit_label(node_id)


def net_name(node_id: str, name_of: Callable[[str], str]) -> str:
    """The name of the net or of the bit (``ck[1]``) *node_id* is or is a copy of."""
    return name_of(base_id(node_id)) + bit_label(node_id)


def ctx_path(node_id: str) -> InstancePath | None:
    """The instance path of a copied id, ``None`` for a real one."""
    if not node_id.startswith(CTX_MARK):
        return None
    return tuple(node_id[1:].split(CTX_SEP, 1)[0].split(PATH_SEP))


def _step_qual(
    step: str,
    qual_of: Callable[[str], str],
    name_of: Callable[[str], str],
    labels: Mapping[str, str] | None = None,
) -> str:
    """The qualified name of an instance path's first step: an element step
    (#349), or an instance with a label in *labels* (#393), reads its label
    in place of the instance's name."""
    inst = step_id(step)
    qual = qual_of(inst)
    if inst == step and not (labels and step in labels):
        return qual
    name = name_of(inst)
    head = qual[: -len(name)] if qual.endswith(name) else f"{qual}."
    return head + step_name(step, name_of, labels)


def context_label(
    path: InstancePath,
    qual_of: Callable[[str], str],
    name_of: Callable[[str], str],
    labels: Mapping[str, str] | None = None,
) -> str:
    """``async_axi_fifo.u_fwd.u_sync``: the first instance qualified, the rest
    by name. With *labels* (:attr:`InstanceContexts.labels`, #393) each step
    in a generate block reads with its blocks: ``top.g1.u``."""
    return ".".join(
        [
            _step_qual(path[0], qual_of, name_of, labels),
            *(step_name(i, name_of, labels) for i in path[1:]),
        ]
    )


def path_labels(view: AliasView) -> Mapping[str, str]:
    """The step labels (#393) of *view*'s instance contexts, empty when none."""
    return view.contexts.labels if view.contexts is not None else {}


def display_name(
    node_id: str, name_of: Callable[[str], str], labels: Mapping[str, str] | None = None
) -> str:
    """A node's name, prefixed by its instance path for a copy (``u_fwd.wr_clk_i``),
    with *labels* (:func:`path_labels`) as :func:`context_label` has it: ``g1.u.ck``."""
    path = ctx_path(node_id)
    if path is None:
        return net_name(node_id, name_of)
    return ".".join([*(step_name(i, name_of, labels) for i in path), net_name(node_id, name_of)])


def qualified_label(
    node_id: str,
    qual_of: Callable[[str], str],
    name_of: Callable[[str], str],
    labels: Mapping[str, str] | None = None,
) -> str:
    """A node's qualified name; a copy reads ``async_axi_fifo.u_fwd.wr_clk_i``, with
    *labels* as :func:`context_label` has it."""
    path = ctx_path(node_id)
    if path is None:
        return qual_of(base_id(node_id)) + bit_label(node_id)
    return f"{context_label(path, qual_of, name_of, labels)}.{net_name(node_id, name_of)}"


#: The instance chains (:func:`register_via`) the SDC objects that name one net
#: are bound through, by ``(query, pattern)``, each with whether a glob names
#: only the net (the edge's ``leaf_glob``, #477).
BoundChains = dict[tuple[str, str], list[tuple[tuple[str, ...], bool]]]

#: The ``(net id, instance chain, leaf_glob)`` of every net each SDC object is
#: bound to, by ``(query, pattern)`` (#521); the chain is empty for one read by
#: name.
ObjectNets = dict[tuple[str, str], list[tuple[str, tuple[str, ...], bool]]]


class Hierarchy(Protocol):
    """The structural lookups :func:`instance_contexts` needs, batched.

    Each maps a node id to a sorted, de-duplicated id list. Implemented over
    NetworkX (:class:`GraphHierarchy`) and over SQLite
    (``storage.summaries._SqlHierarchy``); only called when a collapse exists.
    """

    def declarers(self, ids: Iterable[str]) -> dict[str, list[str]]: ...  # DECLARES in
    def children(self, ids: Iterable[str]) -> dict[str, list[str]]: ...  # DECLARES out
    def implementers(self, ids: Iterable[str]) -> dict[str, list[str]]: ...  # IMPLEMENTS in
    def instances_of(self, ids: Iterable[str]) -> dict[str, list[str]]: ...  # INSTANTIATES in
    def targets(self, ids: Iterable[str]) -> dict[str, list[str]]: ...  # INSTANTIATES out
    def implemented(self, ids: Iterable[str]) -> dict[str, list[str]]: ...  # IMPLEMENTS out
    def kinds(self, ids: Iterable[str]) -> dict[str, str]: ...  # node kind value
    #: the ids whose ``attrs`` carry ``cond_generate`` or ``conditional`` (#198)
    def conditional(self, ids: Iterable[str]) -> set[str]: ...
    #: the INSTANCE ids declared in a generate block of their unit (a
    #: non-empty ``generate`` attr, #401)
    def scoped(self, ids: Iterable[str]) -> set[str]: ...
    #: the INSTANCE ids of instance arrays (a non-empty ``array`` attr,
    #: #427), whose elements a path step names with an index only
    #: and how many dimensions each has
    def arrayed(self, ids: Iterable[str]) -> dict[str, int]: ...
    #: the ids of nodes extracted from VHDL, whose names an SDC path step
    #: matches in any case (:func:`sdc_step_matches`, #423)
    def vhdl(self, ids: Iterable[str]) -> set[str]: ...
    #: ``(name, qualified name, file, line, generate block names)`` of the
    #: INSTANCE ids (:func:`generate_scope_names`, #393)
    def step_infos(self, ids: Iterable[str]) -> dict[str, StepInfo]: ...
    #: the instance chains the SDC objects that name the net are bound through
    #: (#477, :data:`BoundChains`)
    def bound_chains(self, target: str) -> BoundChains: ...
    #: every net each SDC object is bound to (#521, :data:`ObjectNets`)
    def object_nets(self) -> ObjectNets: ...

    def every_level(self) -> frozenset[tuple[str, str]]: ...

    def clocks_of(self, net: str) -> list[tuple[str, str]]: ...

    def shared_nets(self) -> set[str]: ...  # declared by a package or by $unit (#573)


#: The nodes whose nets are one for all instances of the units that use them.
SHARED_SCOPES = (NodeKind.PACKAGE, NodeKind.VHDL_PACKAGE, NodeKind.FILE)


class GraphHierarchy:
    """:class:`Hierarchy` over a materialised graph."""

    def __init__(self, g: nx.MultiDiGraph, present: Container[str] = ()) -> None:
        self._g = g
        #: Instances in `` `ifdef `` branches that the compile analysed has (#689).
        self._present = present

    def _collect(self, ids: Iterable[str], kind: EdgeKind, outgoing: bool) -> dict[str, list[str]]:
        if (lookups := kept(self._g)) is not None:
            others = lookups.others(kind, outgoing)
            return {node: list(others[node]) for node in ids if node in others}
        out: dict[str, set[str]] = defaultdict(set)
        for node in ids:
            if node not in self._g:
                continue
            if outgoing:
                for _, other, d in self._g.out_edges(node, data=True):
                    if d["kind"] is kind:
                        out[node].add(other)
            else:
                for other, _, d in self._g.in_edges(node, data=True):
                    if d["kind"] is kind:
                        out[node].add(other)
        return {k: sorted(v) for k, v in out.items()}

    def declarers(self, ids: Iterable[str]) -> dict[str, list[str]]:
        return self._collect(ids, EdgeKind.DECLARES, outgoing=False)

    def children(self, ids: Iterable[str]) -> dict[str, list[str]]:
        return self._collect(ids, EdgeKind.DECLARES, outgoing=True)

    def implementers(self, ids: Iterable[str]) -> dict[str, list[str]]:
        return self._collect(ids, EdgeKind.IMPLEMENTS, outgoing=False)

    def instances_of(self, ids: Iterable[str]) -> dict[str, list[str]]:
        return self._collect(ids, EdgeKind.INSTANTIATES, outgoing=False)

    def targets(self, ids: Iterable[str]) -> dict[str, list[str]]:
        return self._collect(ids, EdgeKind.INSTANTIATES, outgoing=True)

    def implemented(self, ids: Iterable[str]) -> dict[str, list[str]]:
        return self._collect(ids, EdgeKind.IMPLEMENTS, outgoing=True)

    def shared_nets(self) -> set[str]:
        scopes = [n for n, data in self._g.nodes(data=True) if data["kind"] in SHARED_SCOPES]
        return {
            net
            for nets in self.children(scopes).values()
            for net in nets
            if self._g.nodes[net]["kind"] is NodeKind.SIGNAL
        }

    def kinds(self, ids: Iterable[str]) -> dict[str, str]:
        return {n: self._g.nodes[n]["kind"].value for n in ids if n in self._g}

    def conditional(self, ids: Iterable[str]) -> set[str]:
        return {
            n
            for n in ids
            if n in self._g
            and (
                self._g.nodes[n]["attrs"].get("cond_generate")
                or (n not in self._present and self._g.nodes[n]["attrs"].get("conditional"))
            )
        }

    def scoped(self, ids: Iterable[str]) -> set[str]:
        return {n for n in ids if n in self._g and self._g.nodes[n]["attrs"].get("generate")}

    def arrayed(self, ids: Iterable[str]) -> dict[str, int]:
        dims = {n: self._g.nodes[n]["attrs"].get("array") for n in ids if n in self._g}
        return {n: array_dims(text) for n, text in dims.items() if text}

    def vhdl(self, ids: Iterable[str]) -> set[str]:
        return {
            n for n in ids if n in self._g and self._g.nodes[n].get("language") is Language.VHDL
        }

    def step_infos(self, ids: Iterable[str]) -> dict[str, StepInfo]:
        out: dict[str, StepInfo] = {}
        for n in ids:
            if n not in self._g:
                continue
            data = self._g.nodes[n]
            attrs = data["attrs"]
            name = str(data.get("name") or n)
            out[n] = (
                name,
                str(data.get("qualified_name") or name),
                str(data.get("file") or ""),
                int(data["line_span"][0]),
                tuple(generate_scope_names(attrs.get("generate"), attrs.get("implicit_blocks"))),
            )
        return out

    def bound_chains(self, target: str) -> BoundChains:
        if target not in self._g:
            return {}
        return bound_chains(
            attrs
            for src, dst, key, data in self._g.in_edges(target, keys=True, data=True)
            if data["kind"] is EdgeKind.CONSTRAINS
            for attrs in _read_attrs(self._g, (src, dst, key), data["attrs"])
        )

    def object_nets(self) -> ObjectNets:
        return object_nets(
            (net, attrs)
            for src, node in self._g.nodes(data=True)
            if node["kind"] in (NodeKind.CLOCK, NodeKind.TIMING_CONSTRAINT)
            for _src, net, attrs in _sdc_edges(self._g, src)
            if self._g.nodes[net]["kind"] in (NodeKind.PORT, NodeKind.SIGNAL)
        )

    def every_level(self) -> frozenset[tuple[str, str]]:
        """The ``(query, pattern)`` of the SDC objects read with
        ``-hierarchical`` (#582)."""
        return frozenset(
            (str(d["attrs"].get("query") or ""), str(d["attrs"].get("pattern") or ""))
            for src, node in self._g.nodes(data=True)
            if node["kind"] in (NodeKind.CLOCK, NodeKind.TIMING_CONSTRAINT)
            for _src, _dst, d in self._g.out_edges(src, data=True)
            if d["kind"] is EdgeKind.CONSTRAINS and d["attrs"].get("hierarchical")
        )

    def clocks_of(self, net: str) -> list[tuple[str, str]]:
        """The processes driving *net*, each with the nets that clock it (#533)."""
        drivers = {
            u for u, _v, d in self._g.in_edges(net, data=True) if d["kind"] is EdgeKind.DRIVES
        }
        return sorted(
            {
                (proc, clock)
                for proc in drivers
                for _u, clock, d in self._g.out_edges(proc, data=True)
                if d["kind"] is EdgeKind.CLOCKED_BY
            }
        )


@dataclass
class InstanceContexts:
    """The bounded per-instance expansion of the modules behind a collapse (#180).

    ``roots`` are the modules owning a collapse-site formal; the expanded set is
    them plus every module instantiated (transitively) inside them. Each
    expanded module gets one context per instance path reaching it, and every
    node it declares is copied per context (:func:`ctx_id`).
    """

    #: node id -> the expanded module that declares it (transitively).
    owner: dict[str, str]
    #: expanded module -> its sorted instance paths.
    paths: dict[str, list[InstancePath]]
    #: modules owning a collapse site, sorted.
    roots: list[str]
    #: expanded modules also instantiated *outside* every expanded module (and
    #: not roots), and those below them that are no roots (#662): their real nodes
    #: stay in use alongside the copies.
    real: set[str]
    #: min CONNECTS-binding confidence along each path.
    path_conf: dict[InstancePath, float]
    #: instance -> the element steps it is split into (#349,
    #: :func:`element_splits`), for the instances some path passes.
    elements: dict[str, list[str]] = field(default_factory=dict)
    #: path step -> how it reads where that is not its instance's name
    #: (:func:`step_labels`, #393), for the steps of the paths.
    labels: dict[str, str] = field(default_factory=dict)
    #: the instances of the paths declared in a VHDL unit, whose names an
    #: SDC path step matches in any case (:func:`sdc_step_matches`, #423).
    vhdl: frozenset[str] = frozenset()

    def steps(self, inst: str) -> list[str]:
        """The steps the instance *inst* takes in an instance path: itself,
        or one per element where it is split (#349); those of one element for
        a :func:`keyed_id` (#661)."""
        steps = self.elements.get(step_id(inst), [step_id(inst)])
        return [step for step in steps if step_is(step, inst)] or steps

    def has_element(self, keyed: str) -> bool:
        """Whether the keyed element *keyed* (:func:`keyed_id`) has its own
        step, so its copies are told from the other elements' (#349)."""
        inst = step_id(keyed)
        return any(step_is(step, keyed) for step in self.elements.get(inst, ()) if step != inst)

    def module_of(self, node_id: str) -> str | None:
        """The expanded module that declares *node_id*, or the net it is a bit of."""
        return self.owner.get(whole_net(node_id))

    def _local(self, node_id: str, module: str, path: InstancePath) -> str:
        return ctx_id(node_id, path) if self.module_of(node_id) == module else node_id

    def expand(self, src: str, dst: str) -> list[tuple[str, str, InstancePath | None]]:
        """An edge of a declared-in-module *src*, once per context (+ the real one)."""
        module = self.module_of(src)
        if module is None:
            return [(src, dst, None)]
        out: list[tuple[str, str, InstancePath | None]] = []
        if module in self.real:
            out.append((src, dst, None))
        within = self.module_of(dst) == module
        for path in self.paths.get(module, ()):
            copy = ctx_id("", path)
            out.append((copy + src, copy + dst if within else dst, path))
        return out

    def localize(self, src_copy: str, dst: str) -> str:
        """*dst* as seen from the context *src_copy* lives in."""
        path = ctx_path(src_copy)
        if path is None:
            return dst
        module = self.owner.get(base_id(src_copy))
        return dst if module is None else self._local(dst, module, path)

    def copies(self, node_id: str) -> list[str]:
        """Every id standing for *node_id* in the expanded analysis."""
        module = self.module_of(node_id)
        if module is None:
            return [node_id]
        real = [node_id] if module in self.real else []
        return real + [ctx_id(node_id, p) for p in self.paths.get(module, ())]

    def pairs(self, bindings: Iterable[Binding]) -> list[tuple[str, str]]:
        """The alias pairs with every expanded binding re-keyed by instance path."""
        return [(formal, actual) for _inst, formal, actual, _conf in self.bindings(bindings)]

    def bindings(self, bindings: Iterable[Binding]) -> list[Binding]:
        """*bindings* re-keyed as in :meth:`pairs`, each with its instance."""
        out: list[Binding] = []
        for inst, formal, actual, conf in bindings:
            if not inst:
                out.extend(
                    (inst, net, self.localize(net, actual), conf) for net in self.copies(formal)
                )
                continue
            steps = self.steps(inst)
            inst = step_id(inst)
            parent = self.owner.get(inst)
            child = self.module_of(formal)
            parent_paths: list[InstancePath | None] = []
            if parent is None or parent in self.real:
                parent_paths.append(None)
            if parent is not None:
                parent_paths.extend(self.paths.get(parent, ()))
            for pp in parent_paths:
                a = actual if pp is None or parent is None else self._local(actual, parent, pp)
                if child is None:
                    out.append((inst, formal, a, conf))
                elif pp is not None:
                    out.extend((inst, ctx_id(formal, (*pp, step)), a, conf) for step in steps)
                elif starts := [s for s in steps if (s,) in self.paths.get(child, ())]:
                    out.extend((inst, ctx_id(formal, (step,)), a, conf) for step in starts)
                else:
                    # an outside instance of a non-root: the real node
                    out.append((inst, formal, a, conf))
        return out

    def copy_pairs(self, copies: Iterable[Copy]) -> list[tuple[str, str]]:
        """Whole-net assigns (#198) localised per instance path.

        Unlike a port binding, an assign joins two nets of the *same* module, so
        each context of that module gets its own pair (and the real nodes keep
        theirs when the module is also instantiated outside the expansion).
        """
        out: list[tuple[str, str]] = []
        for proc, lhs, rhs, _conf in copies:
            module = self.owner.get(proc)
            if module is None or module in self.real:
                out.append((lhs, rhs))
            if module is not None:
                out.extend(
                    (self._local(lhs, module, p), self._local(rhs, module, p))
                    for p in self.paths.get(module, ())
                )
        return out

    def gate_instances(self, gates: Iterable[Gate]) -> list[Gate]:
        """Gates (#216) localised per instance path, like :meth:`copy_pairs`:
        each context of the gate's module gets its own copy of the gate."""
        out: list[Gate] = []
        for proc, lhs, terms, conf in gates:
            module = self.owner.get(proc)
            if module is None or module in self.real:
                out.append((proc, lhs, terms, conf))
            if module is not None:
                out.extend(
                    (
                        ctx_id(proc, p),
                        self._local(lhs, module, p),
                        tuple(self._local(t, module, p) for t in terms),
                        conf,
                    )
                    for p in self.paths.get(module, ())
                )
        return out

    def mux_instances(self, muxes: Iterable[Mux]) -> list[Mux]:
        """Muxes (#819) localised per instance path, like :meth:`gate_instances`, so
        a select tied in one instance picks that instance's clock only."""
        out: list[Mux] = []
        for proc, lhs, sel, value, picked, other, conf in muxes:
            module = self.owner.get(proc)
            if module is None or module in self.real:
                out.append((proc, lhs, sel, value, picked, other, conf))
            if module is not None:
                for p in self.paths.get(module, ()):
                    lhs_p, sel_p, picked_p, other_p = (
                        self._local(n, module, p) for n in (lhs, sel, picked, other)
                    )
                    out.append((ctx_id(proc, p), lhs_p, sel_p, value, picked_p, other_p, conf))
        return out

    def instance_ids(self) -> set[str]:
        return {step_id(inst) for paths in self.paths.values() for p in paths for inst in p}


def expression_collapses(
    expressions: Iterable[PortExpression],
    selects: Iterable[SelectBinding],
    pairs: Iterable[tuple[str, str]],
    uf: _UnionFind,
    roots: Container[str],
) -> list[str]:
    """The formal ports of *roots* (the reset nets) that instances connect to
    different things, one of them an expression (#520) or a part of a net
    (#622): as for two nets on one formal (:func:`alias_collapses`), what one
    instance is connected to does not reset the other, so their modules are
    resolved per instance."""
    fed: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for e in expressions:
        if not e.outward and uf.find(e.formal) in roots:
            fed[e.formal].add((e.inst, e.expr))
    for inst, formal, actual, _conf, outward in selects:
        if not outward and uf.find(formal) in roots:
            fed[formal].add((inst, actual))
    for formal, actual in pairs:
        if formal in fed:
            fed[formal].add(("", actual))
    return sorted(formal for formal, sources in fed.items() if len(sources) > 1)


def instance_contexts(
    collapses: dict[str, list[AliasCollapse]],
    bindings: list[Binding],
    hierarchy: Hierarchy,
    extra: Iterable[str] = (),
    split: Mapping[str, list[str]] | None = None,
) -> InstanceContexts | None:
    """Expand the modules owning a collapse-site formal per instance path (#180),
    and the *extra* modules an SDC object names one instance of (#279).
    An instance in *split* (#349, :func:`element_splits`) takes one step
    per element named in the paths through it.

    Bounded to those modules and the sub-hierarchy inside them. A root whose
    expansion exceeds :data:`MAX_CONTEXTS` contexts or
    :data:`MAX_CONTEXT_DEPTH` levels (e.g. a recursive instantiation) is left
    out and its collapse stays reported; the other roots are still resolved.
    Returns ``None`` when no root can be expanded.
    """
    formals = sorted({whole_net(site.formal_id) for sites in collapses.values() for site in sites})
    declarers = hierarchy.declarers(formals)
    roots = sorted({m for f in formals for m in declarers.get(f, [])} | set(extra))
    while roots:
        result = _expand_roots(roots, bindings, hierarchy, split or {})
        if not isinstance(result, str):
            return result
        roots = [r for r in roots if r != result]
    return None


def _expand_roots(
    roots: list[str],
    bindings: list[Binding],
    hierarchy: Hierarchy,
    split: Mapping[str, list[str]] | None = None,
) -> InstanceContexts | str | None:
    """One expansion attempt: the contexts, or the root that blew the budget."""
    # Downward closure: every module instantiated inside an expanded one, and
    # the owner of every node those modules declare.
    owner: dict[str, str] = {}
    local_insts: dict[str, list[str]] = defaultdict(list)
    targets: dict[str, list[str]] = {}
    expanded: list[str] = []
    seen: set[str] = set()
    frontier = set(roots)
    while frontier:
        batch = sorted(frontier - seen)
        frontier = set()
        if not batch:
            break
        seen.update(batch)
        expanded.extend(batch)
        level: dict[str, str] = {m: m for m in batch}
        for module, archs in hierarchy.implementers(batch).items():
            for arch in archs:
                level.setdefault(arch, module)
        visited = set(level)
        owned: list[str] = []
        while level:
            kids = hierarchy.children(sorted(level))
            nxt: dict[str, str] = {}
            for scope, module in sorted(level.items()):
                for kid in kids.get(scope, []):
                    if kid in visited:
                        continue
                    visited.add(kid)
                    owner.setdefault(kid, module)
                    owned.append(kid)
                    nxt[kid] = module
            level = nxt
        for inst, tgts in hierarchy.targets(owned).items():
            local_insts[owner[inst]].append(inst)
            targets[inst] = tgts
            frontier.update(tgts)

    instances = hierarchy.instances_of(expanded)
    root_set = set(roots)
    real = {
        m
        for m in expanded
        if m not in root_set and any(i not in owner for i in instances.get(m, []))
    }
    # So are the modules below them, down to the next root (#662): no other path
    # leads to those copies.
    below = sorted(real)
    while below:
        for inst in local_insts.get(below.pop(), []):
            fresh = set(targets.get(inst, [])) - real - root_set
            real |= fresh
            below.extend(fresh)

    # Instance paths: roots start at their outside instances and at those in the
    # real copy of a module, where one copy for all of them would join their clocks
    # again; each instance declared inside an expanded module extends every path of
    # that module.
    paths: dict[str, list[InstancePath]] = defaultdict(list)
    # (module, path, the root the path starts at — blamed on overflow)
    split = split or {}
    work: list[tuple[str, InstancePath, str]] = [
        (m, (step,), m)
        for m in roots
        for i in instances.get(m, [])
        if i not in owner or owner[i] in real
        for step in split.get(i, [i])
    ]
    per_origin: dict[str, int] = defaultdict(int)
    while work:
        module, path, origin = work.pop()
        per_origin[origin] += 1
        if per_origin[origin] > MAX_CONTEXTS or len(path) > MAX_CONTEXT_DEPTH:
            return origin
        paths[module].append(path)
        for inst in local_insts.get(module, []):
            for tgt in targets.get(inst, []):
                work.extend((tgt, (*path, step), origin) for step in split.get(inst, [inst]))
    if not paths:
        return None

    inst_conf: dict[str, float] = {}
    for inst, _formal, _actual, conf in bindings:
        inst_conf[inst] = min(inst_conf.get(inst, 1.0), conf)
    path_conf = {
        p: min(inst_conf.get(step_id(i), 1.0) for i in p)
        for module_paths in paths.values()
        for p in module_paths
    }
    used = {step for module_paths in paths.values() for p in module_paths for step in p}
    every = [p for module_paths in paths.values() for p in module_paths]
    step_ids = sorted({step_id(s) for s in used})
    labels = step_labels(every, hierarchy.step_infos(step_ids))
    return InstanceContexts(
        owner=owner,
        paths={m: sorted(p) for m, p in paths.items()},
        roots=roots,
        real=real,
        path_conf=path_conf,
        elements={i: steps for i, steps in sorted(split.items()) if used.intersection(steps)},
        labels=labels,
        vhdl=frozenset(hierarchy.vhdl(step_ids)),
    )


@dataclass(frozen=True)
class GatedClock:
    """A clock net gated from exactly one source clock (#216).

    Ids are alias-roots as analysed *before* the gated net joined its source's
    domain (per-instance copies included, #180); ``via_id`` is the real id of
    the gating process (``assign gclk = clk & en_latch;``).
    """

    clock_id: str
    source_id: str
    via_id: str


@dataclass
class AliasView:
    """The net aliasing every clock analysis reads: union-find, the collapses
    left after per-instance expansion, and the expansion itself (if any)."""

    uf: _UnionFind
    #: alias-root -> collapse sites still unresolved (#176); empty = complete.
    collapses: dict[str, list[AliasCollapse]]
    contexts: InstanceContexts | None = None
    #: alias-root -> min confidence of the whole-net assigns (#198) merged into
    #: it; caps that domain's ``min_confidence``. Absent = no assign followed.
    copy_conf: dict[str, float] = field(default_factory=dict)
    #: The alias-roots of the analysed targets (CLOCKED_BY for clocks, RESETS
    #: for resets), every per-instance copy included: "is this net a clock /
    #: reset net" in the resolved view (``subsystems``, #201).
    target_roots: set[str] = field(default_factory=set)
    #: Gated clocks joined to their source's domain (#216), keyed by their own
    #: alias-root before the join (:func:`gate_sources`). Clock view only.
    gated: dict[str, GatedClock] = field(default_factory=dict)
    #: node -> the key of :attr:`gated` its net belonged to before the join.
    gated_members: dict[str, str] = field(default_factory=dict)
    #: Constant / genvar select bindings as directed copies (#224), in the ids
    #: the analysis uses (per-instance copies included); clock and RDC views.
    links: list[Link] = field(default_factory=list)
    #: The nets a port reads an element of over no link, as the binding touches
    #: a clock net (:func:`select_links`).
    unlinked: set[str] = field(default_factory=set)
    #: The port connections that are expressions (#520), each a combinational
    #: process of its own, in the ids the analysis uses.
    expressions: list[ExpressionLink] = field(default_factory=list)
    #: Every gate of the design as analysed (#216), per instance path where its
    #: module is expanded (#180), joined or not: :func:`clock_network` reads
    #: their terms to tell a clock term from an enable or a select (#227).
    gates: list[Gate] = field(default_factory=list)
    #: The formal ports that still merge a net some ``set_false_path`` object
    #: names with another instance's (:func:`still_merged`, #516).
    merged: frozenset[str] = frozenset()
    #: The bits of vectors that are clocks of their own (#661), if any.
    bits: ClockBits | None = None
    #: The formal ports that still merge a reset net of one instance with data
    #: of another (:func:`reset_data_formals`, #651): their module could not be
    #: analysed per instance. No net of theirs counts as a reset net.
    reset_data: frozenset[str] = frozenset()
    #: The formal ports that have several `` `ifdef `` branches at once in this
    #: analysis (:attr:`Compile.joined`, #640), per instance copy.
    choices: frozenset[str] = frozenset()
    #: Alias-root -> the formal ports on it that the instances of a module connect
    #: to different nets, or some of them to none (:class:`JoiningFormals`, #428).
    joining: JoiningFormals | None = None
    #: The hierarchical names that are looks only (#571).
    looks: Looks = NO_LOOKS
    #: The nets of a testbench with a clock pin on a net of the design (#571,
    #: :func:`join_waits`), each with the unit that connects it: as
    #: :attr:`Looks.outside`, no evidence about the net.
    waiting: Mapping[str, str] = field(default_factory=dict)
    #: Whether the compile analysed has a connection, ``(instance, port, net,
    #: expression)`` (:meth:`Compile.has`, #639).
    has: Callable[[str, str, str, str], bool] = lambda *_connection: True

    def sources(self, flow: NetFlow) -> Sources:
        """The nets at the start of each net, to compare it with another analysis."""
        return Sources(self.uf, flow, () if self.bits is None else self.bits.fed)

    def is_look(self, net: str) -> bool:
        """Whether a process with *net*, an id of this view, as its clock or reset only
        waits for a net of the design (#571)."""
        return base_id(net) in self.looks.peeks or net in self.waiting

    def bit_nets(self) -> set[str]:
        """The alias-roots of the nets a bit of which clocks a process of their own
        unit (#661): as a net that data is read from, each is a clock. Not one whose
        bits are clocks behind a port only, for its other bits may be data."""
        if self.bits is None:
            return set()
        nets = {net for _node, net in self.bits.clocked}
        ctx = self.contexts
        copies = (c for n in nets for c in ([n] if ctx is None else ctx.copies(n)))
        return {self.find(net) for net in copies if not self.is_look(net)}

    def clock_parts(self) -> dict[str, list[tuple[str, str]]]:
        """The alias-roots of the nets of which only bits are clocks, all known ->
        ``(net, select)`` of each (#688): the other bits are data, like those of a net
        whose bits are clocks behind a port only."""
        if self.bits is None:
            return {}
        ctx, parts = self.contexts, self.bits.parts
        out: dict[str, list[tuple[str, str]]] = defaultdict(list)
        whole: set[str] = set()
        for net in sorted({net for _node, net in self.bits.clocked}):
            for held in [net] if ctx is None else ctx.copies(net):
                if net in parts:
                    out[self.find(held)] += [(held, select) for select in parts[net]]
                else:
                    whole.add(self.find(held))
        return {root: held for root, held in out.items() if root not in whole}

    def data_nets(self) -> set[str]:
        """The roots of :meth:`clock_parts` and those of the nets whose bits are clocks
        behind a port only: their other bits, and a clock read in logic, are data."""
        clocks, ctx = self.bit_nets() - self.clock_parts().keys(), self.contexts
        nets = () if self.bits is None else self.bits.parts
        return {
            self.find(c) for n in nets for c in ([n] if ctx is None else ctx.copies(n))
        } - clocks

    def bits_of(self, net: str, select: str, whole: bool = False) -> list[str]:
        """The ids of the bits *select* (``[1]``, ``""`` for all) of *net*, a real id
        or a per-instance copy (#661): *net* itself where its bits are one clock.
        With *whole*, all of them are the net itself, too, and so are the bits that are
        data beside a clock (#688)."""
        if self.bits is None or base_id(net) not in self.bits.nets:
            return [net]
        found = self.bits.of(base_id(net), select)
        data = base_id(net) in self.bits.parts and select not in self.bits.nets[base_id(net)]
        if whole and (not select or data):
            found = [*found, base_id(net)]
        path = ctx_path(net)
        return found if path is None else [ctx_id(bit, path) for bit in found]

    def process_copies(self, proc: str) -> list[str]:
        """Every id standing for the process *proc*: per clock of its loop's
        iterations (#661) and per instance path (#180)."""
        split = [proc] if self.bits is None else self.bits.copies.get(proc, [proc])
        if self.contexts is None:
            return split
        return [copy for each in split for copy in self.contexts.copies(each)]

    def find(self, node_id: str) -> str:
        return self.uf.find(node_id)

    def placed(self, inst: str, formal: str, actual: str) -> list[tuple[str, str]]:
        """The copies of a port of *inst* and of a net it connects, one pair per
        instance context, in an order that does not depend on the net."""
        ctx = self.contexts
        return [(formal, actual)] if ctx is None else ctx.pairs([(inst, formal, actual, 1.0)])

    def join(self, connections: Iterable[tuple[str, str, str]]) -> None:
        """Set :attr:`choices` from the *connections* analysed at once."""
        self.choices = frozenset(
            formal for each in connections for formal, _actual in self.placed(*each)
        )

    def gated_of(self, node_id: str) -> GatedClock | None:
        """The gated clock *node_id* is a net of (#216), or ``None``."""
        key = self.gated_members.get(node_id, node_id)
        return self.gated.get(key)

    def gates_of(self, node_id: str) -> set[str]:
        """The gated clocks (:attr:`GatedClock.clock_id`) the copies of a real
        node are nets of."""
        copies = [node_id] if self.contexts is None else self.contexts.copies(base_id(node_id))
        return {gate.clock_id for c in copies if (gate := self.gated_of(c)) is not None}

    def expand_edges(
        self, edges: Iterable[tuple[str, str, float]], *, cap: bool = False
    ) -> Iterator[tuple[str, str, float]]:
        """*edges* (``src, dst, conf``) with each expanded src copied per context.

        With *cap* (CLOCKED_BY), a copy's confidence is capped by its path's
        bindings: the domain it lands in rests on those CONNECTS edges.
        """
        if self.bits is not None:
            bits = self.bits
            edges = [(s, d, c) for src, dst, c in edges for s, d in bits.edge(src, dst, cap)]
        if self.contexts is None:
            yield from edges
            return
        ctx = self.contexts
        for src, dst, conf in edges:
            for s, d, path in ctx.expand(src, dst):
                yield s, d, (min(conf, ctx.path_conf[path]) if cap and path else conf)

    def localize(self, src_copy: str, dst: str) -> str:
        return dst if self.contexts is None else self.contexts.localize(src_copy, dst)

    def roots_of(self, node_id: str) -> set[str]:
        """Alias-roots of every copy of a real node (SDC targets, #180).

        A copied id (a ``set_case_analysis`` on one instance, #296) is its
        own copy's root. A copy this view does not have (one view expanded
        the module from a deeper parent than the other) stands for the
        copies whose instance path ends like its own, and for every copy
        when none does."""
        return {self.uf.find(copy) for copy in self.standing(node_id)}

    def standing(self, node_id: str) -> list[str]:
        """The ids of this view that *node_id* stands for (:meth:`roots_of`)."""
        path = ctx_path(node_id)
        ctx = self.contexts
        if path is not None:
            base = base_id(node_id)
            module = ctx.owner.get(base) if ctx is not None else None
            if ctx is not None and module is not None and path in ctx.paths.get(module, ()):
                return [node_id]
            copies = ctx.copies(base) if ctx is not None else [base]
            ends = [
                c
                for c in copies
                if (cp := ctx_path(c)) is not None and cp[len(cp) - len(path) :] == path
            ]
            return ends or copies
        return [node_id] if ctx is None else ctx.copies(node_id)

    def copy_instances(self, node_id: str) -> list[tuple[str, str]]:
        """``(alias-root, instance)`` of every copy of a real node: the last
        instance of the copy's path, ``""`` for one that stands for them all."""
        copies = [node_id] if self.contexts is None else self.contexts.copies(node_id)
        paths = ((copy, ctx_path(copy)) for copy in copies)
        return [(self.uf.find(c), step_id(path[-1]) if path else "") for c, path in paths]


@dataclass(frozen=True)
class SdcPaths:
    """The SDC objects that may need a per-instance expansion (#279): ``(net
    id, query, pattern)`` of every clock, ``set_false_path`` endpoint and
    net-tying ``set_case_analysis`` (#296) object with an instance path
    (:func:`object_path`), and how to name an instance; a ``set_false_path``
    instance object (#329) is ``(instance id, INSTANCE_QUERY, pattern)``.
    Objects under a failed guard (#283) are left out. Read by
    :func:`sdc_expansion_roots`."""

    objects: tuple[tuple[str, str, str], ...]
    name_of: Callable[[str], str]
    #: ``(instance id, key, label, ranges)`` of each element of an instance
    #: array or generate loop a ``set_false_path`` object names (#349,
    #: :func:`select_elements`), or a net-tying ``set_case_analysis`` or
    #: clock object bound through an instance chain (#387,
    #: :func:`via_elements`), read by :func:`element_splits`.
    elements: tuple[ElementSelect, ...] = ()
    #: ``(target, query, chain)`` of each object pass 2 bound through an
    #: instance chain (#394, :func:`id_chain`): *chain* the instance ids it
    #: names, outermost first (a net's ``via``; an instance object's ``via``
    #: and the instance itself). Read by id, so an instance its names alone
    #: do not tell apart (``g.u`` beside an instance array ``u``) is still
    #: expanded for.
    chains: tuple[tuple[str, str, tuple[str, ...]], ...] = ()
    #: ``(net id, plain)`` of the nets the ``set_false_path`` objects other
    #: than ``get_ports`` ones name (#516): a net, a pin, a register's, a
    #: black-box pin's, or an output port of a ``-from`` / ``-through``
    #: instance object. *plain* for one with no instance path, which names
    #: every instance of the unit declaring it. Read by
    #: :func:`merging_formals`.
    merging: tuple[tuple[str, bool], ...] = ()
    #: ``(PORT id, idle)`` of the ports the ``set_false_path`` ``get_ports``
    #: objects name (#583, :func:`port_merges`), each in every instance of its
    #: unit. *idle* for one that names nothing at the top level. Read by
    #: :func:`port_merging_formals`.
    ports: tuple[tuple[str, bool], ...] = ()
    #: Those of *objects* and *chains* that are a ``set_false_path``'s (#584).
    #: An instance that one does not name keeps its crossings, under another
    #: top-level unit too. (A clock or tie on it would only be one more.) And those
    #: of any command that start at the top level and further down, too
    #: (:meth:`SdcInactive.apart`, #647).
    waiving: frozenset[tuple[str, str, str | tuple[str, ...]]] = frozenset()


#: Marks the actual of a select or expression binding (#224, #520) among the
#: whole-net ones (:func:`with_links`): never a node id.
_LINK_MARK = "\x1c"


def expression_operands(expressions: Iterable[PortExpression]) -> list[SelectBinding]:
    """The nets of *expressions* (``.d(a ^ b)``, #520), each as a directed link
    to or from its formal port, as a select binding is (#583)."""
    return [
        (e.inst, e.formal, net, conf, e.outward)
        for e in expressions
        for net, conf in (*e.nets, *e.index)
    ]


def with_links(bindings: list[Binding], links: Iterable[SelectBinding]) -> list[Binding]:
    """*bindings* and the *links* (``.d(bus[0])``, ``.d(~x)``), those of one
    port of one instance with an actual of their own: they carry another net to
    the formal than a whole-net binding of another instance does, though they
    alias neither (#583). Without such a binding the formal is no other net, and
    they are left out."""
    whole = {formal for _inst, formal, _actual, _conf in bindings}
    return [
        *bindings,
        *sorted(
            {
                (inst, formal, f"{_LINK_MARK}{inst}{_LINK_MARK}{formal}", 1.0)
                for inst, formal, _net, _conf, _outward in links
                if formal in whole
            }
        ),
    ]


class _NamedNets:
    """What a net really is in the elaborated design, in spite of the formal
    ports that merge the nets of several instances (#583). *bindings* include
    the linked ones (:func:`with_links`), *copies* are the whole-net assigns
    followed on clock paths (#198)."""

    def __init__(self, bindings: Iterable[Binding], copies: Iterable[tuple[str, str]]) -> None:
        self._actuals: dict[str, set[str]] = defaultdict(set)
        #: formal -> its ``(instance, actual)`` bindings.
        self._bound: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for inst, formal, actual, _conf in bindings:
            self._actuals[formal].add(actual)
            self._bound[formal].append((inst, actual))
        self._classes = _corroborated(self._actuals, copies)
        #: class -> the formals in it that are bound to several nets.
        self._shared: dict[str, list[str]] = defaultdict(list)
        for formal, actuals in self._actuals.items():
            if len(actuals) > 1:
                self._shared[self._classes.find(formal)].append(formal)
        self._found: dict[str, frozenset[str]] = {}

    def find(self, net: str) -> str:
        """The class of *net*: the nets joined to it in every instance."""
        return self._classes.find(net)

    def of(self, net: str) -> frozenset[str]:
        """The classes a name of *net* reaches in every instance of its unit:
        its own and, up through the instances of the units a formal in one of
        them belongs to, those of the nets bound there. Memoised."""
        start = self.find(net)
        if start not in self._found:
            seen = {start}
            todo = [start]
            while todo:
                for formal in self._shared.get(todo.pop(), ()):
                    fresh = {self.find(a) for a in self._actuals[formal]} - seen
                    seen |= fresh
                    todo.extend(sorted(fresh))
            self._found[start] = frozenset(seen)
        return self._found[start]

    def others(self, formal: str, net: str) -> bool:
        """Whether the formal port *formal* joins *net* with a net that a name
        of *net* does not reach."""
        mine = self.of(net)
        return any(self.find(actual) not in mine for actual in self._actuals.get(formal, ()))

    def merges(self, formals: Iterable[str], net: str, uses: NetUses) -> set[str]:
        """Those of *formals* that join *net* with nets a crossing may run
        through and that a name of *net* does not reach (#583). Without the
        nets it does reach, *formals* join the others in groups; one matters
        when *uses* (by class) has something driving it and something reading
        it, not all of one known domain."""
        mine = self.of(net)
        groups = _UnionFind()
        bounds: list[str] = []
        formals = [formal for formal in formals if self.find(formal) not in mine]
        joined = {f: {self.find(actual) for actual in self._actuals.get(f, ())} for f in formals}
        for formal, nets in joined.items():
            for other in nets - mine:
                groups.union(self.find(formal), other)
        # The formals the net goes down to, in a module in a module, too.
        down, grown = set(mine), True
        while grown:
            grown = False
            for formal in formals:
                if formal not in bounds and joined[formal] & down:
                    bounds.append(formal)
                    down.add(self.find(formal))
                    grown = True
        if not bounds:
            return set()
        by_group: list[dict[str, set[str]]] = []
        for use in uses:
            by_group.append(defaultdict(set))
            for cls, domains in use.items():
                if cls not in mine:
                    by_group[-1][groups.find(cls)] |= domains
        driven, read = by_group

        def crossed(group: str) -> bool:
            domains = driven.get(group, set()) | read.get(group, set())
            return group in driven and group in read and (len(domains) > 1 or "" in domains)

        return {f for f in bounds if crossed(groups.find(self.find(f)))}


def merging_formals(
    sdc: SdcPaths | None,
    bindings: list[Binding],
    uf: _UnionFind,
    hierarchy: Callable[[], Hierarchy],
    copies: Iterable[tuple[str, str]] = (),
    used: Callable[[], NetUses] = lambda: ({}, {}),
) -> dict[str, list[str]]:
    """The formal ports that merge a net a ``set_false_path`` object names
    with another instance's (#516), each with the modules declaring it.

    ``dst u (.d(x))`` and ``dst v (.d(y))`` make ``x`` and ``y`` one net
    through ``dst.d`` (:func:`alias_collapses`, #176, judged here for the
    named nets, not for the clocks), so a false path on ``x``, or from the
    register or instance driving it, reached the crossing on ``y``, too.
    Analysed per instance path (#180), the two are told apart. ``u`` and ``v``
    may be under two top-level units (#584): the clocks of two designs do not
    meet, but a waiver for one hides a crossing of the other. Not counted is
    a formal of the unit whose net a plain name names, when all it joins
    are that net (:meth:`_NamedNets.others`): it names that net in every
    instance. A port object counts only where it could waive a crossing it
    does not name (:func:`port_merging_formals`, #583), as a net of the top
    level often goes into many modules (the reset and scan ports of a SoC).
    *bindings* include the linked ones (:func:`with_links`); *used* are
    the nets something drives and reads. Shared by both builders."""
    if sdc is None or not (sdc.merging or sdc.ports):
        return {}
    named: dict[str, set[tuple[str, bool]]] = defaultdict(set)
    for net, plain in sdc.merging:
        named[uf.find(net)].add((net, plain))
    ports: dict[str, list[tuple[str, bool]]] = defaultdict(list)
    for port in sdc.ports:
        ports[uf.find(port[0])].append(port)
    copies = list(copies)
    pairs = [(formal, actual) for _inst, formal, actual, _conf in bindings]
    sites = alias_collapses(pairs, uf, {*named, *ports}, copies)
    if not sites:
        return {}
    nets = _NamedNets(bindings, copies)
    h = hierarchy()
    found = port_merging_formals(ports, sites, nets, uf, h, used)
    sites = {root: sites[root] for root in sites if root in named}
    formals = {site.formal_id for joined in sites.values() for site in joined}
    declarers = h.declarers(sorted(map(whole_net, formals | found)))
    tops = _Tops(h)
    for root, joined in sites.items():
        units = [(net, tops.unit_of_instance(net) if plain else "") for net, plain in named[root]]
        for site in joined:
            modules = declarers.get(whole_net(site.formal_id), [])
            if any(unit not in modules or nets.others(site.formal_id, net) for net, unit in units):
                found.add(site.formal_id)
    return {formal: declarers.get(whole_net(formal), []) for formal in sorted(found)}


def port_merging_formals(
    ports: Mapping[str, Iterable[tuple[str, bool]]],
    sites: Mapping[str, list[AliasCollapse]],
    nets: _NamedNets,
    uf: _UnionFind,
    hierarchy: Hierarchy,
    used: Callable[[], NetUses],
) -> set[str]:
    """The formal ports of *sites* at which the *ports* of ``get_ports``
    objects (:attr:`SdcPaths.ports`), by alias-root, are merged with another
    net, where that matters (#583): a crossing may run
    through the nets of the root that the port is not
    (:meth:`_NamedNets.merges`). Otherwise all the object waives there are
    paths of the port itself, and no module is split for it. Nor is one for a
    top-level port that names nothing."""
    wanted = {root: sorted(found) for root, found in ports.items() if root in sites}
    if not wanted:
        return set()
    units = _Tops(hierarchy)
    by_root: dict[str, NetUses] = {root: ({}, {}) for root in wanted}
    for i, use in enumerate(used()):
        for net, domains in use.items():
            root = uf.find(net)
            if root in wanted:
                by_root[root][i].setdefault(nets.find(net), set()).update(domains)
    out: set[str] = set()
    for root, found in wanted.items():
        formals = [site.formal_id for site in sites[root]]
        for port, idle in found:
            unit = units.unit_of_instance(port)
            if idle and not hierarchy.instances_of([unit]).get(unit):
                continue
            out |= nets.merges(formals, port, by_root[root])
    return out


def still_merged(
    formals: Iterable[str], bindings: Iterable[Binding], uf: _UnionFind
) -> frozenset[str]:
    """Those of *formals* (:func:`merging_formals`) that still join several
    nets by the *bindings*: their module could not be analysed per
    instance (:data:`MAX_CONTEXTS`). A false path on their net is undecided."""
    wanted = set(formals)
    if not wanted:
        return frozenset()
    pairs = [(formal, actual) for _inst, formal, actual, _conf in bindings]
    sites = alias_collapses(pairs, uf, {uf.find(formal) for formal in wanted})
    return frozenset(s.formal_id for found in sites.values() for s in found) & wanted


class JoiningFormals:
    """Alias-root -> the formal ports on it that have several actuals in the
    analysis: what is known of one actual, an input port may not hand on to the
    others (#428). A part of a net, an expression (*links*) and an instance that
    leaves the port open count as an actual of their own."""

    def __init__(
        self,
        bindings: list[Binding],
        links: Iterable[SelectBinding],
        hierarchy: Callable[[], Hierarchy],
        uf: _UnionFind,
        contexts: InstanceContexts | None,
    ) -> None:
        self._uf, self._contexts = uf, contexts
        self._every = lambda: with_links(bindings, links)
        self._hierarchy = hierarchy
        self._actuals: dict[str, dict[str, set[str]]] | None = None  # by root, formal
        self._unbound: Callable[[list[str]], list[Binding]] = lambda _formals: []

    def __call__(self, root: str) -> list[str]:
        if self._actuals is None:
            every = self._every()
            self._unbound = unbound_formals(every, self._hierarchy)
            self._actuals = defaultdict(lambda: defaultdict(set))
            self._add(every)
        here = self._actuals.get(root, {})
        if single := sorted({own_id(f) for f, nets in here.items() if len(nets) == 1}):
            self._add(self._unbound(single))
        return sorted(formal for formal, nets in here.items() if len(nets) > 1)

    def connected(self, net: str, apart: Container[str]) -> set[str]:
        """The nets that are one with *net* over other ports than *apart*."""
        near: dict[str, set[str]] = defaultdict(set)
        for formal, nets in (self._actuals or {}).get(self._uf.find(net), {}).items():
            if formal not in apart:
                whole = {actual for actual in nets if not actual.startswith(_LINK_MARK)}
                near[formal] |= whole
                for actual in whole:
                    near[actual].add(formal)
        found, todo = {net}, [net]
        while todo:
            fresh = near.get(todo.pop(), set()) - found
            found |= fresh
            todo.extend(fresh)
        return found

    def formals(self, net: str) -> list[str]:
        """The ports of instances that *net* is connected to."""
        here = (self._actuals or {}).get(self._uf.find(net), {})
        return sorted(formal for formal, nets in here.items() if net in nets)

    def _add(self, bindings: Iterable[Binding]) -> None:
        assert self._actuals is not None
        ctx = self._contexts
        for _inst, formal, actual, _conf in bindings if ctx is None else ctx.bindings(bindings):
            self._actuals[self._uf.find(formal)][formal].add(actual)


def reset_data_formals(
    bindings: Iterable[Binding],
    copies: Iterable[tuple[str, str]],
    resets: Iterable[str],
    unbound: Callable[[list[str]], Iterable[Binding]] = lambda _formals: (),
) -> tuple[list[str], list[Binding]]:
    """The formal ports that are a reset net in one instance of their module and
    data in another (#651), and the *unbound* bindings this rests on.

    ``bf u (.o(rst_n))`` and ``bf v (.o(w))`` make ``w`` one net with
    ``rst_n``, and a reset net takes a domain through one process at most, so
    a crossing in ``w`` was hidden. A net is a reset in every instance of its
    unit when one of *resets* (the RESETS targets) is on it, in the unit or in
    a module below. A formal that is no such net is a reset in the instances
    that bind it to one, or to a formal that may be one, and data in those that
    bind it to another net, to a part or an expression (*bindings* with the
    linked ones, :func:`with_links`) or to nothing: *unbound* gives a binding
    for each of the last, and is only asked about formals that may be a reset.
    *copies* are the whole-net assigns followed on clock paths (#198). Shared
    by both builders."""
    one = alias_uf(copies)
    actuals: dict[str, set[str]] = defaultdict(set)
    formals: dict[str, set[str]] = defaultdict(set)  # by the net bound there
    parts: dict[str, set[str]] = defaultdict(set)  # the formals of one net
    for _inst, formal, actual, _conf in bindings:
        actuals[formal].add(one.find(actual))
        formals[one.find(actual)].add(formal)
        parts[one.find(formal)].add(formal)

    def spread(start: Iterable[str], after: Callable[[str], Iterable[str]]) -> set[str]:
        found = set(start)
        todo = list(found)
        while todo:
            fresh = set(after(todo.pop())) - found
            found |= fresh
            todo.extend(fresh)
        return found

    def outward(net: str) -> Iterable[str]:
        return (a for formal in parts.get(net, ()) for a in actuals[formal])

    def inward(net: str) -> set[str]:
        return {one.find(formal) for formal in formals.get(net, ())}

    always = spread((one.find(net) for net in resets), outward)
    # A net with two formals (joined by a copy) carries a reset from one on.
    maybe = spread(
        always, lambda n: inward(n) | set(outward(n) if len(parts.get(n, ())) > 1 else ())
    )
    opened = [
        (inst, formal, one.find(actual), conf)
        for inst, formal, actual, conf in unbound(
            sorted(f for f in actuals if one.find(f) in maybe - always)
        )
    ]
    for _inst, formal, actual, _conf in opened:
        actuals[formal].add(actual)
        formals[actual].add(formal)
    data = {net for net in formals if net not in parts and net not in always}
    data = spread(data, lambda n: inward(n) - always)
    mixed = maybe & data
    return sorted(f for f in actuals if len(actuals[f]) > 1 and one.find(f) in mixed), opened


@dataclass
class ClockDataSites:
    """The formal ports that are a clock net in one instance of their module and in
    another carry data over a part of a net or an expression (#658), as collapse
    sites by alias-root, and the *bindings* with those connections."""

    bindings: list[Binding]
    sites: dict[str, list[AliasCollapse]] = field(default_factory=dict)

    def left(
        self,
        ctx: InstanceContexts,
        copies: Iterable[tuple[str, str]],
        clocks: Iterable[str],
        uf: _UnionFind,
        kept: Container[str],
    ) -> dict[str, list[AliasCollapse]]:
        """Those of :attr:`sites`, of the ports *kept*, that *ctx* does not tell
        apart (:data:`MAX_CONTEXTS`); *copies* and *clocks* are in its ids."""
        ours = {s.formal_id: s for sites in self.sites.values() for s in sites}
        ours = {formal: site for formal, site in ours.items() if formal in kept}
        if not ours:
            return {}
        out: dict[str, dict[str, AliasCollapse]] = defaultdict(dict)
        for formal in reset_data_formals(ctx.bindings(self.bindings), copies, clocks)[0]:
            if (site := ours.get(own_id(formal))) is not None:
                out[uf.find(formal)][site.formal_id] = site
        return {root: [sites[f] for f in sorted(sites)] for root, sites in out.items()}


def clock_data_collapses(
    bindings: list[Binding],
    links: Sequence[SelectBinding],
    copies: Iterable[tuple[str, str]],
    clocks: Iterable[str],
    uf: _UnionFind,
) -> ClockDataSites:
    """The collapse sites that :func:`alias_collapses` does not see (#658).

    ``bf u1 (.i(clk), .o(k))`` and ``bf u2 (.i(a & e), .o(v[0]))`` bind one net to
    each port of ``bf``, so no two nets are merged. But the ports are clock nets,
    onto which no link goes (:func:`select_links`), so the data of ``u2`` ended
    there. A port that is a clock in every instance is no such site, as for a
    reset (:func:`reset_data_formals`). *links* are the ports connected to a part
    of a net or an expression. Shared by both builders."""
    clocks = list(clocks)
    # A bit that is a clock is bound as a net here (#661), not as a part of one.
    bits = {(step_id(inst), formal, whole_net(net)) for inst, formal, net, _conf in bindings}
    links = [link for link in links if link[:3] not in bits]
    ends = {uf.find(formal) for _inst, formal, _net, _conf, _outward in links}
    ends &= {uf.find(net) for net in clocks}
    if not ends:
        return ClockDataSites(bindings)
    every = with_links(bindings, links)
    formals = reset_data_formals(every, copies, clocks)[0]
    nets: dict[str, set[str]] = {f: set() for f in formals if uf.find(f) in ends}
    for formal, net in (*(b[1:3] for b in bindings), *(link[1:3] for link in links)):
        if formal in nets:
            nets[formal].add(net)
    sites: dict[str, list[AliasCollapse]] = defaultdict(list)
    for formal, found in sorted(nets.items()):
        sites[uf.find(formal)].append(AliasCollapse(formal, tuple(sorted(found))))
    return ClockDataSites(every if sites else bindings, dict(sites))


def unbound_formals(
    bindings: Iterable[Binding], hierarchy: Callable[[], Hierarchy]
) -> Callable[[list[str]], list[Binding]]:
    """For :func:`reset_data_formals`: a binding to a net of its own for each
    instance of its module that leaves a formal port open. A net that stands for
    one of a package (#573) is no port."""
    bindings = list(bindings)
    names = {formal for inst, formal, _actual, _conf in bindings if not inst}

    def unbound(formals: list[str]) -> list[Binding]:
        formals = [formal for formal in formals if formal not in names]
        if not formals:
            return []
        h = hierarchy()
        modules = h.declarers(sorted(set(map(whole_net, formals))))
        users = h.instances_of(sorted({m for found in modules.values() for m in found}))
        bound = {(step_id(inst), formal) for inst, formal, _actual, _conf in bindings}
        return [
            (inst, formal, f"{_LINK_MARK}{inst}{_LINK_MARK}{formal}", 1.0)
            for formal in formals
            for module in modules.get(whole_net(formal), ())
            for inst in users.get(module, ())
            if (inst, formal) not in bound
        ]

    return unbound


def limited_formals(
    formals: list[str],
    uf: _UnionFind,
    clocked: Container[str],
    drives: Iterable[tuple[str, str, float]],
    reads: Iterable[tuple[str, str, float]],
    links: Iterable[SelectBinding],
) -> list[str]:
    """Those of *formals* (:func:`reset_data_formals`) on a net whose domains
    the rules for a reset net (:func:`_bridge_combinational`) can cut (#651):
    one that logic drives, or that a register drives and logic reads. The
    others need no analysis per instance: a reset input of the design, say,
    under a second testbench. *clocked* are the processes with a clock, *links*
    the ports connected to a part of a net or an expression."""
    roots = {uf.find(formal) for formal in formals}
    fed: set[str] = set()  # the unclocked processes that read a net
    launched: set[str] = set()
    logic_in: set[str] = set()
    logic_out: set[str] = set()
    for proc, net, _conf in reads:
        if proc not in clocked:
            fed.add(proc)
            logic_out.add(uf.find(net))
    for proc, net, _conf in drives:
        if proc in clocked:
            launched.add(uf.find(net))
        elif proc in fed:
            logic_in.add(uf.find(net))
    for _inst, formal, actual, _conf, outward in links:
        src, dst = (formal, actual) if outward else (actual, formal)
        logic_out.add(uf.find(src))
        logic_in.add(uf.find(dst))
    roots &= logic_in | (launched & logic_out)
    return [formal for formal in formals if uf.find(formal) in roots]


def still_reset_data(
    mixed: Container[str],
    ctx: InstanceContexts,
    bindings: list[Binding],
    copies: Iterable[tuple[str, str]],
    resets: Iterable[tuple[str, str]],
) -> frozenset[str]:
    """The formal ports, of those *mixed* (:func:`reset_data_formals`), that
    still are a reset net and data in one: their module could not be analysed
    per instance (:data:`MAX_CONTEXTS`), or one instance binds the port twice
    (in two `` `ifdef `` branches). *copies* are those of *ctx*."""
    actuals: dict[tuple[str, str], set[str]] = defaultdict(set)
    for inst, formal, actual, _conf in bindings:
        if formal in mixed:
            actuals[inst, formal].add(actual)
    if not any(
        len(nets) > 1 or (module := ctx.module_of(formal)) is None or module in ctx.real
        for (_inst, formal), nets in actuals.items()
    ):
        return frozenset()
    nets = (dst for src, net in resets for _s, dst, _p in ctx.expand(src, net))
    left, _opened = reset_data_formals(ctx.bindings(bindings), copies, nets)
    return frozenset(f for f in left if f.rsplit(CTX_SEP, 1)[-1] in mixed)


def sdc_expansion_roots(
    sdc: SdcPaths, hierarchy: Hierarchy, ctx: InstanceContexts | None
) -> list[str]:
    """The modules to analyse per instance path for *sdc* (#279).

    An SDC clock or false-path object naming a net of a module by an
    instance path (``get_pins u0/u_mmcm/CLKOUT0``, ``get_nets u0/clk_out0``)
    can only be applied to the copy of the net it names. A module analysed
    once for several instances in one elaboration (for a false path in any,
    :attr:`SdcPaths.waiving`, #584), some named by the path
    and some not, has no such copy (:class:`SdcObjects` applies nothing):
    expand it per instance path, reusing the #180 machinery, so each
    instance gets its own copy and its own constraint. When *target* is
    already owned by *ctx* (#180 expanded it under another parent, #367),
    any root that *ctx* does not already expand without a remaining real
    copy is still returned so both expansions run together. Shared by the
    NetworkX and SQL paths; the hierarchy is only read for objects with a
    path.
    """
    chains = _SdcChains(lambda: hierarchy, sdc.name_of)
    roots: set[str] = set()
    for target, query, pattern in sorted(set(sdc.objects)):
        path = object_path(query, pattern)
        if not path:
            continue
        found: set[str] = set()
        apart = (target, query, pattern) in sdc.waiving
        if query == INSTANCE_QUERY:
            # An instance object (#329) names the instances of the modules it
            # instantiates: those are told apart.
            for unit in hierarchy.targets([target]).get(target, []):
                found |= chains.expansion_roots(target, path, unit, apart=apart)
                if apart and chains.used_elsewhere(path, unit):
                    found.add(unit)
        else:
            found |= chains.expansion_roots(target, path, apart=apart)
        if ctx is not None and target in ctx.owner:
            found = {r for r in found if r not in ctx.paths or r in ctx.real}
        roots |= found
    # An object bound through an instance chain (#394) names the copies whose
    # chain ends with those instances (:meth:`SdcObjects.roots`), not every
    # instance of the same names: tell those apart too.
    for target, query, ids in sorted(set(sdc.chains)):
        found = set()
        apart = (target, query, ids) in sdc.waiving
        if query == INSTANCE_QUERY:
            for unit in hierarchy.targets([target]).get(target, []):
                found |= chains.expansion_roots(target, list(ids), unit, by_id=True, apart=apart)
                if apart and chains.used_elsewhere(list(ids), unit, by_id=True):
                    found.add(unit)
        else:
            found |= chains.expansion_roots(target, list(ids), by_id=True, apart=apart)
        if ctx is not None and target in ctx.owner:
            found = {r for r in found if r not in ctx.paths or r in ctx.real}
        roots |= found
    return sorted(roots)


def _every_step(
    inst: str,
    label: str,
    ranges: tuple[tuple[int, int], ...],
    valid: tuple[tuple[int, ...], ...] | None = None,
) -> list[str]:
    """One step per element of the instance *inst* (array elements and
    loop iterations) with index *ranges*, an element of which a path reads
    as *label* (#349): each reads as *label* with its own indexes. When
    *valid* is given (#371, nested ``if``/``case``-generate inside a loop),
    only those exact index tuples are emitted. Empty past
    :data:`MAX_ELEMENT_STEPS` elements, or when *label* does not hold one
    index per range."""
    parts = _KEY_INDEX_RE.split(label)  # text, index, text, index, ..., text
    if len(parts) != 2 * len(ranges) + 1:
        return []
    indices: Iterable[tuple[int, ...]]
    if valid is not None:
        if not valid or len(valid) > MAX_ELEMENT_STEPS:
            return []
        indices = valid
    else:
        size = 1
        for lo, hi in ranges:
            size *= hi - lo + 1
        if size > MAX_ELEMENT_STEPS:
            return []
        indices = product(*(range(lo, hi + 1) for lo, hi in ranges))
    out: list[str] = []
    for index in indices:
        key = "".join(f"[{i}]" for i in index)
        tails = zip(index, parts[2::2], strict=True)
        out.append(element_step(inst, key, parts[0] + "".join(f"[{i}]{t}" for i, t in tails)))
    return out


def element_splits(sdc: SdcPaths | None) -> dict[str, list[str]]:
    """The steps (:func:`element_step`) each instance whose elements the
    SDC objects of *sdc* name (:attr:`SdcPaths.elements`) takes in an
    instance path (#349, #370, #371, #387). An instance whose index ranges
    are all known (constant array dimensions and generate loop bounds,
    including parameter/generic bounds resolved in pass 2 and nested
    ``if``/``case``-generate conditions) takes one step per active element
    (``u_arr[0]``, ``gen_blk[1].u_sync``), up to :data:`MAX_ELEMENT_STEPS`.
    An instance whose bounds or conditions are unknown, conflicting, or
    exceed :data:`MAX_ELEMENT_STEPS` is not split: an object naming an
    element of it stays undecided rather than expanding a phantom copy.
    Shared by both builders."""
    if sdc is None or not sdc.elements:
        return {}
    labels: dict[str, dict[str, str]] = defaultdict(dict)
    sizes: dict[
        str, set[tuple[tuple[tuple[int, int], ...], tuple[tuple[int, ...], ...] | None]]
    ] = defaultdict(set)
    for elem in sorted(set(sdc.elements)):
        inst, key, label, ranges = elem[0], elem[1], elem[2], elem[3]
        valid = elem[4] if len(elem) == 5 else None
        labels[inst][key] = min(labels[inst].get(key, label), label)
        sizes[inst].add((ranges, valid))
    out: dict[str, list[str]] = {}
    for inst, named in sorted(labels.items()):
        keys = sorted(named)
        rset = sizes[inst]
        if len(rset) == 1:
            ((ranges, valid),) = rset
            if ranges and (steps := _every_step(inst, named[keys[0]], ranges, valid)):
                out[inst] = steps
    return out


#: The nets driven and the nets read (:func:`net_uses`), each with the domains
#: of the processes that do, ``""`` for one that is not known.
NetUses = tuple[dict[str, set[str]], dict[str, set[str]]]


def net_uses(
    drives: Iterable[tuple[str, str, float]],
    reads: Iterable[tuple[str, str, float]],
    links: Iterable[SelectBinding],
    clocked: Iterable[tuple[str, str]],
    uf: _UnionFind,
    unsure: Container[str],
) -> NetUses:
    """The nets some process drives (*drives*) and reads (*reads*, a reset
    too), one of *links* (a select, #224, or an operand of an expression, #520)
    reading one of its two nets and driving the other. The domain of a process
    is the alias-roots of its *clocked* targets (its clock; its clock and
    resets in the RDC view), not known for a
    combinational one, or when one of them is in *unsure* (a root that merges
    several clocks)."""
    targets: dict[str, set[str]] = defaultdict(set)
    for proc, net in clocked:
        targets[proc].add(uf.find(net))
    domain = {
        proc: "" if any(root in unsure for root in roots) else " ".join(sorted(roots))
        for proc, roots in targets.items()
    }
    out: NetUses = ({}, {})
    for use, edges in zip(out, (drives, reads), strict=True):
        for proc, net, _conf in edges:
            use.setdefault(net, set()).add(domain.get(proc, ""))
    for _inst, formal, actual, _conf, outward in links:
        for use, net in zip(out, (actual, formal) if outward else (formal, actual), strict=True):
            use.setdefault(net, set()).add("")
    return out


def bit_bindings(bindings: list[Binding], bits: ClockBits | None) -> list[Binding]:
    """*bindings* with the connections of *bits* (#661) for the whole nets they
    stand for."""
    if bits is None:
        return bindings
    held = [b for b in bindings if (b[0], b[1], b[2]) not in bits.replaced]
    return [*held, *((keyed_id(i, key), f, a, c) for i, key, f, a, c in bits.bindings)]


def alias_view(
    bindings: list[Binding],
    clocked: Iterable[tuple[str, str]],
    hierarchy: Callable[[], Hierarchy],
    copies: Iterable[Copy] = (),
    gates: Iterable[Gate] = (),
    drives: Callable[[], Iterable[tuple[str, str, float]]] = lambda: (),
    selects: Iterable[SelectBinding] = (),
    sdc: SdcPaths | None = None,
    expressions: Iterable[PortExpression] = (),
    clock_edges: Iterable[tuple[str, str]] | None = None,
    reads: Callable[[], Iterable[tuple[str, str, float]]] = lambda: (),
    bits: ClockBits | None = None,
    resets: Iterable[tuple[str, str]] = (),
    apart: Iterable[str] = (),
    looks: Looks = NO_LOOKS,
) -> AliasView:
    """Alias the nets, detect collapses (#176), and resolve them per instance (#180).

    *clocked* is every CLOCKED_BY ``(src, dst)`` — or every RESETS edge for
    :func:`reset_view` (#201): the dsts are the roots the collapses, the
    expansion and the copy following are judged against. *hierarchy* is only called
    when something collapsed, so a design without the pattern pays nothing.
    *copies* are the whole-net continuous assigns (#198); those on a clock path
    alias their two nets (:func:`clock_copies`), corroborate a collapse
    (:func:`alias_collapses`), and are re-keyed per instance path with the rest
    of the expansion. *gates* (#216, the clock view only) then join each
    gated clock to its source's domain (:func:`gate_sources`); *drives* (the
    PROCESS DRIVES edges, ``(proc, net, conf)``) is only called when there are
    gates, to tell an enable from an undriven input. *selects* (#224, the
    clock and RDC views) become :attr:`AliasView.links` once everything else is
    resolved — after the gates, so #216 sees exactly what it saw before —
    minus those touching a clock (:func:`select_links`). They
    never change the union-find. Shared by the NetworkX and SQL paths, which
    differ only in how they read *bindings*, *clocked*, *copies*, *gates*,
    *selects* and the hierarchy. *sdc* (the clock and RDC views)
    adds the modules an SDC object names one instance of to the expansion
    (:func:`sdc_expansion_roots`, #279). *expressions* (#520) become
    :attr:`AliasView.expressions`, minus those onto a clock, the target of one
    of *clock_edges* (*clocked* when not given); they do not alias either. With
    *clock_edges* (the RDC view), the other targets are resets, resolved per
    instance where expressions or selects feed them (:func:`expression_collapses`).
    *reads* (the PROCESS READS and RESETS edges) is only called when a
    ``get_ports`` object of *sdc* is on a net a module merges with another
    (:func:`port_merging_formals`, #583), as is *drives*. *bits* (the clock and
    RDC views, :func:`~hdl_kgraph.graph.bits.clock_bits`) make each bit of a vector
    that is a clock of its own a net, connected, copied and gated as they say (#661).
    *resets* (the clock and RDC views) are the RESETS edges of whole nets: a module
    with a port that is a reset net in one instance and data in another is analysed
    per instance, too (:func:`reset_data_formals`, #651). *looks* (the clock and RDC
    views) are the hierarchical names that are no evidence of a clock or a reset (#571).
    """
    clocked = list(clocked)
    expressions = list(expressions)
    selects = list(selects)
    clock_edges = None if clock_edges is None else list(clock_edges)
    split: SplitLooks | None = None
    every = clocked
    apart = {*apart, *looks.buses}
    if looks.peeks:
        named = bindings
        split = split_looks(bindings, copies, clocked, looks)
        bindings, copies = split.bindings, split.copies
        selects += split.links
        if waiting := waiting_formals(named, split, clocked, looks):
            h = hierarchy()
            units = sorted({u for found in h.declarers(waiting).values() for u in found})
            of_unit = h.implemented(units)
            apart = {*apart, *(u for unit in units for u in of_unit.get(unit, [unit]))}
        clocked = [e for e in clocked if e[1] not in looks.peeks]
        resets = [e for e in resets if e[1] not in looks.peeks]
        if clock_edges is not None:
            clock_edges = [e for e in clock_edges if e[1] not in looks.peeks]
    if bits is not None:
        clocked = [e for src, dst in clocked for e in bits.edge(src, dst, True)]
        if clock_edges is not None:
            clock_edges = [e for src, dst in clock_edges for e in bits.edge(src, dst, True)]
        bindings = bit_bindings(bindings, bits)
        selects += bits.data
        copies = [*(c for c in copies if (c[0], c[1], c[2]) not in bits.replaced), *bits.assigns]
        gates = [*gates, *bits.gates]
    view = _resolve_aliases(
        bindings,
        clocked,
        hierarchy,
        copies,
        sdc,
        [] if clock_edges is None else expressions,
        clock_edges,
        [] if clock_edges is None else selects,
        [*selects, *expression_operands(expressions)],
        drives,
        reads,
        bits,
        resets,
        apart,
        looks.elements,
    )
    view.looks = looks
    gate_sources(view, gates, drives)
    clock_nets = view.bit_nets()  # behind the gates: none of them is a clock pin's
    data = view.data_nets()  # nets with bits that are none (#688)
    if bits is not None:
        view.target_roots |= clock_nets
        whole = bits.net_gates
        view.gates += whole if view.contexts is None else view.contexts.gate_instances(whole)
    if selects:
        view.links = select_links(
            view,
            selects,
            clocked if clock_edges is None else clock_edges,
            view.unlinked,
            clock_nets,
            data,
        )
    if expressions:
        clock_roots = _target_roots(view, clocked if clock_edges is None else clock_edges)
        clock_roots = (clock_roots | clock_nets) - data
        view.expressions = expression_links(
            expressions, view.placed, lambda net: view.find(net) in clock_roots
        )
    if split is not None:
        join_waits(view, split, every)
    return view


def _resolve_aliases(
    bindings: list[Binding],
    clocked: Iterable[tuple[str, str]],
    hierarchy: Callable[[], Hierarchy],
    copies: Iterable[Copy],
    sdc: SdcPaths | None = None,
    expressions: Sequence[PortExpression] = (),
    clock_edges: list[tuple[str, str]] | None = None,
    selects: Iterable[SelectBinding] = (),
    links: Sequence[SelectBinding] = (),
    drives: Callable[[], Iterable[tuple[str, str, float]]] = lambda: (),
    reads: Callable[[], Iterable[tuple[str, str, float]]] = lambda: (),
    bits: ClockBits | None = None,
    resets: Iterable[tuple[str, str]] = (),
    cells: Iterable[str] = (),
    elements: Mapping[str, Elements] = MappingProxyType({}),
) -> AliasView:
    clocked = list(clocked)
    clock_nets = {dst for _src, dst in clock_edges or ()}
    resets = list(resets)
    pairs = [(formal, actual) for _inst, formal, actual, _conf in bindings]
    cached: list[Hierarchy] = []

    def hierarchy_once() -> Hierarchy:
        if not cached:
            cached.append(hierarchy())
        return cached[0]

    if elements:  # each step of a path to one of these is an element
        of_inst = hierarchy_once().targets(sorted(elements))
        cells = {*cells, *(t for inst in elements for t in of_inst.get(inst, []))}
    cells = sorted(set(cells))
    copies = followed_copies(pairs, sorted(copies), [d for _s, d in clocked], hierarchy_once)
    uf = alias_uf(pairs)
    local = [((lhs, rhs), conf) for _p, lhs, rhs, conf in copies]
    followed = clock_copies(uf, [pair for pair, _c in local], (d for _s, d in clocked))
    twice = named_twice(bindings)
    taken = [*followed, *twice]
    collapses = alias_collapses(pairs, uf, {uf.find(dst) for _src, dst in clocked}, taken)
    merged_clocks = frozenset(collapses)
    linked = clock_data_collapses(  # #658
        bindings,
        links,
        taken,
        [d for _s, d in (clocked if clock_edges is None else clock_edges)],
        uf,
    )
    for root, found in linked.sites.items():
        held = {site.formal_id for site in collapses.get(root, ())}
        collapses[root] = [*collapses.get(root, ()), *(s for s in found if s.formal_id not in held)]
    ctx: InstanceContexts | None = None
    if collapses:
        h = hierarchy_once()
        # Only nets that can coexist in one elaboration are a harmful merge.
        collapses = coexisting_collapses(collapses, linked.bindings, h, taken)
        if collapses:
            split = bit_splits(bits, h, elements)
            ctx = instance_contexts(collapses, bindings, h, split=split)
    every = with_links(bindings, links) if sdc is not None or resets else bindings
    merging = merging_formals(  # #516
        sdc,
        every,
        uf,
        hierarchy_once,
        taken,
        lambda: net_uses(drives(), reads(), links, clocked, uf, merged_clocks),
    )
    shared = expression_collapses(
        expressions, selects, pairs, uf, {uf.find(d) for _s, d in clocked if d not in clock_nets}
    )
    mixed: list[str] = []
    opened: list[Binding] = []
    if resets:  # #651
        mixed, opened = reset_data_formals(
            every, taken, (net for _proc, net in resets), unbound_formals(every, hierarchy_once)
        )
    if mixed:
        with_clock = {src for src, _dst in (clocked if clock_edges is None else clock_edges)}
        mixed = limited_formals(mixed, uf, with_clock, drives(), reads(), links)
    if (
        shared
        or mixed
        or cells
        or (sdc is not None and (sdc.objects or sdc.elements or sdc.chains or merging))
    ):
        extra = sdc_expansion_roots(sdc, hierarchy_once(), ctx) if sdc is not None else []
        extra = sorted({*extra, *cells, *(m for modules in merging.values() for m in modules)})
        if apart := [*shared, *mixed]:
            declarers = hierarchy_once().declarers(sorted(set(map(whole_net, apart))))
            modules = {m for f in shared for m in declarers.get(whole_net(f), [])}
            for m in (m for f in mixed for m in declarers.get(whole_net(f), [])):
                if ctx is None or m not in ctx.paths or m in ctx.real:
                    modules.add(m)
            extra = sorted({*extra, *modules})
        split = element_splits(sdc) if sdc is not None else {}  # #349
        if split:
            # Each split instance's module is expanded, so the instance is
            # a step of every path to its copies.
            targets = hierarchy_once().targets(sorted(split))
            extra = sorted({*extra, *(t for inst in split for t in targets.get(inst, []))})
        split = {**split, **bit_splits(bits, hierarchy_once(), elements)}
        if extra:
            ctx = instance_contexts(collapses, bindings, hierarchy_once(), extra, split) or ctx
    if ctx is None:
        return AliasView(
            uf,
            collapses,
            copy_conf=_copy_conf(uf, local, followed),
            target_roots={uf.find(dst) for _src, dst in clocked},
            merged=still_merged(merging, every, uf),
            bits=bits,
            reset_data=frozenset(mixed),
            joining=JoiningFormals(bindings, links, hierarchy_once, uf, None),
        )
    harmful = {site.formal_id for sites in collapses.values() for site in sites}
    pairs = ctx.pairs(bindings)
    uf = alias_uf(pairs)
    dsts = [d for src, dst in clocked for _s, d, _p in ctx.expand(src, dst)]
    local = [(pair, copy[3]) for copy in copies for pair in ctx.copy_pairs([copy])]
    followed = clock_copies(uf, [pair for pair, _c in local], dsts)
    taken = [*followed, *(named_twice(ctx.bindings(bindings)) if twice else ())]
    roots = {uf.find(d) for d in dsts}
    remaining = {
        root: kept
        for root, sites in alias_collapses(pairs, uf, roots, taken).items()
        if (kept := [site for site in sites if site.formal_id in harmful])
    }
    for root, sites in linked.left(ctx, taken, dsts, uf, harmful).items():
        remaining.setdefault(root, sites)
    return AliasView(
        uf,
        remaining,
        ctx,
        _copy_conf(uf, local, followed),
        roots,
        merged=still_merged(merging, ctx.bindings(every) if merging else (), uf),
        bits=bits,
        reset_data=still_reset_data(set(mixed), ctx, [*every, *opened], taken, resets)
        if mixed
        else frozenset(),
        joining=JoiningFormals(bindings, links, hierarchy_once, uf, ctx),
    )


def bit_splits(
    bits: ClockBits | None, hierarchy: Hierarchy, named: Mapping[str, Elements]
) -> dict[str, list[str]]:
    """The steps of each instance whose elements are on several clocks (#661), or are
    *named* one by one (#727), one per element: as :func:`element_splits` for those an SDC
    object names."""
    elements = {**named, **(bits.elements if bits is not None else {})}
    if not elements:
        return {}
    out: dict[str, list[str]] = {}
    for inst, info in sorted(hierarchy.step_infos(sorted(elements)).items()):
        ranges, valid = elements[inst]
        name, scopes = info[0], info[4]
        loops = sum(scope.endswith("[*]") for scope in scopes)
        label = ".".join([*scopes, name]) + "[*]" * (len(ranges) - loops)
        if steps := _every_step(inst, label, ranges, valid):
            out[inst] = steps
    return out


def gate_sources(
    view: AliasView,
    gates: Iterable[Gate],
    drives: Callable[[], Iterable[tuple[str, str, float]]] = lambda: (),
) -> None:
    """Join every gated clock to its source clock's domain, in *view* (#216).

    Structure only, never a name. A **gated clock** is a net driven by gates
    (:data:`Gate`: ``clk & en``, ``clk | ~en``, ``~(~clk | en)``, ``~clk``;
    an ICG module's ``assign gclk = clk & en_latch;``, reached through its
    port bindings) each of which has **exactly one clock term**, all naming
    the **same** source, and every other term (the enables) **driven** by a
    process of the design; and it is itself a clock (a CLOCKED_BY target) or
    the source of one (gated from gated, transitively). A clock term is a
    term on a clock net: a CLOCKED_BY target, or a net some gate derives from
    one (the closure, so ``a & b`` of two derived clocks is two terms). The
    enables must be driven because a clock that clocks nothing is not a
    CLOCKED_BY target: an undriven input (a top-level ``scan_clk`` entering
    only an AND-OR mux) may be a second clock, so its gate stays separate —
    the conservative side, a crossing reported rather than hidden.

    Not gated, so their own domains: a gate of two clocks (an AND-OR clock
    mux), a ``?:`` mux (not a gate), a register (a divider), a module output
    with no gate behind it (a PLL), and a net any of whose driving gates
    disagrees (an alternative that clocks it from elsewhere). A gate whose
    module is analysed per instance (#180) is judged per instance path.

    The gated net's component is hung under its source's root
    (:meth:`_UnionFind.attach`), so every analysis reading the view sees one
    domain and no crossing between them; :attr:`AliasView.gated` keeps what
    was joined, and how, for the payload. The gate's resolution confidence
    caps the domain like a whole-net copy (:attr:`AliasView.copy_conf`).
    """
    gates = sorted(gates)
    if not gates:
        return
    if view.contexts is not None:
        gates = sorted(view.contexts.gate_instances(gates))
    view.gates = gates
    find = view.find
    resolved = [
        (find(lhs), {find(t) for t in terms}, proc, conf) for proc, lhs, terms, conf in gates
    ]
    targets = set(view.target_roots)
    derived = set(targets)
    grew = True
    while grew:
        grew = False
        for lhs, terms, _p, _c in resolved:
            if lhs not in derived and terms & derived:
                derived.add(lhs)
                grew = True
    driven = {find(net) for _p, net, _c in view.expand_edges(drives())}
    sources: dict[str, set[str]] = defaultdict(set)
    rejected: set[str] = set()
    # The gate reported as ``via``: the one nearest the gated net (the
    # shortest instance path: an ICG module's own gate before the cell model
    # inside one of its `ifdef arms), then the smallest id.
    via: dict[str, tuple[tuple[int, str], float]] = {}
    for lhs, terms, proc, conf in resolved:
        clock_terms = terms & derived
        if lhs in terms or len(clock_terms) != 1 or not (terms - clock_terms) <= driven:
            rejected.add(lhs)
            continue
        sources[lhs].update(clock_terms)
        rank = (len(ctx_path(proc) or ()), base_id(proc))
        held = via.get(lhs)
        via[lhs] = (min(held[0], rank), min(held[1], conf)) if held else (rank, conf)
    candidates = {
        lhs: next(iter(srcs))
        for lhs, srcs in sources.items()
        if lhs not in rejected and len(srcs) == 1
    }
    # Only what clocks something, and the gated clocks it is gated from.
    accepted: dict[str, str] = {}
    frontier = sorted((lhs for lhs in candidates if lhs in targets), reverse=True)
    while frontier:
        lhs = frontier.pop()
        if lhs in accepted:
            continue
        accepted[lhs] = candidates[lhs]
        if candidates[lhs] in candidates and candidates[lhs] not in accepted:
            frontier.append(candidates[lhs])
    if not accepted:
        return
    members = {node: find(node) for node in list(view.uf._parent)}
    for lhs in sorted(accepted):
        source = find(accepted[lhs])
        if source == lhs:  # a loop of gates: no source outside it
            continue
        view.uf.attach(lhs, source)
        view.gated[lhs] = GatedClock(lhs, accepted[lhs], via[lhs][0][1])
    view.gated_members = {n: r for n, r in members.items() if r in view.gated}
    capped: dict[str, float] = {}
    for root, c in view.copy_conf.items():
        capped[find(root)] = min(capped.get(find(root), 1.0), c)
    for lhs in view.gated:
        capped[find(lhs)] = min(capped.get(find(lhs), 1.0), via[lhs][1])
    view.copy_conf = capped
    collapses: dict[str, list[AliasCollapse]] = defaultdict(list)
    for root, sites in sorted(view.collapses.items()):
        collapses[find(root)].extend(sites)
    view.collapses = dict(collapses)
    view.target_roots = {find(r) for r in view.target_roots}


def _copy_conf(
    uf: _UnionFind,
    copies: list[tuple[tuple[str, str], float]],
    taken: list[tuple[str, str]],
) -> dict[str, float]:
    """alias-root -> min confidence of the followed copies merged into it.

    A copy is as good as the DRIVES / READS resolution of its two names: a
    copy through an implicit net (a ``CONFIDENCE_AMBIGUOUS`` stub) caps the
    domain it joins at that confidence (:func:`build_domains`).
    """
    followed = set(taken)
    conf: dict[str, float] = {}
    for pair, c in copies:
        if pair in followed:
            root = uf.find(pair[0])
            conf[root] = min(conf.get(root, 1.0), c)
    return conf


def clock_view(
    g: nx.MultiDiGraph,
    inactive: SdcInactive | None = None,
    taken: Compile | None = None,
    apart: Iterable[str] = (),
    muxed: tuple[Gate, ...] = (),
) -> AliasView:
    """:func:`alias_view` over a materialised graph; *inactive* are the SDC
    facts whose guard fails (#283, :func:`graph_sdc_paths`), *taken* the compile
    to analyse (#639), the one without defines if None, *muxed* the muxes whose
    select is tied, as gates (:func:`tied_muxes`, #819). The summaries of one build
    share it (#793), as ``storage.summaries.SharedViews.clock_view`` does."""
    taken = taken or graph_compiles(g).default
    if (lookups := kept(g)) is None:
        return _clock_view(g, inactive, taken, apart, muxed)
    inactive = graph_sdc_inactive(g) if inactive is None else inactive
    modules = tuple(sorted(apart))
    question = (clock_view, inactive.key, taken, modules, muxed)
    return lookups.once(question, lambda: _clock_view(g, inactive, taken, modules, muxed))


def _clock_view(
    g: nx.MultiDiGraph,
    inactive: SdcInactive | None,
    taken: Compile,
    apart: Iterable[str],
    muxed: tuple[Gate, ...] = (),
) -> AliasView:
    view = alias_view(
        taken.bindings(alias_bindings(g)),
        [(u, v) for u, v, _d in _edges(g, EdgeKind.CLOCKED_BY)],
        lambda: GraphHierarchy(g, taken.present),
        taken.copies(assign_copies(g), assign_copies(g, skipped=True)),
        [*taken.driving(assign_gates(g)), *muxed],
        lambda: taken.driving(
            (u, v, d["confidence"])
            for u, v, d in _edges(g, EdgeKind.DRIVES)
            if g.nodes[u]["kind"] is NodeKind.PROCESS
        ),
        taken.bindings(select_bindings(g)),
        graph_sdc_paths(g, inactive),
        taken.expressions(expression_bindings(g)),
        reads=lambda: [
            (u, v, d["confidence"]) for u, v, d in process_edges(g, EdgeKind.READS, EdgeKind.RESETS)
        ],
        bits=graph_clock_bits(g, taken),
        resets=[
            (u, v)
            for u, v, d in _edges(g, EdgeKind.RESETS)
            if g.nodes[u]["kind"] is NodeKind.PROCESS and not d["attrs"].get("part")
        ],
        apart=[*apart, *taken.apart],
        looks=graph_looks(g),
    )
    view.join(taken.joined)
    view.has = taken.has
    return view


class GraphBitFacts:
    """:class:`~hdl_kgraph.graph.bits.BitFacts` over a materialised graph. SQL twin:
    ``storage.summaries._SqlBitFacts``."""

    def __init__(self, g: nx.MultiDiGraph) -> None:
        self._g = g
        self.design = GraphDesign(g)

    def pinned(self) -> dict[str, dict[str, Any]]:
        return {
            n: d["attrs"]
            for n, d in self._g.nodes(data=True)
            if (d["attrs"].get("parts") or {}).get("c")
        }

    def assigns(self) -> dict[str, tuple[dict[str, Any], Refs]]:
        g = self._g
        return {
            n: (
                d["attrs"],
                [
                    (e["kind"], v, g.nodes[v]["name"], e["confidence"])
                    for _, v, e in g.out_edges(n, data=True)
                    if e["kind"] in (EdgeKind.DRIVES, EdgeKind.READS)
                ],
            )
            for n, d in g.nodes(data=True)
            if d["kind"] is NodeKind.PROCESS and any(d["attrs"].get(key) for key in COPY_ATTRS)
        }

    def ports(self) -> list[PortRow]:
        g = self._g
        rows: list[PortRow] = []
        for inst, net, d in _edges(g, EdgeKind.READS, EdgeKind.DRIVES):
            attrs = d["attrs"]
            if attrs.get("derived") == "connects":
                text = str(attrs.get("expr_text") or "").strip()
                rest = (g.nodes[net]["name"], d["confidence"], d["kind"] is EdgeKind.DRIVES, text)
                for formal in _formal_ports(g, inst, str(attrs.get("via_port", ""))):
                    rows.append(PortRow(inst, formal, net, *rest))
        return rows

    def attrs(self, nodes: Iterable[str]) -> dict[str, dict[str, Any]]:
        return {n: self._g.nodes[n]["attrs"] for n in nodes if n in self._g}

    def names(self, nodes: Iterable[str]) -> dict[str, str]:
        return {n: self._g.nodes[n]["name"] for n in nodes if n in self._g}


def graph_clock_bits(g: nx.MultiDiGraph, taken: Compile) -> ClockBits | None:
    """:func:`~hdl_kgraph.graph.bits.clock_bits` over a materialised graph, in the
    compile *taken* (#661). SQL twin: ``storage.summaries.SharedViews.clock_bits``."""
    selects, expressions = select_bindings(g), expression_bindings(g)
    return clock_bits(
        GraphBitFacts(g),
        [(u, v) for u, v, _d in _edges(g, EdgeKind.CLOCKED_BY)],
        [(f, a) for _i, f, a, _c in taken.bindings(alias_bindings(g))],
        [
            *((f, a) for _i, f, a, _c, _o in selects),
            *((e.formal, net) for e in expressions for net, _c in e.nets),
        ],
        lambda: [
            v for u, v, _d in _edges(g, EdgeKind.DRIVES) if g.nodes[u]["kind"] is NodeKind.PROCESS
        ],
        lambda row: taken.has(row.inst, row.formal, row.net, row.expr),
        taken.runs,
    )


def graph_compiles(g: nx.MultiDiGraph) -> Compiles:
    """:func:`~hdl_kgraph.graph.branch_compiles.branch_compiles` over a
    materialised graph. SQL twin: ``storage.summaries.SharedViews.compiles``."""
    derived = [
        (u, v, d["attrs"])
        for u, v, d in _edges(g, EdgeKind.READS, EdgeKind.DRIVES)
        if d["attrs"].get("derived") == "connects"
    ]
    branched = {u for u, _v, attrs in derived if attrs.get("branches")}
    rows = [
        (inst, formal, actual, attrs.get("branches"), attrs.get("expr_text"))
        for inst, actual, attrs in derived
        if inst in branched
        for formal in _formal_ports(g, inst, str(attrs.get("via_port", "")))
    ]

    # Each is read once, and only if a choice asks for it.
    bindings = functools.cache(lambda: alias_bindings(g))
    selects = functools.cache(lambda: select_bindings(g))
    expressions = functools.cache(lambda: expression_bindings(g))

    @functools.cache
    def pairs(kind: EdgeKind) -> list[tuple[str, str]]:
        return [(u, v) for u, v, _d in process_edges(g, kind)]

    return branch_compiles(
        rows,
        lambda nets, behind=False: on_clock(
            nets,
            bindings(),
            selects(),
            expressions(),
            [(u, v) for u, v, _d in _edges(g, EdgeKind.CLOCKED_BY)],
            [(u, v) for u, v, _d in _edges(g, EdgeKind.RESETS)],
            pairs(EdgeKind.READS),
            pairs(EdgeKind.DRIVES),
            behind,
        ),
        lambda: process_flows(
            bindings(),
            selects(),
            expressions(),
            graph_port_directions(g),
            pairs(EdgeKind.CLOCKED_BY),
            pairs(EdgeKind.READS),
            pairs(EdgeKind.DRIVES),
        ),
        _branch_drivers(g),
        lambda: net_drivers(
            bindings(),
            selects(),
            expressions(),
            graph_port_directions(g),
            functools.partial(_net_writers, g),
            pairs(EdgeKind.CLOCKED_BY),
            [(u, v) for u, v, _d in _edges(g, EdgeKind.CLOCKED_BY, EdgeKind.RESETS)],
            [*assign_copies(g), *assign_copies(g, skipped=True)],
        ),
    )


def _net_writers(g: nx.MultiDiGraph, net: str) -> list[Writer]:
    """The processes that drive *net*, in the order of their ids (#689). SQL twin:
    ``storage.summaries._net_writers``."""
    procs = sorted(
        {
            u
            for u, _v, d in g.in_edges(net, data=True)
            if d["kind"] is EdgeKind.DRIVES and g.nodes[u]["kind"] is NodeKind.PROCESS
        }
    )
    return [
        (
            proc,
            g.nodes[proc]["attrs"],
            [
                (d["kind"], v, g.nodes[v]["name"], d["confidence"])
                for _, v, d in g.out_edges(proc, data=True)
                if d["kind"] in (EdgeKind.DRIVES, EdgeKind.READS)
            ],
        )
        for proc in procs
    ]


def _branch_drivers(g: nx.MultiDiGraph) -> Iterator[tuple[Connection, list[Branches]]]:
    """What drives the nets that a process or an instance in an `` `ifdef `` branch
    drives, as :func:`~hdl_kgraph.graph.branch_compiles.branch_compiles` reads it
    (#689). SQL twin: ``storage.summaries._branch_drivers``."""
    kinds = (NodeKind.PROCESS, NodeKind.INSTANCE)
    drives = [(u, v, d) for u, v, d in _edges(g, EdgeKind.DRIVES) if g.nodes[u]["kind"] in kinds]
    around = {u: g.nodes[u]["attrs"].get("in_branches") for u, _v, _d in drives}
    nets = {v for u, v, _d in drives if around[u]}
    for node, net, data in drives:
        text = data["attrs"].get("expr_text")
        if net not in nets or not is_target(str(g.nodes[net]["name"]), text):
            continue
        port, ways = str(data["attrs"].get("via_port", "")), data["attrs"].get("branches")
        is_inst = g.nodes[node]["kind"] is NodeKind.INSTANCE
        for formal in _formal_ports(g, node, port) or [port] if is_inst else [""]:
            yield (node, formal, net), driver_branches(around[node], ways)


def graph_port_directions(g: nx.MultiDiGraph) -> dict[str, str]:
    """The declared direction of each port, by id."""
    return {
        node: str(data["attrs"].get("direction", ""))
        for node, data in g.nodes(data=True)
        if data["kind"] is NodeKind.PORT
    }


def on_clock(
    formals: set[str],
    bindings: Iterable[Binding],
    selects: Iterable[SelectBinding],
    expressions: Iterable[PortExpression],
    clocked: Iterable[tuple[str, str]],
    resets: Iterable[tuple[str, str]],
    reads: Iterable[tuple[str, str]],
    drives: Iterable[tuple[str, str]],
    behind: bool = False,
) -> set[str]:
    """Those of the ports and nets *formals* that a clock or a reset comes through, as a
    net, an element or an expression, and through any logic (#639); with *behind* those
    that a clock goes on to that way (#689)."""
    uf = alias_uf((formal, actual) for _inst, formal, actual, _conf in bindings)
    reads, drives = list(reads), list(drives)
    links = [(f, a, outward) for _i, f, a, _c, outward in selects]
    links += [(e.formal, net, e.outward) for e in expressions for net, _c in (*e.nets, *e.index)]
    for at, (formal, actual, outward) in enumerate(links):
        src, dst = (formal, actual) if outward else (actual, formal)
        reads.append((f"{LINK_SEP}{at}", src))
        drives.append((f"{LINK_SEP}{at}", dst))
    clocked = list(clocked)
    targets = [net for _src, net in (*clocked, *resets)]
    if behind:
        reads, drives, targets = drives, reads, [net for _src, net in clocked]
    found = upstream(targets, uf.find, {src for src, _net in clocked}, reads, drives)
    return {formal for formal in formals if uf.find(formal) in found}


def net_drivers(
    bindings: Iterable[Binding],
    selects: Iterable[SelectBinding],
    expressions: Iterable[PortExpression],
    directions: Mapping[str, str],
    writers: Callable[[str], list[Writer]],
    clocked: Iterable[tuple[str, str]],
    pins: Iterable[tuple[str, str]],
    copies: Iterable[Copy],
) -> Drivers:
    """:class:`~hdl_kgraph.graph.branch_drivers.Drivers` of a design (#689): *clocked*
    are the CLOCKED_BY edges of its processes, *pins* all such edges and the RESETS
    edges. Shared by both builders."""
    clocked = list(clocked)
    links = [(f, a, outward) for _i, f, a, _c, outward in selects]
    links += [(e.formal, net, e.outward) for e in expressions for net, _c in (*e.nets, *e.index)]
    return Drivers(
        bindings,
        links,
        directions,
        functools.cache(writers),
        {proc for proc, _net in clocked},
        {net for _src, net in pins},
        {net for _proc, net in clocked},
        [(lhs, rhs) for _p, lhs, rhs, _c in copies],
    )


def _binding_flows(
    bindings: Iterable[Binding], directions: Mapping[str, str]
) -> Iterator[tuple[tuple[str, str, str], str, str]]:
    """``(connection, from, to)`` of the connections of a net, both ways where the port
    is neither an input nor an output."""
    for inst, formal, actual, _conf in bindings:
        direction = directions.get(formal, "")
        if direction not in ("output", "out", "buffer"):
            yield (inst, formal, actual), actual, formal
        if direction not in ("input", "in"):
            yield (inst, formal, actual), formal, actual


def _link_flows(
    selects: Iterable[SelectBinding], expressions: Iterable[PortExpression]
) -> Iterator[tuple[tuple[str, str, str], str, str]]:
    """:func:`_binding_flows` for the connections of an element or an expression."""
    ends = [(i, f, a, outward) for i, f, a, _conf, outward in selects]
    ends += [(e.inst, e.formal, n, e.outward) for e in expressions for n, _c in (*e.nets, *e.index)]
    for inst, formal, actual, outward in ends:
        src, dst = (formal, actual) if outward else (actual, formal)
        yield (inst, formal, actual), src, dst


def process_flows(
    bindings: Iterable[Binding],
    selects: Iterable[SelectBinding],
    expressions: Iterable[PortExpression],
    directions: Mapping[str, str],
    clocked: Iterable[tuple[str, str]],
    reads: Iterable[tuple[str, str]],
    drives: Iterable[tuple[str, str]],
) -> Flows:
    """How the design is connected (#640). Shared by both builders."""
    links = [*_binding_flows(bindings, directions), *_link_flows(selects, expressions)]
    return Flows(links, list(reads), list(drives), list(clocked))


def net_flow(
    compiles: Compiles,
    bindings: Iterable[Binding],
    selects: Iterable[SelectBinding],
    expressions: Iterable[PortExpression],
    copies: Iterable[Copy],
    gates: Iterable[Gate],
    directions: Mapping[str, str],
    hierarchy: Hierarchy,
) -> NetFlow:
    """How the nets are connected, to tell those of the analyses of *compiles* apart
    (#639); *directions* are those of the ports by id."""
    flows: list[tuple[tuple[str, str, str] | None, str, str]] = []
    flows += _binding_flows(bindings, directions)
    flows += [((p, "", lhs), rhs, lhs) for p, lhs, rhs, _c in copies]
    fed = {dst for _connection, _src, dst in flows}
    # What follows takes a clock on, but is no net with it.
    flows += _link_flows(selects, expressions)
    flows += [((p, "", lhs), term, lhs) for p, lhs, terms, _c in gates for term in terms]
    moving = moving_nets(compiles, flows)
    return NetFlow(moving, fed, elaboration_tops(hierarchy), compiles.driven)


def shape_instance_contexts(
    view: AliasView, qual_of: Callable[[str], str], name_of: Callable[[str], str]
) -> list[dict[str, Any]]:
    """The ``instance_contexts`` payload: which modules were analysed per instance.

    ``instance_count`` is exact; ``instances`` lists up to
    :data:`MAX_CONTEXT_INSTANCES` paths spread across distinct parents
    (:func:`diverse_paths`, #197; cut exactly when ``instance_count`` is
    larger), and at most :data:`MAX_CONTEXT_REPORT`
    modules are listed, so the stored summary stays bounded.
    """
    ctx = view.contexts
    if ctx is None:
        return []
    rows: list[dict[str, Any]] = []
    for module in ctx.roots[:MAX_CONTEXT_REPORT]:
        paths = ctx.paths.get(module, [])
        labels = dict.fromkeys((context_label(p, qual_of, name_of, ctx.labels) for p in paths), 0)
        rows.append(
            {
                "module": qual_of(module),
                "instance_count": len(paths),
                "instances": diverse_paths(labels, MAX_CONTEXT_INSTANCES),
            }
        )
    return rows


def diverse_paths(rank: dict[str, int], limit: int) -> list[str]:
    """Up to *limit* of *rank*'s paths: lowest rank first, then the path with
    the shortest common dotted prefix with every pick so far, then the one
    with the most of its own path below that prefix (so ``u_xing_cpu.u_fifo``,
    a new parent, beats ``u_aw_fifo`` beside a picked ``u_ar_fifo``), then by
    name."""
    parts = {label: label.split(".") for label in rank}

    def shared(a: list[str], b: list[str]) -> int:
        n = 0
        while n < min(len(a), len(b)) and a[n] == b[n]:
            n += 1
        return n

    left = sorted(rank)
    picked: list[str] = []
    closest = dict.fromkeys(left, 0)
    while left and len(picked) < limit:
        best = min(
            left,
            key=lambda label: (
                rank[label],
                closest[label],
                closest[label] - len(parts[label]),
                label,
            ),
        )
        picked.append(best)
        left.remove(best)
        for label in left:
            closest[label] = max(closest[label], shared(parts[label], parts[best]))
    return sorted(picked)


#: Caps on the ``instance_contexts`` payload (modules listed, paths per module).
#: Every domain and CDC entry lists its own instance paths since #193, so the
#: per-module list is a summary and shares their cap (``summary.MAX_GROUP_INSTANCES``).
MAX_CONTEXT_REPORT = 20
MAX_CONTEXT_INSTANCES = 4


class CrossingSites:
    """Names a per-instance crossing relative to the module it occurs in (#193).

    A crossing found in a per-instance copy (#180) reports its domains by the
    nets they resolve to *in that elaboration* (``u_soc.core_clk``), so the
    same crossing inside one FIFO reads differently under every testbench that
    clocks it differently, and one SoC under four tops is listed four times.

    The **scope** of a crossing is the deepest instance path both its driver
    and its reader copy lie under, and the module elaborated there. Each
    domain is named by the scope module's own net in that domain (its clock
    port, or the net it generates the clock on), e.g. ``cdc_gray_fifo``'s
    ``rd_clk_i -> wr_clk_i``. Two crossings with the same signal, processes,
    scope module, relative instance paths and relative domains are the same
    site of the design, differing only in where the scope module is
    instantiated. ``None`` when the crossing is not inside a per-instance copy,
    or a domain has no net in the scope module (then the absolute names stand).
    """

    def __init__(
        self,
        view: AliasView,
        qual_of: Callable[[str], str],
        name_of: Callable[[str], str],
        tops: Iterable[str] = (),
    ) -> None:
        self._view = view
        self._qual_of = qual_of
        self._name_of = name_of
        self._tops = frozenset(tops)
        self._members: dict[str, dict[InstancePath, list[str]]] | None = None
        self._module_at: dict[InstancePath, str] = {}
        if view.contexts is not None:
            for module, paths in view.contexts.paths.items():
                for path in paths:
                    self._module_at[path] = module

    def _local(self, root: str, scope: InstancePath) -> str | None:
        if self._members is None:
            members: dict[str, dict[InstancePath, list[str]]] = defaultdict(
                lambda: defaultdict(list)
            )
            for node in list(self._view.uf._parent):
                path = ctx_path(node)
                if path is not None:
                    members[self._view.find(node)][path].append(node)
            self._members = members
        found = list(self._members.get(root, {}).get(scope, ()))
        if ctx_path(root) == scope:
            found.append(root)
        if not found:
            return None
        return min(net_name(n, self._name_of) for n in found)

    def _members_at(self, root: str, path: InstancePath) -> list[str]:
        self._local(root, path)  # builds the member index
        assert self._members is not None
        found = list(self._members.get(root, {}).get(path, ()))
        if ctx_path(root) == path:
            found.append(root)
        return found

    def _design_depth(self, path: InstancePath) -> int:
        """How many leading instances of *path* lie above "the design" (#197).

        The design is the configured top (``[build].top``) when *path* passes
        through an instance of it, else the module the path's first instance
        elaborates — the unit a top-level module (often a testbench or a
        harness) instantiates.
        """
        for depth in range(1, len(path) + 1):
            module = self._module_at.get(path[:depth])
            if module is not None and self._name_of(module) in self._tops:
                return depth
        return 1

    def _clock(self, root: str, scope: InstancePath) -> str:
        """A domain named by declaration, relative to the top (#196).

        Among the nets of the domain declared in the copy of the module the
        top instantiates (the first instance of the path), the smallest
        qualified name (``soc_top.core_clk``), so the copies of one design
        under several tops name the same clock. When that module has no net in
        the domain, or *is* the crossing's scope (whose own ports are the
        relative names already), the domain's root declaration
        (``tb_fifo.wr_clk``).
        """
        if len(scope) > 1:
            found = self._members_at(root, scope[:1])
            if found:
                return min(self._qual_of(base_id(n)) for n in found)
        return self._qual_of(base_id(root))

    def placement(
        self, driver: str, proc: str, root: str, reader_root: str
    ) -> dict[str, Any] | None:
        """Where a per-instance crossing occurs, for listing (#197), and the
        clocks it connects by declaration (#196); ``None`` off every copy.

        ``use`` identifies the occurrence up to the top it is under: the
        design module and the instance names of the path. Two paths with one
        ``use`` but different ``site`` (the first instance, so in different
        parents) differ only by the top above them. ``full`` is the path,
        ``design`` it relative to the design (``soc_top.u_cpu_axi_cdc``,
        the instance's qualified name in the graph), and ``configured`` whether
        the design is a configured top.
        """
        dpath, rpath = ctx_path(driver), ctx_path(proc)
        path = rpath if rpath is not None else dpath
        if path is None:
            return None
        depth = self._design_depth(path)
        scope = path
        if dpath is not None and rpath is not None:
            common = 0
            while common < min(len(dpath), len(rpath)) and dpath[common] == rpath[common]:
                common += 1
            scope = dpath[:common]
        design = self._module_at.get(path[:depth])
        labels = path_labels(self._view)
        below = [step_name(i, self._name_of, labels) for i in path[depth:]]
        return {
            "use": [design, [step_name(i, self._name_of, labels) for i in path[:depth]], below],
            "site": path[0],
            "full": context_label(path, self._qual_of, self._name_of, labels),
            "design": ".".join(
                [
                    self._qual_of(design)
                    if design is not None
                    else step_name(path[0], self._name_of, labels),
                    *below,
                ]
            ),
            "configured": design is not None and self._name_of(design) in self._tops,
            "clocks": [self._clock(root, scope), self._clock(reader_root, scope)],
        }

    def site(self, driver: str, proc: str, root: str, reader_root: str) -> dict[str, Any] | None:
        """The relative site of one crossing (copy ids, as :func:`cdc_analysis` emits)."""
        dpath, rpath = ctx_path(driver), ctx_path(proc)
        if dpath is None or rpath is None:
            return None
        depth = 0
        while depth < min(len(dpath), len(rpath)) and dpath[depth] == rpath[depth]:
            depth += 1
        scope = dpath[:depth]
        module = self._module_at.get(scope)
        if module is None:
            return None
        launch, capture = self._local(root, scope), self._local(reader_root, scope)
        if launch is None or capture is None:
            return None
        return {
            "scope": self._qual_of(module),
            "scope_id": module,
            "driver_domain": launch,
            "reader_domain": capture,
            "driver_path": ".".join(step_name(i, self._name_of) for i in dpath[depth:]),
            "reader_path": ".".join(step_name(i, self._name_of) for i in rpath[depth:]),
        }


def _corroborated(
    by_formal: dict[str, set[str]], copies: Iterable[tuple[str, str]] = ()
) -> _UnionFind:
    """Corroborating evidence: aliasing through only the formals that
    aggregated nothing (bound to exactly one net), plus the whole-net assigns
    followed on clock paths (#198), each of which joins two nets of one module."""
    uf = alias_uf(
        (formal, next(iter(actuals))) for formal, actuals in by_formal.items() if len(actuals) == 1
    )
    for lhs, rhs in copies:
        uf.union(lhs, rhs)
    return uf


#: Node kinds an instance can elaborate; anything else declaring an instance
#: (a generate block, an architecture) is climbed through to one of these.
_UNIT_KINDS = frozenset(
    k.value
    for k in (
        NodeKind.MODULE,
        NodeKind.ENTITY,
        NodeKind.INTERFACE,
        NodeKind.PROGRAM,
        NodeKind.CHECKER,
        NodeKind.PRIMITIVE,
    )
)


class _Tops:
    """Which top-level units elaborate each design unit (memoised, upward only).

    A collapse merges two nets only harmfully if both can exist in *one*
    elaboration. An index of several testbenches routinely instantiates the
    same DUT once per testbench on that testbench's own clock; the formal then
    binds several distinct nets, but no top ever contains two of them, so the
    merged domain hides no crossing and must neither degrade the report nor be
    expanded — that would only copy the DUT once per testbench.
    """

    def __init__(self, hierarchy: Hierarchy) -> None:
        self._h = hierarchy
        self._unit: dict[str, str] = {}
        self._tops: dict[str, frozenset[str]] = {}

    def unit_of_instance(self, inst: str) -> str:
        inst = whole_net(step_id(inst))  # an element step (#349)
        if inst not in self._unit:
            node = inst
            for _ in range(64):  # climb DECLARES to the elaborating unit
                parents = self._h.declarers([node]).get(node, [])
                if not parents:
                    break
                node = parents[0]
                kind = self._h.kinds([node]).get(node)
                if kind in _UNIT_KINDS:
                    break
                if kind == NodeKind.ARCHITECTURE.value:
                    node = (self._h.implemented([node]).get(node) or [node])[0]
                    break
            self._unit[inst] = node
        return self._unit[inst]

    def of_unit(self, unit: str, stack: frozenset[str] = frozenset()) -> frozenset[str]:
        if unit in self._tops:
            return self._tops[unit]
        if unit in stack:
            return frozenset({unit})  # recursive instantiation: stop climbing
        tops: set[str] = set()
        for inst in self._h.instances_of([unit]).get(unit, []):
            tops |= self.of_unit(self.unit_of_instance(inst), stack | {unit})
        result = frozenset(tops or {unit})
        if not stack:
            self._tops[unit] = result
        return result

    def of_instance(self, inst: str) -> frozenset[str]:
        return self.of_unit(self.unit_of_instance(inst))


def copy_members(view: AliasView) -> dict[str, frozenset[str]]:
    """alias-root -> the real ids of its members that are per-instance copies
    (#180), the root included: the formal ports and nets of the expanded
    design a clock reaches through alias tracing (#210).

    Two per-top copies of one clock reach the same declarations
    (``soc_top.tck_i``, ``jtag_tap.tck_i``, ...); their top-level nets
    (``tb_a.tck_i``) are real nodes and do not count. Two different clocks of
    the design enter it through different ports, so their sets differ even
    when, by a symmetric instantiation, they clock the same process
    declarations. Empty without a per-instance expansion.
    """
    out: dict[str, set[str]] = defaultdict(set)
    for node in list(view.uf._parent):
        root = view.find(node)
        for member in (node, root):
            if ctx_path(member) is not None:
                out[root].add(base_id(member))
    return {root: frozenset(ids) for root, ids in out.items()}


def elaboration_tops(hierarchy: Hierarchy) -> Callable[[str], frozenset[str]]:
    """The top-level units whose elaboration holds a domain root (#210).

    *root_id* is a :attr:`ClockDomain.root_id`: a per-instance copy is held by
    the tops above the first instance of its path, a real net by the tops above
    the unit that declares it (:class:`_Tops`, memoised). Two roots whose sets
    are disjoint never exist in one elaboration — the test
    :func:`coexisting_collapses` applies to collapse sites, used here to fold
    the per-top copies of one clock (``summary.fold_domains``).
    """
    tops = _Tops(hierarchy)

    def of_root(root_id: str) -> frozenset[str]:
        path = ctx_path(root_id)
        return tops.of_instance(path[0] if path is not None else root_id)

    return of_root


class _ConditionalUnits:
    """Which design units exist only in some elaborations (#198, memoised, upward only).

    A unit is *only conditionally instantiated* when it has at least one
    instance and every instance either is stamped ``cond_generate`` (declared
    in an ``if``/``case`` generate) or ``conditional`` (an `` `ifdef ``
    alternative kept by both-branches mode), or is declared in a unit that is
    itself only conditionally instantiated. The climb stops after
    :data:`MAX_CONTEXT_DEPTH` levels and at a recursive instantiation; either
    answers "unconditional", i.e. the copy is followed as before. A top (no
    instances) is unconditional.
    """

    def __init__(self, hierarchy: Hierarchy) -> None:
        self._h = hierarchy
        self._tops = _Tops(hierarchy)
        self._memo: dict[str, bool] = {}

    def of_node(self, node: str) -> bool:
        """Whether the unit declaring *node* is only conditionally instantiated."""
        return self.only_conditional(self._tops.unit_of_instance(node))

    def only_conditional(self, unit: str, stack: tuple[str, ...] = ()) -> bool:
        if unit in self._memo:
            return self._memo[unit]
        if unit in stack or len(stack) >= MAX_CONTEXT_DEPTH:
            return False
        insts = self._h.instances_of([unit]).get(unit, [])
        flagged = self._h.conditional(insts) if insts else set()
        result = bool(insts) and all(
            inst in flagged
            or self.only_conditional(self._tops.unit_of_instance(inst), (*stack, unit))
            for inst in insts
        )
        if not stack:
            self._memo[unit] = result
        return result


def coexisting_collapses(
    collapses: dict[str, list[AliasCollapse]],
    bindings: list[Binding],
    hierarchy: Hierarchy,
    copies: Iterable[tuple[str, str]] = (),
) -> dict[str, list[AliasCollapse]]:
    """The collapse sites whose conflicting nets can coexist in one elaboration.

    Judged per collapsed alias-root, not per formal: a root is kept, with all
    its sites, when two bindings at *any* of its sites bind nets the
    corroborating evidence keeps distinct *and* the two binding instances
    share a top unit.

    Per formal is not enough (#180): a testbench tying a DUT's two clock
    formals to one clock, while the real top drives them from two clocks,
    gives each formal only cross-top conflicts — yet the shared testbench net
    chains the top's two clocks into one root through the two formals.
    """
    flagged = {site.formal_id for sites in collapses.values() for site in sites}
    by_formal: dict[str, set[str]] = defaultdict(set)
    sites_of: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for inst, formal, actual, _conf in bindings:
        by_formal[formal].add(actual)
        if formal in flagged:
            sites_of[formal].append((inst, actual))
    corroborated = _corroborated(by_formal, copies)
    tops = _Tops(hierarchy)

    def coexists(sites: list[AliasCollapse]) -> bool:
        bound = sorted({b for site in sites for b in sites_of[site.formal_id]})
        seen: list[tuple[str, frozenset[str]]] = []  # (net root, tops)
        for inst, actual in bound:
            net, where = corroborated.find(actual), tops.of_instance(inst)
            if any(other != net and where & other_tops for other, other_tops in seen):
                return True
            seen.append((net, where))
        return False

    return {root: sites for root, sites in collapses.items() if coexists(sites)}


def _formal_ports(g: nx.MultiDiGraph, inst_id: str, port_name: str) -> list[str]:
    """Every formal PORT named *port_name* on a module *inst_id* instantiates.

    Normally one. An instance whose module name has two candidate definitions
    resolves to several, and *all* of them are returned — the SQL twin's join
    (``storage.summaries._alias_pairs``) already yields every match, and the
    parity test pins the two paths equal. Aliasing through both candidates is
    also the conservative reading: it merges more, so #176's collapse detector
    sees the ambiguity rather than silently picking one definition.
    """
    if (lookups := kept(g)) is not None:
        return lookups.formals(inst_id, port_name)
    formals: list[str] = []
    for _, target, d in g.out_edges(inst_id, data=True):
        if d["kind"] is not EdgeKind.INSTANTIATES:
            continue
        for _, child, dd in g.out_edges(target, data=True):
            if (
                dd["kind"] is EdgeKind.DECLARES
                and g.nodes[child]["kind"] is NodeKind.PORT
                and g.nodes[child]["name"] == port_name
            ):
                formals.append(child)
    return formals


#: The internal query kind of an SDC pin object resolved through a black-box
#: cell (#271): ``get_pins u_mmcm/CLKOUT0`` names the net bound to that port.
#: Never stored; only :func:`object_path` reads it.
BLACK_BOX_QUERY = "black_box"

#: As :data:`BLACK_BOX_QUERY`, for a pin whose cell path pass 2's reader
#: matched to its instances (#416, :class:`BlackBoxNet`): it is told by the
#: ids of those above the cell, and its text is no path of plain names
#: (``g.u_bb/A``, ``g1.u/pll/CO``, ``g_u_bb/A``).
BLACK_BOX_CELL_QUERY = "black_box_cell"

#: ``(instance id, instance name, port name, connection text)`` of one named
#: port binding of an instance whose module is not parsed (#271): a CONNECTS
#: edge to a port of an unresolved stub module.
BlackBoxConnection = tuple[str, str, str, str]

#: ``(instance id, port name, net id)``: the parsed net one black-box port
#: binding names (#271).
BlackBoxPin = tuple[str, str, str]


#: One or more trailing bus bit selects of an SDC object name (#298): a bit
#: (``[3]``), every bit (``[*]``) or a range (``[7:0]``, spaces allowed).
#: Any other bracket (``x[ab]``) is a glob character class, kept.
_BIT_SELECT_RE = re.compile(r"(?:\[\s*(?:\d+\s*:\s*\d+|\d+|\*)\s*\])+$")


def drop_bit_select(name: str) -> str:
    """*name* less its trailing bus bit selects (``led[3]``, ``sw[*]``,
    ``bus[7:0]``, ``mem[1][2]`` -> the bus name, #281/#298); a name that is
    only a bit select, or ends in a glob character class (``x[ab]``), is
    returned unchanged. What pass 2 resolves a ``get_ports`` pattern and a
    ``get_pins`` / ``get_nets`` leaf by."""
    match = _BIT_SELECT_RE.search(name)
    if match is None or match.start() == 0:
        return name
    return name[: match.start()]


#: The indexes of an SDC name or path step (#474), wherever they stand: a bit
#: or element (``[3]``), every one (``[*]``) or a range (``[7:0]``). A number
#: of several digits in the middle of a name (``u[12]*``) is left a glob
#: class, as #298 reads it: only one that ends a step is an index. ``keep`` is
#: what holds none: a VHDL extended identifier, whose brackets are its own
#: (``\\g[0]\\``, #436), and a digit between two ``_`` (``u_[0]__q``), where a
#: flattened name spells an element (``u_0__q``, #351).
_INDEX_RE = re.compile(
    rf"(?P<keep>{EXTENDED_ID}|(?<=_)\[\d\](?=_))"
    r"|(?<=[^\[!^])\[\s*(?:\d+\s*:\s*\d+|\d|\*|\d+(?=\s*\](?:$|[\[./:])))\s*\]"
)


def without_indexes(name: str) -> str:
    """*name* less every index in it (``g[0].u*`` -> ``g.u*``): what may
    still make it a glob (#474)."""
    return _INDEX_RE.sub(lambda m: m["keep"] or "", name) if "[" in name else name


@functools.lru_cache(maxsize=4096)
def _literal_indexes(pattern: str) -> str:
    """The glob *pattern* with the brackets of its indexes as plain text, so
    ``u1[0]`` matches the name ``u1[0]`` and not ``u10`` (#474)."""
    return _INDEX_RE.sub(lambda m: m["keep"] or m[0].replace("[", "[[]", 1), pattern)


#: The query kind pass 2 stores on the CONSTRAINS edge of a ``set_false_path``
#: ``get_cells`` / ``get_pins`` object it resolved through a synthesized
#: register name (#316, :func:`register_net`): ``get_cells u0/a_q_reg`` ->
#: the net ``a_q`` of ``u0``.
REGISTER_QUERY = "registers"

#: The queries of an object that names a net, or a register, in a generate block
#: of the unit its path starts in (#476): ``gg.a_q``, ``gg/a_q_reg/D``. The steps
#: are blocks, so :func:`object_path` gives no instance path. One that starts with
#: an instance (``u/gg.a_q``) has that query it would have without the block, and
#: the instances in ``via``.
BLOCK_NET_QUERY = "block_nets"
BLOCK_REGISTER_QUERY = "block_registers"

#: The queries of an object that names a register.
REGISTER_QUERIES = frozenset({REGISTER_QUERY, BLOCK_REGISTER_QUERY})
#: Those of an object that is not to be looked up again by its last step.
_BOUND_QUERIES = REGISTER_QUERIES | {BLOCK_NET_QUERY}
#: The same for a ``[cdc] static`` or ``same_clock`` name (:func:`config_case_refs`),
#: which may start at any level.
CONFIG_BLOCK_QUERY = "config_block_nets"

#: The query kind of a ``set_false_path`` object that names a hierarchical
#: instance (#329; pass 2 binds ``get_cells u_sync`` to the INSTANCE node):
#: it stands for the flops under that instance (:meth:`SdcObjects.processes`).
#: Not stored on an edge; :class:`SdcPaths` reads it, with the instance as
#: the target, to expand the instantiated module per instance path (#279).
INSTANCE_QUERY = "instance"

#: A synthesized register's cell name (#316): ``<signal>_reg``, as Vivado and
#: Design Compiler name an inferred flop, with optional bit selects
#: (``a_q_reg[3]``, ``mem_reg[1][2]``, every bit ``[*]``), or Design
#: Compiler's bits after ``change_names -rules verilog`` (``a_q_reg_3_``,
#: ``mem_reg_1__2_``, #328: ``dc``). The stem may be a glob (``a_*_reg``,
#: ``*_reg``, ``a_[pq]_reg``, #328). The two bit forms cannot both read one
#: name: a DC suffix holds no letter, so its ``_reg`` is the name's last, and
#: a name ending ``_reg`` has no DC bits (``x_reg_3__reg`` is the register
#: of the signal ``x_reg_3_``). The suffix in another case (``n_REG``,
#: ``reg``) names a VHDL signal only, whose name matches in any case (#423,
#: :func:`register_any_case`).
_REGISTER_CELL_RE = re.compile(
    r"^(?P<stem>(?:[A-Za-z_*?]|\[[^\]/]*\])(?:[A-Za-z0-9_$*?]|\[[^\]/]*\])*?)"
    r"_(?P<reg>[Rr][Ee][Gg])"
    r"(?:(?:\[\s*(?:\d+|\*)\s*\])*|(?P<dc>(?:_\d+_)+))$"
)

#: The data and enable inputs of a flop a ``-to`` pin may name (#316, #328):
#: in RTL the enable is part of the logic into ``D``, so ``CE`` covers what
#: ``D`` does. Neither covers a crossing into the flop's reset
#: (:attr:`CrossingEnds.reset`). ``ENA`` is Quartus's (#437).
REGISTER_DATA_PINS = frozenset({"D", "CE", "E", "EN", "ENA"})

#: The set / reset / clear / preset inputs a ``-to`` pin may name (#328),
#: as the common libraries call them (Xilinx ``R`` / ``S`` / ``CLR`` /
#: ``PRE``, ``RN`` / ``CDN`` / ``SDN`` style active-low pins, Quartus
#: ``PRN`` / ``ACLR``, #437): they cover only the crossings into the flop's
#: reset (:attr:`CrossingEnds.reset`), the twin of
#: :data:`REGISTER_DATA_PINS`. Quartus's ``SCLR`` is a synchronous clear, so
#: part of the logic into ``D``: it is no such pin, and is not read.
REGISTER_RESET_PINS = frozenset(
    {"R", "RN", "RST", "RSTN", "CLR", "CLRN", "CDN", "PRE", "PREN", "S", "SN", "SDN", "SET"}
    | {"PRN", "ACLR"}
)

#: The register pins a ``set_false_path`` option may name (#316): a path is
#: launched at a flop's clock pin or output (``-from``), captured at its data,
#: enable or reset input (``-to``, #328), and passes its output (``-through``,
#: #328: read as the launch, as ``-from`` its ``Q``).
REGISTER_PINS: dict[str, frozenset[str]] = {
    "from": frozenset({"C", "CK", "CP", "CLK", "Q", "QN"}),
    "to": REGISTER_DATA_PINS | REGISTER_RESET_PINS,
    "through": frozenset({"Q", "QN"}),
}


def split_sdc_path(pattern: str, sep: str = "/") -> list[str]:
    """Split an SDC object path *pattern* on ``/``, Quartus ``:``, and *sep*
    (when ``sep != "/"``), ignoring any separator inside ``[...]`` or
    ``(...)`` (#373)."""
    seps = {"/", ":"}
    if sep and sep != "/":
        seps.add(sep)
    out: list[str] = []
    buf: list[str] = []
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
            out.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    out.append("".join(buf))
    return out


#: Every pin name a ``get_pins`` register object may end in (#316, #328),
#: in upper case: :func:`register_pin_name` reads one in any case (#437).
_ALL_REGISTER_PINS = REGISTER_PINS["from"] | REGISTER_PINS["to"] | REGISTER_PINS["through"]

#: The pins only Quartus's registers have (#437), of those above.
_QUARTUS_PINS = frozenset({"ENA", "PRN", "ACLR"})

#: One letter of a pin name, or a glob class of letters.
_PIN_LETTER_RE = re.compile(r"\[([A-Za-z]+)\]|([A-Za-z])")


def register_pin_name(pin: str) -> str:
    """The register pin (one of :data:`REGISTER_PINS`, in upper case) the
    last step *pin* of a ``get_pins`` path names, or ``""`` (#437). A pin
    name is a library's, not an HDL identifier, and the libraries differ in
    its case (Quartus ``d``, ``clk``, ``clrn``), so it is read in any case
    for SV and VHDL alike. A glob names a pin when each of its classes holds
    one letter in one or both cases (``[dD]``, ``[cC][eE]``); any other glob
    (``*``, ``[DR]``) may name several pins and names none."""
    if not pin or _PIN_LETTER_RE.sub("", pin):
        return ""
    letters = [set((many or one).upper()) for many, one in _PIN_LETTER_RE.findall(pin)]
    name = "".join(min(letter) for letter in letters)
    return name if name in _ALL_REGISTER_PINS and all(len(c) == 1 for c in letters) else ""


def register_pin_first(pin: str) -> bool:
    """Whether the register reading of a ``get_pins`` path ending in *pin*
    comes before an instance pin a glob cell also matches (``*_reg/D``), as
    since #316. In a spelling read since #437 (``*_reg/d``, ``*_reg/ENA``)
    the path keeps naming the real pin it named before."""
    return pin in _ALL_REGISTER_PINS - _QUARTUS_PINS


def register_cell(leaf: str) -> re.Match[str] | None:
    """The :data:`_REGISTER_CELL_RE` match of a register cell name *leaf*
    (``stem``; ``dc`` when its bits are Design Compiler's), or ``None``."""
    return _REGISTER_CELL_RE.match(leaf)


def names_register_pin(leaf: str) -> bool:
    """Whether the last step *leaf* of the path of an object that names a register is
    its pin (``D``, ``[dD]``), not its cell (``a_q_reg``, ``a*``, #705): no pin is
    as long as the ``x_reg`` of a cell."""
    return register_cell(leaf) is None and bool(register_pin_name(leaf))


def register_of_vector(match: re.Match[str]) -> bool:
    """Whether a :func:`register_cell` *match* names flops of vectors only: with Design
    Compiler's bits, and with an index behind a glob, as a one-bit register that
    ``*_reg[0]`` or ``*_reg[*]`` would name has no index (#705)."""
    indexed = match.end() > match.end("reg")
    glob = any(ch in without_indexes(match["stem"]) for ch in "*?[")
    return bool(match["dc"]) or (indexed and glob)


def register_any_case(match: re.Match[str]) -> bool:
    """Whether the :func:`register_cell` *match* spells its ``_reg`` suffix
    in another case (``N_REG``): the cell of a VHDL signal named in any case
    (#423), never of an SV or Verilog one."""
    return match["reg"] != "reg"


def register_net(query: str, pattern: str, role: str, sep: str = "/") -> str | None:
    """The net path a ``set_false_path`` object names through a synthesized
    register (#316), or ``None``: a ``get_cells`` cell (``-from`` / ``-to``)
    or ``get_pins`` pin (one of :data:`REGISTER_PINS` for *role*, in any
    case, :func:`register_pin_name`) whose cell leaf is ``<signal>_reg``
    with optional bit selects, Vivado's or Design Compiler's (#328), as
    ``<path>/<signal>`` (``u0/a_q_reg[3]/D``, ``u0/a_q_reg_3_/D`` -> ``u0/a_q``;
    a glob stem stays a glob, ``a_*_reg`` -> ``a_*``). The bits of a bus
    register find the whole net, as a ``get_nets`` bit does (#281); which ones they
    are is read from *pattern* again (``tie_bits.named_select``). A path
    passes a net, not a cell, so a ``-through`` names a register by its output
    pin only. The roles of :data:`REGISTER_OUTPUT_ROLES` (a
    ``set_case_analysis`` or clock object, #403) read their pins the same way."""
    parts = register_cell_path(query, pattern, role, sep)
    match = register_cell(parts[-1]) if parts else None
    if match is None:
        return None
    return "/".join([*parts[:-1], match["stem"]])


def register_cell_path(query: str, pattern: str, role: str, sep: str = "/") -> list[str]:
    """The path *pattern* down to the cell that would be a register's in an object of
    *query* and *role*, less its pin; ``[]`` where such an object names none
    (:func:`register_net`)."""
    pins = REGISTER_PINS.get(role, REGISTER_OUTPUT_ROLES.get(role))
    if pins is None or query not in ("cells", "pins"):
        return []
    if query == "cells" and role not in ("from", "to"):
        return []  # a -through, case analysis or clock names a pin (#403)
    parts = split_sdc_path(pattern, sep)
    if query == "pins":
        if len(parts) < 2 or register_pin_name(parts[-1]) not in pins:
            return []
        parts = parts[:-1]
    return parts


#: The register pins a net-tying ``set_case_analysis`` object (#403) may
#: name: the output ``Q``, read as the net the flop drives (``sel_reg/Q``
#: ties ``sel``). A constant on ``QN`` is the complement on another pin, and
#: a timing tool does not carry it back through the flop to ``Q``'s loads,
#: so the graph, which holds the one net ``sel``, does not tie it.
REGISTER_CASE_PINS = frozenset({"Q"})

#: The register pins an SDC clock's own object (``create_clock``,
#: ``create_generated_clock``, #403) may name: the outputs, read as the net
#: the flop drives (``div_reg/Q`` clocks ``div``; ``QN`` toggles with it, in
#: the same domain).
REGISTER_CLOCK_PINS = frozenset({"Q", "QN"})

#: The clock pins of a register, by library (#533).
REGISTER_SOURCE_PINS = REGISTER_PINS["from"] - REGISTER_CLOCK_PINS

#: The CONSTRAINS ``role`` of a generated clock's ``-source`` object (#413).
#: Pass 2 binds it like the clock's own objects (role ``clock_source``), but
#: the clock is not defined there: only the readers of ``-source``
#: (:class:`GeneratedObjects`) read these edges.
MASTER_SOURCE_ROLE = "master_source"


def is_own_object(attrs: Mapping[str, Any]) -> bool:
    """Whether a CLOCK node's CONSTRAINS edge with *attrs* names a net the
    clock is defined on, not one of its ``-source`` objects (#413)."""
    return attrs.get("role") != MASTER_SOURCE_ROLE


#: The :func:`register_role` of a net-tying ``set_case_analysis`` object and
#: of a clock's own object (#403), and the register pins each may name. Both
#: name a register by a pin, never by its ``get_cells`` cell (those commands
#: take pins and ports), and never by an input pin (``D``, ``CK``, a reset):
#: a constant there is not propagated through the flop, and a clock defined
#: there reaches that one flop, not the net feeding it, neither of which the
#: graph holds.
#: Only the ``-source`` of a generated clock may name a clock pin (#533): it says
#: which clock is the master, and the graph knows which net clocks the flop.
REGISTER_OUTPUT_ROLES: dict[str, frozenset[str]] = {
    "case_analysis": REGISTER_CASE_PINS,
    "clock_source": REGISTER_CLOCK_PINS,
    MASTER_SOURCE_ROLE: REGISTER_CLOCK_PINS | REGISTER_SOURCE_PINS,
}

#: The query of a generated clock's ``-source`` object on the clock pin of a
#: register (``div_reg/CK``, #533). Pass 2 binds it to the net the register
#: drives, as every register object; the analyses read it as the net that clocks
#: the register (:meth:`SdcObjects.roots`).
REGISTER_CLOCK_QUERY = "register_clocks"
#: The same for a register that a :data:`BLOCK_REGISTER_QUERY` names (#476).
BLOCK_REGISTER_CLOCK_QUERY = "block_register_clocks"

#: How pass 2 bound an object read as the net that clocks its register.
_REGISTER_OF = {
    REGISTER_CLOCK_QUERY: REGISTER_QUERY,
    BLOCK_REGISTER_CLOCK_QUERY: BLOCK_REGISTER_QUERY,
}
_CLOCK_OF = {register: clock for clock, register in _REGISTER_OF.items()}


def register_role(kind: NodeKind, attrs: Mapping[str, Any], role: str) -> str | None:
    """The role a ``get_cells`` / ``get_pins`` object of the SDC node of
    *kind* and *attrs* is read with as a synthesized register name
    (:func:`register_net`), or ``None`` for one that never names a register:
    a ``set_false_path`` object keeps its own *role* (#316,
    :data:`REGISTER_PINS`); a net-tying ``set_case_analysis`` object
    (:func:`ties_net`) and a clock's own object name the register's output
    pin (#403, :data:`REGISTER_OUTPUT_ROLES`), and so does a generated
    clock's ``-source`` object (#413), or its clock pin (#533)."""
    if kind is NodeKind.TIMING_CONSTRAINT and attrs.get("set_type") == "false_path":
        return role
    if kind is NodeKind.CLOCK:
        return MASTER_SOURCE_ROLE if role == MASTER_SOURCE_ROLE else "clock_source"
    if kind is NodeKind.TIMING_CONSTRAINT and ties_net(attrs):
        return "case_analysis"
    return None


def _names_register(step: str) -> bool:
    """Whether the last *step* of a path is a register's cell, maybe with its
    generate blocks (``gg.a_q_reg``, #476)."""
    return any(register_cell(name) is not None for name in (step, step.rsplit(".", 1)[-1]))


def register_object_hint(source: str, pattern: str) -> str:
    """The build-warning hint for a ``set_case_analysis`` (*source*
    ``"set_case_analysis"``), clock (``"sdc_clock"``) or generated clock's
    ``-source`` or same-clock (``"sdc_generated_clock"``,
    ``"sdc_same_clock"``, #413) object *pattern* that matches no net and
    reads as a synthesized register's cell or a pin those commands do not
    read (#403, :data:`REGISTER_OUTPUT_ROLES`): name its output pin, in the
    case *pattern* writes its own (#437). ``""`` for any other pattern."""
    role = "case_analysis" if source == "set_case_analysis" else "clock_source"
    known = (
        "set_case_analysis",
        "sdc_clock",
        "sdc_same_clock",
        "sdc_generated_clock",
        "sdc_clock_source",
    )
    pins = REGISTER_OUTPUT_ROLES[role] if source in known else None
    if pins is None:
        return ""
    parts = split_sdc_path(pattern)
    if _names_register(parts[-1]):
        cell, pin = pattern, ""
    elif (
        len(parts) >= 2
        and _names_register(parts[-2])
        and register_pin_name(parts[-1]) in _ALL_REGISTER_PINS - pins
    ):
        cell, pin = pattern[: -(len(parts[-1]) + 1)], parts[-1]
    else:
        return ""
    q = "q" if pin.islower() else "Q"
    out = f"{cell}/{q}"
    clock = source == "sdc_clock"
    # maybe a -source
    generated = source in ("sdc_same_clock", "sdc_generated_clock", "sdc_clock_source")
    if not pin:
        what = "a clock is defined on" if clock else "set_case_analysis takes"
        if generated:  # a -source; the register's output is often the clock itself (#533)
            return (
                f"; a generated clock names pins and ports, not a cell: name the register's clock"
                f" pin {f'{cell}/C'!r} for the clock it divides, or its output pin {out!r} for a"
                f" clock it drives"
            )
        return f"; {what} pins and ports, not a cell: name the register's output pin {out!r}"
    if register_pin_name(pin) == "QN":
        return (
            f"; {pin!r} is the register's inverted output, whose constant is not carried"
            f" back to {q!r}: name {out!r} with the opposite value"
        )
    if generated:
        return (
            f"; {pin!r} is an input pin of the register, which the graph does not hold:"
            f" name the net feeding {pin!r}, or the register's output pin {out!r} for a"
            f" clock the flop drives"
        )
    if clock:
        return (
            f"; {pin!r} is an input pin of the register, and a clock defined there reaches"
            f" that flop alone, which the graph does not hold: name the register's output"
            f" pin {out!r} for a clock the flop drives, or the net feeding {pin!r}"
        )
    return (
        f"; {pin!r} is an input pin of the register, and a constant there is not carried"
        f" through the flop: name its output pin {out!r} to tie the net it drives"
    )


def register_pin(pattern: str, sep: str = "/") -> str:
    """The pin of a ``get_pins`` register object (``a_q_reg/CLR`` ->
    ``CLR``), in upper case however *pattern* writes it (``a_q_reg/clr``,
    :func:`register_pin_name`, #437); ``""`` for a ``get_cells`` one
    (``a_q_reg``). Also recognizes Quartus ``:`` and custom hierarchy
    separators (#373)."""
    parts = split_sdc_path(pattern, sep)
    if len(parts) >= 2:
        leaf = parts[-1]
        cell = register_cell(leaf) is not None or any(ch in leaf for ch in "*?[")
        return register_pin_name(leaf) or ("" if cell else leaf)
    # Non-default separator (e.g. `u_top|u_sync|q_reg|D` from [sdc]): split
    # at the rightmost non-identifier, non-bracket character.
    for i in range(len(pattern) - 1, 0, -1):
        ch = pattern[i]
        if not (ch.isalnum() or ch in "_$[]()*?-"):
            return register_pin_name(pattern[i + 1 :])
    return ""


def object_path(query: str, pattern: str) -> list[str]:
    """The instance path of an SDC object, as the unit declaring its net sees
    it: a ``get_pins`` / ``get_nets`` path less its leaf (``u0/src_q`` ->
    ``[u0]``), a black-box pin (#271) less its cell too (``a/u_mmcm/CLKOUT0``
    -> ``[a]``: the net lives in the unit instantiating ``u_mmcm``), a
    register cell or pin (#316, :data:`REGISTER_QUERY`) less its cell and
    pin (``u0/a_q_reg/D`` -> ``[u0]``), an instance object (#329,
    :data:`INSTANCE_QUERY`) its whole path, the instance included (``u_sync``
    -> ``[u_sync]``), and no path for any other query."""
    if query == INSTANCE_QUERY:
        return pattern.split("/")
    if query in ("pins", "nets"):
        return pattern.split("/")[:-1]
    if query == BLACK_BOX_QUERY:
        return pattern.split("/")[:-2]
    if query == REGISTER_QUERY:
        parts = pattern.split("/")
        if names_register_pin(parts[-1]):
            parts = parts[:-1]
        return parts[:-1]
    return []


def names_several(pattern: str) -> bool:
    """Whether an SDC object *pattern* bound through an instance chain has a
    glob (``*``, ``?``, a class; an index or ``[*]`` is none, #474), in its
    instance path or in the net, register or pin after it. Pass 2, which
    knows where the path ends, marks the edge ``leaf_glob`` when only the
    latter has one (#477)."""
    text = pattern.replace("[*]", "").replace("(*)", "")
    return any(ch in without_indexes(text) for ch in "*?[")


def bound_chains(edges: Iterable[Mapping[str, Any]]) -> BoundChains:
    """:data:`BoundChains` of the attrs of the CONSTRAINS *edges* to one
    net. Shared by both builders."""
    out: dict[tuple[str, str], set[tuple[tuple[str, ...], bool]]] = defaultdict(set)
    for attrs in edges:
        if via := register_via(attrs):
            key = (str(attrs.get("query") or ""), str(attrs.get("pattern") or ""))
            out[key].add((via, bool(attrs.get("leaf_glob"))))
    return {key: sorted(found) for key, found in out.items()}


def object_nets(edges: Iterable[tuple[str, Mapping[str, Any]]]) -> ObjectNets:
    """:data:`ObjectNets` of the ``(net id, attrs)`` of the CONSTRAINS *edges*
    to a net. Shared by both builders."""
    out: dict[tuple[str, str], set[tuple[str, tuple[str, ...], bool]]] = defaultdict(set)
    for net, attrs in edges:
        key = (str(attrs.get("query") or ""), str(attrs.get("pattern") or ""))
        out[key].add((net, register_via(attrs), bool(attrs.get("leaf_glob"))))
    return {key: sorted(found) for key, found in out.items()}


def quartus_register_path(query: str, pattern: str) -> list[str]:
    """The instance path of a register object (:data:`REGISTER_QUERY`) whose
    steps are plain names or globs joined by ``/``, with a Quartus ``:``
    before its cell or pin only (#412: ``p1:a_q_reg``, ``m/p1/q_reg:D``);
    ``[]`` for any other object. Pass 2 binds it through ``via``, though its
    path is read as that of its ``/`` twin."""
    if query != REGISTER_QUERY:
        return []
    parts = split_sdc_path(pattern)
    cell = -2 if names_register_pin(parts[-1]) else -1
    path = parts[:cell]
    head = "/".join(path)
    return path if head and pattern.startswith(head) and ":" in pattern[len(head) :] else []


def black_box_pins(
    connections: Iterable[BlackBoxConnection],
    nets_named: Callable[[str, bool], Iterable[str]],
    hierarchy: Hierarchy,
) -> list[BlackBoxPin]:
    """The nets black-box port bindings name (#271), sorted.

    A vendor primitive or any other module the corpus does not parse is a
    stub, so its ports declare no net and pass 2 cannot resolve ``get_pins
    u_mmcm/CLKOUT0`` by its leaf. The instance's connection list still says
    which net the port is bound to: a binding to a plain identifier names the
    PORT/SIGNAL of that name declared in the nearest scope enclosing the
    instance (a generate block, then its module). An expression or a select
    names no whole net and is skipped. Shared by both builders, which only
    differ in how they list *connections*."""
    out: set[BlackBoxPin] = set()
    for inst, _inst_name, port, expr in connections:
        name = expr.strip()
        if not (name.isidentifier() or is_extended(name)):
            continue
        nets = sorted(set(nets_named(name, False)))
        if not nets:
            continue
        owner = {n: (hierarchy.declarers([n]).get(n) or [""])[0] for n in nets}
        scope = inst
        for _ in range(MAX_CONTEXT_DEPTH):
            parents = hierarchy.declarers([scope]).get(scope, [])
            if not parents:
                break
            scope = parents[0]
            here = [n for n in nets if owner[n] == scope]
            if here:
                out.update((inst, port, n) for n in here)
                break
    return sorted(out)


def graph_black_box_connections(g: nx.MultiDiGraph) -> list[BlackBoxConnection]:
    """:data:`BlackBoxConnection` rows of *g* (#271)."""
    rows: list[BlackBoxConnection] = []
    for inst, port, data in _edges(g, EdgeKind.CONNECTS):
        src, dst = g.nodes[inst], g.nodes[port]
        if (
            src["kind"] is NodeKind.INSTANCE
            and dst["kind"] is NodeKind.PORT
            and (dst.get("attrs") or {}).get("unresolved")
        ):
            rows.append(
                (inst, str(src["name"]), str(dst["name"]), str(data["attrs"].get("expr_text", "")))
            )
    return rows


def graph_sourceless_pins(g: nx.MultiDiGraph) -> list[tuple[str, str]]:
    """The ``(instance id, connection text)`` of each pin, named or by position, of
    the instances whose module is not in the sources."""
    return [
        (inst, str(data["attrs"].get("expr_text") or ""))
        for inst, target, data in _edges(g, EdgeKind.CONNECTS)
        if (g.nodes[target].get("attrs") or {}).get("unresolved")
    ]


class BlackBoxNets:
    """``pattern -> nets`` for SDC pin objects on black-box cells (#271).

    A pattern with an instance path (``a/u_mmcm/CLKOUT0``) names the nets
    bound to the ports matching its leaf (bit select dropped, a VHDL
    instance's in any case, #423) of the instances its cell path names, read
    as pass 2 reads any cell path (#416,
    :class:`hdl_kgraph.graph.cell_paths.CellPaths`): a cell in a generate
    scope only through it, an array or loop only with an index or a glob.
    The plain names above a :data:`BLACK_BOX_QUERY` net's cell are checked
    by the caller (:func:`object_path`). *pins* is called once, on the first
    pattern that has a path, and *paths* once, on the first that names a
    bound port."""

    def __init__(
        self,
        pins: Callable[[], list[BlackBoxPin]],
        paths: Callable[[], CellPaths],
        inactive: SdcInactive | None = None,
    ) -> None:
        #: What the objects do not name, and by which chains they do (#647).
        self.inactive = inactive or NO_INACTIVE
        self._pins = pins
        self._paths = paths
        self._ports: dict[str, list[tuple[str, str]]] | None = None  # port -> (inst, net)
        self._cells: CellPaths | None = None
        self._found: dict[str, list[BlackBoxNet]] = {}

    @property
    def cells(self) -> CellPaths:
        """The design's cell paths, as pass 2 reads them."""
        if self._cells is None:
            self._cells = self._paths()
        return self._cells

    def __call__(self, pattern: str) -> list[BlackBoxNet]:
        if pattern not in self._found:
            self._found[pattern] = self._lookup(pattern)
        return self._found[pattern]

    def named(self, pattern: str) -> list[BlackBoxNet]:
        """What the SDC objects *pattern* name, all together (#647)."""
        found = self.inactive.boxes.get(pattern)
        return self(pattern) if found is None else list(found)

    def _lookup(self, pattern: str) -> list[BlackBoxNet]:
        last = split_sdc_path(pattern)[-1]
        path, suffix = pattern[: -len(last) - 1], pattern[-len(last) - 1 :]
        if not path or not last:
            return []
        if self._ports is None:
            self._ports = defaultdict(list)
            for inst, port, net in self._pins():
                self._ports[port].append((inst, net))
        leaf = drop_bit_select(last)
        ports = [
            port
            for port in self._ports
            if sdc_step_matches(port, leaf, True) or sdc_step_matches(port, leaf, False)
        ]
        if not ports:
            return []
        cells = self.cells
        bound: dict[str, dict[str, bool]] = defaultdict(dict)  # inst -> net -> unclear
        for port in ports:
            nets: dict[str, list[str]] = defaultdict(list)
            for inst, net in self._ports[port]:
                if sdc_step_matches(port, leaf, cells.is_vhdl(inst)):
                    nets[inst].append(net)
            for inst, held in nets.items():
                unclear = cells.same_name(held)
                for net in held:
                    bound[inst][net] = bound[inst].get(net, False) or unclear
        return sorted(
            {
                BlackBoxNet(
                    net,
                    BLACK_BOX_QUERY if match.by_name else BLACK_BOX_CELL_QUERY,
                    register_via(match.attrs),
                    tuple(via_elements(match.attrs)),
                    unclear or cells.splits(match.inst, net, match.select),
                    bool(match.attrs) and not match.every and names_several(pattern),
                )
                for match in cells.matches(path, bound, leaf, suffix)
                for net, unclear in bound[match.inst].items()
            }
        )


class BlackBoxNet(NamedTuple):
    """One net an SDC pin object on a black-box cell names (#416)."""

    net: str
    #: :data:`BLACK_BOX_QUERY` when the path above the cell is plain names,
    #: checked by name, else :data:`BLACK_BOX_CELL_QUERY`.
    query: str = BLACK_BOX_QUERY
    #: The instances above the cell a :data:`BLACK_BOX_CELL_QUERY` path
    #: names, as :func:`register_via` gives a net's.
    via: tuple[str, ...] = ()
    #: The elements among them (:func:`via_elements`).
    elements: tuple[ElementSelect, ...] = ()
    #: The pin may not be on every net *net* stands for: the path names only
    #: some iterations of the generate loop that declares it, which the graph
    #: holds as one, or several blocks of the unit declare a net of its name.
    #: A false path on it is undecided, and any other object names nothing.
    part: bool = False
    #: Only the cell or the pin has a glob, not the instance path above them
    #: (#477), as a CONSTRAINS edge's ``leaf_glob`` says for a net's.
    leaf_glob: bool = False


#: The :class:`BlackBoxNets` lookup, as the shared readers take it.
BlackBoxLookup = Callable[[str], Iterable[BlackBoxNet]]


def has_object_path(pattern: object) -> bool:
    """Whether an SDC object *pattern* has an instance path, and so may name
    a black-box cell's pin (``u_bb/A``, Quartus ``u_bb:A``)."""
    return len(split_sdc_path(str(pattern))) > 1


def graph_black_box_nets(g: nx.MultiDiGraph, inactive: SdcInactive | None = None) -> BlackBoxNets:
    """:class:`BlackBoxNets` over a materialised graph, less the objects in
    *inactive* (:func:`named_boxes`)."""

    def paths() -> CellPaths:
        from hdl_kgraph.graph.cell_paths import graph_cell_paths  # builder imports us

        return graph_cell_paths(g)

    return BlackBoxNets(
        lambda: black_box_pins(
            graph_black_box_connections(g), graph_nets_named(g, any_case=False), GraphHierarchy(g)
        ),
        paths,
        inactive,
    )


def undecided_box(objects: SdcObjects, box: BlackBoxNet) -> bool:
    """Whether a false path on *box* cannot be applied (#416): it names only
    some copies of its net, which the graph (:attr:`BlackBoxNet.part`) or
    the analysis (:meth:`SdcObjects.element_exact`, #349) does not split."""
    return box.part or (
        any(ELEM_SEP in inst for inst in box.via) and not objects.element_exact(box.net, box.via)
    )


def decided_box_nets(black_box: BlackBoxLookup, objects: SdcObjects) -> BlackBoxLookup:
    """*black_box* less the nets a clock on them reaches no copy of, for the
    warning (:func:`clock_object_misses`): elements the analysis does not
    split name nothing, as a ``get_nets`` object's (#387, #388)."""
    return lambda pattern: [
        box
        for box in objects.boxes(pattern)
        if not box.via or objects.roots(box.net, box.query, pattern, box.via, strict=True)
    ]


def box_sdc_paths(
    rows: Iterable[tuple[str, str, BlackBoxNet]],
) -> tuple[list[tuple[str, str, str]], list[ElementSelect], list[tuple[str, str, tuple[str, ...]]]]:
    """The *objects*, *elements* and *chains* of :func:`sdc_paths` for
    black-box pin objects *rows* (:func:`black_box_objects`,
    :func:`black_box_constraint_objects`). Shared by both builders."""
    objects: list[tuple[str, str, str]] = []
    elements: list[ElementSelect] = []
    chains: list[tuple[str, str, tuple[str, ...]]] = []
    for _id, pattern, box in rows:
        objects.append((box.net, box.query, pattern))
        elements += box.elements
        chains += id_chain(box.net, box.query, box.via)
    return objects, elements, chains


def waiving_boxes(
    rows: Iterable[tuple[str, str, BlackBoxNet]],
    attrs_of: Callable[[str], Mapping[str, Any]],
    inactive: SdcInactive,
) -> list[tuple[str, str, str | tuple[str, ...]]]:
    """The :attr:`SdcPaths.waiving` entries of the black-box pins *rows* of the
    clocks and timing constraints with *attrs_of*. Shared by both builders."""
    paths = [
        row
        for row in rows
        if attrs_of(row[0]).get("set_type") == "false_path" or inactive.apart(row[0], row[1])
    ]
    objects, _elements, chains = box_sdc_paths(paths)
    return [*objects, *chains]


#: Cap on the instance chains :class:`SdcObjects` enumerates for one SDC
#: object (#262); past it the object names nothing (suppresses nothing).
MAX_SDC_CHAINS = 4096


def unindexed_array_step(step: str, arrayed: bool) -> bool:
    """Whether the SDC path step *step*, naming an instance that is an
    instance array when *arrayed*, names it with no index and no glob
    (``u`` for ``leaf u [1:0]``, #427). A timing tool names the elements of
    an array ``u[0]``, ``u[1]`` (Vivado) or ``u:0`` (Quartus), so such a step
    matches no element, as a plain step matches no instance of a generate
    scope (#401); ``u[*]``, ``u[1]`` and Quartus ``u:*`` are read by pass 2's
    step reader (#388), and a glob (``u*``, ``u_*``) still matches every
    element, as a timing tool's glob does. The brackets of a VHDL extended
    identifier (``\\g[0]\\``, #436) are no index. Shared by pass 2 and the
    analyses of both builders."""
    return arrayed and not any(ch in step for ch in ("*?" if is_extended(step) else "*?[("))


def sdc_step_matches(name: str, pattern: str, vhdl: bool) -> bool:
    """Whether the design name *name* matches *pattern*, one step or the
    leaf of an SDC object's path (an exact name or a glob). A step looked up
    in a VHDL unit (*vhdl*: the instance, net or port it names is declared in
    VHDL) matches in any case (#423): VHDL identifiers are case-insensitive
    (IEEE 1076 §15.4) and pass 1 lowercases them, so ``U_X/Y_Z/N`` names
    ``u_x/y_z/n``, as a generate label does (#352). An extended identifier
    (``\\N_Ext\\``) is case-sensitive, so it matches as written only
    (:func:`hdl_kgraph.names.vhdl_name_matches`, #436). Any other step (SV,
    Verilog) matches case-sensitively, so a path crossing languages reads
    only its VHDL steps in any case. An index (``u1[0]``) is never a glob
    class, so it does not match ``u10`` (#474): it matches a name that holds
    it, such as the SV escaped name ``\\u1[0]``, whose backslash is no part
    of the name (IEEE 1800 §5.6.1). Shared by pass 2 and the analyses of both
    builders."""
    if "[" in pattern and (literal := _literal_indexes(pattern)) != pattern:
        pattern = literal
        if not vhdl and name[:1] == "\\" and fnmatch.fnmatchcase(name[1:], pattern):
            return True
    if vhdl:
        return vhdl_name_matches(name, pattern)
    return fnmatch.fnmatchcase(name, pattern)


def sdc_flat_name_matches(names: Sequence[str], vhdl: Sequence[bool], pattern: str) -> bool:
    """:func:`sdc_step_matches` for the flattened name of an instance path:
    *names*, the flattened name of each of its instances (its generate blocks
    included), joined by ``_``. Each is compared by its own language (#479),
    *vhdl* saying which are declared in VHDL."""
    if len(set(vhdl)) == 1:
        return sdc_step_matches("_".join(names), pattern, vhdl[0])
    return mixed_name_matches(zip(names, vhdl, strict=True), _literal_indexes(pattern))


class _SdcChains:
    """The instance chains an SDC object's path is compared with (#262):
    shared by :class:`SdcObjects` and :func:`sdc_expansion_roots` (#279)."""

    def __init__(self, hierarchy: Callable[[], Hierarchy], name_of: Callable[[str], str]) -> None:
        self._hierarchy = hierarchy
        self._name_of: Callable[[str], str] = lambda inst: name_of(step_id(inst))  # #349
        self._cached: list[tuple[Hierarchy, _Tops]] = []
        self._scoped: dict[str, bool] = {}
        self._arrayed: dict[str, bool] = {}
        self._vhdl: dict[str, bool] = {}
        self._contents: dict[str, tuple[list[str], list[str]]] = {}

    def _lookup(self) -> tuple[Hierarchy, _Tops]:
        if not self._cached:
            h = self._hierarchy()
            self._cached.append((h, _Tops(h)))
        return self._cached[0]

    def _up(self, chain: InstancePath, depth: int, out: list[InstancePath]) -> None:
        """*chain* extended up through the hierarchy by *depth* instances, or
        until it reaches a top-level unit, into *out* (capped)."""
        h, tops = self._lookup()
        parents = h.instances_of([unit := tops.unit_of_instance(chain[0])]).get(unit, [])
        if depth <= 0 or not parents:
            out.append(chain)
            return
        for parent in parents:
            if len(out) > MAX_SDC_CHAINS:
                return
            self._up((parent, *chain), depth - 1, out)

    def _chains(self, starts: list[InstancePath], path: list[str]) -> list[InstancePath] | None:
        """Every instance chain *starts* stand for, as far up as *path* goes;
        ``None`` past :data:`MAX_SDC_CHAINS`."""
        out: list[InstancePath] = []
        for start in starts:
            if not start:
                out.append(start)
            else:
                self._up(start, len(path) - len(start), out)
            if len(out) > MAX_SDC_CHAINS:
                return None
        return out

    def too_many(self, target: str, path: list[str]) -> bool:
        """Whether the unit of the net *target* has more instance chains than are
        compared with *path*."""
        h, tops = self._lookup()
        unit = tops.unit_of_instance(target)
        return self._chains([(i,) for i in h.instances_of([unit]).get(unit, [])], path) is None

    def _in_scope(self, insts: Iterable[str]) -> bool:
        """Some of the instances *insts* is declared in a generate block of
        its unit (:meth:`Hierarchy.scoped`, #401); memoised."""
        ids = [step_id(inst) for inst in insts]
        fresh = sorted({i for i in ids if i not in self._scoped})
        if fresh:
            scoped = self._lookup()[0].scoped(fresh)
            self._scoped.update((i, i in scoped) for i in fresh)
        return any(self._scoped[i] for i in ids)

    def _in_array(self, insts: Iterable[str]) -> list[bool]:
        """Whether each of the instances *insts* is an instance array
        (:meth:`Hierarchy.arrayed`, #427); memoised."""
        ids = [step_id(inst) for inst in insts]
        fresh = sorted({i for i in ids if i not in self._arrayed})
        if fresh:
            arrayed = self._lookup()[0].arrayed(fresh)
            self._arrayed.update((i, i in arrayed) for i in fresh)
        return [self._arrayed[i] for i in ids]

    def _in_vhdl(self, insts: Iterable[str]) -> list[bool]:
        """Whether each of the instances *insts* is declared in a VHDL unit
        (:meth:`Hierarchy.vhdl`, #423); memoised."""
        ids = [step_id(inst) for inst in insts]
        fresh = sorted({i for i in ids if i not in self._vhdl})
        if fresh:
            vhdl = self._lookup()[0].vhdl(fresh)
            self._vhdl.update((i, i in vhdl) for i in fresh)
        return [self._vhdl[i] for i in ids]

    def _named(self, chain: InstancePath, path: list[str]) -> bool:
        """*chain* (top down) ends like *path*, all of *path* matched, a step
        naming a VHDL instance in any case (:func:`sdc_step_matches`, #423).
        An instance in a generate block is named by its scope too (``g.u``,
        ``g[0].u``, which pass 2 binds by id, #394), never by its name alone:
        a plain step does not match it (#401). Nor does a plain step match
        an instance array: a timing tool names its elements with an index
        (``u[0]``, ``u[*]``, Quartus ``u:*``), which pass 2 binds by id
        (#388), so ``u/a_q`` names no element (:func:`unindexed_array_step`,
        #427)."""
        if len(chain) < len(path):
            return False
        window = chain[len(chain) - len(path) :]
        names = [self._name_of(inst) for inst in window]
        return (
            all(map(sdc_step_matches, names, path, self._in_vhdl(window)))
            and not self._in_scope(window)
            and not any(map(unindexed_array_step, path, self._in_array(window)))
        )

    def _ends(self, chain: InstancePath, path: list[str], by_id: bool) -> bool:
        """*chain* ends with the instance ids *path* (*by_id*, #394) or like
        the names *path* (:meth:`_named`)."""
        return _ends_with(chain, tuple(path)) if by_id else self._named(chain, path)

    def _tops_of(self, chain: InstancePath, unit: str) -> frozenset[str]:
        tops = self._lookup()[1]
        return tops.of_instance(chain[0]) if chain else tops.of_unit(unit)

    def _split(
        self,
        chains: list[InstancePath],
        path: list[str],
        unit: str,
        by_id: bool = False,
        apart: bool = False,
    ) -> bool:
        """Some of *chains* match *path* and some do not, in one elaboration
        or, with *apart*, in any two (#584; *path* the instance ids a chain
        ends with when *by_id*, #394)."""
        hit: frozenset[str] = frozenset()
        miss: frozenset[str] = frozenset()
        for insts in chains:
            if self._ends(insts, path, by_id):
                hit |= self._tops_of(insts, unit)
            else:
                miss |= self._tops_of(insts, unit)
        return bool(hit and miss if apart else hit & miss)

    def expansion_roots(
        self,
        target: str,
        path: list[str],
        unit: str = "",
        by_id: bool = False,
        apart: bool = False,
    ) -> set[str]:
        """The modules to analyse per instance path so that the copies of
        the unexpanded net *target* tell the instances *path* names from
        those it does not (#279); empty when the object is not ambiguous.
        *unit*, when given, is the unit whose instances are told apart in
        place of *target*'s (an instance object's module, #329).

        *target*'s unit is analysed once for every chain it stands for; when
        *path* names some of them and not others in one elaboration,
        :meth:`SdcObjects.roots` could not apply it. Each named chain is
        expanded from the deepest instance whose chain, as a copy, is no
        longer split (the chain's first instance at worst), so a module
        instantiated twice under a unique parent is expanded alone. With
        *by_id*, *path* is the instance ids a chain ends with (#394), not
        their names. With *apart* (a false path's object, #584) the other
        instances may be under other top-level units, too.
        """
        h, tops = self._lookup()
        unit = unit or tops.unit_of_instance(target)
        outside: list[InstancePath] = [(inst,) for inst in h.instances_of([unit]).get(unit, [])]
        chains = self._chains(outside, path) if outside else None
        if not chains or not self._split(chains, path, unit, by_id, apart):
            return set()
        starts: set[str] = set()
        for insts in chains:
            if not self._ends(insts, path, by_id):
                continue
            for j in range(len(insts) - 1, -1, -1):
                above = self._chains([insts[j:]], path)
                if above is not None and not self._split(above, path, unit, by_id, apart):
                    starts.add(insts[j])
                    break
        targets = h.targets(sorted(starts))
        return {module for inst in starts for module in targets.get(inst, [])}

    def _unit_contents(self, unit: str) -> tuple[list[str], list[str]]:
        """The processes and instances *unit* (with its architectures)
        declares, through its generate blocks; memoised."""
        if unit not in self._contents:
            h, _tops = self._lookup()
            scopes = [unit, *h.implementers([unit]).get(unit, [])]
            visited = set(scopes)
            procs: list[str] = []
            insts: list[str] = []
            level = scopes
            while level:
                kids = h.children(sorted(level))
                fresh = sorted({k for scope in level for k in kids.get(scope, [])} - visited)
                visited.update(fresh)
                kinds = h.kinds(fresh)
                level = []
                for kid in fresh:
                    kind = kinds.get(kid)
                    if kind == NodeKind.PROCESS.value:
                        procs.append(kid)
                    elif kind == NodeKind.INSTANCE.value:
                        insts.append(kid)
                    elif kind not in (NodeKind.PORT.value, NodeKind.SIGNAL.value):
                        level.append(kid)  # a generate block, ...
            self._contents[unit] = (procs, insts)
        return self._contents[unit]

    def used_elsewhere(self, path: list[str], unit: str, by_id: bool = False) -> bool:
        """Whether a module under the instances of *unit* that *path* names (as
        in :meth:`expansion_roots`) is also one of a top-level unit that has
        none of those: analysed once, its crossings there would be those the
        path names (#584)."""
        h, tops = self._lookup()
        chains = self._chains([(inst,) for inst in h.instances_of([unit]).get(unit, [])], path)
        named = [c for c in chains or () if self._ends(c, path, by_id)]
        if not named:
            return False
        held = frozenset().union(*(self._tops_of(chain, unit) for chain in named))
        seen, todo = {unit}, [unit]
        while todo:
            _procs, insts = self._unit_contents(todo.pop())
            for found in h.targets(insts).values():
                fresh = [below for below in found if below not in seen]
                if any(tops.of_unit(below) - held for below in fresh):
                    return True
                seen.update(fresh)
                todo.extend(fresh)
        return False


#: A ``set_false_path`` instance object (#329, #343): ``(instance id, via,
#: element)``, *via* the instances above it that a ``get_cells`` path names
#: (outermost first; empty for a leaf name), *element* when the path names
#: only some elements of an instance array or iterations of a generate loop
#: (the CONSTRAINS edge's ``via`` / ``element`` attrs, from pass 2). An
#: instance the path names some elements of is a keyed id
#: (:func:`keyed_id`, #349) in *via* or as the instance id.
CellObject = tuple[str, tuple[str, ...], bool]


def _keyed_chain(chain: list[str], attrs: Mapping[str, Any]) -> list[str]:
    """*chain* (the instances an edge's path names, outermost first) with
    each instance the path names some elements of keyed by them (#349:
    the edge's ``selects``, one per instance, ``[key, label, count]`` or
    ``null``)."""
    selects = attrs.get("selects") or ()
    if len(selects) != len(chain):
        return chain
    pairs = zip(chain, selects, strict=True)
    return [keyed_id(inst, str(sel[0])) if sel else inst for inst, sel in pairs]


def select_elements(chain: list[str], attrs: Mapping[str, Any]) -> list[ElementSelect]:
    """The :data:`ElementSelect` of each element an edge's path names
    (#349, #371, :attr:`SdcPaths.elements`): *chain* the instances it names,
    outermost first."""
    selects = attrs.get("selects") or ()
    if len(selects) != len(chain):
        return []
    out: list[ElementSelect] = []
    for inst, sel in zip(chain, selects, strict=True):
        if not sel:
            continue
        ranges = tuple((int(lo), int(hi)) for lo, hi in sel[2])
        if len(sel) >= 4 and sel[3] is not None:
            valid = tuple(tuple(int(i) for i in row) for row in sel[3])
            out.append((inst, str(sel[0]), str(sel[1]), ranges, valid))
        else:
            out.append((inst, str(sel[0]), str(sel[1]), ranges))
    return out


def cell_chain(target: str, attrs: Mapping[str, Any]) -> list[str]:
    """The instances a CONSTRAINS edge to the INSTANCE *target* names,
    outermost first: its ``via`` and *target* (#343)."""
    return [*(str(v) for v in attrs.get("via") or ()), target]


def cell_object(target: str, attrs: Mapping[str, Any]) -> CellObject:
    """The :data:`CellObject` of a CONSTRAINS edge to the INSTANCE *target*
    with edge *attrs* (#343), its element instances keyed (#349)."""
    chain = _keyed_chain(cell_chain(target, attrs), attrs)
    return (chain[-1], tuple(chain[:-1]), bool(attrs.get("element")))


def _every_element_step(query: str, pattern: str) -> bool:
    """Whether the instance path of *pattern* has a ``[*]`` / ``(*)`` step
    (``u[*]/a_q``, ``g[*].u/a_q``, ``u_arr[*]/q_reg``, #388): it names every
    element of an array or iteration of a loop, as Quartus ``u:*:a_q`` does,
    so several copies in one elaboration are all named. A ``[*]`` bit
    select of the leaf (``q_reg[*]``) is no such step, but one inside it is, of
    an instance folded into the name (``m_u[*]_a_q``, #530)."""
    parts = split_sdc_path(pattern)
    tail = 1
    if query == BLACK_BOX_CELL_QUERY or (query == REGISTER_QUERY and names_register_pin(parts[-1])):
        tail = 2  # a pin: ``u_arr[*]/q_reg/D``, ``g1.u/u_bb[*]/A``
    steps = [*parts[:-tail], *map(drop_bit_select, parts[-tail:])]
    return any("[*]" in part or "(*)" in part for part in steps)


def register_via(attrs: Mapping[str, Any]) -> tuple[str, ...]:
    """The instance chain a CONSTRAINS edge's *attrs* name a net through
    (#350, #373): its ``via``, outermost first, down to the instance whose
    unit declares the net; empty for one read by name (#316). An instance
    the path names some elements of is keyed (#349)."""
    if not attrs.get("via"):
        return ()
    return tuple(_keyed_chain([str(v) for v in attrs.get("via") or ()], attrs))


def register_via_pattern(
    pattern: str,
    via: tuple[str, ...],
    name_of: Callable[[str], str],
    query: str = REGISTER_QUERY,
) -> str:
    """The object *pattern* with its instance path read as the names of its
    *via* chain (#350, #373), as :func:`object_path` reads it for the
    expansion (#279): ``u_top/u_arr[1]/q_reg`` -> ``u_top/u_arr/q_reg``;
    *pattern* itself when *via* is empty."""
    if not via:
        return pattern
    names = [name_of(step_id(inst)) for inst in via]
    parts = split_sdc_path(pattern)
    if query != REGISTER_QUERY:
        return "/".join([*names, parts[-1]])
    if len(parts) >= 2 and names_register_pin(parts[-1]):
        cell = "/".join(parts[-2:])
    elif len(parts) >= 2 or register_cell(parts[-1]) is not None:
        cell = parts[-1]
    else:
        cell = "r_reg"
    return "/".join([*names, cell])


def cell_object_path(pattern: str, obj: CellObject, name_of: Callable[[str], str]) -> str:
    """The instance-name path an instance object stands for, as
    :func:`object_path` reads it for the expansion (#279): its *pattern*
    for a plain leaf name or leaf glob matching the target's name
    (``u_sync``, ``u_s*``, ``u_[ab]``), else the names of its ``via``
    instances and its own (``u_top/u_sync`` for ``u_top/gen_blk[0].u_sync``,
    ``u_arr`` for ``u_arr[*]`` / ``u_arr[1]``, ``u_sync`` for
    ``gen_blk[*].u_sync``, #343, #366)."""
    target, via, part = obj
    leaf = name_of(step_id(target))
    if (
        not via
        and not part
        and not any(ch in pattern for ch in "/.")
        and drop_bit_select(pattern) == pattern
        and fnmatch.fnmatchcase(leaf, pattern)
    ):
        return pattern
    return "/".join(name_of(step_id(inst)) for inst in (*via, target))


class PinPath(NamedTuple):
    """One pin of a hierarchical instance (:func:`hier_pin`) a false path
    object names, as a point the crossings' paths pass (:func:`_pin_state`,
    #429; :func:`_through_pins_state`, #515): the alias-*root* of its net, the processes
    and select links surely (*under*) and only maybe (*maybe*) inside the
    instance (:meth:`SdcObjects.processes`), the ``(port, alias-root)`` of the
    instance's *other* ports (where a path may leave or enter it too), whether
    it stands for a *single* instance (not every element of an array analysed
    once), the *port* itself (its per-instance copy), and its *direction*
    (``"input"``, ``"output"``, or ``"inout"`` for any other)."""

    root: str
    under: frozenset[str]
    maybe: frozenset[str]
    others: frozenset[tuple[str, str]]
    single: bool
    port: str
    direction: str = "input"
    #: The processes of the instance's own unit (#430), some of them maybe.
    own: frozenset[str] = frozenset()


def _ends_with(chain: InstancePath, steps: tuple[str, ...]) -> bool:
    """*chain* (top down) ends with the instances or keyed elements *steps*
    (:func:`step_is`, #349)."""
    n = len(steps)
    return len(chain) >= n and all(map(step_is, chain[len(chain) - n :], steps))


def _passes(chain: InstancePath, inst: str, via: tuple[str, ...]) -> bool:
    """*chain* (top down) passes *inst* right below the instances *via*
    (each an instance or a keyed element, #349)."""
    base = step_id(inst)
    return any(
        step_id(here) == base and _ends_with(chain[: k + 1], (*via, inst))
        for k, here in enumerate(chain)
    )


#: How an instance chain reads (:meth:`SdcObjects._spelling`): the unit it
#: starts in, and the name and generate blocks of each step.
_Spelling = tuple[str, tuple[tuple[str, tuple[str, ...]], ...]]


#: The indexes at the end of an SDC pattern: ``ck[1]``, ``u0/ck_reg[1]/Q``.
_ONE_BIT_RE = re.compile(r"[^\[\]/*?\s]((?:\[\d+\])+)(?P<pin>/\w+)?[\s})]*$")


def bit_select(query: str, pattern: str) -> str:
    """The bit of a vector (``[1]``) that the SDC object ``query pattern`` names,
    ``""`` when it names no single one (#661)."""
    found = _ONE_BIT_RE.search(pattern)
    if found is None or (found["pin"] and query not in REGISTER_QUERIES):
        return ""  # ``u_arr[1]/ck``: an element of an instance array
    return found[1]


#: A copy of a net that an SDC object names, the tops of the chains it names, and these.
KeptCopy = tuple[str, frozenset[str], list[InstancePath]]


class SdcObjects(_SdcChains):
    """The per-instance copies (#180) an SDC object names (#262).

    Pass 2 resolves an SDC object to a module-level net by its leaf name
    (``get_pins u0/src_q`` -> ``xsub.src_q``). Where the module is expanded
    per instance path, that net stands for several copies, possibly in
    different domains; a clock or a timing exception on the object must
    reach only the copies the object names, or a ``set_false_path`` on one
    instance hides the crossing of every other.

    For a ``get_pins`` / ``get_nets`` path (``u0/src_q``), each copy's
    instance chain (its instance path, extended up through the hierarchy
    as far as the pattern goes) must end like the pattern's path:
    instance-name globs compared from the leaf up, the first instance of
    the pattern under any parent (SDC paths are relative to the current
    design), as :func:`case_analysis_ties` reads a path. A copy is kept
    when some chain it stands for matches; an object with no path keeps
    every copy. Then, with the error on the safe side (report too much):

    * a kept copy that also stands for an instance the path does not name
      in the same elaboration (:class:`_Tops`; a module analysed once for
      two instances, ``u0`` named, ``u1`` not) is dropped, for a false path
      (not *strict*) also in another elaboration (#584). Since #279 the
      clock and RDC views expand such a module for the object
      (:func:`sdc_expansion_roots`), so this is left for an expansion over
      the #180 budget;
    * two kept copies in one elaboration, for an instance path with no glob
      (or no path, without ``-hierarchical``, #582), mean the object names
      one of them and we cannot tell which: the object names nothing. So do
      two nets of different modules that one instance path reaches
      (``-hierarchical p/q_reg`` with a ``p`` of ``leaf`` and one of ``other``,
      #521, :meth:`fits_others`; without ``-hierarchical`` the ``p`` at the top
      level is the one, :func:`low_objects`, #647). A glob in the net's own name does not
      change that (#477: ``{u:a_*}``, ``u_a_*_reg``), nor does pass 2 having
      bound the object through several chains (a ``u`` in two modules,
      :meth:`_names_one`).

    A net with no path and one copy, or a design with no expansion and no
    path, keeps the single answer it always had. *hierarchy* is only
    called when a net has a path or several copies. *black_box* reads the
    pins on black-box cells, which have no edge (#271). Shared by the
    NetworkX and SQL paths.
    """

    def __init__(
        self,
        view: AliasView,
        hierarchy: Callable[[], Hierarchy],
        name_of: Callable[[str], str],
        black_box: BlackBoxLookup | None = None,
    ) -> None:
        super().__init__(hierarchy, name_of)
        self._view = view
        self._black_box = black_box
        self._bound: dict[str, BoundChains] = {}  # by net
        #: :meth:`_kept_chains` by its arguments.
        self._kept_copies: dict[
            tuple[str, tuple[str, ...], bool, bool, bool], list[KeptCopy] | None
        ] = {}
        self._held: dict[tuple[str, tuple[str, ...]], frozenset[str]] = {}
        self._nets: ObjectNets | None = None  # by object, read once
        self._every: frozenset[tuple[str, str]] | None = None  # read once
        #: :meth:`_object_places` by object, then by module.
        self._places: dict[tuple[str, str], dict[str, dict[_Spelling, frozenset[str]]]] = {}
        self._spelt: dict[tuple[str, ...], _Spelling] = {}  # by chain
        self._processes: dict[frozenset[CellObject], tuple[frozenset[str], frozenset[str]]] = {}
        #: The view's select links by the module copies (an instance path, or
        #: the unit of a module analysed once) of their two nets, and one net
        #: of each copy; read once (:meth:`_links_inside`).
        self._link_places: dict[tuple[str | InstancePath, str | InstancePath], list[str]] | None = (
            None
        )
        self._place_net: dict[str | InstancePath, str] = {}

    def processes(
        self, instances: Iterable[str | CellObject]
    ) -> tuple[frozenset[str], frozenset[str]]:
        """The processes under the INSTANCE nodes *instances* (#329), as the
        analyses name them (a per-instance copy where the module is
        expanded, #180): ``(under, maybe)``. A process declared in the
        modules they instantiate, transitively, is *under* them when every
        instance chain it stands for passes through one of them; *maybe* when
        only some do (a module analysed once for an instance named and one
        not, past the #279 expansion; the other may be under another top-level
        unit, #521, #584), or the chains
        are past :data:`MAX_SDC_CHAINS`. An instance named by a path
        (:data:`CellObject`, #343) is passed only on the chains that reach
        it through its ``via`` instances; one named as an element of an
        array or loop is passed only through that element's step where the
        analysis splits it (#349, :meth:`decided`), and makes its processes
        *maybe* at best where it does not. Memoised; shared by both builders."""
        insts = frozenset(i if isinstance(i, tuple) else (i, (), False) for i in instances)
        if insts in self._processes:
            return self._processes[insts]
        h, tops = self._lookup()
        found: set[str] = set()
        seen: set[str] = set()
        todo = sorted({step_id(inst) for inst, _via, _part in insts})
        while todo:
            inst = todo.pop()
            if inst in seen:
                continue
            seen.add(inst)
            for unit in h.targets([inst]).get(inst, []):
                procs, kids = self._unit_contents(unit)
                found.update(procs)
                todo.extend(kids)
        under: set[str] = set()
        maybe: set[str] = set()
        states: dict[str | InstancePath, int] = {}  # one per copy of a module (#429)
        for proc in sorted(found):
            for pid in self._view.process_copies(proc):
                place = ctx_path(pid) or tops.unit_of_instance(pid)
                if place not in states:
                    states[place] = self._inside(pid, insts)
                state = states[place]
                if state == MATCH:
                    under.add(pid)
                elif state == UNDECIDED:
                    maybe.add(pid)
        out = (frozenset(under), frozenset(maybe))
        self._processes[insts] = out
        return out

    def _inside(self, pid: str, objs: frozenset[CellObject]) -> int:
        """Whether the process *pid* is under one of the instance objects
        *objs* (#329): :data:`MATCH` when every chain it stands for passes
        through one, :data:`UNDECIDED` when only some
        do or it is under an element object (#343), :data:`NO_MATCH` when
        none does."""
        exact = [(inst, via) for inst, via, part in objs if not part or self.decided(inst, *via)]
        state = self._inside_of(pid, exact) if exact else NO_MATCH
        part = [
            (step_id(inst), tuple(map(step_id, via)))
            for inst, via, part in objs
            if part and not self.decided(inst, *via)
        ]
        if state != MATCH and part and self._inside_of(pid, part) != NO_MATCH:
            return UNDECIDED
        return state

    def decided(self, *chain: str) -> bool:
        """Whether every keyed element (:func:`keyed_id`) among the instances
        *chain* has its own step in the analysis (#349), so an object naming
        them is matched exactly; False when none is keyed (an element object
        whose keys pass 2 did not record) or one is not split."""
        keyed = [inst for inst in chain if ELEM_SEP in inst]
        ctx = self._view.contexts
        return bool(keyed) and ctx is not None and all(map(ctx.has_element, keyed))

    def _inside_of(self, pid: str, objs: list[tuple[str, tuple[str, ...]]]) -> int:
        """:meth:`_inside` for ``(instance, via)`` objects, as one set."""
        h, tops = self._lookup()
        ctx = self._view.contexts
        path = ctx_path(pid)

        def passes(chain: InstancePath) -> bool:
            return any(_passes(chain, inst, via) for inst, via in objs)

        if path is not None:
            if passes(path):
                return MATCH
            starts: list[InstancePath] = [path]
        else:
            unit = tops.unit_of_instance(pid)
            starts = [
                (inst,)
                for inst in h.instances_of([unit]).get(unit, [])
                if ctx is None or inst not in ctx.owner
            ]
        chains: list[InstancePath] = []
        for start in starts:
            self._up(start, MAX_CONTEXT_DEPTH, chains)
            if len(chains) > MAX_SDC_CHAINS:
                return UNDECIDED
        named = [passes(chain) for chain in chains]
        if not any(named):
            return NO_MATCH
        return MATCH if all(named) else UNDECIDED

    def roots(
        self,
        target: str,
        query: str,
        pattern: str,
        via: tuple[str, ...] = (),
        strict: bool = False,
    ) -> set[str]:
        """The alias-roots of the copies of *target* the object ``query
        pattern`` names. A register name pass 2 bound through an instance
        chain (#350: the edge's ``via``, the instances down to the one whose
        unit declares *target*) names the copies whose instance chain ends
        with *via*, in place of reading the path's names. Where *via* names
        some elements of an array or loop the analysis does not split
        (:meth:`decided`), it names every element's copies, for the caller
        to leave undecided (#349), or nothing with *strict* (a clock's
        object, #387).

        A :data:`REGISTER_CLOCK_QUERY` object names the net that clocks the
        register, in the same copies (#533): nothing when the processes that
        drive it have several clock candidates."""
        view = self._view
        if register := _REGISTER_OF.get(query):
            copies = self._named_copies(target, register, pattern, via, strict)
            return {view.find(clock) for copy in copies for clock in self._clock_copy(target, copy)}
        named = self._named_copies(target, query, pattern, via, strict)
        select = bit_select(query, pattern)
        return {view.find(bit) for net in named for bit in view.bits_of(net, select, not strict)}

    def _clock_copy(self, net: str, copy: str) -> list[str]:
        """The net, or the bit of one (#661), that clocks the register *net*, in
        the module copy that holds *copy* of it (#533)."""
        edges = self._lookup()[0].clocks_of(net)
        if (bits := self._view.bits) is not None:
            edges = [each for proc, clock in edges for each in bits.edge(proc, clock, True)]
        clocks = sorted({clock for _proc, clock in edges})
        ctx, path = self._view.contexts, ctx_path(copy)
        if len(clocks) != 1:
            return []
        if ctx is None or (owner := ctx.module_of(clocks[0])) is None:
            return clocks
        if owner != ctx.owner.get(net):
            return []  # of another module: which copy of it?
        return clocks if path is None else [ctx_id(clocks[0], path)]

    def _named_copies(
        self, target: str, query: str, pattern: str, via: tuple[str, ...], strict: bool = False
    ) -> list[str]:
        """The copies of *target* whose alias-roots :meth:`roots` gives."""
        chain = via
        if not self.decided(*via):
            if strict and any(ELEM_SEP in inst for inst in via):
                return []
            via = tuple(map(step_id, via))  # an element not split (#349)
        path = list(via) if via else object_path(query, pattern)
        kept = self._kept(target, path, bool(via), apart=not strict)
        if kept is None:
            return self._copies(target)
        if via:
            one, others = self._names_one(target, query, pattern, chain)
        else:
            one, others = not any(ch in "".join(path) for ch in "*?["), []
        if one and len(kept) > 1 and not object_path(query, pattern):
            one = not self._every_level(query, pattern)
        if one:
            seen: set[str] = set()
            for _copy, held in kept:
                if seen & held:
                    return []  # two copies in one elaboration: which one?
                seen |= held
            if any(seen & self._held_through(target, other) for other in others):
                return []  # nor which of the chains pass 2 found (#477)
            if self.fits_others(target, query, pattern, chain):
                return []  # nor which module's net (#521)
        return [copy for copy, _held in kept]

    def boxes(self, pattern: str) -> Iterable[BlackBoxNet]:
        """The nets the objects *pattern* on a black-box cell's pin name."""
        if isinstance(self._black_box, BlackBoxNets):
            return self._black_box.named(pattern)
        return self._black_box(pattern) if self._black_box else ()

    def names_registers(self, pattern: str) -> bool:
        """Whether the register pin *pattern* may name several registers of one
        elaboration: it has a glob or ``-hierarchical`` (#533)."""
        several = "*" in pattern or names_several(pattern)
        return several or any(self._every_level(query, pattern) for query in REGISTER_QUERIES)

    def _every_level(self, query: str, pattern: str) -> bool:
        """Whether the object has ``-hierarchical``: without a path it then names
        the net in every instance (#582)."""
        if self._every is None:
            self._every = self._lookup()[0].every_level()
        return (query, pattern) in self._every

    def copy_paths(
        self, pattern: str, nets: Iterable[tuple[str, str, tuple[str, ...]]]
    ) -> list[str]:
        """How to name each copy the object *pattern* fits (#532), when it
        names one instance and fits several in one elaboration: the full
        paths, sorted; ``[]`` otherwise. *nets* are the ``(net, query, via)``
        pass 2 bound it to. Shared by both builders."""
        by_top: dict[str, set[str]] = defaultdict(set)
        h, tops = self._lookup()
        nets = sorted(nets)
        parts = split_sdc_path(pattern)
        for target, query, via in nets:
            path = tuple(map(step_id, via)) or tuple(object_path(query, pattern))
            if not path:
                continue
            if not self._one_instance(target, query, pattern, via):
                return []
            unit = self._unit_of(target)
            chains: list[InstancePath] = []
            for inst in h.instances_of([unit]).get(unit, []):
                self._up((inst,), MAX_CONTEXT_DEPTH, chains)
            n = 2 if query == REGISTER_QUERY and names_register_pin(parts[-1]) else 1
            leaf = parts[-n:]
            if len(parts) - n < len(path):  # a flattened name: one net it stands for
                name = self._name_of(target)
                if name != min(self._name_of(net) for net, _query, _via in nets):
                    continue
                leaf[0] = f"{name}_reg" if query == REGISTER_QUERY else name
            for insts in chains:
                if _ends_with(insts, path) if via else self._named(insts, list(path)):
                    infos = h.step_infos(insts)
                    steps = (".".join([*infos[i][4], infos[i][0]]) for i in insts)
                    text = "/".join([*steps, *leaf])
                    for top in tops.of_instance(insts[0]):
                        by_top[top].add(text)
        return sorted(set().union(*(paths for paths in by_top.values() if len(paths) > 1)))

    def fits_others(self, target: str, query: str, pattern: str, via: tuple[str, ...] = ()) -> bool:
        """Whether the instance path of the object ``query pattern``, which
        names one instance, also reaches a net of another module than
        *target*'s in the same elaboration (#521): ``-hierarchical p/q_reg`` with
        ``leaf p`` in ``v`` and ``other p`` in ``w``. Pass 2 binds the object to a net
        of each. An `` `ifdef `` or ``if``-generate alternative of the same
        path is no other instance (:meth:`_spelling`). ``False`` for an object
        with no path or with a glob in it."""
        if not via and not object_path(query, pattern):
            return False
        places = self._object_places(query, pattern)
        unit = self._unit_of(target)
        if not (set(places) - {unit}) or not self._one_instance(target, query, pattern, via):
            return False
        mine = self._reached(target, query, pattern, via)
        return any(
            here != there and tops & held
            for other, reached in places.items()
            if other != unit
            for there, held in reached.items()
            for here, tops in mine.items()
        )

    def _object_places(
        self, query: str, pattern: str
    ) -> dict[str, dict[_Spelling, frozenset[str]]]:
        """:meth:`_reached` of every net the object is bound to, by the module
        declaring it; empty when one module declares them all. Memoised."""
        key = (query, pattern)
        if key not in self._places:
            if query in (BLACK_BOX_QUERY, BLACK_BOX_CELL_QUERY):
                boxes = self.boxes(pattern)
                nets = [(b.net, b.via, b.leaf_glob) for b in boxes if b.query == query]
            else:
                if self._nets is None:
                    self._nets = self._lookup()[0].object_nets()
                nets = self._nets.get(key, [])
            out: dict[str, dict[_Spelling, frozenset[str]]] = defaultdict(dict)
            if len({self._unit_of(net) for net, _via, _glob in nets}) > 1:
                for net, via, _glob in nets:
                    if self._one_instance(net, query, pattern, via):
                        found = out[self._unit_of(net)]
                        for read, tops in self._reached(net, query, pattern, via).items():
                            found[read] = found.get(read, frozenset()) | tops
            self._places[key] = dict(out)
        return self._places[key]

    def _one_instance(self, target: str, query: str, pattern: str, via: tuple[str, ...]) -> bool:
        """Whether the object names one instance: no glob in its path."""
        if via:
            return self._names_one(target, query, pattern, via)[0]
        return not any(ch in "".join(object_path(query, pattern)) for ch in "*?[")

    def _unit_of(self, target: str) -> str:
        """The module (entity) that declares the net *target*."""
        ctx = self._view.contexts
        if ctx is not None and target in ctx.owner:
            return ctx.owner[target]
        return self._lookup()[1].unit_of_instance(target)

    def _reached(
        self, target: str, query: str, pattern: str, via: tuple[str, ...]
    ) -> dict[_Spelling, frozenset[str]]:
        """How the instance paths by which the object reaches *target* read
        (:meth:`_spelling`), each with the top-level units it is under."""
        ids = tuple(via if self.decided(*via) else map(step_id, via))
        path = ids or tuple(object_path(query, pattern))
        out: dict[_Spelling, frozenset[str]] = {}
        unit = self._unit_of(target)
        for _copy, _held, chains in self._kept_chains(target, list(path), bool(via)) or []:
            for insts in chains:
                read = self._spelling(insts[len(insts) - len(path) :])
                out[read] = out.get(read, frozenset()) | self._tops_of(insts, unit)
        return out

    def _names_one(
        self, target: str, query: str, pattern: str, via: tuple[str, ...]
    ) -> tuple[bool, list[tuple[str, ...]]]:
        """Whether the object ``query pattern`` pass 2 bound to *target*
        through *via* names one instance: no glob, ``[*]`` or ``:*`` in its
        instance path, though its net, register or pin may have one (#477:
        the edge's ``leaf_glob``); and the other instance chains it was bound
        to *target* through. An `` `ifdef `` or ``if``-generate alternative
        of the same path is no other instance."""
        bound = self._bound_through(target, query, pattern)
        text = pattern
        if steps := quartus_register_path(query, pattern):
            path = list(map(step_id, via))
            names = [self._name_of(inst) for inst in path]
            if len(names) == len(steps) and all(
                map(sdc_step_matches, names, steps, self._in_vhdl(path))
            ):
                text = "".join(steps)  # as `/` reads: the cell's glob is no step's (#412)
        plain = not names_several(text) and not _every_element_step(query, pattern)
        if not plain and not dict(bound).get(via):
            return False, []
        others = [v for v, leaf_glob in bound if v != via and (plain or leaf_glob)]
        return True, [v for v in others if self._spelling(v) != self._spelling(via)]

    def _bound_through(
        self, target: str, query: str, pattern: str
    ) -> list[tuple[tuple[str, ...], bool]]:
        """The instance chains the object ``query pattern`` is bound to *target*
        through (:data:`BoundChains`)."""
        if query == BLACK_BOX_CELL_QUERY:
            boxes = self.boxes(pattern)
            return [(b.via, b.leaf_glob) for b in boxes if b.net == target and b.query == query]
        if target not in self._bound:
            self._bound[target] = self._lookup()[0].bound_chains(target)
        return self._bound[target].get((query, pattern), [])

    def _below_too(self, target: str, query: str, pattern: str, via: tuple[str, ...]) -> bool:
        """Whether instances of the names of *via* lead to *target* from another
        unit, too, that the object ``query pattern`` does not name: only what is
        further down than the one it does (:func:`low_objects`, #647)."""
        path = list(map(step_id, via))
        unit = self._unit_of(target)
        insts = self._lookup()[0].instances_of([unit]).get(unit, [])
        bound = {tuple(map(step_id, v)) for v, _g in self._bound_through(target, query, pattern)}
        start, read = self._spelling(tuple(path))
        return any(
            chain not in bound and there != start and steps == read
            for chain in self._chains([(inst,) for inst in insts], path) or ()
            for there, steps in [self._spelling(chain)]
        )

    def _spelling(self, via: tuple[str, ...]) -> _Spelling:
        """The unit the instance chain *via* starts in, and how its steps
        read: alternatives of one instance are the same. Memoised."""
        if via not in self._spelt:
            h, tops = self._lookup()
            ids = list(map(step_id, via))
            infos = h.step_infos(ids)
            self._spelt[via] = (
                tops.unit_of_instance(ids[0]),
                tuple((infos[i][0], tuple(infos[i][4])) if i in infos else (i, ()) for i in ids),
            )
        return self._spelt[via]

    def _held_through(self, target: str, via: tuple[str, ...]) -> frozenset[str]:
        """The top-level units of the copies of *target* the instance chain
        *via* names (:meth:`_kept`). Memoised."""
        key = (target, via)
        if key not in self._held:
            path = list(via if self.decided(*via) else map(step_id, via))
            kept = self._kept(target, path, True) or []
            self._held[key] = frozenset().union(*(held for _copy, held in kept))
        return self._held[key]

    def pin_paths(
        self,
        target: str,
        query: str,
        pattern: str,
        via: tuple[str, ...] = (),
        direction: str = "input",
    ) -> list[PinPath]:
        """The pins of hierarchical instances (:func:`hier_pin`) the object
        ``query pattern`` names, one :class:`PinPath` per copy of the port
        *target* (of *direction*) that :meth:`roots` reads it as (#429).
        Shared by both builders."""
        h, tops = self._lookup()
        ctx = self._view.contexts
        find = self._view.find
        expanded = ctx is not None and target in ctx.owner
        unit = ctx.owner[target] if ctx is not None and expanded else tops.unit_of_instance(target)
        scopes = [unit, *h.implementers([unit]).get(unit, [])]
        kids = sorted({k for found in h.children(scopes).values() for k in found} - {target})
        kinds = h.kinds(kids)
        ports = [k for k in kids if kinds.get(k) == NodeKind.PORT.value]
        out: list[PinPath] = []
        for copy in sorted(set(self._named_copies(target, query, pattern, via))):
            path = ctx_path(copy)
            starts: list[InstancePath] = (
                [path]
                if path is not None
                else [
                    (inst,)
                    for inst in h.instances_of([unit]).get(unit, [])
                    if ctx is None or inst not in ctx.owner
                ]
            )
            insts = [(s[-1], s[:-1], False) for s in starts]
            under, maybe = self.processes(insts)
            found = h.targets(sorted({step_id(inst) for inst, _up, _part in insts}))
            own = {
                pid
                for each in sorted({u for units in found.values() for u in units})
                for proc in self._unit_contents(each)[0]
                for pid in self._view.process_copies(proc)
            }
            links, unsure = self._links_inside([(inst, up) for inst, up, _part in insts])
            out.append(
                PinPath(
                    find(copy),
                    under | links,
                    maybe | unsure,
                    frozenset(
                        (other, find(other))
                        for other in (p if path is None else ctx_id(p, path) for p in ports)
                    ),
                    self._single(starts),
                    copy,
                    direction,
                    frozenset(own & (under | maybe)),
                )
            )
        return out

    def _links_inside(
        self, objs: list[tuple[str, tuple[str, ...]]]
    ) -> tuple[frozenset[str], frozenset[str]]:
        """The select links (``.d(bus[i])``, #224) and the expressions on ports
        (``.d(~a)``, #520), steps of the crossings' paths that are no process of
        the graph, surely and only maybe inside the instances
        *objs*, as :meth:`processes` gives the processes. One is inside when
        both its nets are: the binding of an instance's own port, a net of the
        parent on one end, is not."""
        if self._link_places is None:
            _h, tops = self._lookup()
            self._link_places = defaultdict(list)
            steps = [
                *((lid, src, dst) for lid, src, dst, _conf in self._view.links),
                *((x.id, x.reads[0][0], x.drives[0][0]) for x in self._view.expressions),
            ]
            for lid, src, dst in steps:
                ends = [(ctx_path(n) or tops.unit_of_instance(base_id(n)), n) for n in (src, dst)]
                for place, net in ends:
                    self._place_net.setdefault(place, net)
                self._link_places[ends[0][0], ends[1][0]].append(lid)
        states = {p: self._inside_of(net, objs) for p, net in self._place_net.items()}
        under: set[str] = set()
        maybe: set[str] = set()
        for (src_place, dst_place), lids in self._link_places.items():
            both = min(states[src_place], states[dst_place])
            if both != NO_MATCH:
                (under if both == MATCH else maybe).update(lids)
        return frozenset(under), frozenset(maybe)

    def _single(self, starts: list[InstancePath]) -> bool:
        """Whether the instance chains *starts* stand for one instance per
        elaboration: no second chain in one, and no array or generate loop
        on the way that is not split into its elements (#349)."""
        _h, tops = self._lookup()
        chains: list[InstancePath] = []
        for start in starts:
            self._up(start, MAX_CONTEXT_DEPTH, chains)
            if len(chains) > MAX_SDC_CHAINS:
                return False
        seen: frozenset[str] = frozenset()
        for insts in chains:
            held = tops.of_instance(insts[0])
            whole = [step for step in insts if ELEM_SEP not in step]
            if seen & held or self._in_scope(whole) or any(self._in_array(whole)):
                return False
            seen |= held
        return True

    def unplaced_unit(self, obj: ClockObject) -> str:
        """The unit declaring the net of the clock object *obj*, when *obj*
        names several copies of it in one elaboration and so none of them
        (:meth:`roots`): ``get_nets div``, or ``u/div`` with a ``u`` under
        two instances. ``""`` for one that names a copy, or that no copy
        matches (#413)."""
        if self.roots(*obj, strict=True):
            return ""
        if not self.decided(*obj.via) and any(ELEM_SEP in inst for inst in obj.via):
            return ""  # elements the analysis does not split
        query = _REGISTER_OF.get(obj.query, obj.query)
        path = list(obj.via) or object_path(query, obj.pattern)
        if not self._kept(obj.net, path, bool(obj.via)):
            return ""
        return self._lookup()[1].unit_of_instance(obj.net)

    def merged(self, roots: frozenset[str]) -> bool:
        """Whether a net of *roots* stands for several instances' nets, only
        some of them named, as their module could not be analysed per instance
        (:attr:`AliasView.merged`, #516), or for the signals of several
        `` `ifdef `` branches (:attr:`AliasView.choices`, #640): a
        ``set_false_path`` object on it is undecided."""
        find, formals = self._view.find, self._view.merged | self._view.choices
        return bool(roots) and any(find(formal) in roots for formal in formals)

    def past_limit(self, roots: frozenset[str]) -> bool:
        """Whether :meth:`merged` holds for *roots* since the module has too many
        instances to be analysed one by one (#590)."""
        find = self._view.find
        return bool(roots) and any(find(formal) in roots for formal in self._view.merged)

    def element_exact(self, target: str, via: tuple[str, ...]) -> bool:
        """Whether a register name bound through the instance chain *via*
        with keyed elements (#350, #349) names its element's flops exactly:
        the elements are split (:meth:`decided`) and the copies of *target*
        it keeps share no alias-root with another copy. An array's or a
        loop's elements bound to one net (``.q(q)``, ``.q(q[i])``) share
        it, so the object stays undecided."""
        if not self.decided(*via):
            return False
        kept = {copy for copy, _held in self._kept(target, list(via), True) or []}
        find = self._view.find
        named = {find(copy) for copy in kept}
        return bool(kept) and not any(
            find(copy) in named for copy in self._copies(target) if copy not in kept
        )

    def tied(self, target: str, query: str, pattern: str, via: tuple[str, ...] = ()) -> list[str]:
        """:meth:`_tied`, without the nets that stand for the signals of several
        `` `ifdef `` branches (:attr:`AliasView.choices`, #640)."""
        found, find = self._tied(target, query, pattern, via), self._view.find
        joined = {find(formal) for formal in self._view.choices}
        return [net for net in found if find(net) not in joined]

    def _tied(self, target: str, query: str, pattern: str, via: tuple[str, ...]) -> list[str]:
        """The ids a ``set_case_analysis`` object ties (#296): the copies of
        the expanded net *target* its instance path names, each its own
        tie. A net not expanded, an object with no path, or one whose path
        keeps no copy (over :data:`MAX_SDC_CHAINS`, or naming a copy that
        also stands for an instance it does not name) ties *target*, every
        copy, as #222 does. Unlike :meth:`roots`, two named copies in one
        elaboration are both tied, as :func:`case_analysis_ties` reads a
        path that matches under several parents.

        An object pass 2 bound through the instance chain *via* (a Quartus
        ``u:1:sel`` path, #387) ties the copies whose chain ends with it. When
        *via* names some elements of an array or loop (keyed, #349), only
        those elements' copies are tied; where the analysis does not split
        them (:meth:`decided`), or keeps no copy, it ties nothing rather
        than every element's net. So does a path that also fits further down,
        where the analysis does not tell those copies apart (#647).

        A ``[cdc] static`` name of a net in a generate block
        (:data:`CONFIG_BLOCK_QUERY`, #476) ties the copies that stand for an
        instance it names, also with others: never every copy, as #222 does."""
        ctx = self._view.contexts
        if query == CONFIG_BLOCK_QUERY and via and ctx is not None and target in ctx.owner:
            chains = self._kept_chains(target, list(via), True, shared=True) or []
            return sorted(copy for copy, _held, _by in chains)
        if query == CONFIG_BLOCK_QUERY:
            return [target]
        if via:
            keyed = any(ELEM_SEP in inst for inst in via)
            if keyed and not self.decided(*via):
                return []
            if ctx is not None and target in ctx.owner:
                kept_via = self._kept(target, list(via), True) or []
                if kept_via:
                    return sorted(copy for copy, _held in kept_via)
            exact = keyed or self._below_too(target, query, pattern, via)
            return [] if exact else [target]
        path = object_path(query, pattern)
        if not path or ctx is None or target not in ctx.owner:
            return [target]
        kept = self._kept(target, path) or []
        return sorted(copy for copy, _held in kept) or [target]

    def _copies(self, target: str) -> list[str]:
        ctx = self._view.contexts
        return ctx.copies(target) if ctx is not None and target in ctx.owner else [target]

    def _kept(
        self, target: str, path: list[str], ids: bool = False, apart: bool = False
    ) -> list[tuple[str, frozenset[str]]] | None:
        """The copies of *target* that *path* names, each with the tops of
        the chains it names; ``None`` for a net with no path and one copy
        (that copy, with no hierarchy lookup). With *ids*, *path* is the
        instance ids a chain ends with (#350), not their names. With *apart* (a
        false path's object, #584) a copy that also stands for an instance
        under another top-level unit that *path* does not name is left out."""
        found = self._kept_chains(target, path, ids, apart)
        return None if found is None else [(copy, held) for copy, held, _chains in found]

    def _kept_chains(
        self,
        target: str,
        path: list[str],
        ids: bool = False,
        apart: bool = False,
        shared: bool = False,
    ) -> list[KeptCopy] | None:
        """:meth:`_kept`, each copy with the instance chains *path* names; with
        *shared* also a copy that stands for an instance it does not name. Kept: a
        false path is asked for each crossing (#793)."""
        key = (target, tuple(path), ids, apart, shared)
        if key not in self._kept_copies:
            self._kept_copies[key] = self._find_kept(target, path, ids, apart, shared)
        return self._kept_copies[key]

    def _find_kept(
        self, target: str, path: list[str], ids: bool, apart: bool, shared: bool
    ) -> list[KeptCopy] | None:
        """:meth:`_kept_chains`, worked out."""
        ctx = self._view.contexts
        expanded = ctx is not None and target in ctx.owner
        copies = self._copies(target)
        if not path and len(copies) <= 1:
            return None
        h, tops = self._lookup()
        unit = ctx.owner[target] if ctx is not None and expanded else tops.unit_of_instance(target)
        outside: list[InstancePath] = [
            (inst,)
            for inst in h.instances_of([unit]).get(unit, [])
            if ctx is None or inst not in ctx.owner
        ] or [()]
        kept: list[KeptCopy] = []
        for copy in copies:
            cpath = ctx_path(copy)
            chains = self._chains([cpath] if cpath is not None else outside, path)
            if chains is None:
                continue
            hit: frozenset[str] = frozenset()
            miss: frozenset[str] = frozenset()
            by: list[InstancePath] = []
            for insts in chains:
                named = _ends_with(insts, tuple(path)) if ids else self._named(insts, path)
                if named:
                    by.append(insts)
                    hit |= self._tops_of(insts, unit)
                else:
                    miss |= self._tops_of(insts, unit)
            if hit and (shared or not (miss if apart else hit & miss)):
                kept.append((copy, hit, by))
        return kept


def named_boxes(src: str, pattern: str, black_box: BlackBoxLookup) -> list[BlackBoxNet]:
    """What *black_box* finds for the object *pattern* of the SDC node *src*, less
    what a path from the top level does not name (#647)."""
    if not isinstance(black_box, BlackBoxNets):
        return list(black_box(pattern))
    return [
        named
        for box in black_box(pattern)
        for named in black_box.inactive.box((src, pattern, box), box)
    ]


def black_box_objects(
    clocks: Iterable[tuple[str, Mapping[str, Any]]],
    black_box: BlackBoxLookup,
    key: str = "objects",
) -> list[tuple[str, str, BlackBoxNet]]:
    """``(clock id, pattern, net)`` of each SDC clock object, from each
    ``(CLOCK id, attrs)``, that names a black-box cell's pin (#271,
    :class:`BlackBoxNets`): pass 2 resolves none of them (the pin declares
    no net), so they carry no CONSTRAINS edge. *key* is the attr naming the
    objects: the clock's own, or ``"sources"`` for the ``-source`` ones of
    a generated clock (#413). One that names only some copies of its net
    (:attr:`BlackBoxNet.part`) names nothing. Shared by both builders."""
    out: set[tuple[str, str, BlackBoxNet]] = set()
    for clock_id, attrs in clocks:
        for pattern in map(str, attrs.get(key) or ()):
            if has_object_path(pattern):
                out.update(
                    (clock_id, pattern, box)
                    for box in named_boxes(clock_id, pattern, black_box)
                    if not box.part
                )
    return sorted(out)


#: The object roles of the timing constraints whose pins on a black-box cell
#: name the net bound to them (#282): a net-tying ``set_case_analysis``
#: (its ``to`` objects) and ``set_false_path`` (every endpoint role).
BLACK_BOX_CONSTRAINT_ROLES: dict[str, tuple[str, ...]] = {
    "case_analysis": ("to",),
    "false_path": ("from", "to", "through"),
}


def has_black_box_candidate(attrs: Mapping[str, Any]) -> bool:
    """True for TIMING_CONSTRAINT *attrs* with an object that may be a
    black-box pin (:func:`black_box_constraint_objects`, #282): a
    ``set_case_analysis`` that ties a net or a ``set_false_path``, with a
    pattern that has an instance path."""
    roles = BLACK_BOX_CONSTRAINT_ROLES.get(str(attrs.get("set_type", "")))
    if not roles or (attrs.get("set_type") == "case_analysis" and not ties_net(attrs)):
        return False
    return any(has_object_path(p) for role in roles for p in attrs.get(role) or ())


def black_box_constraint_objects(
    constraints: Iterable[tuple[str, Mapping[str, Any]]],
    black_box: BlackBoxLookup,
) -> list[tuple[str, str, BlackBoxNet]]:
    """``(constraint id, pattern, net)`` of each ``set_case_analysis`` /
    ``set_false_path`` object, from each ``(TIMING_CONSTRAINT id, attrs)``,
    that names a black-box cell's pin (#282): resolved like a clock's
    (:func:`black_box_objects`, #271), at analysis time, since pass 2
    resolves none of them. Only :func:`has_black_box_candidate` constraints
    count. Shared by both builders."""
    out: set[tuple[str, str, BlackBoxNet]] = set()
    for tc_id, attrs in constraints:
        if not has_black_box_candidate(attrs):
            continue
        for role in BLACK_BOX_CONSTRAINT_ROLES[str(attrs["set_type"])]:
            for pattern in map(str, attrs.get(role) or ()):
                if has_object_path(pattern):
                    boxes = named_boxes(tc_id, pattern, black_box)
                    out.update((tc_id, pattern, box) for box in boxes)
    return sorted(out)


def graph_black_box_constraint_objects(
    g: nx.MultiDiGraph, black_box: BlackBoxNets | None = None
) -> list[tuple[str, str, BlackBoxNet]]:
    """:func:`black_box_constraint_objects` over a materialised graph."""
    items = [
        (node, data["attrs"])
        for node, data in g.nodes(data=True)
        if data["kind"] is NodeKind.TIMING_CONSTRAINT and has_black_box_candidate(data["attrs"])
    ]
    if not items:
        return []
    return black_box_constraint_objects(items, black_box or graph_black_box_nets(g))


def graph_black_box_objects(
    g: nx.MultiDiGraph, black_box: BlackBoxNets | None = None
) -> list[tuple[str, str, BlackBoxNet]]:
    """:func:`black_box_objects` over a materialised graph."""
    clocks = [
        (node, data["attrs"])
        for node, data in g.nodes(data=True)
        if data["kind"] is NodeKind.CLOCK
        and any(map(has_object_path, data["attrs"].get("objects") or ()))
    ]
    if not clocks:
        return []
    return black_box_objects(clocks, black_box or graph_black_box_nets(g))


def reads_sources(attrs: Mapping[str, Any], included: Callable[[], bool]) -> bool:
    """Whether the ``-source`` objects of the CLOCK with *attrs* are read
    (#413): the clock is its source's own clock (:func:`is_sdc_same_clock`),
    or its source names its master (no ``-master_clock``) and some
    constraint asks for generated clocks (*included*, #311). Only then may
    they expand a module per instance (:func:`graph_sdc_paths`)."""
    if not attrs.get("generated") or not attrs.get("sources"):
        return False
    return is_sdc_same_clock(attrs) or (not attrs.get("master_clock") and included())


def _clock_net_roots(
    g: nx.MultiDiGraph, objects: SdcObjects, black_box: BlackBoxNets | None = None
) -> dict[str, set[str]]:
    """CLOCK node id → alias-roots of the PORT/SIGNAL nets it constrains (M10).

    A non-virtual ``create_clock``/``create_generated_clock`` carries a
    CONSTRAINS edge to the net it is defined on; the net's alias-root is the
    domain that clock authoritatively names — only in the instances its
    object names (:class:`SdcObjects`, #262). A clock on a black-box cell's
    pin names the net bound to it (#271, :func:`black_box_objects`).
    """
    roots: dict[str, set[str]] = defaultdict(set)
    for clock_id, target, attrs in _sdc_edges(g):
        if g.nodes[clock_id]["kind"] is not NodeKind.CLOCK:
            continue
        if g.nodes[target]["kind"] in (NodeKind.PORT, NodeKind.SIGNAL) and is_own_object(attrs):
            roots[clock_id] |= objects.roots(
                target,
                str(attrs.get("query", "")),
                str(attrs.get("pattern", "")),
                register_via(attrs),  # #387
                strict=True,
            )
    for clock_id, pattern, box in graph_black_box_objects(g, black_box):
        roots[clock_id] |= objects.roots(box.net, box.query, pattern, box.via, strict=True)
    return roots


def graph_sdc_paths(g: nx.MultiDiGraph, inactive: SdcInactive | None = None) -> SdcPaths | None:
    """:class:`SdcPaths` over a materialised graph (#279): the clock,
    ``set_false_path`` endpoint and net-tying ``set_case_analysis`` (#296)
    objects with an instance path, black-box pins (#271, #282) and
    ``set_false_path`` instance objects (#329) included; ``None`` when
    there are none. A generated clock's ``-source`` objects count where
    they are read (:func:`reads_sources`, #413). The objects of an SDC
    command whose guard fails (*inactive*, #283; decided here with no configured top when not
    given) are not read, so they expand nothing (#296)."""
    if inactive is None:
        inactive = graph_sdc_inactive(g)
    g = sdc_active(g, inactive)
    included = functools.cache(lambda: graph_includes_generated(g, inactive))
    objects: list[tuple[str, str, str]] = []
    elements: list[ElementSelect] = []
    chains: list[tuple[str, str, tuple[str, ...]]] = []
    merging: set[tuple[str, bool]] = set()  # #516
    ports: set[tuple[str, bool]] = set()  # #583
    waiving: list[tuple[str, str, str | tuple[str, ...]]] = []  # #584
    for src, target, attrs in _sdc_edges(g):
        kind = g.nodes[target]["kind"]
        known = len(objects), len(chains)
        if kind is NodeKind.INSTANCE:
            if is_false_path(g.nodes[src]["kind"], g.nodes[src]["attrs"]):
                elements += select_elements(cell_chain(target, attrs), attrs)  # #349
                obj = cell_object(target, attrs)
                pattern = str(attrs.get("pattern", ""))
                if object_key(src, attrs) in inactive.low_objects:
                    # Its name is also another instance's: told apart by id.
                    chains += id_chain(step_id(target), INSTANCE_QUERY, (*obj[1], obj[0]))
                else:
                    path = cell_object_path(pattern, obj, lambda n: str(g.nodes[n]["name"]))
                    objects.append((target, INSTANCE_QUERY, path))  # #329, #343
                    chains += cell_id_chain(pattern, path, obj)  # #394
                if attrs.get("role") != "to":
                    merging |= {(port, False) for port in _graph_output_ports(g, target)}
                waiving += [*objects[known[0] :], *chains[known[1] :]]
            continue
        if kind not in (NodeKind.PORT, NodeKind.SIGNAL):
            continue
        if expands_for(g.nodes[src]["kind"], g.nodes[src]["attrs"], attrs.get("role"), included):
            elements += via_elements(attrs)  # #349, #387
            pattern = register_via_pattern(
                str(attrs.get("pattern", "")),
                register_via(attrs),
                lambda n: str(g.nodes[n]["name"]),
                str(attrs.get("query", "")),
            )  # #350, #373
            objects.append((target, str(attrs.get("query", "")), pattern))
            chains += id_chain(target, str(attrs.get("query", "")), register_via(attrs))
            if is_false_path(g.nodes[src]["kind"], g.nodes[src]["attrs"]):
                merging |= merging_net(target, str(attrs.get("query", "")), pattern, attrs)
                direction = g.nodes[target]["attrs"].get("direction")
                query = str(attrs.get("query", ""))
                if port_merges(attrs.get("role"), g.nodes[src]["attrs"], query, direction):
                    ports.add((target, idle_port(attrs.get("role"), direction)))
                waiving += [*objects[known[0] :], *chains[known[1] :]]
            elif inactive.apart(src, attrs.get("pattern")):
                waiving += [*objects[known[0] :], *chains[known[1] :]]
    black_box = graph_black_box_nets(g, inactive)
    # Every black-box constraint object is a false-path endpoint or a
    # net-tying case analysis (:func:`has_black_box_candidate`).
    boxes = graph_black_box_constraint_objects(g, black_box)
    merging |= {(box.net, False) for _tc, _pattern, box in boxes}
    clocked = [
        *graph_black_box_objects(g, black_box),
        *black_box_objects(
            [
                (node, data["attrs"])
                for node, data in g.nodes(data=True)
                if data["kind"] is NodeKind.CLOCK and reads_sources(data["attrs"], included)
            ],
            black_box,
            "sources",
        ),
    ]
    named, parts, ids = box_sdc_paths([*clocked, *boxes])
    return sdc_paths(
        [*objects, *named],
        lambda n: str(g.nodes[n]["name"]),
        [*elements, *parts],
        [*chains, *ids],
        merging,
        ports,
        [*waiving, *waiving_boxes([*clocked, *boxes], lambda n: g.nodes[n]["attrs"], inactive)],
    )


def _graph_output_ports(g: nx.MultiDiGraph, inst: str) -> set[str]:
    """The ports of the units the INSTANCE *inst* instantiates that are no
    input: what a path launched in it, or passing it, leaves by (#516)."""
    return {
        port
        for _i, unit, d in g.out_edges(inst, data=True)
        if d["kind"] is EdgeKind.INSTANTIATES
        for _u, port, dd in g.out_edges(unit, data=True)
        if dd["kind"] is EdgeKind.DECLARES
        and g.nodes[port]["kind"] is NodeKind.PORT
        and g.nodes[port]["attrs"].get("direction") != "input"
    }


def merging_net(
    target: str, query: str, pattern: str, attrs: Mapping[str, Any]
) -> set[tuple[str, bool]]:
    """The :attr:`SdcPaths.merging` entry of the ``set_false_path`` net
    object ``query pattern`` on *target*, its CONSTRAINS edge's *attrs*: none
    for a ``get_ports`` one (:func:`port_merges`). Shared by both builders."""
    if query == "ports":
        return set()
    return {(target, not object_path(query, pattern) and not register_via(attrs))}


def port_merges(role: object, attrs: Mapping[str, Any], query: str, direction: object) -> bool:
    """Whether the *query* object in *role* of the ``set_false_path`` with
    *attrs*, matching a port with *direction*, is a ``get_ports`` one that may
    waive the crossings on its net (:attr:`SdcPaths.ports`, #583). With other
    options a ``-to`` port covers no flop-to-flop crossing (#324), and one of
    the wrong direction names nothing (:func:`misdirected_port`, #342). Shared
    by both builders."""
    if query != "ports":
        return False
    if len(false_path_options(attrs)) < 2:
        return True
    return role != "to" and not misdirected_port(str(role), direction)


def idle_port(role: object, direction: object) -> bool:
    """Whether a lone ``get_ports`` object in *role* that matches a top-level
    port with *direction* names nothing (:data:`PORT_DROPPED`, #347, #348)."""
    return role in _DROPPED_ROLES and misdirected_port(str(role), direction)


def via_elements(attrs: Mapping[str, Any]) -> list[ElementSelect]:
    """:func:`select_elements` of the CONSTRAINS edge *attrs* of a net object
    bound through an instance chain (its ``via``): a register name (#350,
    #349) or a ``get_nets`` / ``get_pins`` path (#387) that names some
    elements of an instance array or iterations of a generate loop (the
    edge's ``selects``). Read for every object that can expand a module
    (:func:`expands_for`): a ``set_false_path`` object, a net-tying
    ``set_case_analysis`` object and a clock's. Shared by both builders."""
    return select_elements([str(v) for v in attrs.get("via") or ()], attrs)


def is_false_path(kind: NodeKind, attrs: Mapping[str, Any]) -> bool:
    """True for a ``set_false_path`` node: its instance objects (#329) can
    expand a module per instance (:class:`SdcPaths`). Shared by both
    builders."""
    return kind is NodeKind.TIMING_CONSTRAINT and attrs.get("set_type") == "false_path"


def expands_for(
    kind: NodeKind,
    attrs: Mapping[str, Any],
    role: object = None,
    included: Callable[[], bool] = lambda: False,
) -> bool:
    """True for the SDC nodes whose objects can expand a module per instance
    (:class:`SdcPaths`): a clock (#279), a ``set_false_path`` (#279) and a
    ``set_case_analysis`` that ties a net (#296). A generated clock's
    ``-source`` object (*role*) does when it is read (:func:`reads_sources`
    with *included*, #413). Shared by both builders."""
    if kind is NodeKind.CLOCK:
        return role != MASTER_SOURCE_ROLE or reads_sources(attrs, included)
    if kind is not NodeKind.TIMING_CONSTRAINT:
        return False
    return attrs.get("set_type") == "false_path" or ties_net(attrs)


def sdc_paths(
    objects: Iterable[tuple[str, str, str]],
    name_of: Callable[[str], str],
    elements: Iterable[ElementSelect] = (),
    chains: Iterable[tuple[str, str, tuple[str, ...]]] = (),
    merging: Iterable[tuple[str, bool]] = (),
    ports: Iterable[tuple[str, bool]] = (),
    waiving: Iterable[tuple[str, str, str | tuple[str, ...]]] = (),
) -> SdcPaths | None:
    """The :class:`SdcPaths` of *objects* that have an instance path, of
    the *elements* named (#349), of the instance id *chains* (#394), of
    the *merging* nets (#516) and of the *ports* (#583), or ``None``; *waiving*
    are those of *objects* and *chains* that are a false path's (#584)."""
    kept = tuple(sorted({obj for obj in objects if object_path(obj[1], obj[2])}))
    named = tuple(sorted(set(elements)))
    by_id = tuple(sorted(set(chains)))
    nets = tuple(sorted(set(merging)))
    plain = tuple(sorted(set(ports)))
    if not (kept or named or by_id or nets or plain):
        return None
    return SdcPaths(kept, name_of, named, by_id, nets, plain, frozenset(waiving))


def id_chain(target: str, query: str, via: Iterable[str]) -> list[tuple[str, str, tuple[str, ...]]]:
    """The :attr:`SdcPaths.chains` entry of a net object pass 2 bound
    through the instance chain *via* (#394, :func:`register_via`): its
    instance ids, an element's keyed id read as its instance (#349,
    :func:`element_splits` splits those); none for an object read by name."""
    ids = tuple(step_id(inst) for inst in via)
    return [(target, query, ids)] if ids else []


def cell_id_chain(
    pattern: str, path: str, obj: CellObject
) -> list[tuple[str, str, tuple[str, ...]]]:
    """The :attr:`SdcPaths.chains` entry of a ``set_false_path`` instance
    object *obj* (#394): its ``via`` and instance ids; none for a plain
    leaf name read by name (no ``via``, *path* is *pattern*:
    :func:`cell_object_path`), unless the name holds a ``/`` (SV ``\\m/u1``,
    #529), which the steps of a path do not spell."""
    target, via, _part = obj
    if path == pattern and not via and "/" not in path:
        return []
    return id_chain(step_id(target), INSTANCE_QUERY, (*via, target))


class ClockObject(NamedTuple):
    """One net an SDC clock's object names, as pass 2 bound it (a
    CONSTRAINS edge) or its black-box pin is read (#271): the arguments of
    :meth:`SdcObjects.roots`. A net a non-virtual clock is defined on, for
    the #223 promotion (:func:`sdc_backed_clocks`), or one a generated
    clock's own or ``-source`` object names (:class:`GeneratedObjects`,
    #413)."""

    net: str
    query: str
    pattern: str
    #: The instance chain it was bound through (:func:`register_via`, keyed
    #: elements, #402); empty for an object read by name.
    via: tuple[str, ...] = ()


def clock_object(net: str, attrs: Mapping[str, Any]) -> ClockObject:
    """The :class:`ClockObject` of a CONSTRAINS edge to *net* with *attrs*."""
    return ClockObject(
        net, str(attrs.get("query", "")), str(attrs.get("pattern", "")), register_via(attrs)
    )


def _clock_objects(
    g: nx.MultiDiGraph, black_box: BlackBoxNets
) -> tuple[list[ClockObject], list[ElementSelect]]:
    """The :data:`ClockObject` of each object a non-virtual SDC clock is
    defined on (M10): a PORT/SIGNAL, or a black-box cell's pin naming the
    net bound to it (#271); and the elements of an instance array or loop
    their ``via`` names (:func:`via_elements`, #402)."""
    objects: set[ClockObject] = set()
    elements: list[ElementSelect] = []
    for clock_id, target, attrs in _sdc_edges(g):
        if g.nodes[clock_id]["kind"] is not NodeKind.CLOCK:
            continue
        if g.nodes[target]["kind"] not in (NodeKind.PORT, NodeKind.SIGNAL):
            continue
        if not is_own_object(attrs):
            continue
        objects.add(clock_object(target, attrs))
        elements += via_elements(attrs)
    for _clock, pattern, box in graph_black_box_objects(g, black_box):
        objects.add(ClockObject(box.net, box.query, pattern, box.via))
        elements += box.elements
    return sorted(objects), elements


def sdc_backed_clocks(
    bindings: list[Binding],
    clocked: Iterable[tuple[str, str]],
    hierarchy: Callable[[], Hierarchy],
    copies: Iterable[Copy],
    targets: Iterable[str],
    sdc: SdcPaths | None = None,
    bound: Iterable[ClockObject] = (),
    black_box: BlackBoxLookup | None = None,
) -> set[tuple[str, str]]:
    """The CLOCKED_BY ``(src, clock)`` pairs an SDC clock on *targets* backs (#223).

    *targets* are resolved in the same aliasing as the clock domains
    (:func:`alias_view`, before the #216 gated-clock join: a gated clock is not
    the clock a ``create_clock`` names): port bindings, the whole-net assigns
    on clock paths (#198), and the per-instance expansion of every module
    behind a collapse (#180). A formal shared by several instances therefore
    no longer carries a constraint from one instance's net to another's: a pad
    buffer stub (``assign O = I``) on both the constrained clock pin and a data
    pin, or a synchronizer whose ``d_i`` carries data in one instance and a
    clock-like strobe in another, joins those nets only at module level.

    A CLOCKED_BY edge is module-level, but its clock can be a different net in
    each instance path. The edge is backed when its clock is a constrained net
    in at least one path, and in *every* path that lies under a top-level unit
    the constraint's net lives in. A path under another top (a block
    testbench driving the module from its own clock) is not counter-evidence:
    no SDC there says anything. An alias-root whose collapse the expansion
    could not resolve (``cdc_analysis: "degraded"``) backs nothing, since its
    nets are only known to share a name-level formal. Shared by the NetworkX
    and SQL paths.

    *sdc* are the clock objects with an instance path (#296, :func:`sdc_paths`
    of the clock objects; *targets* are the nets of those with none). A
    module analysed once for several instances, one named, is expanded per
    instance as for the clock view (:func:`sdc_expansion_roots`, #279), and
    such an object backs only the copy it names (:meth:`SdcObjects.roots`):
    with ``u0`` constrained and ``u1`` not, the module-level edge is no
    longer promoted. On a net not expanded it backs every copy, as before.

    *bound* are those objects as :data:`ClockObject` (#402,
    :func:`clock_object_split`): one pass 2 bound through an instance chain
    (``g.u/div``, ``{u[1]/div}``, ``u:1:div``) is read by that chain as the
    clock view reads it (:meth:`SdcObjects.roots` with *via*, strict), on a
    net expanded or not, and *sdc* carries its instance ids
    (:attr:`SdcPaths.chains`) and elements so the expansion splits the
    copies it names. One with no *via* is read by name, as before.
    *black_box* reads those that are pins on black-box cells.
    """
    plain = sorted(set(targets))
    named = sorted(set(bound))
    targets = sorted({*plain, *(t for t, _q, _p, _v in named)})
    if not targets:
        return set()
    clocked = sorted(set(clocked))
    cached: list[Hierarchy] = []

    def hierarchy_once() -> Hierarchy:
        if not cached:
            cached.append(hierarchy())
        return cached[0]

    view = _resolve_aliases(bindings, clocked, hierarchy_once, copies, sdc)
    backed: set[str] = set().union(*(view.roots_of(t) for t in plain))
    if named:
        assert sdc is not None
        objects = SdcObjects(view, hierarchy_once, sdc.name_of, black_box)
        ctx = view.contexts
        for target, query, pattern, via in named:
            if via or (ctx is not None and target in ctx.owner):
                # A bound object is read by its chain even on a net not
                # expanded: an element the analysis does not split backs
                # nothing (strict, as for the clock view, #387, #402).
                backed |= objects.roots(target, query, pattern, via, strict=True)
            elif not objects.fits_others(target, query, pattern):  # #521
                backed |= view.roots_of(target)
    backed -= set(view.collapses)
    out: set[tuple[str, str]] = set()
    if not backed:
        return out
    ctx = view.contexts
    constrained: frozenset[str] = frozenset()
    tops: _Tops | None = None
    for src, clock in clocked:
        if ctx is None:
            if view.find(clock) in backed:
                out.add((src, clock))
            continue
        hits = 0
        misses: list[InstancePath | None] = []
        for _s, copy, path in ctx.expand(src, clock):
            if view.find(copy) in backed:
                hits += 1
            else:
                misses.append(path)
        if not hits:
            continue
        if misses:
            if tops is None:
                tops = _Tops(hierarchy_once())
                constrained = frozenset().union(
                    *(tops.of_unit(tops.unit_of_instance(t)) for t in targets)
                )
            if any(tops.of_instance(src if p is None else p[0]) & constrained for p in misses):
                continue
        out.add((src, clock))
    return out


def graph_sdc_backed_clocks(
    g: nx.MultiDiGraph,
    clocked: list[tuple[str, str]] | None = None,
    inactive: SdcInactive | None = None,
) -> set[tuple[str, str]]:
    """:func:`sdc_backed_clocks` over a materialised graph; *clocked* defaults
    to every CLOCKED_BY pair. *g* is the design less what is *inactive*
    (:func:`sdc_active`)."""
    black_box = graph_black_box_nets(g, inactive)
    objects, elements = _clock_objects(g, black_box)
    if not objects:
        return set()
    if clocked is None:
        clocked = [(src, clock) for src, clock, _d in _edges(g, EdgeKind.CLOCKED_BY)]
    return sdc_backed_clocks(
        alias_bindings(g),
        clocked,
        lambda: GraphHierarchy(g),
        assign_copies(g),
        *clock_object_split(objects, lambda n: str(g.nodes[n]["name"]), elements),
        black_box=black_box,
    )


def clock_object_split(
    objects: Iterable[ClockObject],
    name_of: Callable[[str], str],
    elements: Iterable[ElementSelect] = (),
) -> tuple[list[str], SdcPaths | None, list[ClockObject]]:
    """The *targets*, *sdc* and *bound* of :func:`sdc_backed_clocks` from
    the clock objects: the nets of the objects with no instance path, the
    :class:`SdcPaths` of the others (#296) and those others. An object
    bound through an instance chain (#402) is expanded as the clock view
    expands it (:func:`graph_sdc_paths`): its path read as its chain's
    names (:func:`register_via_pattern`), its instance ids
    (:func:`id_chain`) and the *elements* its chain names. Shared by both
    builders."""
    plain: set[str] = set()
    named: list[ClockObject] = []
    paths: list[tuple[str, str, str]] = []
    chains: list[tuple[str, str, tuple[str, ...]]] = []
    for target, query, pattern, via in sorted(set(objects)):
        if not via and not object_path(query, pattern):
            plain.add(target)
            continue
        named.append(ClockObject(target, query, pattern, via))
        paths.append((target, query, register_via_pattern(pattern, via, name_of, query)))
        chains += id_chain(target, query, via)
    return sorted(plain), sdc_paths(paths, name_of, elements, chains), named


def apply_sdc_clock_evidence(g: nx.MultiDiGraph, tops: Iterable[str] = ()) -> set[str]:
    """Upgrade CLOCKED_BY confidence to 1.0 for clocks an SDC ``create_clock`` names.

    SDC ``create_clock`` is authoritative clock evidence (ROADMAP M10): every
    CLOCKED_BY edge whose clock an SDC clock backs (:func:`sdc_backed_clocks`:
    the same net, per instance path) is promoted from the M5 name heuristic
    (0.4) to 1.0 and stamped ``attrs["evidence"] = "sdc_create_clock"``.
    Mutates *g* in place; a no-op when no SDC clocks are present, so it is safe
    to call on every link. Returns the srcs whose edges it upgraded (the
    incremental write must reconcile them, #90). *tops* are the configured
    tops (``[build].top``), which decide the SDC guards (#283) as the CDC
    analysis does (#295). SQL twin: ``storage.summaries.sdc_clock_evidence_sql``.
    """
    upgraded: set[str] = set()
    edges = _edges(g, EdgeKind.CLOCKED_BY)
    # A clock whose guard fails (#283) backs nothing; the guard is decided
    # with the configured tops, as in the clock payload (#295).
    inactive = graph_sdc_inactive(g, tops)
    backed = graph_sdc_backed_clocks(
        sdc_active(g, inactive), [(src, clock) for src, clock, _d in edges], inactive
    )
    for src, clock, data in edges:
        if (src, clock) in backed and data["confidence"] < CONFIDENCE_RESOLVED:
            data["confidence"] = CONFIDENCE_RESOLVED
            data["attrs"] = {**data["attrs"], "evidence": SDC_CLOCK_EVIDENCE}
            upgraded.add(src)
    return upgraded


#: One object an SDC guard needs (#283): ``(query, name, file, line,
#: negate)``, the query ``"ports"`` / ``"cells"`` / ``"nets"`` / ``"pins"``
#: (#295), the line that of the guarding ``if``; with *negate* (#295) the
#: guard needs it absent.
GuardObject = tuple[str, str, str, int, bool]


#: An SDC object (#521, #582): ``(constraint or clock id, role, query,
#: pattern)``.
ObjectKey = tuple[str, str, str, str]


def object_key(tc_id: str, attrs: Mapping[str, Any]) -> ObjectKey:
    """The :data:`ObjectKey` of the CONSTRAINS edge *attrs* of *tc_id*."""
    return (
        tc_id,
        str(attrs.get("role")),
        str(attrs.get("query") or ""),
        str(attrs.get("pattern") or ""),
    )


class LowObject(NamedTuple):
    """What an :data:`ObjectKey` object that shares its name with instances
    (#521) or nets (#582) it does not name, or whose path starts further down
    (#647, :func:`low_objects`), is said with when it waives, ties or clocks
    nothing."""

    #: Whether it names some other object, at the top level.
    kept: bool
    #: The paths that name the others, sorted.
    below: tuple[str, ...] = ()
    #: Or else the configured tops, one inside the other, that each have one.
    tops: tuple[str, ...] = ()
    #: The units that declare the nets, by name; empty for instances and paths.
    units: tuple[str, ...] = ()
    #: Whether the object is a path (#647).
    path: bool = False


class OtherTops(NamedTuple):
    """A path that names something at the top level of a unit and starts further
    down, too (#647)."""

    #: The top-level units in which it names something, by name, sorted.
    named_in: tuple[str, ...]
    #: The paths by which the top-level units it names nothing in have what it
    #: fits there, sorted; none if it is only further down in the same units.
    below: tuple[str, ...]


#: One CONSTRAINS edge, as the builder at hand tells edges apart: ``(src, dst,
#: key)`` in NetworkX, the row id in SQLite. A black-box pin has none (#271): it
#: is ``(constraint or clock id, pattern, BlackBoxNet)``.
EdgeRef = Hashable


class ObjectStart(NamedTuple):
    """Where the names of an SDC object begin (:func:`object_start`), as far as
    one of its targets says."""

    #: The instance names from the unit that holds the target up, outermost
    #: first: the object starts wherever they lead to.
    names: tuple[str, ...] = ()
    #: Or the outermost instance pass 2 bound the object through.
    via: str = ""
    #: Whether the object is a path; else it is the name of the target alone.
    path: bool = True


#: What :func:`low_objects` reads of an edge: its object, its target (an
#: INSTANCE or a net), where the object starts there (``None``: at any level),
#: and the edge.
LowEdge = tuple[ObjectKey, str, ObjectStart | None, EdgeRef]


class LowObjects(NamedTuple):
    """What :func:`low_objects` finds; the fields of :class:`SdcInactive`."""

    low_objects: Mapping[ObjectKey, LowObject] = {}
    edges: frozenset[EdgeRef] = frozenset()
    chains: Mapping[EdgeRef, tuple[InstancePath, ...]] = {}
    boxes: Mapping[str, tuple[BlackBoxNet, ...]] = {}
    other_tops: Mapping[tuple[str, str, str], OtherTops] = {}

    def added_to(self, inactive: SdcInactive) -> SdcInactive:
        return replace(inactive, **self._asdict()) if self.low_objects else inactive


#: How many paths :func:`low_objects` looks for at most.
_MAX_LOW_PATHS = 64


def low_objects(
    edges: Iterable[LowEdge],
    hierarchy: Callable[[], Hierarchy],
    name_of: Callable[[str], str],
    tops: Iterable[str] = (),
) -> LowObjects:
    """The instances that ``get_cells p`` does not name (#521), the nets
    that ``get_nets a_q``, ``get_cells a_q_reg`` and ``get_pins a_q_reg/Q`` do
    not (#582), and what a path like ``p/r`` does not, as the ``p`` is further
    down (#647): the objects that have some, and the edges to those.

    *edges* are what pass 2 bound, each with where its object starts
    (:func:`object_start`). A timing tool looks a name without a path
    up at its current design only, so it names what a top-level unit declares
    (:func:`_is_top_unit`, as for ``get_ports``), and none below. Each of
    several top-level units is a design of its own, and the object names that
    of each. A configured top goes before a unit around it that has
    one of the name too: the user said which one the files are for.
    If one configured top is inside another and both have one, it names
    neither. For a path, see :func:`_low_paths`. Shared by both builders."""
    bare: dict[ObjectKey, set[str]] = defaultdict(set)
    every: dict[ObjectKey, set[str]] = defaultdict(set)
    refs: dict[tuple[ObjectKey, str], list[EdgeRef]] = defaultdict(list)
    paths: dict[ObjectKey, list[tuple[str, ObjectStart | None, EdgeRef]]] = defaultdict(list)
    edges = list(edges)
    for key, target, start, ref in edges:
        (every if start is None or start.path else bare)[key].add(target)
        refs[(key, target)].append(ref)
        paths[key].append((target, start, ref))
    paths = {
        key: rows
        for key, rows in paths.items()
        if key not in bare and all(start is not None for _t, start, _r in rows)
    }
    if not bare and not paths:
        return LowObjects()
    h = hierarchy()
    found = _Tops(h)
    tops = frozenset(tops)
    is_top = functools.cache(_is_top_unit(h, name_of, tops))
    out: dict[ObjectKey, LowObject] = {}
    dropped_edges: set[EdgeRef] = set()
    for key, insts in sorted(bare.items()):
        insts -= every.get(key, set())
        units = {inst: found.unit_of_instance(inst) for inst in insts}
        high = sorted({unit for unit in units.values() if is_top(unit)})
        chosen = [unit for unit in high if name_of(unit) in tops]
        held = frozenset().union(*map(found.of_unit, chosen))
        high = [unit for unit in high if unit in chosen or not found.of_unit(unit) & held]
        clash = any(found.of_unit(a) & found.of_unit(b) for a, b in combinations(chosen, 2))
        dropped = frozenset(i for i, unit in units.items() if clash or unit not in high)
        if not dropped:
            continue
        dropped_edges.update(ref for target in dropped for ref in refs[(key, target)])
        if clash:
            tops_of = tuple(sorted({name_of(unit) for unit in high}))
            out[key] = LowObject(kept=False, tops=tops_of)
        else:
            held_in = sorted({units[target] for target in dropped})
            below = {p for unit in held_in for p in _paths_down_to(unit, h, found, is_top)}
            out[key] = LowObject(
                len(dropped) < len(insts) or key in every,
                tuple(sorted(f"{path}/{key[3]}" for path in below)),
                units=() if key[2] == "cells" else tuple(sorted(set(map(name_of, held_in)))),
            )
    chains: dict[EdgeRef, tuple[InstancePath, ...]] = {}
    others: dict[tuple[str, str, str], OtherTops] = {}
    if paths:
        deeper, chains, others = _low_paths(paths, out, h, found, is_top, name_of, tops)
        dropped_edges |= deeper
    said = {
        key[3]
        for key, _t, _s, ref in edges
        if key[2] == BLACK_BOX_QUERY and (ref in dropped_edges or ref in chains)
    }
    boxes: dict[str, set[BlackBoxNet]] = {pattern: set() for pattern in said}
    for key, _target, _start, ref in edges:
        if key[2] == BLACK_BOX_QUERY and key[3] in said:
            boxes[key[3]].update(_boxes_read(ref, ref[2], dropped_edges, chains))  # type: ignore[index]
    read = {pattern: tuple(sorted(found)) for pattern, found in boxes.items()}
    return LowObjects(out, frozenset(dropped_edges), chains, read, others)


def _low_paths(
    paths: Mapping[ObjectKey, list[tuple[str, ObjectStart | None, EdgeRef]]],
    out: dict[ObjectKey, LowObject],
    h: Hierarchy,
    found: _Tops,
    is_top: Callable[[str], bool],
    name_of: Callable[[str], str],
    tops: frozenset[str],
) -> tuple[
    set[EdgeRef],
    dict[EdgeRef, tuple[InstancePath, ...]],
    dict[tuple[str, str, str], OtherTops],
]:
    """The part of :func:`low_objects` for the objects with a path (#647),
    their ``(target, start, edge)`` by object: adds to *out* and returns the
    edges to what they do not name, the instance chains by which they name
    the target of an edge that stands for others too, and :func:`_other_tops`.

    The first step of a path is looked up at the current design, like a name
    without one: ``p/r`` names what is in the ``p`` of a top-level unit, not what
    is in that of a unit further down, and nothing where only the latter has one.
    A configured top goes before
    a unit around it as for a name. Between two such units, or two readings of a
    path in one, the rules of :class:`SdcObjects` decide."""
    boxes: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    # A path may start with a generate block of one unit and an instance of another.
    named_so = (BLOCK_NET_QUERY, BLOCK_REGISTER_QUERY)
    blocks = {(src, role, pattern) for src, role, q, pattern in paths if q in named_so}
    starts: dict[EdgeRef, frozenset[str]] = {}
    chain_starts = functools.cache(functools.partial(_chain_starts, h, found, name_of))
    for (src, role, query, pattern), rows in paths.items():
        for target, start, ref in rows:
            assert start is not None
            if start.via:
                units = frozenset({found.unit_of_instance(start.via)})
            else:
                units = chain_starts(found.unit_of_instance(target), start.names)
            starts[ref] = units
            if query == BLACK_BOX_QUERY or (src, role, pattern) in blocks:
                boxes[(src, role, pattern)] |= units
    dropped_edges: set[EdgeRef] = set()
    chains: dict[EdgeRef, tuple[InstancePath, ...]] = {}
    begins: dict[tuple[str, str, str], tuple[set[str], set[str]]] = {}
    for key, rows in sorted(paths.items(), key=lambda item: item[0]):
        read = rows
        if key[2] in REGISTER_QUERIES and any(is_top(u) for _t, _s, r in rows for u in starts[r]):
            # A net of the name that no flop drives is no register.
            read = [r for r in rows if starts[r[2]] and h.clocks_of(r[0])] or rows
        # An object is one path, whether its pin is a register's or a black box's
        # and whether its first step is an instance or a generate block (#476).
        here = frozenset().union(*(starts[ref] for _t, _s, ref in read))
        every = here | boxes.get((key[0], key[1], key[3]), set())
        high = {unit for unit in every if is_top(unit)}
        if not here:
            continue
        chosen = [unit for unit in sorted(high) if name_of(unit) in tops]
        held = frozenset().union(*map(found.of_unit, chosen))
        named = {unit for unit in high if unit in chosen or not found.of_unit(unit) & held}
        if any(found.of_unit(a) & found.of_unit(b) for a, b in combinations(chosen, 2)):
            dropped_edges.update(ref for _t, _s, ref in read)
            out[key] = LowObject(False, tops=tuple(sorted(map(name_of, high))), path=True)
            continue
        named_at, others_at = begins.setdefault((key[0], key[1], key[3]), (set(), set()))
        named_at |= named
        others_at |= here - named
        if named:
            read = rows  # nor is any other net of the name further down
        dropped = {ref for _t, _s, ref in read if not starts[ref] & named}
        for target, start, ref in read:
            if ref in dropped or starts[ref] <= named or start is None:
                continue
            by = _chains_from(named, h, found, name_of, target, start.names)
            if by:
                chains[ref] = by
            else:
                dropped.add(ref)
        if named and not any(starts[ref] - named for _t, _s, ref in read):
            continue
        dropped_edges.update(dropped)
        below = {
            _deeper_path(path, key[3])
            for unit in sorted(here)
            if not named
            for path in _paths_down_to(unit, h, found, is_top)
        }
        out[key] = LowObject(bool(named), tuple(sorted(below)), path=True)
    return dropped_edges, chains, _other_tops(begins, h, found, name_of)


def _other_tops(
    begins: Mapping[tuple[str, str, str], tuple[set[str], set[str]]],
    h: Hierarchy,
    found: _Tops,
    name_of: Callable[[str], str],
) -> dict[tuple[str, str, str], OtherTops]:
    """The paths, by ``(constraint or clock id, role, pattern)``, that start in a
    top-level unit and in one further down. *begins* are the units each starts in:
    those where it names something, and the others. Where another top-level unit has
    it only further down, the ``below`` say so: with a testbench that has a ``p`` of
    its own, and one around the chip that has the ``p`` meant, it cannot be told
    without ``[build].top`` which of the two the file is for."""
    out: dict[tuple[str, str, str], OtherTops] = {}
    for key, (named, others) in sorted(begins.items()):
        below: set[str] = set()
        for unit in sorted(others - named) if named else ():
            missed = found.of_unit(unit) - named
            if missed:
                below |= {
                    _deeper_path(path, key[2])
                    for path in _paths_down_to(unit, h, found, missed.__contains__)
                }
        if named and others - named:
            out[key] = OtherTops(tuple(sorted(set(map(name_of, named)))), tuple(sorted(below)))
    return out


def _steps_up(
    h: Hierarchy, name_of: Callable[[str], str], units: Iterable[str], step: str
) -> dict[str, list[str]]:
    """The instances of each of *units* that the *step* of a path names, read as
    :func:`case_analysis_ties` reads it."""
    out: dict[str, list[str]] = {}
    for unit, insts in h.instances_of(units).items():
        scoped, vhdl, arrayed = h.scoped(insts), h.vhdl(insts), h.arrayed(insts)
        out[unit] = [
            inst
            for inst in insts
            if inst not in scoped
            and sdc_step_matches(name_of(inst), step, inst in vhdl)
            and not unindexed_array_step(step, inst in arrayed)
        ]
    return out


def _chain_starts(
    h: Hierarchy, found: _Tops, name_of: Callable[[str], str], unit: str, names: tuple[str, ...]
) -> frozenset[str]:
    """The units from which the instance *names*, outermost first, lead down to
    *unit*."""
    at = {unit}
    for step in reversed(names):
        above = _steps_up(h, name_of, at, step).values()
        at = {found.unit_of_instance(inst) for insts in above for inst in insts}
    return frozenset(at)


def _chains_from(
    starts: Container[str],
    h: Hierarchy,
    found: _Tops,
    name_of: Callable[[str], str],
    target: str,
    names: tuple[str, ...],
) -> tuple[InstancePath, ...]:
    """The instance chains (ids, outermost first) by which the instance *names*
    lead from one of the units *starts* down to the net *target*; none past
    :data:`MAX_SDC_CHAINS`."""
    chains: list[tuple[str, InstancePath]] = [(found.unit_of_instance(target), ())]
    for step in reversed(names):
        above = _steps_up(h, name_of, {unit for unit, _chain in chains}, step)
        chains = [
            (found.unit_of_instance(inst), (inst, *chain))
            for unit, chain in chains
            for inst in above.get(unit, ())
        ]
        if len(chains) > MAX_SDC_CHAINS:
            return ()
    return tuple(sorted(chain for unit, chain in chains if unit in starts))


def object_separator(pattern: str) -> str:
    """The hierarchy separator the SDC object *pattern* uses: ``/``, Quartus
    ``:``, or the one the file sets (``set_hierarchy_separator |``, #373), which
    is no character of a plain name; ``/`` for an object with none. A ``.``
    may be a generate block's, so it is not taken for one."""
    bare = re.sub(EXTENDED_ID, "", without_indexes(pattern))
    if "/" in bare:
        return "/"
    other = re.search(r"[^\w$.()\[\]*?\\-]", bare)
    return other[0] if other else "/"


def _deeper_path(path: str, pattern: str) -> str:
    """The SDC object *pattern* written from the instance *path* down, in the
    separator it uses itself."""
    sep = object_separator(pattern)
    return f"{path.replace('/', sep)}{sep}{pattern}"


def _paths_down_to(unit: str, h: Hierarchy, tops: _Tops, is_top: Callable[[str], bool]) -> set[str]:
    """The instance paths from the top-level units down to *unit*, each step
    with its generate blocks and an every-element index where it is an array or
    in a loop (#427); at most :data:`_MAX_LOW_PATHS`."""
    out: set[str] = set()
    todo: list[tuple[str, tuple[str, ...]]] = [(unit, ())]
    while todo and len(out) < _MAX_LOW_PATHS:
        at, path = todo.pop()
        if path and is_top(at):
            out.add("/".join(path))
            continue
        if len(path) > MAX_CONTEXT_DEPTH:
            continue
        insts = h.instances_of([at]).get(at, [])
        infos = h.step_infos(insts)
        arrayed = h.arrayed(insts)
        for inst in sorted(infos, reverse=True):
            step = ".".join([*infos[inst][4], infos[inst][0]]) + "[*]" * arrayed.get(inst, 0)
            todo.append((tops.unit_of_instance(inst), (step, *path)))
    return out


@dataclass(frozen=True)
class SdcInactive:
    """The SDC facts whose guard does not hold (#283): the pass 1 reads the
    commands under ``if {[llength [get_ports -quiet NAME]] > 0}`` with a
    ``guard`` attr, decided here, at analysis time, once the top-level
    ports are known."""

    #: CLOCK / TIMING_CONSTRAINT ids not read: as if the SDC had none.
    nodes: frozenset[str] = frozenset()
    #: ``set_clock_groups`` id -> the indices of its ``groups`` not read.
    groups: Mapping[str, frozenset[int]] = field(default_factory=dict)
    #: The objects whose guard fails, sorted: reported in ``unmatched_names``.
    misses: tuple[GuardObject, ...] = ()
    #: The objects that something below the top level fits, too: by its name
    #: (#521, #582), or as a path that starts there (#647).
    low_objects: Mapping[ObjectKey, LowObject] = field(default_factory=dict)
    #: The CONSTRAINS edges from those to what they do not name, and their pins
    #: on black boxes: not read.
    edges: frozenset[EdgeRef] = frozenset()
    #: Those by which a path names the target in some instances and not in others
    #: of the same names further down, each with the instance chains it names (ids,
    #: outermost first, #647).
    chains: Mapping[EdgeRef, tuple[InstancePath, ...]] = field(default_factory=dict)
    #: What the objects on black-box pins that have some of either name.
    boxes: Mapping[str, tuple[BlackBoxNet, ...]] = field(default_factory=dict)
    #: The paths, by ``(id, role, pattern)``, that start at the top level and
    #: further down (:func:`_other_tops`).
    other_tops: Mapping[tuple[str, str, str], OtherTops] = field(default_factory=dict)

    def vias(self, ref: EdgeRef, via: InstancePath) -> tuple[InstancePath, ...]:
        """The instance chains by which the object of the CONSTRAINS edge *ref*,
        bound through *via* (:func:`register_via`), names its target; none for an
        edge that is not read."""
        return () if ref in self.edges else self.chains.get(ref, (via,))

    def attrs(self, ref: EdgeRef, attrs: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        """The *attrs* of the CONSTRAINS edge *ref* as its object is read: once for
        each of its :attr:`chains`, bound through it."""
        if ref in self.edges:
            return []
        if ref not in self.chains:
            return [attrs]
        query, pattern = str(attrs.get("query") or ""), str(attrs.get("pattern") or "")
        one = _one_path(object_path(query, pattern))
        return [{**attrs, "via": list(via), "leaf_glob": one} for via in self.chains[ref]]

    def apart(self, src: str, pattern: object) -> bool:
        """Whether the object *pattern* of the SDC node *src* starts at the top
        level and further down (:attr:`other_tops`): the copies that two top-level
        units have of one module are then told apart, as it may not name all."""
        return any(key[0] == src and key[2] == pattern for key in self.other_tops)

    def box(self, ref: EdgeRef, box: BlackBoxNet) -> list[BlackBoxNet]:
        """:meth:`attrs` for the *box* of an object on a black-box pin."""
        return _boxes_read(ref, box, self.edges, self.chains)

    @property
    def key(self) -> Hashable:
        """What the SDC that is read depends on."""
        return self.nodes, self.edges, frozenset(self.chains.items())


def _one_path(path: Iterable[str]) -> bool:
    """Whether the instance names *path* have no glob: they name one instance."""
    return not any(ch in step for step in path for ch in "*?[")


def _boxes_read(
    ref: EdgeRef,
    box: BlackBoxNet,
    edges: Container[EdgeRef],
    chains: Mapping[EdgeRef, tuple[InstancePath, ...]],
) -> list[BlackBoxNet]:
    """:meth:`SdcInactive.box`: *box* bound through each chain, as pass 2 binds
    a path it reads by ids."""
    if ref in edges:
        return []
    if ref not in chains:
        return [box]
    one = _one_path(object_path(box.query, str(ref[1])))  # type: ignore[index]
    return [box._replace(query=BLACK_BOX_CELL_QUERY, via=via, leaf_glob=one) for via in chains[ref]]


#: No SDC fact is guarded off (#283).
NO_INACTIVE = SdcInactive()

#: The object a guard's query names, for its warning (#283, #295).
_GUARD_OBJECT_WORDS = {"cells": "cell", "nets": "net", "pins": "pin"}

#: The SDC node kinds a guard (#283) can be on.
GUARDED_KINDS = (NodeKind.CLOCK, NodeKind.TIMING_CONSTRAINT)


def is_guarded(attrs: Mapping[str, Any]) -> bool:
    """True for SDC node *attrs* with a guard (#283), on the node or a group."""
    return bool(attrs.get("guard") or attrs.get("group_guards"))


def sdc_inactive(
    guarded: Iterable[tuple[str, Mapping[str, Any], str]],
    named: Callable[[str, str], Iterable[str]],
    hierarchy: Callable[[], Hierarchy],
    name_of: Callable[[str], str],
    tops: Iterable[str] = (),
    blocks: Callable[[], BlockNets] | None = None,
) -> SdcInactive:
    """Decide the guards of the SDC nodes *guarded*, ``(id, attrs, file)``
    (#283). A ``ports`` object exists when a port of that name is a
    top-level unit's, as for :func:`port_object_notes` (#271): a configured
    top (*tops*) or a unit nothing instantiates. A ``cells`` object exists
    when its instance path, from the leaf up, starts in a top-level unit;
    a ``nets`` / ``pins`` object (#295) when a net named its leaf is
    declared in a unit its path reaches that way, and a ``pins`` object
    also when it names a port binding of a black-box cell (#271) so
    reached. An object with ``negate`` holds when it does not exist, and
    an ``{any: [...]}`` item when one of its guards holds (#295). *named*
    ``(kind, name)`` gives the parsed PORT (``"ports"``), INSTANCE
    (``"cells"``) or PORT / SIGNAL (``"nets"``) nodes of that name, and
    for ``"black_box"`` and ``CELL/PORT`` the instances named CELL bound
    to a port PORT of an unparsed module. A net in a generate block is none of
    *named*: *blocks* finds it by a name with its blocks (``u/gg.a_q``, #476).
    Shared by both builders."""
    items = [(n, a, f) for n, a, f in guarded if is_guarded(a)]
    if not items:
        return NO_INACTIVE
    top_names = frozenset(tops)
    cached: list[tuple[Hierarchy, _Tops]] = []

    def lookup() -> tuple[Hierarchy, _Tops]:
        if not cached:
            h = hierarchy()
            cached.append((h, _Tops(h)))
        return cached[0]

    def instances(unit: str) -> list[str]:
        return lookup()[0].instances_of([unit]).get(unit, [])

    def unit_of(node: str) -> str:
        return lookup()[1].unit_of_instance(node)

    def is_top(unit: str) -> bool:
        return name_of(unit) in top_names or not instances(unit)

    def from_top(unit: str, path: list[str], depth: int = 0) -> bool:
        """*unit* is a top-level unit, or an instance named ``path[-1]`` of
        it is in a unit the rest of *path* reaches from one."""
        if not path:
            return is_top(unit)
        if depth > MAX_CONTEXT_DEPTH:
            return False
        insts = instances(unit)
        vhdl = lookup()[0].vhdl(insts) if insts else set()  # #423
        step = path[-1]
        return any(
            (name_of(inst) == step or (inst in vhdl and name_of(inst) == vhdl_name(step)))
            and from_top(unit_of(inst), path[:-1], depth + 1)
            for inst in insts
        )

    held: dict[tuple[str, str], bool] = {}

    def holds(query: str, name: str) -> bool:
        if (query, name) not in held:
            path = name.split("/")
            if query == "ports":
                ok = any(is_top(unit_of(p)) for p in named("ports", name))
            elif query == "cells":
                ok = any(from_top(unit_of(inst), path[:-1]) for inst in named("cells", path[-1]))
            else:
                # A net or pin (#295): resolved by its leaf, as pass 2 does.
                ok = any(from_top(unit_of(net), path[:-1]) for net in named("nets", path[-1]))
                if not ok and query == "pins" and len(path) >= 2:
                    ok = any(
                        from_top(unit_of(inst), path[:-2])
                        for inst in named("black_box", "/".join(path[-2:]))
                    )
                if not ok and blocks is not None and has_object_path(static_pattern(name)):
                    ok = bool(blocks().at(static_pattern(name), is_top))
            held[(query, name)] = ok
        return held[(query, name)]

    nodes: set[str] = set()
    groups: dict[str, frozenset[int]] = {}
    misses: set[GuardObject] = set()

    def failing(guard: Any, file: str) -> list[GuardObject]:
        """The objects that make *guard* fail; none when it holds."""
        failed: list[GuardObject] = []
        for item in guard or ():
            if "any" in item:
                # A disjunction (#295) fails when each of its guards does.
                parts = [failing(term, file) for term in item["any"]]
                if all(parts):
                    failed.extend(o for part in parts for o in part)
                continue
            negate = bool(item.get("negate"))
            if holds(str(item["query"]), str(item["name"])) == negate:
                failed.append(
                    (str(item["query"]), str(item["name"]), file, int(item["line"]), negate)
                )
        return failed

    def fails(guard: Any, file: str) -> bool:
        failed = failing(guard, file)
        misses.update(failed)
        return bool(failed)

    for node, attrs, file in items:
        if fails(attrs.get("guard"), file):
            nodes.add(node)
            continue
        off = frozenset(
            i for i, guard in enumerate(attrs.get("group_guards") or ()) if fails(guard, file)
        )
        if off:
            groups[node] = off
    if not nodes and not groups:
        return NO_INACTIVE
    return SdcInactive(frozenset(nodes), groups, tuple(sorted(misses)))


def active_groups(
    tc_id: str, attrs: Mapping[str, Any], inactive: SdcInactive
) -> list[list[str]] | None:
    """The ``groups`` of a ``set_clock_groups`` whose guard holds (#283);
    ``None`` when it had groups and none is left: it declares nothing
    (never the bare form). Shared by both builders."""
    groups = list(attrs.get("groups") or [])
    off = inactive.groups.get(tc_id)
    if not off:
        return groups
    return [grp for i, grp in enumerate(groups) if i not in off] or None


def graph_named(g: nx.MultiDiGraph) -> Callable[[str, str], list[str]]:
    """The *named* lookup of :func:`sdc_inactive` over *g*: parsed PORT nodes
    (``"ports"``, as :func:`graph_nets_named` keeps them), INSTANCE nodes
    (``"cells"``) and parsed PORT / SIGNAL nodes outside any generate block
    (``"nets"``, #295, #476) by name, and the instances bound to a black-box port (``"black_box"``,
    ``CELL/PORT``, #295). A VHDL node matches its name in any case (#423)."""
    by_name: dict[tuple[str, str], list[str]] = defaultdict(list)
    vhdl: set[str] = set()
    for node_id, data in g.nodes(data=True):
        kind = data["kind"]
        attrs = data.get("attrs") or {}
        if kind in (NodeKind.PORT, NodeKind.SIGNAL):
            if not is_named(attrs) or attrs.get("source") == "elaborated":
                continue
            if kind is NodeKind.PORT:
                by_name[("ports", str(data["name"]))].append(node_id)
            if attrs.get("generate"):
                continue
            by_name[("nets", str(data["name"]))].append(node_id)
        elif kind is NodeKind.INSTANCE:
            by_name[("cells", str(data["name"]))].append(node_id)
        else:
            continue
        if data.get("language") is Language.VHDL:
            vhdl.add(node_id)
    for inst, inst_name, port, _expr in graph_black_box_connections(g):
        by_name[("black_box", f"{inst_name}/{port}")].append(inst)

    def named(query: str, name: str) -> list[str]:
        found = set(by_name.get((query, name), ()))
        if query != "black_box" and (low := vhdl_name(name)) != name:
            found.update(n for n in by_name.get((query, low), ()) if n in vhdl)
        return sorted(found)

    return named


def _graph_low_objects(g: nx.MultiDiGraph, skip: Container[str], tops: Iterable[str]) -> LowObjects:
    """:func:`low_objects` over a materialised graph, less the constraints in
    *skip*."""
    nodes = [
        (src, node)
        for src, node in g.nodes(data=True)
        if names_design_objects(node["kind"], node["attrs"]) and src not in skip
    ]
    return low_objects(
        [
            (object_key(src, data["attrs"]), target, object_start(data["attrs"]), (src, target, k))
            for src, node in nodes
            for _src, target, k, data in g.out_edges(src, keys=True, data=True)
            if data["kind"] is EdgeKind.CONSTRAINS
            and (
                g.nodes[target]["kind"] in (NodeKind.PORT, NodeKind.SIGNAL)
                or (
                    g.nodes[target]["kind"] is NodeKind.INSTANCE
                    and is_false_path(node["kind"], node["attrs"])
                )
            )
        ]
        + low_boxes(((src, node["attrs"]) for src, node in nodes), graph_black_box_nets(g)),
        lambda: GraphHierarchy(g),
        lambda n: str(g.nodes[n]["name"]),
        tops,
    )


def names_design_objects(kind: NodeKind, attrs: Mapping[str, Any]) -> bool:
    """Whether the objects of the SDC node of *kind* with *attrs* are read as
    names of the top level (:func:`low_objects`): those of a clock, a false path
    and a net-tying ``set_case_analysis``."""
    return kind is NodeKind.CLOCK or (
        kind is NodeKind.TIMING_CONSTRAINT and constraint_command(attrs) != ""
    )


def object_start(attrs: Mapping[str, Any]) -> ObjectStart | None:
    """Where the object of the CONSTRAINS edge *attrs* starts: a name without a
    path (an instance's, #521, a net's, a register's or a register pin's, #582),
    or a path (#647), a pin of an instance (``u/d``) included. ``None`` for one
    that is looked up at every level: with ``-hierarchical``, or whose first step
    is a glob (``*/u/r``); and for a ``get_ports`` object, which is read by its
    own rule (#269)."""
    query, pattern = str(attrs.get("query") or ""), str(attrs.get("pattern") or "")
    if attrs.get("hierarchical") or query == "ports":
        return None
    if via := attrs.get("via"):
        return None if starts_with_glob(pattern) else ObjectStart(via=str(via[0]))
    if query in (BLOCK_NET_QUERY, BLOCK_REGISTER_QUERY):
        return ObjectStart()  # its blocks are those of a top-level unit, with a glob too
    parts = split_sdc_path(pattern)
    if query == REGISTER_QUERY and names_register_pin(parts[-1]):
        parts = parts[:-1]
    if query == "cells" or len(parts) == 1:
        return ObjectStart(path=False)
    if starts_with_glob(pattern):
        return None
    return ObjectStart(tuple(object_path(query, pattern)))


def starts_with_glob(pattern: str) -> bool:
    """Whether the first step of the SDC object *pattern* is a glob (``p*/r``,
    and a flattened ``p_*``); an index is none (``p[*]/r``)."""
    first = rf"(?:{EXTENDED_ID}|[\w$()\\-])*[*?\[]"
    return re.match(first, without_indexes(pattern)) is not None


def low_boxes(
    nodes: Iterable[tuple[str, Mapping[str, Any]]], black_box: BlackBoxLookup
) -> list[LowEdge]:
    """The :data:`LowEdge` rows of the objects of the SDC *nodes* ``(id, attrs)``
    on the pins of black-box cells (#271, #282): pass 2 binds none, so each net
    *black_box* finds stands for an edge. ``u_bb/A`` starts where ``u_bb`` is."""
    out: list[LowEdge] = []
    for src, attrs in nodes:
        every = {(str(r), str(p)) for r, p in attrs.get("hierarchical_objects") or ()}
        for key, role in _BOX_OBJECT_ROLES.items():
            for pattern in dict.fromkeys(map(str, attrs.get(key) or ())):
                if not has_object_path(pattern):
                    continue
                named = (src, role, BLACK_BOX_QUERY, pattern)
                for box in black_box(pattern):
                    start: ObjectStart | None = ObjectStart(
                        tuple(object_path(box.query, pattern)), box.via[0] if box.via else ""
                    )
                    if (role, pattern) in every or starts_with_glob(pattern):
                        start = None
                    out.append((named, box.net, start, (src, pattern, box)))
    return out


#: The attrs of an SDC node that list its objects, and the role of each.
_BOX_OBJECT_ROLES = {
    "objects": "clock_source",
    "sources": MASTER_SOURCE_ROLE,
    "from": "from",
    "through": "through",
    "to": "to",
}


def graph_sdc_inactive(g: nx.MultiDiGraph, tops: Iterable[str] = ()) -> SdcInactive:
    """:func:`sdc_inactive` and :func:`low_objects` over a materialised graph."""
    tops = list(tops)
    inactive = _graph_guarded_off(g, tops)
    return _graph_low_objects(g, inactive.nodes, tops).added_to(inactive)


def _graph_guarded_off(g: nx.MultiDiGraph, tops: Iterable[str]) -> SdcInactive:
    guarded = [
        (node, data["attrs"], str(data.get("file") or ""))
        for node, data in g.nodes(data=True)
        if data["kind"] in GUARDED_KINDS and is_guarded(data["attrs"])
    ]
    if not guarded:
        return NO_INACTIVE
    return sdc_inactive(
        guarded,
        graph_named(g),
        lambda: GraphHierarchy(g),
        lambda n: str(g.nodes[n]["name"]),
        tops,
        lambda: graph_block_nets(g, lambda n: str(g.nodes[n]["name"]), tops),
    )


def sdc_active(g: nx.MultiDiGraph, inactive: SdcInactive) -> nx.MultiDiGraph:
    """*g* without the SDC nodes whose guard fails (#283) and the edges to what
    an object does not name (#521, #582), a read-only view; *g* itself when
    there are none. :func:`_sdc_edges` reads its other edges by the chains the
    object names (#647)."""
    if not inactive.nodes and not inactive.edges and not inactive.chains:
        return g
    view: nx.MultiDiGraph = nx.restricted_view(g, inactive.nodes, inactive.edges)
    view.graph = {**g.graph, _SDC_INACTIVE: inactive}
    return view


def waiving_false_path(attrs: Mapping[str, Any]) -> bool:
    """True for TIMING_CONSTRAINT *attrs* of a ``set_false_path`` that waives
    what it covers on its own (#280): not one with only ``-setup`` or
    ``-hold`` (the other check is still timed), nor only ``-rise`` or
    ``-fall``. Such a half false path neither suppresses a crossing nor
    declares its clocks asynchronous alone, but it does together with
    false paths on the same objects that cover the other half
    (:class:`EdgeCover`, #305)."""
    return (
        attrs.get("set_type") == "false_path"
        and not attrs.get("check")
        and not attrs.get("transition")
    )


#: The two edges of an endpoint object; a plain ``-from`` / ``-through`` /
#: ``-to`` object has both (#297). Also the two data transitions a
#: ``set_false_path`` covers without ``-rise`` / ``-fall`` (#305).
BOTH_EDGES = frozenset({"rise", "fall"})

#: The two timing checks a ``set_false_path`` covers without ``-setup`` /
#: ``-hold`` (#305).
BOTH_CHECKS = frozenset({"setup", "hold"})

#: The endpoint roles of a false path, in :data:`EdgePattern` order.
FALSE_PATH_ROLES = ("from", "through", "to")

#: What a false path covers through one of its objects (#297, #305): the
#: edges per role of :data:`FALSE_PATH_ROLES` (the paths it waives launch
#: on a ``from`` edge, pass a ``through`` edge and capture on a ``to``
#: edge of these), then the timing checks (``-setup`` / ``-hold``) and the
#: data transitions (``-rise`` / ``-fall``) it covers.
EdgePattern = tuple[frozenset[str], frozenset[str], frozenset[str], frozenset[str], frozenset[str]]

#: The pattern of a false path with no one-edge option and no half flag:
#: every path.
FULL_EDGES: EdgePattern = (BOTH_EDGES, BOTH_EDGES, BOTH_EDGES, BOTH_CHECKS, BOTH_EDGES)

_CoverKey = TypeVar("_CoverKey")


def object_edges(attrs: Mapping[str, Any], role: str, pattern: str) -> frozenset[str]:
    """The edges of the object *pattern* in *role* of a TIMING_CONSTRAINT's
    *attrs* (#297): one edge when every time it is named for that role it
    is through ``-rise_<role>`` (``rise``) or ``-fall_<role>`` (``fall``)
    options only; both otherwise. Pass 1 lists one-edge objects under
    ``rise_<role>`` / ``fall_<role>`` as well as under ``<role>``."""
    named = list(attrs.get(role) or ()).count(pattern)
    one = {e: list(attrs.get(f"{e}_{role}") or ()).count(pattern) for e in sorted(BOTH_EDGES)}
    if named > sum(one.values()) or not any(one.values()):
        return BOTH_EDGES
    return frozenset(e for e, n in one.items() if n)


def false_path_halves(attrs: Mapping[str, Any]) -> tuple[frozenset[str], frozenset[str]]:
    """``(checks, transitions)`` a ``set_false_path`` with *attrs* covers
    (#305): one check with only ``-setup`` or ``-hold`` (pass 1's ``check``,
    #280), one transition with only ``-rise`` or ``-fall`` (``transition``);
    both otherwise."""
    check, transition = attrs.get("check"), attrs.get("transition")
    return (
        frozenset({str(check)}) if check else BOTH_CHECKS,
        frozenset({str(transition)}) if transition else BOTH_EDGES,
    )


def edge_pattern(attrs: Mapping[str, Any], *objects: tuple[str, str]) -> EdgePattern:
    """The :data:`EdgePattern` a false path with *attrs* covers through its
    *objects* (``(role, pattern)`` pairs, #297): each object's own edges
    (:func:`object_edges`) for its role; for another role, the edges of
    any of its objects (both when it names none); then its checks and
    transitions (:func:`false_path_halves`, #305)."""
    own: dict[str, set[str]] = defaultdict(set)
    for role, pattern in objects:
        own[role] |= object_edges(attrs, role, pattern)
    dims: list[frozenset[str]] = []
    for role in FALSE_PATH_ROLES:
        if role in own:
            dims.append(frozenset(own[role]))
        elif attrs.get(role):
            dims.append(
                frozenset().union(*(object_edges(attrs, role, str(p)) for p in attrs[role]))
            )
        else:
            dims.append(BOTH_EDGES)
    checks, transitions = false_path_halves(attrs)
    return dims[0], dims[1], dims[2], checks, transitions


def covers_both_edges(patterns: Iterable[EdgePattern]) -> bool:
    """True when the false paths of *patterns* together cover every edge of
    every role, both checks and both transitions (#297, #305): e.g. a
    ``-rise_to`` and a ``-fall_to`` on one object, a ``-setup`` and a
    ``-hold`` one, or one plain ``-to``."""
    pats = list(patterns)
    return all(
        any(all(v in dim for v, dim in zip(point, p, strict=True)) for p in pats)
        for point in product(*(sorted(dim) for dim in FULL_EDGES))
    )


class EdgeCover(Generic[_CoverKey]):
    """The keys (net roots, clock-root pairs) that false paths waive (#297):
    those the :data:`EdgePattern` s added for them together cover
    (:func:`covers_both_edges`). A plain false path covers its keys alone;
    one named only by ``-rise_*`` or only by ``-fall_*`` options does not,
    nor one with only ``-setup`` / ``-hold`` or only ``-rise`` / ``-fall``
    (#305), unless others on the same keys cover the rest. Shared by both
    builders. Each key is also recorded under the false path that named it
    (*owner*, its constraint id), for :func:`uncovered_false_paths` (#307)."""

    def __init__(self) -> None:
        self._full: set[_CoverKey] = set()
        self._partial: dict[_CoverKey, set[EdgePattern]] = defaultdict(set)
        self._owned: dict[str, set[_CoverKey]] = defaultdict(set)

    def add(self, keys: Iterable[_CoverKey], pattern: EdgePattern, owner: str = "") -> None:
        """Record that a false path (*owner*) covering *pattern* names *keys*."""
        keys = set(keys)
        if owner:
            self._owned[owner] |= keys
        if pattern == FULL_EDGES:
            self._full.update(keys)
        else:
            for key in keys:
                self._partial[key].add(pattern)

    def owned(self, owner: str) -> set[_CoverKey]:
        """The keys the false path *owner* named."""
        return self._owned.get(owner, set())

    def patterns(self, key: _CoverKey) -> set[EdgePattern]:
        """The patterns recorded for *key* (#314)."""
        if key in self._full:
            return {FULL_EDGES}
        return set(self._partial.get(key, ()))

    def covered(self) -> set[_CoverKey]:
        """The keys the recorded false paths waive."""
        return self._full | {
            key
            for key, pats in self._partial.items()
            if key not in self._full and covers_both_edges(pats)
        }


def half_false_path(attrs: Mapping[str, Any]) -> bool:
    """True for TIMING_CONSTRAINT *attrs* of a ``set_false_path`` that alone
    covers only part of what a plain one does (#280, #297, #305): only
    ``-setup`` or ``-hold``, only ``-rise`` or ``-fall``, or an object named
    for a role only by ``-rise_*`` or only by ``-fall_*`` options."""
    if attrs.get("set_type") != "false_path":
        return False
    if attrs.get("check") or attrs.get("transition"):
        return True
    return any(
        object_edges(attrs, role, str(pattern)) != BOTH_EDGES
        for role in FALSE_PATH_ROLES
        for pattern in attrs.get(role) or ()
    )


def uncovered_false_paths(
    halves: Iterable[str],
    covers: Iterable[tuple[EdgeCover[Any], set[Any]]],
) -> set[str]:
    """The false paths of *halves* (:func:`half_false_path` constraint ids)
    that some key they name stays timed for (#307): per ``(cover,
    covered)`` of *covers*, a net root or clock-root pair a half names that
    the false paths of all SDC files, by any name of the same net, do not
    together cover (:meth:`EdgeCover.covered`). A half that names no key
    (every object matches nothing, or only cells) is not one: a plain false
    path on it would waive nothing either, and an object that matches no
    net is said on its own (#281)."""
    pairs = list(covers)
    out: set[str] = set()
    for tc_id in halves:
        owned = [(cover.owned(tc_id), covered) for cover, covered in pairs]
        if any(keys for keys, _c in owned) and any(not keys <= cov for keys, cov in owned):
            out.add(tc_id)
    return out


def add_false_path_pairs(
    cover: EdgeCover[tuple[str, str]],
    attrs: Mapping[str, Any],
    clock_objects: Iterable[tuple[str, str, set[str]]],
    owner: str = "",
    every_clock: Iterable[str] = (),
) -> None:
    """Record in *cover* the directional clock-root pairs of a clock-to-clock
    false path with *attrs*, from its clock objects ``(role, pattern,
    roots)``: a ``from`` clock launches, any other captures; each pair
    covers the edges of :func:`edge_pattern` (#297). Shared by both
    builders.

    A one-sided command (#315) — ``-from`` clocks and no ``-through`` /
    ``-to`` option, or ``-to`` clocks and no ``-from`` / ``-through`` —
    covers every path its clocks launch (or capture): its missing side is
    *every_clock* (the roots of every active SDC clock, as
    ``[get_clocks *]`` reads), in its direction only."""
    objs = list(clock_objects)
    launch = [o for o in objs if o[0] == "from"]
    capture = [o for o in objs if o[0] != "from"]
    every = sorted(set(every_clock))
    for f_role, f_pat, f_roots in launch:
        for t_role, t_pat, t_roots in capture:
            pattern = edge_pattern(attrs, (f_role, f_pat), (t_role, t_pat))
            cover.add(((a, b) for a in f_roots for b in t_roots), pattern, owner)
    if not every or attrs.get("through"):
        return
    if launch and not attrs.get("to"):
        for f_role, f_pat, f_roots in launch:
            pattern = edge_pattern(attrs, (f_role, f_pat))
            cover.add(((a, b) for a in f_roots for b in every), pattern, owner)
    elif not attrs.get("from"):
        for t_role, t_pat, t_roots in capture:
            pattern = edge_pattern(attrs, (t_role, t_pat))
            cover.add(((a, b) for a in every for b in t_roots), pattern, owner)


def black_box_false_path_objects(
    attrs: Mapping[str, Any], pattern: str, roots: frozenset[str]
) -> list[FalsePathObject]:
    """The objects of a false path's black-box pin *pattern* (#282) with
    *roots*: one per role that names it (#297)."""
    return [
        (role, pattern, roots, False)
        for role in FALSE_PATH_ROLES
        if pattern in (attrs.get(role) or ())
    ]


#: One resolved object of a ``set_false_path`` (#314): ``(role, pattern,
#: roots, is a clock)``; the roots are clock-net roots for a clock, net roots
#: (per instance path, #262) for a port, signal or black-box pin (#282).
FalsePathObject = tuple[str, str, frozenset[str], bool]

#: The port directions a ``set_false_path`` ``get_ports`` object cannot have
#: in each role (#342): an output port is no path startpoint (``-from``), an
#: input port no path endpoint (``-to``), and no path between two flops of
#: the design passes through an output port (``-through``, #348): a path
#: through it ends there, and the flop-to-flop path past it is timed through
#: the net, not the port object. Inout ports, ports of no known direction and
#: ``-through`` input ports are read as before (as their nets).
MISDIRECTED_PORTS: Mapping[str, frozenset[str]] = {
    "from": frozenset({"output", "out", "buffer"}),
    "through": frozenset({"output", "out", "buffer"}),
    "to": frozenset({"input", "in"}),
}


#: What a ``sdc_port_direction`` entry's warning says of its object, by role
#: (#342).
PORT_DIRECTION_MISS: Mapping[str, str] = {
    "from": (
        "matches an output port, which is no path startpoint; "
        "as in a timing tool, that match waives nothing"
    ),
    "through": (
        "matches an output port, through which no path between two flops "
        "passes; as in a timing tool, that match waives nothing"
    ),
    "to": (
        "matches an input port, which is no path endpoint; "
        "as in a timing tool, that match waives nothing"
    ),
}


#: The words for the direction of an input port.
INPUT_DIRECTIONS = frozenset({"input", "in"})


def misdirected_port(role: str, direction: object) -> bool:
    """True when a ``get_ports`` match with *direction* names no valid
    startpoint (``-from``), endpoint (``-to``) or flop-to-flop path point
    (``-through`` output port, #348) in *role* (#342): a timing tool warns
    and ignores it, so it names no net. Shared by both builders."""
    return str(direction or "").lower() in MISDIRECTED_PORTS.get(role, frozenset())


#: The direction words a hierarchical pin (:func:`hier_pin`, #391) is said
#: with, by port direction.
_PIN_DIRECTIONS: Mapping[str, str] = {
    "input": "input",
    "in": "input",
    "output": "output",
    "out": "output",
    "buffer": "output",
}


#: The pin direction of a hierarchical instance that is noted in each role
#: (:func:`hier_pin`, #391): a ``-to`` output pin, whose net the flop behind
#: it drives, and a ``-from`` input pin, whose net that flop reads. Read as a
#: point the paths pass, neither waives that flop's crossings. A ``-to`` input
#: pin (``u_sync/d``) or ``-from`` output pin is read so too, but the crossing
#: into or out of the flop behind it passes it, also with logic between the
#: two (:data:`PATH_PIN_DIRECTIONS`, #429), so the line does what it says and
#: is not noted.
NOTED_PIN_DIRECTIONS: Mapping[str, str] = {"to": "output", "from": "input"}

#: The pin direction of a hierarchical instance that, in each role, also
#: waives the crossings whose paths pass the pin with logic between it and
#: the flop behind it (:func:`_pin_state`, #429): a ``-to`` input pin, a
#: ``-from`` output pin, and a ``-to`` inout pin, or one of no known direction,
#: where the path enters the instance by it (#522). The others
#: (:data:`NOTED_PIN_DIRECTIONS`, a ``-from`` inout) waive only the crossings
#: that pass them on their own net. A ``-through`` pin of any direction waives
#: both (#515).
PATH_PIN_DIRECTIONS: Mapping[str, frozenset[str]] = {
    "to": frozenset({"input", "inout"}),
    "from": frozenset({"output"}),
}


def hier_pin(role: str, query: str, pattern: str, kind: NodeKind, direction: object) -> str:
    """``"input"`` / ``"output"`` when the ``set_false_path`` *role* object
    *pattern* of *query* matches, as a node of *kind* with *direction*, a
    port of a hierarchical instance (``get_pins u/q``: a pin on the
    instance's boundary, not a cell's); ``"inout"`` for such a pin of any
    other direction; else ``""`` (#391).

    It names the paths that pass that pin, not every one on its net (#515,
    :func:`_through_pins_state`): not those into another instance on the same
    net, nor one inside the instance beside an output pin. No path starts or
    ends at such a pin (the path ``a_q_reg/Q -> q_reg/D`` ends at the flop,
    before it reaches ``u/q``), so in a ``-from`` or ``-to`` option it is a
    point the paths pass too, alone and with other options alike, never the
    flop behind it. There it covers the crossings on its own net; a ``-to``
    input or inout pin and a ``-from`` output pin also those past it
    (:data:`PATH_PIN_DIRECTIONS`, #429); a ``-to`` output pin and a ``-from``
    input pin are noted (:data:`NOTED_PIN_DIRECTIONS`,
    :func:`~hdl_kgraph.graph.pin_flops.pin_direction_notes`). Shared by both builders."""
    if role not in FALSE_PATH_ROLES or query != "pins" or kind is not NodeKind.PORT:
        return ""
    if len(split_sdc_path(pattern)) < 2:
        return ""
    return _PIN_DIRECTIONS.get(str(direction or "").lower(), "inout")


#: What :func:`port_direction_state` makes of a ``get_ports`` match (#342,
#: #347, #365): read as before, noted (a joint option leaves its object out,
#: :meth:`FalsePaths.add`), noted and dropped (it names no net), or kept as
#: its net with a warning (a lone ``-to`` input port of a configured top that
#: is also instantiated by another unit).
PORT_KEPT, PORT_NOTED, PORT_DROPPED, PORT_WARNED = 0, 1, 2, 3


#: The roles in which a lone misdirected top-level port is dropped
#: (:func:`port_direction_state`, #347, #348).
_DROPPED_ROLES = frozenset({"from", "through"})


def sub_top_of(top: object, key: tuple[str, str, str]) -> str | None:
    """The configured-top unit name when *key* matches a port of a configured
    top that is also instantiated by another unit (#365), else ``None``."""
    return top.sub_top(key) if isinstance(top, TopPorts) else None


def port_direction_state(
    role: str,
    direction: object,
    joint: bool,
    top: Container[tuple[str, str, str]],
    match: tuple[str, str, str],
) -> int:
    """How the ``get_ports`` *match* ``(constraint id, pattern, PORT id)``
    with *direction* in *role* is read: with other options (*joint*), a match of the wrong
    direction (:func:`misdirected_port`) is :data:`PORT_NOTED` (#342).
    Alone, a ``-from`` or ``-through`` (#348) output port is
    :data:`PORT_DROPPED` when it is a top-level port, or a sub-module port
    bound to one (in *top*, :class:`TopPorts`, #347): as in a timing tool,
    it names no startpoint, and no flop-to-flop path passes through it, so
    it waives nothing (not the crossings launched by the flop that drives
    it). A lone ``-to`` input port of a configured top that is also
    instantiated by another unit is :data:`PORT_WARNED` (#365): it keeps the
    #271 / #294 net reading (waiving crossings on its net), but is no longer
    silent. Any other sub-module port, or a ``-to`` input port of a top
    nothing instantiates, keeps :data:`PORT_KEPT` (less dropped ports' nets,
    :func:`drop_port_nets`). Shared by both builders."""
    if not misdirected_port(role, direction):
        return PORT_KEPT
    if joint:
        return PORT_NOTED
    if role in _DROPPED_ROLES and match in top:
        return PORT_DROPPED
    if role == "to" and sub_top_of(top, match) is not None:
        return PORT_WARNED
    return PORT_KEPT


#: How one option of a false path, or the whole command, meets a crossing
#: (#314): it matches, it cannot be decided on the graph, or it does not.
MATCH, UNDECIDED, NO_MATCH = 2, 1, 0


def false_path_options(attrs: Mapping[str, Any]) -> list[tuple[str, frozenset[str]]]:
    """The options of a ``set_false_path`` with *attrs* (#314), each ``(role,
    patterns)``: its ``-from`` objects, each ``-through`` option (pass 1's
    ``through_groups`` when there are several, else one with all of them)
    and its ``-to`` objects, the one-edge forms (#297) included. A crossing
    must match every option; the objects of one option are alternatives."""
    out: list[tuple[str, frozenset[str]]] = []
    for role in FALSE_PATH_ROLES:
        named = [str(p) for p in attrs.get(role) or ()]
        if not named:
            continue
        groups = attrs.get("through_groups") if role == "through" else None
        if groups:
            out.extend((role, frozenset(str(p) for p in grp)) for grp in groups)
        else:
            out.append((role, frozenset(named)))
    return out


@dataclass(frozen=True)
class CrossingEnds:
    """What a false path's options are matched against for one crossing
    (#314). *net* is the crossing net's root; *launch_root* / *capture_root*
    the clock roots of its launching and capturing registers; *launch_nets*
    the roots of the net the launching register drives into it (the net
    itself when the register drives it, else every net it drives: the path
    leaves through one of them); *capture_nets* the roots of what the
    capturing registers drive. *reset* is True when the crossing enters the
    capturing registers through their asynchronous reset (a reset-domain
    crossing, or a net the capturing process resets on, #316): a ``-to``
    register data pin (``get_pins a_q_reg/D``) does not cover it.

    *through_nets* (#327) are the nets on the combinational paths from the
    launching register's nets to the crossing net (those launch nets
    included, the crossing net not), and *through_edges* the ``(read,
    driven)`` net pairs of the combinational processes along them
    (:func:`comb_paths`): a ``-through`` net among them matches when every
    path passes through it. When *through_known* is False the paths could
    not be told (the walk found no path from the launching register, or
    *through_cut*: it stopped at :data:`MAX_THROUGH_STEPS`): *through_nets*
    is then every net the walk reached, and a ``-through`` net among them
    is undecided, as is any ``-through`` net when the walk was cut.

    *launcher* and *capturers* (#329) are the launching and capturing
    register processes themselves: an instance object (``get_cells u_sync``)
    is matched against them (:meth:`SdcObjects.processes`).

    *through_hops* (#340) are the ``(read, process, driven)`` steps of the
    combinational processes behind *through_edges* (every step the walk
    reached when the paths are not known; none when it was cut): a
    ``-through`` instance is matched against the processes under it
    (:func:`_through_instance_state`). *through_reads* (#429) are the
    ``(process, read, net as read)`` of those steps, the last no alias-root:
    which of two ports on one net a process reads (:func:`_pin_steps`).
    *through_drives* (#515) are the ``(process, driven, net as driven)`` of
    those steps and of the launching register's nets, and of the crossing net
    alone when the walk was cut; *capture_reads* the ``(process, net as
    read)`` of the capturing registers on the crossing net: where a path
    enters or leaves an instance (:func:`_through_pins_state`)."""

    net: str
    launch_root: str
    capture_root: str
    launch_nets: frozenset[str]
    capture_nets: frozenset[str]
    reset: bool = False
    through_nets: frozenset[str] = frozenset()
    through_edges: frozenset[tuple[str, str]] = frozenset()
    through_known: bool = False
    through_cut: bool = False
    launcher: str = ""
    capturers: frozenset[str] = frozenset()
    through_hops: frozenset[tuple[str, str, str]] = frozenset()
    through_reads: frozenset[tuple[str, str, str]] = frozenset()
    through_drives: frozenset[tuple[str, str, str]] = frozenset()
    capture_reads: frozenset[tuple[str, str]] = frozenset()


#: Cap on the read edges :func:`comb_paths` examines per crossing (#327):
#: past it the walk stops and a ``-through`` net it reached is undecided.
MAX_THROUGH_STEPS = 4096


def comb_paths(
    index: CdcIndex, net: str, launch_nets: frozenset[str]
) -> tuple[frozenset[str], frozenset[str], frozenset[tuple[str, str]], bool, bool]:
    """The combinational paths into the crossing net *net* from
    *launch_nets* (#327), over *index*'s reads and drives: ``(cone, nets,
    edges, known, cut)``. *cone* is every net a combinational process (one with
    no clock) carries into *net*, transitively, the walk stopping at
    clocked processes; *nets* those of them on a path from a launch net
    (the launch nets included, *net* not); *edges* the ``(read, driven)``
    pairs along those paths. *cut* is True when the walk stopped at
    :data:`MAX_THROUGH_STEPS` read edges; *known* is False then, and when
    no launch net reaches *net*.
    Visits reads and drivers in sorted order, so both builders cut the walk
    alike. Shared by both builders."""
    clocked = index.proc_domain.keys() | index.ambiguous
    cone = {net}
    back: dict[str, set[str]] = defaultdict(set)  # driven net -> nets read into it
    todo = [net]
    steps = 0
    done = set()
    truncated = False
    while todo and not truncated:
        n = todo.pop()
        for proc in index.drivers.get(n, ()):
            if proc in clocked or (proc, n) in done:
                continue
            done.add((proc, n))
            for r in sorted({r for r, _c, _s in index.reads.get(proc, ())}):
                steps += 1
                if steps > MAX_THROUGH_STEPS:
                    truncated = True
                    break
                back[n].add(r)
                if r not in cone:
                    cone.add(r)
                    todo.append(r)
            if truncated:
                break
    forward: dict[str, set[str]] = defaultdict(set)
    for dst, srcs in back.items():
        for src in srcs:
            forward[src].add(dst)
    reached = set(launch_nets & cone)
    stack = sorted(reached)
    while stack:
        for nxt in forward.get(stack.pop(), ()):
            if nxt not in reached:
                reached.add(nxt)
                stack.append(nxt)
    known = not truncated and net in reached and net not in launch_nets
    nets = frozenset(reached - {net}) if known else frozenset()
    edges = (
        frozenset(
            (src, dst)
            for dst, srcs in back.items()
            if dst in reached
            for src in srcs
            if src in reached
        )
        if known
        else frozenset()
    )
    return frozenset(cone - {net}), nets, edges, known, truncated


def comb_hops(index: CdcIndex, net: str, nets: frozenset[str]) -> frozenset[tuple[str, str, str]]:
    """The ``(read, process, driven)`` steps of the combinational processes
    (no clock) that carry a net of *nets* into another, or into the crossing
    net *net* (#340): :func:`comb_paths`' edges with the process that makes
    each. Visits drivers in sorted order; shared by both builders."""
    clocked = index.proc_domain.keys() | index.ambiguous
    out: set[tuple[str, str, str]] = set()
    for dst in sorted(nets | {net}):
        for proc in index.drivers.get(dst, ()):
            if proc in clocked:
                continue
            out.update((src, proc, dst) for src, _c, _s in index.reads.get(proc, ()) if src in nets)
    return frozenset(out)


def crossing_ends(
    index: CdcIndex,
    net: str,
    launch_root: str,
    capture_root: str,
    launcher: str,
    capturers: Iterable[str],
    reset: bool = False,
    through: bool = False,
) -> CrossingEnds:
    """The :class:`CrossingEnds` of a crossing on *net* from the register
    process *launcher* to the processes *capturers*, from *index*'s drives
    (#314); *reset* when it enters them through their reset (#316). With
    *through* (some false path names a ``-through`` net,
    :attr:`FalsePaths.through`, or a pin read like one, #429), the
    combinational paths between them too
    (:func:`comb_paths`, #327). Shared by the CDC and RDC builders."""
    launched = frozenset(r for r, _c, _s in index.drives.get(launcher, ()))
    capturers = list(capturers)
    captured = frozenset(r for p in capturers for r, _c, _s in index.drives.get(p, ()))
    launch_nets = frozenset({net}) if net in launched or not launched else launched
    procs = frozenset(capturers)
    launch_drives = {
        (launcher, r, name)
        for r, _c, name in index.drives.get(launcher, ())
        if through and r in launch_nets
    }
    capture_reads = frozenset(
        (p, name)
        for p in (sorted(procs) if through else ())
        for r, _c, name in index.reads.get(p, ())
        if r == net
    )
    if not through or net in launch_nets:
        return CrossingEnds(
            net,
            launch_root,
            capture_root,
            launch_nets,
            captured,
            reset,
            launcher=launcher,
            capturers=procs,
            through_drives=frozenset(launch_drives),
            capture_reads=capture_reads,
        )
    cone, nets, edges, known, cut = comb_paths(index, net, launch_nets)
    reach = nets if known else cone
    hops = frozenset() if cut else comb_hops(index, net, reach)
    feeds = (
        {(proc, net) for proc in index.drivers.get(net, ())}
        if cut
        else {(proc, dst) for _s, proc, dst in hops}
    )
    return CrossingEnds(
        net,
        launch_root,
        capture_root,
        launch_nets,
        captured,
        reset,
        reach,
        edges,
        known,
        cut,
        launcher,
        procs,
        hops,
        frozenset(
            (proc, src, name)
            for proc in {p for _s, p, _d in hops}
            for src, _c, name in index.reads.get(proc, ())
            if src in reach
        ),
        frozenset(launch_drives)
        | {
            (proc, dst, name)
            for proc, dst in feeds
            for r, _c, name in index.drives.get(proc, ())
            if r == dst
        },
        capture_reads,
    )


def reset_reads(view: AliasView, resets: Iterable[tuple[str, str, float]]) -> set[tuple[str, str]]:
    """``(process, net root)`` of each RESETS edge (``process, net, conf``)
    of *view*, per instance copy: the nets a process resets on, for
    :attr:`CrossingEnds.reset` (#316). Shared by both builders."""
    return {(proc, view.find(net)) for proc, net, _c in view.expand_edges(resets)}


def _within(candidates: frozenset[str], roots: frozenset[str]) -> int:
    """Whether a crossing end with *candidates* (the nets it may be) is one
    of *roots*: :data:`MATCH` when every candidate is, :data:`NO_MATCH`
    when none is, :data:`UNDECIDED` when only some are."""
    hit = candidates & roots
    if not hit:
        return NO_MATCH
    return MATCH if hit == candidates else UNDECIDED


def _clock_end(role: str, ends: CrossingEnds) -> str:
    """The clock root a clock object in *role* is matched against (#314): a
    ``-from`` clock is the crossing's launch clock, any other its capture
    clock (as :func:`add_false_path_pairs` reads them)."""
    return ends.launch_root if role == "from" else ends.capture_root


def _net_ends(role: str, ends: CrossingEnds) -> frozenset[str]:
    """The nets a net object in *role* may name for a crossing (#314): a
    ``-from`` net is the net its launching register drives into it, a
    ``-to`` net one its capturing register drives, a ``-through`` net the
    crossing net, the launching register's net or a net on the
    combinational paths between them (:attr:`CrossingEnds.through_nets`,
    #327)."""
    if role == "from":
        return ends.launch_nets
    if role == "to":
        return ends.capture_nets
    return ends.launch_nets | ends.through_nets | {ends.net}


def _cuts(ends: CrossingEnds, roots: frozenset[str]) -> bool:
    """True when every combinational path of *ends* from a launch net to the
    crossing net passes through one of *roots* (#327)."""
    forward: dict[str, set[str]] = defaultdict(set)
    for src, dst in ends.through_edges:
        forward[src].add(dst)
    reached = set((ends.launch_nets & ends.through_nets) - roots)
    stack = sorted(reached)
    while stack:
        for nxt in forward.get(stack.pop(), ()):
            if nxt == ends.net:
                return False
            if nxt not in reached and nxt not in roots:
                reached.add(nxt)
                stack.append(nxt)
    return True


def _net_state(role: str, roots: frozenset[str], ends: CrossingEnds) -> int:
    """How the net objects of one option, with the union of their *roots*,
    meet a crossing's *ends* (#314). A ``-through`` net on the
    combinational paths into the crossing net matches when every path from
    the launching register passes through the option's nets, and is
    undecided when only some do or the paths are not known (#327)."""
    if role == "from":
        return _within(ends.launch_nets, roots)
    if role == "to":
        return _within(ends.capture_nets, roots)
    if ends.net in roots:
        return MATCH
    if ends.through_known:
        if roots & ends.through_nets:
            return MATCH if _cuts(ends, roots) else UNDECIDED
        return NO_MATCH
    state = _within(ends.launch_nets, roots)
    if state == NO_MATCH and (ends.through_cut or roots & ends.through_nets):
        return UNDECIDED
    return state


#: The processes an instance object of a false path stands for (#329,
#: :meth:`SdcObjects.processes`): ``(pattern, under, maybe)``, *under* the
#: register processes surely in the instance's subtree, *maybe* those that
#: also stand for instances outside it.
InstanceObject = tuple[str, frozenset[str], frozenset[str]]


def _end_state(procs: frozenset[str], under: frozenset[str], maybe: frozenset[str]) -> int:
    """Whether the crossing end *procs* (its launching or capturing register
    processes) is under an instance (#329): :data:`MATCH` when every one is
    in *under*, :data:`UNDECIDED` when some are or may be, else
    :data:`NO_MATCH`."""
    if procs and procs <= under:
        return MATCH
    return UNDECIDED if procs & (under | maybe) else NO_MATCH


def _avoids(ends: CrossingEnds, blocked: Container[tuple[str, str, str]]) -> bool:
    """True when some combinational path of *ends* from a launch net reaches
    the crossing net without a step in *blocked* (#340)."""
    forward: dict[str, list[str]] = defaultdict(list)
    for hop in sorted(ends.through_hops):
        if hop not in blocked:
            forward[hop[0]].append(hop[2])
    reached = set(ends.launch_nets & ends.through_nets)
    stack = sorted(reached)
    while stack:
        for nxt in forward.get(stack.pop(), ()):
            if nxt == ends.net:
                return True
            if nxt not in reached:
                reached.add(nxt)
                stack.append(nxt)
    return False


def _through_instance_state(
    under: frozenset[str], maybe: frozenset[str], ends: CrossingEnds
) -> int:
    """How a ``-through`` instance, with the processes *under* it and those
    *maybe* under it (:meth:`SdcObjects.processes`), meets a crossing's
    *ends* (#340), as a path through the instance's pins:

    * a crossing from a flop under it to one outside, or from outside into
      one under it, passes through them: :data:`MATCH`;
    * one between two flops under it does not (:data:`NO_MATCH`);
    * one between two flops outside passes when every combinational path
      from the launch to the crossing net takes a step of a process under
      it (:attr:`CrossingEnds.through_hops`): it enters the instance and
      leaves it. Only some paths, or paths that could not be told, are
      :data:`UNDECIDED`, as for a ``-through`` net (#327);
    * an end or a step that is only *maybe* under it is :data:`UNDECIDED`."""
    launch = _end_state(frozenset({ends.launcher} - {""}), under, maybe)
    capture = _end_state(ends.capturers, under, maybe)
    if {launch, capture} == {MATCH, NO_MATCH}:
        return MATCH
    if launch == MATCH and capture == MATCH:
        return NO_MATCH
    if UNDECIDED in (launch, capture):
        return UNDECIDED
    inside = {hop for hop in ends.through_hops if hop[1] in under}
    doubt = {hop for hop in ends.through_hops if hop[1] in maybe}
    if ends.through_cut:
        return UNDECIDED if under or maybe else NO_MATCH
    if not inside and not doubt:
        return NO_MATCH
    if ends.through_known and not _avoids(ends, inside):
        return MATCH
    return UNDECIDED


def _instance_state(role: str, objs: Iterable[InstanceObject], ends: CrossingEnds) -> int:
    """How the instance objects *objs* of one option meet a crossing's
    *ends* (#329): a ``-to`` instance matches when every capturing process
    is under it, a ``-from`` one when the launching process is, undecided
    when only some are or one may be; a ``-through`` instance when the
    crossing's paths pass through its pins (:func:`_through_instance_state`,
    #340)."""
    objs = list(objs)
    if not objs:
        return NO_MATCH
    under = frozenset().union(*(u for _p, u, _m in objs))
    maybe = frozenset().union(*(m for _p, _u, m in objs))
    if role == "through":
        return _through_instance_state(under, maybe, ends)
    ends_procs = ends.capturers if role == "to" else frozenset({ends.launcher} - {""})
    return _end_state(ends_procs, under, maybe)


def _reach(starts: Iterable[str], steps: Iterable[tuple[str, str]]) -> set[str]:
    """*starts* and every net the ``(net, next net)`` *steps* lead to."""
    nexts: dict[str, set[str]] = defaultdict(set)
    for src, dst in steps:
        nexts[src].add(dst)
    seen = set(starts)
    stack = sorted(seen)
    while stack:
        fresh = nexts.get(stack.pop(), set()) - seen
        seen |= fresh
        stack.extend(fresh)
    return seen


def _pin_steps(
    role: str, pin: PinPath, named: frozenset[str], ends: CrossingEnds
) -> tuple[int, set[tuple[str, str, str]]]:
    """How the paths of *ends* pass the hierarchical *pin* in *role* (#429):
    ``(state, steps)``, *steps* the combinational steps
    (:attr:`CrossingEnds.through_hops`) that read the pin's net on its far
    side: inside the instance for a ``-to`` input or inout pin, outside it for
    a ``-from`` output pin; *named* are the ports of all the option's pins.
    :data:`MATCH` when those steps surely pass the pin and the flop at the
    role's end of the crossing (the capturing one for ``-to``) is surely in
    the instance, :data:`NO_MATCH` when no step does or that flop is
    outside, else :data:`UNDECIDED`: the pin's net also stands for another
    port of the instance (``.d(x), .e(x)``), or, in a module analysed once
    for several instances, for a net on the pin's other side."""
    end = _end_state(
        ends.capturers if role == "to" else frozenset({ends.launcher} - {""}), pin.under, pin.maybe
    )
    if end == NO_MATCH:
        return NO_MATCH, set()
    if ends.through_cut:
        return UNDECIDED, set()
    hops = ends.through_hops
    reads = {hop for hop in hops if hop[0] == pin.root}
    inside = {hop for hop in reads if hop[1] in pin.under}
    unsure = {hop for hop in reads if hop[1] in pin.maybe}
    steps = inside if role == "to" else reads - inside - unsure
    if not steps:
        return (UNDECIDED if unsure else NO_MATCH), set()
    # What drives the pin's net on the paths: from outside the instance for an
    # input pin, from inside it for an output pin, or it is another net too.
    feeds = {proc for _s, proc, dst in hops if dst == pin.root}
    if pin.root in ends.launch_nets:
        feeds.add(ends.launcher)
    if pin.direction == "inout" and feeds & (pin.under | pin.maybe):
        # The instance drives the pin's net too (#522): a path from there to a
        # reader inside passes no pin.
        return (NO_MATCH if feeds <= pin.under else UNDECIDED), set()
    twins = {port for port, root in pin.others if root == pin.root}
    shared = not twins <= named
    if role == "from" and (shared or not feeds <= pin.under):
        return UNDECIDED, set()
    if role == "to" and (shared or feeds & (pin.under | pin.maybe)):
        # Only a process that reads the pin's port itself (or one of the
        # instance's on its net, named too) surely passes it.
        exact = {pin.port} | (twins & named)
        other = {p for p, r, name in ends.through_reads if r == pin.root and name not in exact}
        steps = {hop for hop in steps if hop[1] not in other}
        if not steps:
            return UNDECIDED, set()
    if end != MATCH or not pin.single:
        # The flop may be in another instance of the module, unless the path
        # stays in the pin's one between the two: it takes only steps surely
        # inside, and touches none of the other ports.
        if role == "to":
            near = _reach({dst for _s, _p, dst in steps}, {(s, d) for s, _p, d in hops})
            between = {proc for src, proc, _d in hops if src in near}
        else:
            near = _reach({pin.root}, {(d, s) for s, _p, d in hops})
            between = {proc for _s, proc, dst in hops if dst in near}
        if near & {root for _port, root in pin.others} or not between <= pin.under:
            return UNDECIDED, set()
    return MATCH, steps


def _pin_state(role: str, pins: Iterable[PinPath], ends: CrossingEnds) -> int:
    """How the hierarchical *pins* of one ``-to`` or ``-from`` option meet a
    crossing whose own net is not theirs (#429): as the same pins in a
    ``-through`` option (:func:`_net_state`, #327), but by the pins
    themselves and not every net they are bound to, and with the option's
    end of the crossing behind the pin (:func:`_pin_steps`).
    :data:`MATCH` when every combinational path from the launching register
    passes one of them, :data:`UNDECIDED` when only some do or it cannot be
    told. A crossing into a reset is left to the pin's own net (#316)."""
    if ends.reset:
        return NO_MATCH
    pins = list(pins)
    named = frozenset(pin.port for pin in pins)
    found = [_pin_steps(role, pin, named, ends) for pin in pins]
    if all(state == NO_MATCH for state, _steps in found):
        return NO_MATCH
    sure = {hop for state, steps in found if state == MATCH for hop in steps}
    return MATCH if sure and ends.through_known and not _avoids(ends, sure) else UNDECIDED


#: Whether a process uses a pin's net by the pin itself (or another one the
#: option names), by another port of the instance on that net, or by some
#: other name or several (:func:`_port_use`).
_OWN, _OTHER, _UNKNOWN = "own", "other", "unknown"


def _port_use(names: set[str], pin: PinPath, twins: set[str]) -> str:
    """How a process that uses the net of *pin* by *names* names it; *twins*
    are the instance's other ports on the net that the option does not name."""
    if names and not names & twins and names <= {pin.port, *(p for p, _r in pin.others)}:
        return _OWN
    return _OTHER if names and names <= twins else _UNKNOWN


def _pin_passed(pin: PinPath, feed: tuple[int, str], take: tuple[int, str], shared: bool) -> int:
    """Whether a path passes *pin* between the process that drives its net
    (*feed*) and the one that reads it (*take*), each ``(whether it is in
    the pin's instance, how it names the net)`` (#515): into the instance for
    an input pin, out of it for an output pin, either for another one.
    *shared* when the option leaves out another port of the instance on the
    net: a process that does not name the port may go by that one."""
    (feed_in, feed_use), (take_in, take_use) = feed, take
    into = out = NO_MATCH
    if pin.direction != "output" and take_in != NO_MATCH and take_use != _OTHER:
        if pin.direction == "input" and take_use == _OWN:
            into = take_in  # nothing inside drives an input port's net
        elif feed_in == NO_MATCH:
            into = UNDECIDED if shared and take_use != _OWN else take_in
        elif pin.direction == "input" or feed_in == UNDECIDED or shared:
            into = UNDECIDED
    if pin.direction != "input" and feed_in != NO_MATCH and feed_use != _OTHER:
        if take_in == NO_MATCH:
            out = UNDECIDED if shared and feed_use != _OWN else feed_in
        elif UNDECIDED in (feed_in, take_in):
            out = UNDECIDED
        elif shared and take_use != _OWN:
            # Out by the pin and back in by the other port.
            out = MATCH if (feed_use, take_use) == (_OWN, _OTHER) else UNDECIDED
    return max(into, out)


def _through_pins_state(
    pins: Iterable[PinPath], ends: CrossingEnds, roots: frozenset[str] = frozenset()
) -> int:
    """How the hierarchical *pins* of one option, with its nets *roots*, meet
    a crossing's *ends*, as points its paths pass (#515): :data:`MATCH` when
    every path from the launching to the capturing registers passes one of
    them (:func:`_pin_passed`) or a net of *roots*, :data:`UNDECIDED` when
    only some do, or when it cannot be told (a walk past its bound, a module
    analysed once for an instance in the pin's and one outside), else
    :data:`NO_MATCH`. Each path is read as steps, a process that reads one
    net and drives the next, and the capture as the last one."""
    pins = list(pins)
    named = {pin.port for pin in pins}
    captures = {(ends.net, proc, "") for proc in ends.capturers}
    names: dict[tuple[str, str], set[str]] = defaultdict(set)  # (process, net) -> as read
    for proc, src, name in ends.through_reads:
        names[proc, src].add(name)
    for proc, name in ends.capture_reads:
        names[proc, ends.net].add(name)
    feeds: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for proc, dst, name in ends.through_drives:
        feeds[dst][proc].add(name)
    by_root: dict[str, list[PinPath]] = defaultdict(list)
    for pin in pins:
        by_root[pin.root].append(pin)

    def side(proc: str, pin: PinPath) -> int:
        return MATCH if proc in pin.under else UNDECIDED if proc in pin.maybe else NO_MATCH

    sure: set[tuple[str, str, str]] = set()
    some = ends.through_cut and any(root != ends.net for root in by_root)
    for step in [*sorted(captures), *sorted(ends.through_hops)]:
        net, reader, _dst = step
        if net not in by_root:
            continue
        states = set()
        for driver, driven in sorted(feeds[net].items()) or [("", set())]:
            best = NO_MATCH
            for pin in by_root[net]:
                twins = {port for port, root in pin.others if root == net} - named
                feed = (
                    (side(driver, pin), _port_use(driven, pin, twins))
                    if driver
                    else (UNDECIDED, _UNKNOWN)  # what drives the net is not known
                )
                take = (side(reader, pin), _port_use(names[reader, net], pin, twins))
                best = max(best, _pin_passed(pin, feed, take, bool(twins)))
            states.add(best)
        if states == {MATCH}:
            sure.add(step)
        elif states != {NO_MATCH}:
            some = True
    if not sure:
        return UNDECIDED if some else NO_MATCH
    if captures <= sure:
        return MATCH
    if ends.net in ends.launch_nets or not ends.through_known:
        return UNDECIDED
    sure |= {hop for hop in ends.through_hops if hop[0] in roots or hop[2] in roots}
    return UNDECIDED if _avoids(ends, sure) else MATCH


def _pins_meet(
    role: str, pins: list[PinPath], ends: CrossingEnds, roots: frozenset[str] = frozenset()
) -> int:
    """How the hierarchical *pins* of one option in *role*, with its nets
    *roots*, meet a crossing's *ends*: a ``-through`` one as a point its paths
    pass (:func:`_through_pins_state`, #515), a ``-to`` or ``-from`` one so on
    the pin's own net only, and past logic with the option's end of the
    crossing behind the pin (:func:`_pin_state`, #429)."""
    if role == "through":
        return _through_pins_state(pins, ends, roots)
    own = [pin for pin in pins if pin.root == ends.net]
    past = [pin for pin in pins if pin.direction in PATH_PIN_DIRECTIONS[role]]
    return max(_through_pins_state(own, ends), _pin_state(role, past, ends))


#: Why a ``-to`` / ``-from`` pin leaves a crossing listed whose path passes it
#: and whose flop is not outside the instance (:func:`_pins_fed_through`, #522):
#: the ``reason`` of its ``sdc_pin_feed_through`` entry.
FED_RESET, FED_INOUT = "reset", "inout"


def _passes_pin(pin: PinPath, ends: CrossingEnds, named: Container[str] = ()) -> bool:
    """Whether some path of *ends* surely passes the hierarchical *pin* before
    it reaches the crossing's net (#518): a process inside the instance reads
    the pin's net and one outside drives it, or, for a pin that is no input,
    the other way round. One that may go by another port of the instance on
    that net, not in *named*, counts only when it uses the pin's port."""
    if not ends.through_known:
        return False
    twins = {port for port, root in pin.others if root == pin.root and port not in named}
    inner = pin.under | pin.maybe

    def by_pin(uses: Iterable[tuple[str, str, str]]) -> dict[str, bool]:
        """Each process that uses the pin's net -> whether by the pin."""
        out: dict[str, bool] = defaultdict(bool)
        for proc, net, name in uses:
            if net == pin.root:
                out[proc] |= name == pin.port or not twins
        return out

    feeds, takes = by_pin(ends.through_drives), by_pin(ends.through_reads)
    into = (
        any(own and proc in pin.under for proc, own in takes.items()) and not feeds.keys() <= inner
    )
    out = (
        any(own and proc in pin.under for proc, own in feeds.items()) and not takes.keys() <= inner
    )
    return (into and pin.direction != "output") or (out and pin.direction != "input")


def _pins_fed_through(
    role: str, pins: Iterable[tuple[str, PinPath]], ends: CrossingEnds
) -> set[tuple[str, str]]:
    """The ``(pattern, reason)`` of the ``(pattern, pin)`` *pins* of a ``-to``
    or ``-from`` option that some path of *ends* passes (:func:`_passes_pin`)
    without being covered, *reason* one of:

    * ``""``: the capturing (``-to``) or launching (``-from``) flop is outside
      the pin's instance, so the pin is no end of the path (#518);
    * :data:`FED_RESET`: the path ends in the reset of a flop, which a pin
      covers on its own net only (:func:`_pin_state`, #522);
    * :data:`FED_INOUT`: a ``-from`` inout pin, which covers the crossings on
      its own net only (:data:`PATH_PIN_DIRECTIONS`, #522)."""
    end = ends.capturers if role == "to" else frozenset({ends.launcher} - {""})
    found: list[tuple[str, str, PinPath]] = []
    for pattern, pin in pins:
        if role == "from" and pin.direction == "inout":
            found.append((pattern, FED_INOUT, pin))
        elif pin.direction not in PATH_PIN_DIRECTIONS.get(role, ()):
            continue  # noted by its direction (#391)
        elif _end_state(end, pin.under, pin.maybe) == NO_MATCH:
            found.append((pattern, "", pin))
        elif ends.reset:
            found.append((pattern, FED_RESET, pin))
    # Pins on one net may only pass together, by a port that is not told.
    named = {pin.port for _p, _why, pin in found}
    return {(pattern, why) for pattern, why, pin in found if _passes_pin(pin, ends)} or {
        (pattern, why) for pattern, why, pin in found if _passes_pin(pin, ends, named)
    }


#: One option of a false path for one crossing (:meth:`JointFalsePath.option_states`):
#: ``(state, hits)`` of all its objects, and of those that name no bits.
OptionState = tuple[int, list[tuple[str, str]], int, list[tuple[str, str]]]


_NO_NETS: Mapping[str, Container[str]] = MappingProxyType({})


@dataclass(frozen=True)
class JointFalsePath:
    """A ``set_false_path`` whose objects span several options and include a
    net (#314): it waives only the crossings that match all of its options
    together (:func:`false_path_options`), through the edges of the
    objects that match (:func:`edge_pattern`, #297, #305)."""

    tc_id: str
    attrs: Mapping[str, Any]
    #: One ``(role, objects)`` per option; each object ``(pattern, roots,
    #: is a clock)``.
    options: tuple[tuple[str, tuple[tuple[str, frozenset[str], bool], ...]], ...]
    #: The ``-to`` register data pins (``a_q_reg/D``, #316; ``a_q_reg/CE``,
    #: #328): they do not cover a crossing into the flop's reset
    #: (:attr:`CrossingEnds.reset`).
    data_pins: frozenset[str] = frozenset()
    #: The ``-to`` register reset pins (``a_q_reg/CLR``, #328): they cover
    #: only a crossing into the flop's reset, the twin of :attr:`data_pins`.
    reset_pins: frozenset[str] = frozenset()
    #: The ``-through`` register output pins (``a_q_reg/Q``, #328): matched
    #: as the launch, as a ``-from`` one is.
    launch_pins: frozenset[str] = frozenset()
    #: The instance objects of each option, in :attr:`options` order
    #: (:data:`InstanceObject`, #329); empty when it names no instance.
    instances: tuple[tuple[InstanceObject, ...], ...] = ()
    #: The register names under some elements of an instance array or
    #: iterations of a generate loop (``u_arr[1]/q_reg``, #350): their net
    #: stands for every element's flop, so a crossing they alone match is
    #: undecided, as for an element instance object (#343).
    elements: frozenset[str] = frozenset()
    #: ``(role, pattern, pin)`` of each pin of a hierarchical instance
    #: (:func:`hier_pin`): it matches the crossings whose paths pass it
    #: (:func:`_through_pins_state`, #515); a ``-from`` / ``-to`` one those
    #: on its own net, and past logic as :func:`_pin_state` reads it (#429).
    pin_paths: tuple[tuple[str, str, PinPath], ...] = ()
    #: The objects that name some bits of a net only, with these (#692).
    bits: Parts = field(default_factory=dict)
    #: Those of them that stand alone and waive every crossing on their net,
    #: whatever the option (:attr:`FalsePaths.root_cover`).
    on_net: frozenset[str] = frozenset()

    def reads_through(self) -> bool:
        """True when some option is a ``-through`` (#327), or names a pin the
        crossings' paths may pass (:attr:`pin_paths`)."""
        return bool(self.pin_paths) or any(role == "through" for role, _objs in self.options)

    def named_roots(self) -> set[str]:
        """Every root its objects name, and every process its instance
        objects stand for (#329): a crossing it matches has one of them as
        an end."""
        out = {r for _role, objs in self.options for _p, roots, _c in objs for r in roots}
        out |= {pin.root for _role, _p, pin in self.pin_paths}
        for objs in self.instances:
            for _p, under, maybe in objs:
                out |= under | maybe
        return out

    def through_instance(self) -> bool:
        """True when a ``-through`` option names an instance (#329): it may
        meet any crossing."""
        return any(
            role == "through" and insts
            for (role, _objs), insts in zip(self.options, self.instances, strict=False)
        )

    def match(self, ends: CrossingEnds) -> tuple[int, EdgePattern | None]:
        """``(state, pattern)``: :data:`MATCH` / :data:`UNDECIDED` /
        :data:`NO_MATCH` for the crossing with *ends*, and (unless no match)
        the :data:`EdgePattern` of the objects that match or may."""
        state = MATCH
        hits: list[tuple[str, str]] = []
        for i in range(len(self.options)):
            best, found = self._option_state(i, ends)
            if best == NO_MATCH:
                return NO_MATCH, None
            hits.extend(found)
            state = min(state, best)
        return state, edge_pattern(self.attrs, *hits)

    def option_states(self, ends: CrossingEnds) -> list[OptionState] | None:
        """What each option says of the crossing with *ends*: with all objects, as if
        each named its nets as a whole, and without those that name some bits
        (:attr:`bits`); ``None`` when an option does not match either way (#692)."""
        out: list[OptionState] = []
        for i, (role, _objs) in enumerate(self.options):
            state, hits = self._option_state(i, ends)
            if state == NO_MATCH:
                return None
            some = {pattern: nets for (held, pattern), nets in self.bits.items() if held == role}
            out.append(
                (state, hits, *(self._option_state(i, ends, some) if some else (state, hits)))
            )
        return out

    def match_way(
        self, states: list[OptionState], ends: CrossingEnds, way: Path
    ) -> tuple[int, EdgePattern | None]:
        """:meth:`match` for the bits on one *way* of the crossing with *ends* (#692),
        whose :meth:`option_states` are *states*. An object on some bits matches
        where the way passes them, and never where the name of the whole net
        would not."""
        state = MATCH
        hits: list[tuple[str, str]] = []
        for i, (every, found, whole, sure) in enumerate(states):
            best, near = whole, sure
            if whole != MATCH and found is not sure:
                here, at = self._way_state(i, ends, way)
                best = max(whole, min(every, here))
                near = [*sure, *(hit for hit in found if hit in at)]
            if best == NO_MATCH:
                return NO_MATCH, None
            hits.extend(near)
            state = min(state, best)
        return state, edge_pattern(self.attrs, *hits)

    def _way_state(self, i: int, ends: CrossingEnds, way: Path) -> tuple[int, set[tuple[str, str]]]:
        """Whether *way* passes the nets, or the bits of them, that the *i*-th option
        names, and the ``(role, pattern)`` of the objects it passes or may."""
        from hdl_kgraph.graph.path_bits import bits_state

        role, objs = self.options[i]
        skip = self.data_pins if ends.reset else self.reset_pins
        passed: set[Spot | None] = {*way.passed, way.at, way.launch}
        ends_at: set[Spot | None] = {way.capture if role == "to" else way.launch}
        near: list[tuple[str, frozenset[str], set[Spot | None]]] = [
            (p, frozenset({pin.root}), passed)
            for held, p, pin in self.pin_paths
            if held == role and (role, p) in self.bits
        ]
        for p, roots, is_clock in objs:
            if p in self.on_net:
                near.append((p, roots, {way.at}))
            elif not (is_clock or (role == "to" and p in skip)):
                at_end = role != "through" or p in self.launch_pins
                near.append((p, roots, ends_at if at_end else passed))
        best = NO_MATCH
        hits: set[tuple[str, str]] = set()
        for pattern, roots, spots in near:
            some = self.bits.get((role, pattern), {})
            here = max(bits_state(spot, roots, some) for spot in spots)
            if here != NO_MATCH:
                hits.add((role, pattern))
            best = max(best, here)
        return best, hits

    def _option_state(
        self, i: int, ends: CrossingEnds, without: Mapping[str, Container[str]] = _NO_NETS
    ) -> tuple[int, list[tuple[str, str]]]:
        """``(state, hits)`` of the *i*-th option for the crossing with *ends*:
        :data:`MATCH` / :data:`UNDECIDED` / :data:`NO_MATCH`, and the ``(role,
        pattern)`` of its objects that match or may. The nets that a pattern in
        *without* has there are left out: one glob may name some bits of a net and
        the whole of another (#705)."""
        role, objs = self.options[i]
        insts = self.instances[i] if self.instances else ()
        clock = _clock_end(role, ends)
        clocks_hit = [p for p, roots, is_clock in objs if is_clock and clock in roots]
        if clocks_hit:
            return MATCH, [(role, p) for p in clocks_hit]
        skip = self.data_pins if ends.reset else self.reset_pins
        nets = [
            (p, roots)
            for p, roots, is_clock in objs
            if not is_clock
            and not (role == "to" and p in skip)
            and not any(root in without.get(p, ()) for root in roots)
        ]
        on_net = [(p, r) for p, r in nets if p in self.on_net]
        nets = [(p, r) for p, r in nets if p not in self.on_net]
        # A -through register is matched as the launch (#328).
        launch = [(p, r) for p, r in nets if role == "through" and p in self.launch_pins]
        nets = [(p, r) for p, r in nets if (p, r) not in launch]
        best = self._nets_state(role, nets, ends) if nets else NO_MATCH
        if launch:
            best = max(best, self._nets_state("from", launch, ends))
        if any(ends.net in roots for _p, roots in on_net):
            best = MATCH
        # The paths that pass a hierarchical pin (#429, #515).
        passed = [
            (p, pin)
            for r, p, pin in self.pin_paths
            if r == role and pin.root not in without.get(p, ())
        ]
        state_at = self._pins_state(role, passed, ends, nets)
        best = max(best, state_at)
        # An instance stands for the flops under it (#329).
        best = max(best, _instance_state(role, insts, ends))
        if best == NO_MATCH:
            return NO_MATCH, []
        near = _net_ends(role, ends)
        hits = [(role, p) for p, roots in nets if roots & near]
        hits.extend((role, p) for p, roots in launch if roots & ends.launch_nets)
        hits.extend((role, p) for p, roots in on_net if ends.net in roots)
        hits.extend((role, o[0]) for o in insts if _instance_state(role, [o], ends))
        if state_at == best:
            hits.extend((role, p) for p, pin in passed if _pins_meet(role, [pin], ends))
        return best, hits

    def fed_through(self, ends: CrossingEnds) -> set[tuple[str, str, str]]:
        """The ``(role, pattern, reason)`` of the hierarchical pins that keep this
        false path from matching the crossing with *ends* although its paths
        pass them (:func:`_pins_fed_through`, #518): empty when the command
        matches, or fails for another reason too. A pin of some elements the
        analysis cannot tell apart (:attr:`elements`) is left out."""
        out: set[tuple[str, str, str]] = set()
        if not self.pin_paths:
            return out
        for i, (role, _objs) in enumerate(self.options):
            if self._option_state(i, ends)[0] != NO_MATCH:
                continue
            pins = [
                (p, pin) for r, p, pin in self.pin_paths if r == role and p not in self.elements
            ]
            found = _pins_fed_through(role, pins, ends)
            if not found:
                return set()
            out |= {(role, p, why) for p, why in found}
        return out

    def _pins_state(
        self,
        role: str,
        pins: list[tuple[str, PinPath]],
        ends: CrossingEnds,
        nets: Iterable[tuple[str, frozenset[str]]] = (),
    ) -> int:
        """:func:`_pins_meet` of the ``(pattern, pin)`` *pins* of one option,
        *nets* its net objects: undecided, not a match, when the match needs
        a pin or net of some elements the analysis cannot tell apart
        (:attr:`elements`, #350)."""
        if not pins:
            return NO_MATCH
        nets = list(nets)
        roots: frozenset[str] = frozenset().union(*(r for _p, r in nets))
        state = _pins_meet(role, [pin for _p, pin in pins], ends, roots)
        if state == MATCH and any(p in self.elements for p, _x in [*pins, *nets]):
            whole = [pin for p, pin in pins if p not in self.elements]
            roots = frozenset().union(*(r for p, r in nets if p not in self.elements))
            if _pins_meet(role, whole, ends, roots) != MATCH:
                return UNDECIDED
        return state

    def _nets_state(
        self, role: str, nets: list[tuple[str, frozenset[str]]], ends: CrossingEnds
    ) -> int:
        """:func:`_net_state` of the ``(pattern, roots)`` net objects *nets*
        of one option: undecided, not a match, when the match needs an
        element register (:attr:`elements`, #350)."""
        union = frozenset().union(*(roots for _p, roots in nets))
        state = _net_state(role, union, ends)
        if state == MATCH and any(p in self.elements for p, _r in nets):
            whole = frozenset().union(*(r for p, r in nets if p not in self.elements))
            if _net_state(role, whole, ends) != MATCH:
                return UNDECIDED
        return state


#: A ``-to`` / ``-from`` pin of a hierarchical instance that a crossing's paths
#: only pass (#518): ``(constraint id, role, pattern, reason)``, *reason* as
#: :func:`_pins_fed_through` gives it (#522).
FedPin = tuple[str, str, str, str]

#: One crossing for :attr:`FalsePaths.fed` (:func:`feed_key`).
FeedKey = tuple[str, str, frozenset[str], str]


def feed_key(net: str, launch_root: str, capturers: Iterable[str], capture_root: str) -> FeedKey:
    """The crossing on *net* between the two clock roots into the register
    processes *capturers*, whichever registers launch it."""
    return net, launch_root, frozenset(capturers), capture_root


class UnsettledPaths(set[str]):
    """The false paths, by constraint id, that the graph cannot match to a crossing they
    may waive; and those that waive some bits of a crossing that stays listed for its
    others (#692)."""

    def __init__(self) -> None:
        super().__init__()
        self.partial: set[str] = set()
        #: Why the graph cannot match each (#590): :data:`UNDECIDED_REASONS`, or ``""``.
        self.reasons: dict[str, set[str]] = defaultdict(set)


#: Why the graph cannot match a false path to a crossing, the ``reason`` of its
#: ``sdc_undecided_false_path`` entry (#590), and how it reads. One without a reason
#: has one of those that :func:`unmatched_lines` lists.
UNDECIDED_REASONS = {
    "instances": "a net stands for the nets of several instances, as their module has too many "
    "instances to be analysed one by one",
    "bits": "it names bits of a vector, and which bits the crossing takes is not known",
}


class FalsePaths:
    """The object ``set_false_path`` s of a design, read the way both
    builders share (#314). A command naming only clocks is a clock-level
    declaration (:func:`add_false_path_pairs`, #276); with clocks on one
    side only, the other is every clock (*every_clock*, #315). One with a net in a
    single option (``-to`` alone, one ``-through``) waives every crossing on
    that net, as before; others on the same net add up per edge, check and
    transition (:class:`EdgeCover`, #297, #305). One whose objects span
    several options waives a crossing only when its launch matches the
    ``-from``, its net every ``-through`` and its capture the ``-to``
    (:class:`JointFalsePath`); when the graph cannot tell (a register
    process that drives several nets, only some named), the crossing stays
    listed and the command is noted (``undecided``).

    A half false path (:func:`half_false_path`, #307) of the first two kinds
    is judged by its keys (:func:`uncovered_false_paths`, :meth:`covered`);
    a joint one, and a lone ``-through`` one, by the crossings it matches: it
    stays timed when one of them is not waived (:attr:`open_halves`)."""

    def __init__(
        self,
        every_clock: Iterable[str] = (),
        clock_names: Mapping[str, Iterable[str]] = MappingProxyType({}),
    ) -> None:
        #: Root -> the SDC clocks on it, of *clock_names* (clock -> its roots).
        self.clock_names: dict[str, set[str]] = defaultdict(set)
        for name, roots in clock_names.items():
            for root in roots:
                self.clock_names[root].add(name)
        #: The roots of every active SDC clock: the missing side of a
        #: one-sided clock false path (:func:`add_false_path_pairs`, #315).
        self.every_clock = frozenset(every_clock)
        self.pair_cover: EdgeCover[tuple[str, str]] = EdgeCover()
        self.root_cover: EdgeCover[str] = EdgeCover()
        #: :attr:`root_cover` with the nets of the lone hierarchical pins, which
        #: waive only the crossings that pass them (#515): what completes a
        #: half false path on a net with no crossing to judge it by.
        self.net_cover: EdgeCover[str] = EdgeCover()
        self.joint: list[JointFalsePath] = []
        self._by_key: dict[str, list[JointFalsePath]] = defaultdict(list)
        #: The half false paths that are not joint (#307).
        self.halves: list[str] = []
        #: Those of them naming hierarchical pins only: judged by the crossings
        #: they match, if any (#515).
        self.pin_halves: set[str] = set()
        #: The half false paths matched as joint ones (#307, #314), a lone
        #: ``-through`` net too (#523).
        self.joint_halves: set[str] = set()
        #: The false paths :meth:`waives` found to match some crossing.
        self._matched: set[str] = set()
        #: Those of :attr:`joint_halves` that match a crossing :meth:`waives`
        #: found not waived: they stay timed for it (#307, #314).
        self.open_halves: set[str] = set()
        #: Constraint id -> its net roots on the paths of a crossing it
        #: matches that :meth:`waives` found waived, for :attr:`joint_halves`:
        #: the crossing may be past logic, on another net (#523).
        self._reached: dict[str, set[str]] = defaultdict(set)
        #: The crossing nets :meth:`waives` judged past the single-option
        #: cover, and those of them some crossing on which it did not waive.
        self._seen: set[str] = set()
        self._open: set[str] = set()
        self._covered: tuple[set[tuple[str, str]], set[str]] = (set(), set())
        #: True when some false path names a ``-through`` net, or a pin the
        #: crossings' paths may pass (:data:`PATH_PIN_DIRECTIONS`, #429): the
        #: crossings' ends then carry their combinational paths
        #: (:func:`crossing_ends`, #327).
        self.through = False
        #: The joint false paths with a ``-through`` instance (#329): matched
        #: against every crossing.
        self._any: list[JointFalsePath] = []
        #: ``(constraint id, pattern)`` of each ``-through`` instance object,
        #: and those some crossing's paths pass through (:meth:`passes`,
        #: #340): the others waive nothing (:meth:`idle_through`).
        self.through_cells: set[tuple[str, str]] = set()
        self.passed: set[tuple[str, str]] = set()
        #: ``(constraint id, role, pattern)`` of each ``get_ports`` object
        #: with a match of the wrong direction (:func:`misdirected_port`,
        #: #342): noted as a ``sdc_port_direction`` entry.
        self.misdirected: set[tuple[str, str, str]] = set()
        #: ``(constraint id, role, pattern) -> configured-top names`` for a
        #: lone ``-to`` input port of a configured top that is also a
        #: sub-module (#365): keeps the net reading and warns.
        self.misdirected_applied: dict[tuple[str, str, str], set[str]] = defaultdict(set)
        #: Net root -> ``(constraint id, edge pattern)`` of each single-option
        #: ``-from`` / ``-to`` net object naming some elements of an array or
        #: loop that the analysis cannot tell apart (#387): a crossing on
        #: that net is undecided, not waived.
        self.element_nets: dict[str, list[tuple[str, EdgePattern]]] = defaultdict(list)
        #: ``(constraint id, role, pattern) -> {(direction, port id)}`` of
        #: each ``-to`` object matching an output pin, or ``-from`` object an
        #: input pin, of a hierarchical instance (:func:`hier_pin`,
        #: :data:`NOTED_PIN_DIRECTIONS`, #391): noted as a
        #: ``sdc_pin_direction`` entry (:func:`~hdl_kgraph.graph.pin_flops.pin_direction_notes`).
        self.hier_pins: dict[tuple[str, str, str], set[tuple[str, str]]] = defaultdict(set)
        #: Those of its keys whose pattern (``u/*``) matches a net or a pin that is
        #: not noted, too: the note then names the pins it is about (#431).
        self.mixed_pins: set[tuple[str, str, str]] = set()
        #: The false paths with a net of several instances past the limit (#590,
        #: :meth:`SdcObjects.past_limit`).
        self.past_limit: set[str] = set()
        #: The pins of each ``-from`` / ``-to`` object that names some, and the
        #: objects that name a net or a clock, too (#430).
        self.pin_points: dict[tuple[str, str, str], list[PinPath]] = defaultdict(list)
        self.net_objects: set[tuple[str, str, str]] = set()
        #: The crossings :meth:`waives` did not waive, by :func:`feed_key` ->
        #: the pins their paths only pass (:data:`FedPin`, #518).
        self.fed: dict[FeedKey, set[FedPin]] = defaultdict(set)
        #: Which bits a process reads and writes, for the objects that name some
        #: bits of a net (#692); set once the analysis has its index.
        self.reach: BitReach | None = None
        self._ways: PathBits | None = None
        #: By :func:`feed_key`, of the false paths on some bits of a net: those that
        #: waive some launching flop's bits, and those that leave another's (#692).
        self._waived_part: dict[FeedKey, set[str]] = defaultdict(set)
        self._left_part: dict[FeedKey, set[str]] = defaultdict(set)

    def covered(self, uncovered: set[str] | None = None) -> tuple[set[tuple[str, str]], set[str]]:
        """``(clock-root pairs, net roots)`` the clock-level and single-option
        false paths waive (:meth:`EdgeCover.covered`); *uncovered*, when
        given, collects their halves no other completes
        (:func:`uncovered_false_paths`, #307)."""
        pairs, roots = self.pair_cover.covered(), self.root_cover.covered()
        self._covered = (pairs, roots)
        if uncovered is not None:
            uncovered |= uncovered_false_paths(
                self.halves, [(self.pair_cover, pairs), (self.net_cover, roots)]
            )
        return pairs, roots

    def add(
        self,
        tc_id: str,
        attrs: Mapping[str, Any],
        objects: Iterable[FalsePathObject],
        registers: Container[tuple[str, str]] = (),
        ports: Container[tuple[str, str]] = (),
        instances: Mapping[tuple[str, str], tuple[frozenset[str], frozenset[str]]] | None = None,
        misdirected: Iterable[tuple[str, str]] = (),
        elements: Container[tuple[str, str]] = (),
        misdirected_applied: Mapping[tuple[str, str], Iterable[str]] | None = None,
        pins: Mapping[tuple[str, str], Iterable[tuple[str, str]]] | None = None,
        pin_paths: Iterable[tuple[str, str, PinPath]] = (),
        bits: ObjectBits | None = None,
    ) -> None:
        """Record the ``set_false_path`` *tc_id* with *attrs* and its resolved
        *objects*. The ``(role, pattern)`` objects in *registers* name a flop
        by its synthesized register name (:data:`REGISTER_QUERY`, #316): in
        a single option too, they are matched at the flop's end of a crossing
        (``-to``: the crossings into it), not as a net to waive every
        crossing on. Those in *ports* are ``get_ports`` objects (#324): a
        port is a path endpoint of its own, so with other options a ``-to``
        port covers no flop-to-flop crossing (not the one into the flop that
        drives it); alone it waives the crossings on its net, as before.
        *instances* maps each ``(role, pattern)`` object naming a
        hierarchical instance (#329) to the ``(under, maybe)`` processes it
        stands for (:meth:`SdcObjects.processes`): in any option, alone too,
        it is matched at the flop's end of a crossing (:func:`_instance_state`),
        with the other options as a joint one. The ``(role, pattern)``
        objects in *misdirected* match a ``get_ports`` port of the wrong
        direction (:func:`misdirected_port`, #342): with other options, a
        ``-from`` output port names no launch (not the flop that drives it),
        and no flop-to-flop path passes through a ``-through`` output port
        (#348), so the caller passes that match (only that one: not a net
        of the same name, #348) with no net roots: it matches nothing, and
        it is noted (:attr:`misdirected`). Alone, a top-level ``-from`` or
        ``-through`` output port is left out of *objects* by the caller and
        only noted here (:func:`port_direction_state`, #347, #348); a
        sub-module port, or a
        ``-to`` input port, waives the crossings on its net, as before
        (#271, #294), with *misdirected_applied* noting the configured-top
        sub-module matches (#365). The objects in *elements* name a register
        (#350) or a net (#387) under some elements of an array or loop that
        the analysis cannot tell from the other elements' (not split, or
        sharing their net, :meth:`SdcObjects.element_exact`): a crossing
        they alone match is undecided (:attr:`JointFalsePath.elements`;
        alone, a ``-through`` is matched as a joint one and a ``-from`` /
        ``-to`` net through :attr:`element_nets`), never waived on the net
        every element shares. *pins* maps each ``(role, pattern)`` object
        matching a pin of a hierarchical instance (:func:`hier_pin`, #391) to
        its ``(direction, port id)`` matches; a ``-to`` output or ``-from``
        input pin is noted (:data:`NOTED_PIN_DIRECTIONS`, :attr:`hier_pins`).
        *pin_paths* are their ``(role, pattern, pin)``
        (:meth:`SdcObjects.pin_paths`): alone and with other options, each
        covers the crossings whose paths pass it, not every one on its net
        (:attr:`JointFalsePath.pin_paths`, #429, #515), so the caller passes
        those matches with no net roots. *bits* are the objects that name some
        bits of a net only (#692): alone too, each is matched as a joint one."""
        objs = list(objects)
        passed = tuple(sorted(set(pin_paths), key=lambda p: (p[0], p[1], p[2].port)))
        pins = pins or {}
        for (role, pat), found in sorted(pins.items()):
            for direction, port in sorted(set(found)):
                if direction == NOTED_PIN_DIRECTIONS.get(role):
                    self.hier_pins[(tc_id, role, pat)].add((direction, port))
                elif role in NOTED_PIN_DIRECTIONS:
                    self.mixed_pins.add((tc_id, role, pat))
        named = {(tc_id, role, pat) for role, pat, roots, _clock in objs if roots}
        self.mixed_pins |= named
        self.net_objects |= named
        for role, pat, point in passed:
            if role in NOTED_PIN_DIRECTIONS:
                self.pin_points[(tc_id, role, pat)].append(point)
        inst_objs = sorted((instances or {}).items())
        clock_objects = [(role, pat, set(roots)) for role, pat, roots, clock in objs if clock]
        nets = [(role, pat, roots) for role, pat, roots, clock in objs if not clock]
        options = false_path_options(attrs)
        half = half_false_path(attrs)
        self.misdirected.update((tc_id, role, pat) for role, pat in sorted(set(misdirected)))
        for (role, pat), units in sorted((misdirected_applied or {}).items()):
            self.misdirected_applied[(tc_id, role, pat)].update(units)
        self.through |= any(role == "through" for role, _p, _r in nets)
        # A -through instance is matched on the crossings' paths too (#340).
        some: Parts = {}
        if bits is not None:
            some = bits.parts(lambda obj: edge_pattern(attrs, obj))
        lone: list[tuple[str, str, frozenset[str]]] = []  # on some bits, on their net
        through_cells = {(tc_id, pat) for (role, pat), _procs in inst_objs if role == "through"}
        self.through |= bool(through_cells) or bool(passed)
        self.through_cells |= through_cells
        if not (nets or inst_objs) or len(options) < 2:
            # Clock-to-clock (#276), or a net in one option (#297, #305).
            for role, pat, roots in nets:
                if (role, pat) in registers:
                    continue
                if (role, pat) in elements:
                    # An element net it cannot tell apart (#387): undecided
                    # on the crossings on its net, never waived on it.
                    if role != "through":  # a -through is matched as a joint one
                        for root in sorted(roots):
                            self.element_nets[root].append(
                                (tc_id, edge_pattern(attrs, (role, pat)))
                            )
                    continue
                parted = frozenset(roots) & some.get((role, pat), {}).keys()
                if parted and role != "through":
                    lone.append((role, pat, parted))
                self.root_cover.add(roots - parted, edge_pattern(attrs, (role, pat)), tc_id)
                self.net_cover.add(roots, edge_pattern(attrs, (role, pat)), tc_id)
            for role, pat, pin in passed:
                if (role, pat) not in elements:
                    self.net_cover.add({pin.root}, edge_pattern(attrs, (role, pat)), tc_id)
            add_false_path_pairs(self.pair_cover, attrs, clock_objects, tc_id, self.every_clock)
            if half:
                self.halves.append(tc_id)
                if passed and not self.root_cover.owned(tc_id):
                    self.pin_halves.add(tc_id)
            # A lone -through also covers the crossings past its nets, when
            # every path into them passes through one (#327): matched like a
            # joint one, its halves still judged by their nets. So is a lone
            # pin of an instance, by the crossings that pass it (#429, #515).
            objs = [
                (role, pat, roots, False)
                for role, pat, roots in nets
                if (role, pat) in registers or role == "through"
            ]
            objs += [(role, pat, roots, False) for role, pat, roots in lone]
            if not objs and not inst_objs and not passed:
                return
        if half:
            self.joint_halves.add(tc_id)
        data_pins, reset_pins, launch_pins = (
            frozenset(
                pat
                for o_role, pat in (o[:2] for o in objs)
                if o_role == role and (role, pat) in registers and register_pin(pat) in pins
            )
            for role, pins in (
                ("to", REGISTER_DATA_PINS),
                ("to", REGISTER_RESET_PINS),
                ("through", REGISTER_PINS["through"]),
            )
        )
        joint = JointFalsePath(
            tc_id,
            attrs,
            tuple(
                (
                    role,
                    tuple(
                        (pat, frozenset(roots), clock)
                        for o_role, pat, roots, clock in objs
                        if o_role == role
                        and pat in patterns
                        and not (role == "to" and (role, pat) in ports and not lone)  # #324
                    ),
                )
                for role, patterns in options
            ),
            data_pins,
            reset_pins,
            launch_pins,
            tuple(
                tuple(
                    (pat, under, maybe)
                    for (o_role, pat), (under, maybe) in inst_objs
                    if o_role == role and pat in patterns
                )
                for role, patterns in options
            )
            if inst_objs
            else (),
            frozenset(
                o[1] for o in [*(o[:2] for o in objs), *(p[:2] for p in passed)] if o in elements
            ),
            passed,
            {obj: some[obj] for obj in some if obj not in elements},
            frozenset(pat for _role, pat, _roots in lone),
        )
        self.joint.append(joint)
        if joint.through_instance():
            self._any.append(joint)
        for key in joint.named_roots():
            self._by_key[key].append(joint)

    def passes(self, ends: CrossingEnds) -> None:
        """Record in :attr:`passed` the ``-through`` instance objects the
        crossing with *ends* may pass through (#340), whatever the other
        options of their commands and whether it is waived."""
        for joint in self._any:
            for (role, _objs), insts in zip(joint.options, joint.instances, strict=False):
                if role != "through":
                    continue
                for obj in insts:
                    key = (joint.tc_id, obj[0])
                    if key not in self.passed and _instance_state(role, [obj], ends) != NO_MATCH:
                        self.passed.add(key)

    def idle_through(self) -> set[tuple[str, str]]:
        """The ``-through`` instance objects no crossing :meth:`passes`
        through so far (#340)."""
        return self.through_cells - self.passed

    def waives(
        self, ends: CrossingEnds, covered: Container[str], undecided: set[str] | None = None
    ) -> bool:
        """True when the false paths waive the crossing with *ends*: its net is
        in *covered* (:meth:`EdgeCover.covered` of :attr:`root_cover`), or the
        joint ones matching it, with the single-option ones on its net, cover
        every edge, check and transition. *undecided*, when given, collects
        the joint ones that would have, had the graph told whether they
        match."""
        if ends.net in covered:
            return True
        self._seen.add(ends.net)
        if self._waives(ends, undecided):
            return True
        self._open.add(ends.net)
        return False

    def _waives(self, ends: CrossingEnds, undecided: set[str] | None) -> bool:
        """:meth:`waives` past the single-option cover."""
        ends_keys = {ends.net, ends.launch_root, ends.capture_root}
        ends_keys |= ends.launch_nets | ends.capture_nets | ends.through_nets
        ends_keys |= ends.capturers | {ends.launcher}  # instance objects (#329)
        candidates = {j.tc_id: j for k in sorted(ends_keys) for j in self._by_key.get(k, ())}
        candidates.update((j.tc_id, j) for j in self._any)
        if ends.through_cut:
            # Past the walk's bound any -through net may be on the paths
            # (#327), as may any pin the paths may pass (#429).
            candidates.update((j.tc_id, j) for j in self.joint if j.reads_through())
        elements = self.element_nets.get(ends.net, ())
        if not candidates and not elements:
            return False
        sure = self.root_cover.patterns(ends.net)
        maybe: set[EdgePattern] = {pattern for _tc, pattern in elements}
        pending: list[str] = [tc_id for tc_id, _pattern in elements]
        matched: list[str] = []
        # Those that name some bits of a net are matched way by way (#692).
        parted: dict[str, list[OptionState]] = {}
        for tc_id in sorted(candidates):
            if candidates[tc_id].bits:
                if (states := candidates[tc_id].option_states(ends)) is not None:
                    parted[tc_id] = states
                continue
            state, pattern = candidates[tc_id].match(ends)
            if pattern is None:
                continue
            if state == MATCH:
                sure.add(pattern)
                matched.append(tc_id)
                self._matched.add(tc_id)
            else:
                maybe.add(pattern)
                pending.append(tc_id)
        done: set[str] = set()  # what waives some way
        left = False  # some way is not waived
        ways: list[Path | None] = [*self._ways_of(ends)] if parted else [None]
        for way in ways:
            here, may = set(sure), set(maybe)
            took, unsure = list(matched), list(pending)
            by_bits: set[str] = set()
            for tc_id, states in parted.items():
                if way is None:
                    break
                state, pattern = candidates[tc_id].match_way(states, ends, way)
                if pattern is None:
                    continue
                if state == MATCH:
                    here.add(pattern)
                    took.append(tc_id)
                    self._matched.add(tc_id)
                else:
                    may.add(pattern)
                    unsure.append(tc_id)
                    if all(every == MATCH for every, *_rest in states):
                        by_bits.add(tc_id)
            if here and covers_both_edges(here):
                done.update(took)
                continue
            left = True
            self.open_halves.update(t for t in took if t in self.joint_halves)
            if undecided is not None and unsure and covers_both_edges(here | may):
                undecided.update(unsure)
                if isinstance(undecided, UnsettledPaths):
                    for tc_id in unsure:
                        why = "instances" if tc_id in self.past_limit else ""
                        undecided.reasons[tc_id].add(why or ("bits" if tc_id in by_bits else ""))
        if parted:
            # Each launching flop is judged by itself, and one entry may stand for more.
            key = feed_key(ends.net, ends.launch_root, ends.capturers, ends.capture_root)
            self._waived_part[key] |= done & parted.keys()
            if left:
                self._left_part[key] |= parted.keys()
            if isinstance(undecided, UnsettledPaths):
                undecided.partial |= self._waived_part[key] & self._left_part[key]
        if not left:
            for tc_id in self.joint_halves & done:
                self._reached[tc_id] |= self.net_cover.owned(tc_id) & ends.through_nets
            return True
        fed = {(tc, *pin) for tc, joint in candidates.items() for pin in joint.fed_through(ends)}
        if fed:
            key = feed_key(ends.net, ends.launch_root, ends.capturers, ends.capture_root)
            self.fed[key] |= fed
        return False

    def _ways_of(self, ends: CrossingEnds) -> list[Path]:
        """The ways of the crossing with *ends*, by the bits that the false paths name
        (:class:`~hdl_kgraph.graph.path_bits.PathBits`, #692)."""
        from hdl_kgraph.graph.path_bits import PathBits

        if self._ways is None:
            named: dict[str, list[Named]] = defaultdict(list)
            tracked: set[str] = set()
            for joint in self.joint:
                if joint.bits:
                    tracked |= joint.named_roots()
                for each in joint.bits.values():
                    for root, bits in each.items():
                        named[root] += bits
            self._ways = PathBits(self.reach, named, tracked)
        return self._ways.paths(ends)

    def settle(self, uncovered: Iterable[str]) -> set[str]:
        """The half false paths that stay timed (#307), from those the
        single-option and clock-level cover leaves open (*uncovered*,
        :meth:`covered`), once :meth:`waives` has judged every crossing: a
        single-option half whose open net roots had crossings, all waived
        with the joint false paths (#314), is completed after all, and so is
        a lone ``-through`` one whose nets lie on the paths of a waived
        crossing past logic (#523); a joint
        half is open when a crossing it matches is not waived
        (:attr:`open_halves`), and so is a lone ``-through`` one, on
        hierarchical pins (#515) or nets (#523). A net
        with no crossing is judged by the false paths that name it, by a pin
        too (:attr:`net_cover`), as is a pin no crossing passes."""
        pairs, roots = self._covered
        named = self.net_cover.covered()
        done = (self._seen - self._open) | (named - self._seen)
        out = set(self.open_halves)
        for tc_id in uncovered:
            lone_pin = tc_id in self.pin_halves
            if lone_pin and tc_id in self._matched:
                continue
            open_roots = self.net_cover.owned(tc_id) - roots
            settled = (
                bool(open_roots)
                and self.pair_cover.owned(tc_id) <= pairs
                and open_roots
                <= (named if lone_pin else done | (self._reached[tc_id] - self._open))
            )
            if not settled:
                out.add(tc_id)
        return out


class DeclaredSafe(NamedTuple):
    """SDC-declared safe crossings (:func:`_declared_safe_crossings`)."""

    #: Clock-root pairs ``set_clock_groups`` declares asynchronous, both ways.
    async_pairs: set[frozenset[str]]
    #: Directional clock-root pairs of clock-to-clock false paths.
    pairs: set[tuple[str, str]]
    #: Net roots single-option false paths waive.
    roots: set[str]
    #: The object false paths, for the joint ones (#314).
    paths: FalsePaths


def _declared_safe_crossings(
    g: nx.MultiDiGraph,
    view: AliasView,
    inactive: SdcInactive = NO_INACTIVE,
    drop: Container[tuple[str, str, str]] = (),
    sources: GeneratedSources | None = None,
    uncovered: set[str] | None = None,
    top: Container[tuple[str, str, str]] = (),
    *,
    shapes: Callable[[], Shapes],
) -> DeclaredSafe:
    """SDC-declared safe crossings (M10): ``(async clock-root pairs, directional
    false-path clock pairs, false-path net roots, the object false paths)``
    (:class:`DeclaredSafe`). *uncovered*, when given, collects the half
    false paths no other completes (:func:`uncovered_false_paths`, #307);
    a joint one (#314) is judged per crossing instead
    (:attr:`FalsePaths.open_halves`).

    ``set_clock_groups -asynchronous`` (or ``-logically_exclusive`` /
    ``-physically_exclusive``, #238) makes every cross-group clock-root pair
    safe in *both* directions (the bare form with no ``-group`` declares all
    clocks mutually asynchronous). A clock-to-clock ``set_false_path`` is
    *directional* — ``-from A -to B`` declares only the A→B crossing safe, not
    B→A — so its pairs are kept ordered and matched against the crossing's
    (driver, reader) direction at the call site. A port/signal ``set_false_path``
    endpoint marks that net's root safe directly. A false path with only one
    of ``-setup`` / ``-hold`` (or ``-rise`` / ``-fall``) does neither alone
    (:func:`waiving_false_path`, #280), nor does one naming an object only
    by ``-rise_*`` or only by ``-fall_*`` options, unless other false paths
    on the same objects (net roots or clock pair) cover the other check,
    transition or edge (:class:`EdgeCover`, #297, #305). A false path whose
    objects span several options (``-from`` / each ``-through`` / ``-to``)
    and include a net waives only the crossings matching all of them
    together (:class:`FalsePaths`, #314). An object naming a hierarchical
    instance stands for the flops under it (:func:`instance_objects`,
    #329). A net of a module expanded per
    instance path (#180) stands for one copy per path: a clock or endpoint
    reaches only the copies its SDC object's path names (:class:`SdcObjects`,
    #262). The SDC facts whose guard fails (*inactive*, #283) are not read,
    nor the ``get_ports`` matches in *drop* (``(constraint id, pattern, port
    id)``, :func:`mixed_port_drops`, #294). A ``get_ports`` match of the
    wrong direction is left out of a joint option, and a lone ``-from`` or
    ``-through`` output port too when it is in *top*
    (:func:`port_direction_state`, #342, #347, #348). A ``get_clocks
    -include_generated_clocks`` object also names every clock generated
    from its clocks (#311, :class:`GeneratedClocks`; *sources* are the
    generated clocks' source nets, :func:`generated_source_nets`). *shapes*
    tell the bits of a net that an object names (#692); the caller then sets
    :attr:`FalsePaths.reach`.
    """
    from hdl_kgraph.graph.path_bits import ObjectBits

    g = sdc_active(g, inactive)
    black_box = graph_black_box_nets(g, inactive)
    objects = SdcObjects(
        view, lambda: GraphHierarchy(g), lambda n: str(g.nodes[n]["name"]), black_box
    )
    clock_roots = _clock_net_roots(g, objects, black_box)
    generated = _graph_generated(g, objects, clock_roots, sources, inactive)
    name_roots: dict[str, set[str]] = defaultdict(set)
    for clock_id, nets in clock_roots.items():
        name_roots[g.nodes[clock_id]["name"]] |= nets
    all_clock_roots: set[str] = set().union(*clock_roots.values()) if clock_roots else set()

    async_pairs: set[frozenset[str]] = set()
    paths = FalsePaths(all_clock_roots, name_roots)
    # The black-box pin objects of each false path (#282), read with its others.
    box_objects: dict[str, list[tuple[str, BlackBoxNet]]] = defaultdict(list)
    for tc_id, pattern, box in graph_black_box_constraint_objects(g, black_box):
        box_objects[tc_id].append((pattern, box))
    for tc_id, attrs in (
        (n, d["attrs"]) for n, d in g.nodes(data=True) if d["kind"] is NodeKind.TIMING_CONSTRAINT
    ):
        set_type = attrs.get("set_type")
        if set_type == "clock_groups" and (attrs.get("asynchronous") or attrs.get("exclusive")):
            declared = active_groups(tc_id, attrs, inactive)
            if declared is None:
                continue  # every group guarded off (#283)
            groups = [
                set().union(*(name_roots.get(name, set()) for name in grp)) if grp else set()
                for grp in declared
            ]
            for grp_roots, names in zip(
                groups, group_generated(attrs, tc_id, inactive), strict=True
            ):
                grp_roots |= generated.roots_named(names)  # #311
            if not groups:
                # Bare ``-asynchronous`` (no -group): all clocks mutually async.
                groups = [{root} for root in sorted(all_clock_roots)]
            for i in range(len(groups)):
                for j in range(i + 1, len(groups)):
                    async_pairs.update(frozenset((a, b)) for a in groups[i] for b in groups[j])
        elif set_type == "false_path":
            found: list[tuple[FalsePathObject, bool]] = []
            flagged = false_path_generated(attrs)
            registers: set[tuple[str, str]] = set()
            ports: set[tuple[str, str]] = set()
            wrong: set[tuple[str, str]] = set()
            applied_wrong: dict[tuple[str, str], set[str]] = defaultdict(set)
            joint = len(false_path_options(attrs)) > 1
            lost: dict[tuple[str, str], set[str]] = defaultdict(set)
            cells: dict[tuple[str, str], set[CellObject]] = defaultdict(set)
            elements: set[tuple[str, str]] = set()
            pins: dict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)
            pin_paths: list[tuple[str, str, PinPath]] = []
            bits = ObjectBits(shapes)  # #692
            for _, tgt, edge in _sdc_edges(g, tc_id):
                role = str(edge.get("role"))
                pattern = str(edge.get("pattern", ""))
                if g.nodes[tgt]["kind"] is NodeKind.INSTANCE:
                    cells[(role, pattern)].add(cell_object(tgt, edge))  # #329, #343
                elif g.nodes[tgt]["kind"] is NodeKind.CLOCK:
                    roots = frozenset(clock_roots.get(tgt, ()))
                    if (role, pattern) in flagged:
                        roots |= generated.roots_from([tgt])  # #311
                    found.append(((role, pattern, roots, True), False))
                elif g.nodes[tgt]["kind"] in (NodeKind.PORT, NodeKind.SIGNAL):
                    query = str(edge.get("query", ""))
                    if query == "ports" and (tc_id, pattern, tgt) in drop:
                        continue  # a sub-module match left out (#294)
                    state = (
                        port_direction_state(
                            role,
                            g.nodes[tgt]["attrs"].get("direction"),
                            joint,
                            top,
                            (tc_id, pattern, tgt),
                        )
                        if query == "ports"
                        else PORT_KEPT
                    )
                    via = register_via(edge)
                    roots = frozenset(objects.roots(tgt, query, pattern, via))
                    roots = bits.take((role, pattern), tgt, query, roots)
                    if state in (PORT_KEPT, PORT_WARNED) and objects.merged(roots):
                        elements.add((role, pattern))  # #516, #583
                        if objects.past_limit(roots):
                            paths.past_limit.add(tc_id)
                    if state == PORT_WARNED:
                        unit = sub_top_of(top, (tc_id, pattern, tgt))
                        if unit is not None:
                            applied_wrong[(role, pattern)].add(unit)  # #365
                    elif state != PORT_KEPT:
                        wrong.add((role, pattern))  # #342, #347
                        if state == PORT_DROPPED:
                            lost[(role, pattern)] |= roots
                            continue
                        # This match names no net, but a net of the same
                        # name in the option still does (#348).
                        roots = frozenset()
                    pin = hier_pin(
                        role,
                        query,
                        pattern,
                        g.nodes[tgt]["kind"],
                        g.nodes[tgt]["attrs"].get("direction"),
                    )
                    if pin and roots:
                        pins[(role, pattern)].add((pin, tgt))  # #391
                        found_paths = objects.pin_paths(tgt, query, pattern, via, pin)
                        pin_paths.extend((role, pattern, p) for p in found_paths)  # #429
                        roots = frozenset()  # the pin, not its net (#515)
                    found.append(((role, pattern, roots, False), query == "ports"))
                    if query in REGISTER_QUERIES:
                        registers.add((role, pattern))  # #316
                    elif query == "ports":
                        ports.add((role, pattern))  # #324
                    if edge.get("element") and not objects.element_exact(tgt, via):
                        elements.add((role, pattern))  # #350, #349, #387
            for pattern, box in box_objects.get(tc_id, ()):
                roots = frozenset(objects.roots(box.net, box.query, pattern, box.via))
                boxed = black_box_false_path_objects(attrs, pattern, roots)
                for role, *_rest in boxed:
                    bits.take((role, pattern), box.net, box.query, roots)
                found.extend((obj, False) for obj in boxed)
                if undecided_box(objects, box) or objects.merged(roots):
                    elements.update((role, pattern) for role, *_rest in boxed)  # #416
                    if boxed and objects.past_limit(roots):
                        paths.past_limit.add(tc_id)
            paths.add(
                tc_id,
                attrs,
                drop_port_nets(found, lost),
                registers,
                ports,
                instance_objects(objects, cells),
                wrong,
                elements,
                applied_wrong,
                pins,
                pin_paths,
                bits,
            )
    return DeclaredSafe(async_pairs, *paths.covered(uncovered), paths)


def instance_objects(
    objects: SdcObjects, cells: Mapping[tuple[str, str], Iterable[CellObject]]
) -> dict[tuple[str, str], tuple[frozenset[str], frozenset[str]]]:
    """The ``(under, maybe)`` processes of each ``(role, pattern)`` instance
    object of a false path, from the :data:`CellObject` in *cells* (#329,
    #343, :meth:`SdcObjects.processes`). Shared by both builders."""
    return {key: objects.processes(insts) for key, insts in sorted(cells.items())}


def _graph_generated(
    g: nx.MultiDiGraph,
    objects: SdcObjects,
    clock_roots: Mapping[str, set[str]],
    sources: GeneratedSources | None,
    inactive: SdcInactive = NO_INACTIVE,
) -> GeneratedClocks:
    """The :class:`GeneratedClocks` of the active SDC *g* in the view of
    *objects* (#311);
    :data:`NO_GENERATED` when no constraint that is read names
    ``-include_generated_clocks`` (:func:`graph_includes_generated`).
    *sources* default to those resolved with no configured top."""
    if not graph_includes_generated(g, inactive):
        return NO_GENERATED
    rows = [
        (node, str(data["name"]), data["attrs"])
        for node, data in g.nodes(data=True)
        if data["kind"] is NodeKind.CLOCK
    ]
    if sources is None:
        sources = graph_generated_sources(g, inactive=inactive)
    return generated_clocks(rows, clock_roots, generated_source_roots(sources, objects))


def graph_includes_generated(g: nx.MultiDiGraph, inactive: SdcInactive = NO_INACTIVE) -> bool:
    """Whether a constraint of *g* that is read names ``-include_generated_clocks``
    (:func:`includes_generated`, #311, #325)."""
    return any(
        data["kind"] is NodeKind.TIMING_CONSTRAINT
        and includes_generated(node, data["attrs"], inactive)
        for node, data in g.nodes(data=True)
    )


def graph_generated_objects(
    g: nx.MultiDiGraph, black_box: BlackBoxNets | None = None
) -> GeneratedObjects:
    """:func:`generated_objects` over a materialised graph (its active SDC)."""
    clocks = [
        (node, data["attrs"])
        for node, data in g.nodes(data=True)
        if data["kind"] is NodeKind.CLOCK and data["attrs"].get("generated")
    ]
    if not clocks:
        return GeneratedObjects()
    return generated_objects(
        clocks,
        (
            (
                clock,
                str(attrs.get("role", "")),
                clock_object(target, attrs),
                g.nodes[target]["kind"] in (NodeKind.PORT, NodeKind.SIGNAL),
            )
            for clock, _attrs in clocks
            for _s, target, attrs in _sdc_edges(g, clock)
        ),
        black_box or graph_black_box_nets(g),
    )


def graph_generated_sources(
    g: nx.MultiDiGraph, tops: Iterable[str] = (), inactive: SdcInactive = NO_INACTIVE
) -> GeneratedSources:
    """:func:`generated_source_nets` over a materialised graph (its active
    SDC); ``{}`` when no constraint that is read names
    ``-include_generated_clocks`` (#311, #325)."""
    if not graph_includes_generated(g, inactive):
        return {}
    return generated_source_nets(
        graph_generated_objects(g, graph_black_box_nets(g, inactive)),
        lambda: GraphHierarchy(g),
        lambda n: str(g.nodes[n]["name"]),
        tops,
    )


def graph_generated_misses(
    g: nx.MultiDiGraph,
    view: AliasView,
    sources: GeneratedSources,
    inactive: SdcInactive = NO_INACTIVE,
) -> list[GeneratedMiss]:
    """The generated clocks of the active SDC *g* whose master is not known
    (#311), when some constraint that is read names
    ``-include_generated_clocks`` (#325)."""
    if not graph_includes_generated(g, inactive):
        return []
    black_box = graph_black_box_nets(g, inactive)
    objects = SdcObjects(
        view, lambda: GraphHierarchy(g), lambda n: str(g.nodes[n]["name"]), black_box
    )
    clock_roots = _clock_net_roots(g, objects, black_box)
    gen = _graph_generated(g, objects, clock_roots, sources, inactive)
    return generated_misses(
        gen,
        lambda n: (
            str(g.nodes[n]["name"]),
            str(g.nodes[n].get("file") or ""),
            int(g.nodes[n]["line_span"][0]),
        ),
        lambda n: unplaced_sources(g.nodes[n]["attrs"], sources.get(n, ()), objects),
    )


def sdc_verdict(
    safe: DeclaredSafe,
    net: str,
    launch_root: str,
    capture_root: str,
    unsynchronized: bool,
    async_groups: str = DEFAULT_ASYNC_GROUPS,
    ends: CrossingEnds | None = None,
    undecided: set[str] | None = None,
) -> tuple[bool, bool]:
    """``(declared_safe, declared_async)`` of one crossing on *net* from
    *launch_root* to *capture_root*, given the SDC-declared safe crossings
    *safe* (:func:`_declared_safe_crossings`) — shared by the CDC and RDC
    builders (#276).

    A ``set_false_path`` on the net (an object or endpoint waiver) declares it
    safe whatever else, as does one whose objects span several options and
    match the crossing together (#314): its *ends* (:func:`crossing_ends`;
    without them, only the net and clocks are known), with *undecided*
    collecting those the graph cannot match (:meth:`FalsePaths.waives`). A
    domain-level declaration — ``set_clock_groups`` between the two clocks
    (either way) or a clock-to-clock
    ``set_false_path -from launch -to capture`` — says the clocks are
    asynchronous, which a CDC review reads as "every crossing needs a
    synchronizer": it declares the crossing safe only when it is synchronized
    (not *unsynchronized*), unless *async_groups* is ``"all"``. An
    unsynchronized crossing it covers is listed with ``declared_async``.
    The CDC builders pass
    :func:`hdl_kgraph.graph.synchronizers.counts_unsynchronized`: no
    recognized synchronizer or the unsafe ``multi_bit_n_flop``, but not an
    `` `ifdef `` alternative whose selected branch synchronizes the crossing.
    """
    async_pairs, false_path_pairs, false_path_roots, paths = safe
    if ends is not None and paths.through_cells:
        paths.passes(ends)  # #340
    if net in false_path_roots:
        return True, False
    if (paths.joint or paths.element_nets) and paths.waives(
        ends or CrossingEnds(net, launch_root, capture_root, frozenset({net}), frozenset()),
        false_path_roots,
        undecided,
    ):
        return True, False
    domain = (
        frozenset((launch_root, capture_root)) in async_pairs
        or (launch_root, capture_root) in false_path_pairs
    )
    if not domain:
        return False, False
    if async_groups == "all" or not unsynchronized:
        return True, False
    return False, True


#: ``set_case_analysis`` values that tie a net (#222). ``rise``/``fall`` only
#: restrict which transitions are timed: the net still toggles.
CASE_ANALYSIS_VALUES = frozenset({"0", "1", "zero", "one", "1'b0", "1'b1"})


def case_value(value: object) -> str:
    """A tying ``set_case_analysis`` value as ``"0"`` / ``"1"`` (#236); ``""``
    for one that does not tie (:data:`CASE_ANALYSIS_VALUES`)."""
    text = str(value).lower()
    if text not in CASE_ANALYSIS_VALUES:
        return ""
    return "1" if text in ("1", "one", "1'b1") else "0"


#: One resolved ``set_case_analysis`` object (#222): ``(constraint id, query
#: kind, pattern, target net id, value)``, from a CONSTRAINS edge of a
#: TIMING_CONSTRAINT whose ``set_type`` is ``case_analysis`` and whose value
#: ties the net (:data:`CASE_ANALYSIS_VALUES`); the value as :func:`case_value`
#: spells it (#236). A ``get_nets`` / ``get_pins`` object pass 2 bound
#: through an instance chain carries that chain last (:func:`register_via`,
#: #387), keyed where it names some elements of an array or loop, and an SDC
#: object whether it says ``-hierarchical`` (#582).
CaseRef = (
    tuple[str, str, str, str, str]
    | tuple[str, str, str, str, str, tuple[str, ...]]
    | tuple[str, str, str, str, str, tuple[str, ...], bool]
)


def ties_net(attrs: Mapping[str, Any]) -> bool:
    """True for a TIMING_CONSTRAINT's *attrs* that tie a net (#222)."""
    return (
        attrs.get("set_type") == "case_analysis"
        and str(attrs.get("value", "")).lower() in CASE_ANALYSIS_VALUES
    )


def case_analysis_targets(
    refs: Iterable[CaseRef],
    hierarchy: Callable[[], Hierarchy],
    name_of: Callable[[str], str],
    tops: Iterable[str] = (),
) -> list[str]:
    """The nets SDC ``set_case_analysis`` ties (#222), real ids, sorted
    (the keys of :func:`case_analysis_ties`)."""
    return list(case_analysis_ties(refs, hierarchy, name_of, tops))


def case_analysis_ties(
    refs: Iterable[CaseRef],
    hierarchy: Callable[[], Hierarchy],
    name_of: Callable[[str], str],
    tops: Iterable[str] = (),
    matched: set[tuple[str, str]] | None = None,
    ambiguous: dict[tuple[str, str], list[str]] | None = None,
    roots: bool = False,
    narrow: Callable[[str, str, str, tuple[str, ...]], Iterable[str]] | None = None,
    named: dict[str, set[Naming]] | None = None,
) -> dict[str, str]:
    """The nets SDC ``set_case_analysis`` ties (#222), real ids, sorted, each
    with the value it is tied to (``"0"`` / ``"1"``, #236; ``""`` when two
    constraints tie it to both).

    Pass 2 resolves an SDC object by name only (``get_pins`` / ``get_nets``
    by the leaf of the path), so a pattern can match same-named nets all over
    the corpus. Each pattern keeps only:

    * a hierarchical ``get_pins`` / ``get_nets`` path (``u_dft/scan_mode_o``):
      the nets declared in a unit that the path's instances reach, matched
      from the leaf up (``u_dft`` instantiates the unit declaring
      ``scan_mode_o``; the first instance of the path may be under any
      parent, as SDC paths are relative to the current design);
    * a bare name matching one net, or with ``-hierarchical`` (#582): those
      nets;
    * a bare name matching several (``get_ports scan_mode_i`` in an index of
      testbenches around the SoC): only those declared in a top-level unit —
      a configured top (*tops*, ``[build].top``) when there is one, else a
      unit no instance instantiates. A testbench's top-level port reaches the
      DUT's port through the port binding (aliasing), so the DUT net is tied
      too.

    *hierarchy* is only called when some pattern needs it. *matched*, when
    given, collects the ``(constraint id, pattern)`` of every object that
    kept a net, so the caller can name those that kept none (#254).
    *ambiguous*, when given, maps each bare name that matched nets but kept
    none (none of their units top-level) to the sorted names of those units,
    so the warning can say so rather than "matches no net" (#269). With
    *roots*, a unit nothing instantiates is top-level even when *tops* names
    others (an SDC clock of a board wrapper next to the configured SoC top,
    #269). *narrow*, when given, maps each kept ``(net, query, pattern,
    via)`` to the ids it ties (:meth:`SdcObjects.tied`, #296): the copies
    of an expanded net that the path names, so the keys may be copied ids;
    an object bound through an instance chain (*via*, #387) is narrowed
    even with no ``/`` path, and one whose narrowing ties nothing (an
    element the analysis does not split) counts as matching no net.
    *named*, when given, collects how the constraints name each id (#657,
    :func:`~hdl_kgraph.graph.ties.tie_scope`).
    Shared by the NetworkX and SQL paths.
    """
    groups: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    every: set[tuple[str, str, str]] = set()
    value_of: dict[str, str] = {}
    # A glob may bind one net through several chains (``g*.u/bb/Y``, #416).
    via_of: dict[tuple[str, str, str, str], set[tuple[str, ...]]] = defaultdict(set)
    for ref in refs:
        tc_id, query, pattern, target, value = ref[:5]
        groups[(tc_id, query, pattern)].add(target)
        value_of[tc_id] = value
        if len(ref) > 5 and ref[5]:
            via_of[(tc_id, query, pattern, target)].add(ref[5])
        if len(ref) > 6 and ref[6]:
            every.add((tc_id, query, pattern))
    if not groups:
        return {}
    top_names = frozenset(tops)
    cached: list[tuple[Hierarchy, _Tops]] = []

    def lookup() -> tuple[Hierarchy, _Tops]:
        if not cached:
            h = hierarchy()
            cached.append((h, _Tops(h)))
        return cached[0]

    def unit_of(node: str) -> str:
        return lookup()[1].unit_of_instance(node)

    def instances(unit: str) -> list[str]:
        return lookup()[0].instances_of([unit]).get(unit, [])

    def reaches(unit: str, path: list[str], depth: int = 0) -> bool:
        """Some instance named ``path[-1]`` (glob), not in a generate block
        (#401), instantiates *unit*, inside a unit the rest of *path*
        reaches."""
        if not path:
            return True
        if depth > MAX_CONTEXT_DEPTH:
            return False
        insts = instances(unit)
        scoped = lookup()[0].scoped(insts) if insts else set()  # #401
        vhdl = lookup()[0].vhdl(insts) if insts else set()  # #423
        arrayed = lookup()[0].arrayed(insts) if insts else set()  # #427
        return any(
            sdc_step_matches(name_of(inst), path[-1], inst in vhdl)
            and inst not in scoped
            and not unindexed_array_step(path[-1], inst in arrayed)
            and reaches(unit_of(inst), path[:-1], depth + 1)
            for inst in insts
        )

    def is_top(unit: str) -> bool:
        if top_names and name_of(unit) in top_names:
            return True
        return (roots or not top_names) and not instances(unit)

    tied: dict[str, str] = {}
    for (tc, query, pattern), all_targets in groups.items():
        # A net pass 2 bound through an instance chain (#387, #388) was
        # matched by that chain: its pattern is not read again by name
        # (``u[1]`` is no glob for ``u1``).
        chained = {t for t in all_targets if (tc, query, pattern, t) in via_of}
        targets = all_targets - chained
        path = object_path(query, pattern) if targets else []
        if not targets:
            kept = set()
        elif path:
            kept = {t for t in targets if reaches(unit_of(t), path)}
        elif len(all_targets) == 1 or (tc, query, pattern) in every:
            kept = targets
        else:
            kept = {t for t in targets if is_top(unit_of(t))}
            if not kept and ambiguous is not None:
                units = {name_of(unit_of(t)) for t in targets}
                ambiguous.setdefault((tc, pattern), sorted(units))
        kept |= chained
        tied_by = [
            (n, via)
            for t in kept
            for via in sorted(via_of.get((tc, query, pattern, t), {()}))
            for n in (
                [t] if narrow is None or not (path or via) else narrow(t, query, pattern, via)
            )
        ]
        kept = {n for n, _via in tied_by}
        if named is not None:
            for n, via in tied_by:
                named.setdefault(n, set()).add((tc, query, pattern, via))
        if kept and matched is not None:
            matched.add((tc, pattern))
        for t in sorted(kept):
            held = tied.setdefault(t, value_of[tc])
            if held != value_of[tc]:
                tied[t] = ""  # tied to 0 and to 1: tied, value unknown
    return dict(sorted(tied.items()))


#: One object a net-tying ``set_case_analysis`` names (#254): ``(constraint
#: id, pattern, file, line)``, whether or not pass 2 resolved it.
CaseDecl = tuple[str, str, str, int]


def case_decls(constraints: Iterable[tuple[str, Mapping[str, Any], str, int]]) -> list[CaseDecl]:
    """The :data:`CaseDecl` of each ``(TIMING_CONSTRAINT id, attrs, file,
    line)`` that ties a net (:func:`ties_net`): one per object pattern it
    names (its ``to`` attr, as the SDC pass 1 records it). Shared by both
    builders."""
    out: list[CaseDecl] = []
    for tc_id, attrs, file, line in constraints:
        if ties_net(attrs):
            out.extend((tc_id, str(p), file, line) for p in attrs.get("to") or ())
    return out


def graph_case_decls(g: nx.MultiDiGraph) -> list[CaseDecl]:
    """:func:`case_decls` over a materialised graph."""
    return case_decls(
        (node, data["attrs"], str(data.get("file") or ""), int(data["line_span"][0]))
        for node, data in g.nodes(data=True)
        if data["kind"] is NodeKind.TIMING_CONSTRAINT
    )


#: One object an SDC clock is defined on (#264): ``(clock name, pattern,
#: file, line)``, whether or not pass 2 resolved it.
ClockDecl = tuple[str, str, str, int]


def clock_decls(clocks: Iterable[tuple[str, Mapping[str, Any], str, int]]) -> list[ClockDecl]:
    """The :data:`ClockDecl` of each ``(CLOCK name, attrs, file, line)``: one
    per net object of its own (the ``objects`` attr the SDC pass 1 records,
    #264) — every ``create_clock`` and ``create_generated_clock``, whatever
    its ratio. Shared by both builders."""
    out: list[ClockDecl] = []
    for name, attrs, file, line in clocks:
        out.extend((name, str(p), file, line) for p in attrs.get("objects") or () if p)
    return sorted(set(out))


#: A cell or a clock that an SDC clock is put on, or that a generated clock has
#: as its ``-source`` (#411): ``(the source of its unmatched_names entry, its
#: ClockDecl, query)``.
OtherObject = tuple[str, ClockDecl, str]


def other_clock_objects(
    clocks: Iterable[tuple[str, Mapping[str, Any], str, int]],
) -> list[OtherObject]:
    """The :data:`OtherObject` of each ``(CLOCK name, attrs, file, line)``: a clock
    is defined on ports, pins and nets, so these define none (#411). Shared by both
    builders."""
    return sorted(
        {
            (source, (name, str(pattern), file, line), str(query))
            for name, attrs, file, line in clocks
            for key, source in (
                ("other_objects", "sdc_clock"),
                ("other_sources", "sdc_clock_source"),
            )
            for query, pattern in attrs.get(key) or ()
        }
    )


def graph_clock_rows(g: nx.MultiDiGraph) -> list[tuple[str, Mapping[str, Any], str, int]]:
    """The ``(name, attrs, file, line)`` of each CLOCK node of *g*."""
    return [
        (
            str(data["name"]),
            data["attrs"],
            str(data.get("file") or ""),
            int(data["line_span"][0]),
        )
        for _node, data in g.nodes(data=True)
        if data["kind"] is NodeKind.CLOCK
    ]


def graph_clock_decls(g: nx.MultiDiGraph) -> list[ClockDecl]:
    """:func:`clock_decls` over a materialised graph."""
    return clock_decls(graph_clock_rows(g))


#: One net object of an SDC clock that pass 2 bound (#388): ``(the clock's
#: name, the net id, query, pattern, the instance chain it was bound
#: through, :func:`register_via`)``.
ClockObjectRef = tuple[str, str, str, str, tuple[str, ...]]


def chained_clock_objects(
    refs: Iterable[ClockObjectRef], objects: SdcObjects
) -> set[tuple[str, str]]:
    """``(clock name, pattern)`` of each clock object pass 2 bound through an
    instance chain (a Quartus ``u:1:div`` or a Vivado ``u[1]/div`` path,
    #387, #388) that names some net (:meth:`SdcObjects.roots`, strict): the
    chain matched it, so :func:`clock_object_misses` does not read its
    pattern again by name. One whose elements the analysis does not split
    names no net and stays a miss. A register output pin (#403,
    :data:`REGISTER_QUERY`) was matched by its register name, chained or
    not, and is not read again as a pin. Shared by both builders."""
    out: set[tuple[str, str]] = set()
    for clock, target, query, pattern, via in refs:
        if (
            (via or query in _BOUND_QUERIES)
            and (clock, pattern) not in out
            and objects.roots(target, query, pattern, via, strict=True)
        ):
            out.add((clock, pattern))
    return out


#: One port object of an SDC ``set_input_delay -clock`` (#822): ``(constraint
#: id, the -clock word as written, port id)``.
_READ_WORD_RE = re.compile(r"[A-Za-z_$][\w$]*")


ResetUse = tuple[str, str, str, "Mapping[str, Any] | None", bool]


def reset_test_reads(uses: Iterable[ResetUse]) -> set[tuple[str, str]]:
    """``(process, net)`` of the reads that are only a process's asynchronous
    reset test (#820): a net read only as ``if (!rst_n)`` under ``negedge
    rst_n`` is a reset use, which the RDC view reports, and no CDC data read.

    *uses* are ``(process, net, net name, process attrs, is_async)`` of the
    process's RESETS edges to the whole net. Only an asynchronous one counts,
    as the RDC view reads only those: a reset pass 1 finds by name alone (a
    VHDL ``process (clk, rst_n)``) keeps its read, so the crossing is still
    reported somewhere. The read is a reset test only when the name is in
    none of the process's ``assigns`` (data and index), ``cond_reads`` and
    ``local_reads``. A process without ``assigns`` (pass 1 did not record
    them) or with task calls keeps its reads, so a use the analysis cannot see
    stays listed. Shared by both builders."""
    out: set[tuple[str, str]] = set()
    for proc, net, name, attrs, is_async in uses:
        if not is_async or not attrs or "assigns" not in attrs or attrs.get("task_calls"):
            continue
        texts = [
            str(text) for _lhs, _op, data, index in attrs["assigns"] for text in (*data, *index)
        ]
        texts += [str(t) for t in (*attrs.get("cond_reads", ()), *attrs.get("local_reads", ()))]
        if name not in {w for text in texts for w in _READ_WORD_RE.findall(text)}:
            out.add((proc, net))
    return out


def graph_reset_uses(g: nx.MultiDiGraph) -> list[ResetUse]:
    """The *uses* of :func:`reset_test_reads` in *g*."""
    return [
        (u, v, str(g.nodes[v].get("name") or ""), g.nodes[u].get("attrs"), bool(a.get("is_async")))
        for u, v, d in process_edges(g, EdgeKind.RESETS)
        if not (a := d["attrs"]).get("part")
    ]


InputDelay = tuple[str, str, str]


def clock_word_name(word: str) -> str:
    """The one clock a ``-clock`` word names (#822): ``CB``, ``{CB}``,
    ``"CB"`` or ``[get_clocks CB]`` (also ``-quiet``, braced); ``""`` for a
    glob, several clocks or anything else, which is not read."""
    text = word.strip()
    if text.startswith("[") and text.endswith("]"):
        parts = text[1:-1].split()
        if not parts or parts[0] != "get_clocks":
            return ""
        args = [p for p in parts[1:] if not p.startswith("-")]
        if len(args) != 1:
            return ""
        text = args[0]
    text = text.strip('{}"')
    if not text or len(text.split()) != 1 or any(ch in text for ch in "*?["):
        return ""
    return text


def input_delay_launchers(
    delays: Iterable[InputDelay],
    clock_refs: Iterable[ClockObjectRef],
    directions: Mapping[str, str],
) -> tuple[list[tuple[str, str, float]], list[tuple[str, str, float]]]:
    """The CLOCKED_BY and DRIVES rows that launch each input port an SDC
    ``set_input_delay -clock`` constrains in that clock (#822).

    An input port has no driving process, so without them nothing it carries
    has a domain and a crossing from it is not found. Each constraint is one
    launcher: its TIMING_CONSTRAINT node, clocked by the nets the clock is
    defined on (its own objects with no instance chain) and driving its input
    ports. A ``-clock`` that names no single clock, a clock with no such net
    and a port that is not an input add nothing. Shared by both builders."""
    nets: dict[str, set[str]] = defaultdict(set)
    for clock, net, _query, _pattern, via in clock_refs:
        if not via:
            nets[clock].add(net)
    clocked: set[tuple[str, str, float]] = set()
    drives: set[tuple[str, str, float]] = set()
    for tc_id, word, port in delays:
        on = nets.get(clock_word_name(word))
        if not on or directions.get(port) != "input":
            continue
        clocked.update((tc_id, net, CONFIDENCE_RESOLVED) for net in on)
        drives.add((tc_id, port, CONFIDENCE_RESOLVED))
    return sorted(clocked), sorted(drives)


def graph_input_delays(g: nx.MultiDiGraph) -> list[InputDelay]:
    """The :data:`InputDelay` of every ``set_input_delay -clock`` PORT object of
    *g* (the design less what is inactive, :func:`sdc_active`)."""
    return sorted(
        (tc_id, str(data["attrs"]["clock"]), target)
        for tc_id, data in g.nodes(data=True)
        if data["kind"] is NodeKind.TIMING_CONSTRAINT
        and data["attrs"].get("set_type") == "input_delay"
        and data["attrs"].get("clock")
        for _tc, target, _attrs in _sdc_edges(g, tc_id)
        if g.nodes[target]["kind"] is NodeKind.PORT
    )


def graph_clock_object_refs(g: nx.MultiDiGraph) -> list[ClockObjectRef]:
    """The :data:`ClockObjectRef` of every SDC clock's PORT/SIGNAL object."""
    return sorted(
        (
            str(g.nodes[clock]["name"]),
            target,
            str(attrs.get("query", "")),
            str(attrs.get("pattern", "")),
            register_via(attrs),
        )
        for clock, target, attrs in _sdc_edges(g)
        if g.nodes[clock]["kind"] is NodeKind.CLOCK
        and g.nodes[target]["kind"] in (NodeKind.PORT, NodeKind.SIGNAL)
        and is_own_object(attrs)
    )


def graph_hierarchical_clock_objects(g: nx.MultiDiGraph) -> set[tuple[str, str]]:
    """The ``(clock name, pattern)`` of the ``-hierarchical`` objects of the SDC
    clocks that name a net (#582): no miss, though none is at the top level."""
    return {
        (str(g.nodes[clock]["name"]), str(d["attrs"].get("pattern", "")))
        for clock, _net, d in _edges(g, EdgeKind.CONSTRAINS)
        if g.nodes[clock]["kind"] is NodeKind.CLOCK
        and d["attrs"].get("hierarchical")
        and is_own_object(d["attrs"])
    }


def clock_object_misses(
    decls: Iterable[ClockDecl],
    checked: Iterable[Iterable[str]],
    nets_named: Callable[[str, bool], Iterable[str]],
    hierarchy: Callable[[], Hierarchy],
    name_of: Callable[[str], str],
    tops: Iterable[str] = (),
    black_box: BlackBoxLookup | None = None,
    ambiguous: dict[ClockDecl, list[str]] | None = None,
    chained: Container[tuple[str, str]] = (),
) -> list[ClockDecl]:
    """The SDC clock objects (*decls*) that match no net (#264), resolved
    like a ``[cdc] same_clock`` member (:func:`same_clock_nets`: the leaf by
    name or glob, a hierarchical path from the leaf up, an ambiguous bare
    name only on a top-level unit). Pass 2 resolves a clock's object by its
    leaf name alone, so a typo in an instance path still lands on some net
    and the clock would otherwise be taken at its word. An object already
    a member of a *checked* same-clock group (the #250 generated clocks and
    the configured groups, named under those sources) is skipped.

    A constraint file may belong to another top than the configured one (a
    board wrapper's XDC next to the SoC top, #269), so a bare name also
    counts on a unit nothing instantiates. A pin of a black-box cell
    resolves through *black_box* (#271). *ambiguous*, when given, maps each
    miss that only named nets outside a top-level unit to their units. An
    object in *chained* (:func:`chained_clock_objects`, #388) matched its net
    through an instance chain and is no miss. Shared by both builders."""
    seen = {static_pattern(m) for group in checked for m in group}
    todo = [d for d in decls if static_pattern(d[1]) not in seen and d[:2] not in chained]
    if not todo:
        return []
    misses: list[tuple[int, str]] = []
    held: dict[tuple[int, str], list[str]] = {}
    same_clock_nets(
        [[d[1]] for d in todo],
        nets_named,
        hierarchy,
        name_of,
        tops,
        misses,
        black_box,
        held,
        roots=True,
    )
    if ambiguous is not None:
        ambiguous.update({todo[i]: held[(i, text)] for i, text in misses if (i, text) in held})
    return [todo[i] for i, _text in misses]


#: Why an SDC clock's own object defines the clock on no net, or on too many
#: (#532): it fits several copies of a net and names none of them; it fits
#: several that the analysis reads as one (:data:`CLOCK_SHARED`); it asks for a
#: port and only an internal net has the name; it has no query, so it is not read.
CLOCK_COPIES = "copies"
CLOCK_SHARED = "shared"
CLOCK_NO_PORT = "port"
CLOCK_BARE = "bare"

#: ``(reason, the paths of the copies)`` of an SDC clock object (#532).
ClockNote = tuple[str, tuple[str, ...]]


def clock_patterns_said(
    boxes: Iterable[tuple[str, str, BlackBoxNet]],
    misses: Iterable[tuple[int, str]],
    ports: Iterable[ClockDecl],
) -> set[str]:
    """The patterns :func:`clock_object_notes` need not say: a pin of a
    black-box cell, which no edge binds (*boxes*, #271), an object of a
    generated clock that is its source's own and matches no net (*misses*,
    #250), and a sub-module's port (*ports*, #271)."""
    return {p for _c, p, _b in boxes} | {p for _i, p in misses} | {d[1] for d in ports}


def clock_object_notes(
    clocks: Iterable[tuple[str, Mapping[str, Any], str, int]],
    refs: Iterable[ClockObjectRef],
    objects: SdcObjects,
    known: Container[str],
    misses: Container[ClockDecl],
) -> dict[ClockDecl, ClockNote]:
    """The own objects of the SDC *clocks*, ``(name, attrs, file, line)``, that
    define their clock on no net, though some net has the name, or on every copy
    of a net though they name one (#532). *refs* are the nets pass 2 bound them
    to and *objects* reads them, as the clock view does. The patterns *known* are
    said, or read, elsewhere; one in *misses* matches no net, and is only
    explained. Shared by both builders."""
    bound: dict[tuple[str, str], list[tuple[str, str, tuple[str, ...]]]] = defaultdict(list)
    for clock, target, query, pattern, via in refs:
        bound[(clock, pattern)].append((target, query, via))
    out: dict[ClockDecl, ClockNote] = {}
    for clock, attrs, file, line in clocks:
        for word in map(str, attrs.get("bare") or ()):
            out[(clock, word, file, line)] = (CLOCK_BARE, ())
        for pattern in map(str, attrs.get("objects") or ()):
            decl = (clock, pattern, file, line)
            nets = bound.get((clock, pattern))
            if not nets:
                if pattern not in known and decl not in misses:
                    out[decl] = (CLOCK_NO_PORT, ())
                continue
            named = any(objects.roots(t, q, pattern, via, strict=True) for t, q, via in nets)
            paths = tuple(objects.copy_paths(pattern, nets))
            if paths:
                out[decl] = (CLOCK_SHARED if named else CLOCK_COPIES, paths)
            elif not named and pattern not in known:
                out[decl] = ("", ())
    return out


#: One ``get_ports`` object of an SDC clock that pass 2 resolved (#271):
#: ``(the clock's ClockDecl, the PORT id it resolved to)``.
PortRef = tuple[ClockDecl, str]

#: What :func:`port_object_notes` says of one ``get_ports`` clock object:
#: ``(the sorted names of the units declaring the ports it matched, whether
#: it names some net)``.
PortNote = tuple[list[str], bool]


def graph_clock_port_refs(g: nx.MultiDiGraph) -> list[PortRef]:
    """The :data:`PortRef` of every SDC clock's resolved ``get_ports`` object."""
    refs: list[PortRef] = []
    for clock, port, data in _edges(g, EdgeKind.CONSTRAINS):
        node = g.nodes[clock]
        attrs = data["attrs"]
        if (
            node["kind"] is NodeKind.CLOCK
            and attrs.get("query") == "ports"
            and is_own_object(attrs)
            and g.nodes[port]["kind"] is NodeKind.PORT
        ):
            decl = (
                str(node["name"]),
                str(attrs.get("pattern", "")),
                str(node.get("file") or ""),
                int(node["line_span"][0]),
            )
            refs.append((decl, port))
    return sorted(refs)


def port_object_notes(
    refs: Iterable[PortRef],
    objects: SdcObjects,
    hierarchy: Callable[[], Hierarchy],
    name_of: Callable[[str], str],
    tops: Iterable[str] = (),
    skip: Container[ClockDecl] = (),
) -> dict[ClockDecl, PortNote]:
    """The SDC clocks' ``get_ports`` objects that match no top-level port (#271).

    ``get_ports`` names ports of the design a timing tool runs on, but pass 2
    resolves it by name to the ports of every module. A clock whose port is
    a top-level unit's (a configured top or a unit nothing instantiates, as
    an SDC file may belong to either, #269) is as written. One whose ports
    are all sub-module ports is kept on them (a block-level constraint file
    names its block's ports), but said: with the units, and whether it names
    any net at all (one instance's port does; a port of a module analysed
    per instance, #262, names none, since the object cannot say which).
    Objects in *skip* (already named as matching no net) are left out.
    Shared by both builders."""
    by_decl: dict[ClockDecl, list[str]] = defaultdict(list)
    for decl, port in refs:
        if decl not in skip:
            by_decl[decl].append(port)
    if not by_decl:
        return {}
    h = hierarchy()
    found = _Tops(h)
    is_top = _is_top_unit(h, name_of, tops)
    out: dict[ClockDecl, PortNote] = {}
    for decl, ports in sorted(by_decl.items()):
        units = {found.unit_of_instance(p) for p in ports}
        if any(map(is_top, units)):
            continue
        named = any(objects.roots(p, "ports", decl[1]) for p in ports)
        out[decl] = (sorted({name_of(u) for u in units}), named)
    return out


def _is_top_unit(
    h: Hierarchy, name_of: Callable[[str], str], tops: Iterable[str]
) -> Callable[[str], bool]:
    """Whether a unit is top-level for a ``get_ports`` object (#269, #271): a
    configured top or a unit nothing instantiates."""
    top_names = frozenset(tops)

    def is_top(unit: str) -> bool:
        return name_of(unit) in top_names or not h.instances_of([unit]).get(unit, [])

    return is_top


def constraint_command(attrs: Mapping[str, Any]) -> str:
    """The SDC command of a TIMING_CONSTRAINT whose objects #281 checks:
    ``"set_false_path"``, ``"set_case_analysis"`` for one that ties a net
    (:func:`ties_net`), else ``""``."""
    if attrs.get("set_type") == "false_path":
        return "set_false_path"
    return "set_case_analysis" if ties_net(attrs) else ""


#: One checked timing constraint (#281): ``(constraint id, attrs, file,
#: line)`` of a ``set_false_path`` or a net-tying ``set_case_analysis``.
ConstraintRow = tuple[str, Mapping[str, Any], str, int]

#: One CONSTRAINS edge of a :data:`ConstraintRow` (#281): ``(constraint id,
#: query, pattern, target id, target kind, via)``, *via* the instance chain
#: of a register name (:func:`register_via`, #350).
ConstraintEdge = tuple[str, str, str, str, NodeKind, tuple[str, ...]]


def constraint_port_refs(
    constraints: Iterable[ConstraintRow], edges: Iterable[ConstraintEdge]
) -> list[PortRef]:
    """The :data:`PortRef` of each ``get_ports`` object of a
    ``set_false_path`` / ``set_case_analysis`` (#281) that pass 2 resolved to
    a PORT, for :func:`port_object_notes`: its decl is ``(command, pattern,
    file, line)``, shaped like a :data:`ClockDecl`. Shared by both
    builders."""
    rows = {
        tc_id: (constraint_command(attrs), file, line) for tc_id, attrs, file, line in constraints
    }
    out: set[PortRef] = set()
    for tc_id, query, pattern, target, kind, _via in edges:
        if tc_id in rows and query == "ports" and kind is NodeKind.PORT:
            command, file, line = rows[tc_id]
            out.add(((command, pattern, file, line), target))
    return sorted(out)


#: The sub-module matches of the ``set_false_path`` ``get_ports`` objects that
#: also match a top-level port (#294): ``{("set_false_path", pattern, file,
#: line): [(constraint id, PORT id, unit name), ...]}``.
MixedPorts = dict[ClockDecl, list[tuple[str, str, str]]]

#: What :func:`port_waivers` says of one :data:`MixedPorts` object (#294):
#: ``(the units of the sub-module ports that waive, the names of the signals
#: they waive, the count of crossings)``.
PortWaiver = tuple[list[str], list[str], int]


#: One port binding (#294): ``(instance id, PORT id, the expression bound
#: to it)``, from a CONNECTS edge (:func:`binding_expr`).
PortBinding = tuple[str, str, str]


def binding_expr(attrs: Mapping[str, Any]) -> str:
    """The expression a CONNECTS edge with *attrs* binds to its port: its
    ``expr_text``, or the port's own name for a ``.name`` / ``.*`` binding
    with none (#294)."""
    text = str(attrs.get("expr_text") or "").strip()
    return text or str(attrs.get("port_name") or "")


def graph_port_bindings(g: nx.MultiDiGraph) -> Callable[[Iterable[str]], list[PortBinding]]:
    """The *bindings* of :func:`mixed_port_objects` over a materialised graph."""

    def bindings(ports: Iterable[str]) -> list[PortBinding]:
        out: list[PortBinding] = []
        for port in ports:
            for inst, _p, data in g.in_edges(port, data=True):
                if data["kind"] is EdgeKind.CONNECTS:
                    out.append((inst, port, binding_expr(data["attrs"])))
        return sorted(out)

    return bindings


def _port_reach(
    constraints: Iterable[ConstraintRow],
    edges: Iterable[ConstraintEdge],
    hierarchy: Callable[[], Hierarchy],
    name_of: Callable[[str], str],
    tops: Iterable[str] = (),
    bindings: Callable[[Iterable[str]], list[PortBinding]] | None = None,
) -> list[tuple[ClockDecl, list[tuple[str, str]], dict[str, str], set[str]]]:
    """Each ``set_false_path`` ``get_ports`` object as ``(decl, its sorted
    (constraint id, PORT id) matches, PORT id -> unit, the top-level
    ones)``. A match is top-level when its unit is a top
    (:func:`_is_top_unit`), or when some instance binds it to a top-level
    match of the same object in the instantiating unit, from the top down
    (*bindings*, #294). Shared by :func:`mixed_port_objects` and
    :func:`top_ports`."""
    rows = {
        tc_id: (file, line)
        for tc_id, attrs, file, line in constraints
        if attrs.get("set_type") == "false_path"
    }
    by_decl: dict[ClockDecl, set[tuple[str, str]]] = defaultdict(set)
    for tc_id, query, pattern, target, kind, _via in edges:
        if tc_id in rows and query == "ports" and kind is NodeKind.PORT:
            by_decl[("set_false_path", pattern, *rows[tc_id])].add((tc_id, target))
    if not by_decl:
        return []
    h = hierarchy()
    found = _Tops(h)
    is_top = _is_top_unit(h, name_of, tops)
    out: list[tuple[ClockDecl, list[tuple[str, str]], dict[str, str], set[str]]] = []
    for decl, refs in sorted(by_decl.items()):
        unit_of = {port: found.unit_of_instance(port) for _tc, port in refs}
        reached = {port for port, unit in unit_of.items() if is_top(unit)}
        if reached and len(reached) < len(unit_of):
            by_name = {(unit, name_of(port)): port for port, unit in unit_of.items()}
            binds = bindings(sorted(set(unit_of) - reached)) if bindings is not None else []
            grew = True
            while grew:
                grew = False
                for inst, port, expr in binds:
                    if port in reached:
                        continue
                    if by_name.get((found.unit_of_instance(inst), expr)) in reached:
                        reached.add(port)
                        grew = True
        out.append((decl, sorted(refs), unit_of, reached))
    return out


def mixed_port_objects(
    constraints: Iterable[ConstraintRow],
    edges: Iterable[ConstraintEdge],
    hierarchy: Callable[[], Hierarchy],
    name_of: Callable[[str], str],
    tops: Iterable[str] = (),
    bindings: Callable[[Iterable[str]], list[PortBinding]] | None = None,
) -> MixedPorts:
    """The ``set_false_path`` ``get_ports`` objects that match a top-level
    port (:func:`port_object_notes`' test) *and* sub-module ports (#294),
    with those sub-module ports. A sub-module port that some instance binds
    to a matched port of the instantiating unit counts as top-level too,
    from the top down (*bindings*, :data:`PortBinding` of the given ports):
    ``.i2c_scl_i(i2c_scl_i)`` from a testbench wrapper into the design top,
    and on into a peripheral, carries the top-level port itself
    (:func:`_port_reach`). The waiver is applied to all of them (an object
    matching sub-module ports only is said by :func:`port_object_notes`);
    :func:`port_waivers` reports the crossings only a sub-module match
    waives. Shared by both builders."""
    out: MixedPorts = {}
    for decl, refs, unit_of, reached in _port_reach(
        constraints, edges, hierarchy, name_of, tops, bindings
    ):
        if not reached:
            continue
        subs = [
            (tc_id, port, name_of(unit_of[port])) for tc_id, port in refs if port not in reached
        ]
        if subs:
            out[decl] = subs
    return out


class TopPorts:
    """The ``(constraint id, pattern, PORT id)`` of each ``set_false_path``
    ``get_ports`` match that is a top-level port, or a sub-module port
    bound to one (:func:`_port_reach`, #294, #347), worked out on the first
    lookup: only a single-option false path with a match of the wrong
    direction asks (:func:`port_direction_state`). Also tracks which matches
    belong to a configured top that is also instantiated by another unit
    (:meth:`sub_top`, #365). Shared by both builders, and by the RDC view
    after the CDC report (:attr:`CdcIndex.sdc_top_ports`)."""

    def __init__(
        self,
        find: Callable[[], Iterable[tuple[str, str, str]]],
        find_sub_tops: Callable[[], Mapping[tuple[str, str, str], str]] | None = None,
    ) -> None:
        self._find = find
        self._find_sub_tops = find_sub_tops
        self._found: frozenset[tuple[str, str, str]] | None = None
        self._sub_tops: Mapping[tuple[str, str, str], str] | None = None

    def __contains__(self, key: object) -> bool:
        if self._found is None:
            self._found = frozenset(self._find())
        return key in self._found

    def sub_top(self, key: tuple[str, str, str]) -> str | None:
        """The configured-top unit name when *key* is a port of a configured
        top that is also instantiated by another unit (#365), else ``None``."""
        if self._sub_tops is None:
            self._sub_tops = self._find_sub_tops() if self._find_sub_tops is not None else {}
        return self._sub_tops.get(key)


def top_ports(
    constraints: Iterable[ConstraintRow],
    edges: Iterable[ConstraintEdge],
    hierarchy: Callable[[], Hierarchy],
    name_of: Callable[[str], str],
    tops: Iterable[str] = (),
    bindings: Callable[[Iterable[str]], list[PortBinding]] | None = None,
) -> TopPorts:
    """The :class:`TopPorts` of the checked *constraints* and their *edges*
    (#347, #365), with the arguments of :func:`mixed_port_objects`."""
    constraints, edges, tops = list(constraints), list(edges), list(tops)
    top_names = frozenset(tops)

    def find() -> list[tuple[str, str, str]]:
        return [
            (tc_id, decl[1], port)
            for decl, refs, _units, reached in _port_reach(
                constraints, edges, hierarchy, name_of, tops, bindings
            )
            for tc_id, port in refs
            if port in reached
        ]

    def find_sub_tops() -> dict[tuple[str, str, str], str]:
        if not top_names:
            return {}
        reach = _port_reach(constraints, edges, hierarchy, name_of, tops, bindings)
        if not reach:
            return {}
        h = hierarchy()
        cfg_units = sorted(
            {
                unit
                for _decl, _refs, unit_of, _reached in reach
                for unit in unit_of.values()
                if name_of(unit) in top_names
            }
        )
        if not cfg_units:
            return {}
        inst_map = h.instances_of(cfg_units)
        instantiated = {u for u in cfg_units if inst_map.get(u)}
        if not instantiated:
            return {}
        return {
            (tc_id, decl[1], port): name_of(unit_of[port])
            for decl, refs, unit_of, _reached in reach
            for tc_id, port in refs
            if unit_of[port] in instantiated
        }

    return TopPorts(find, find_sub_tops)


def drop_port_nets(
    found: Iterable[tuple[FalsePathObject, bool]],
    lost: Mapping[tuple[str, str], Iterable[str]],
) -> list[FalsePathObject]:
    """*found* (each ``(object, is_port)``) without the nets of the
    top-level ``get_ports`` matches dropped from a lone false path (*lost*,
    ``(role, pattern) -> net roots``, #347): the object's sub-module
    ``get_ports`` matches still name their own nets (#271, #294), but not
    the dropped port's, which a sub-module port bound to it shares. Non-port
    objects (``get_nets``, ``get_pins``, registers) of the same name in the
    same option keep their own nets (#368). Shared by both builders."""
    if not lost:
        return [obj for obj, _is_port in found]
    return [
        (role, pat, frozenset(roots) - frozenset(lost.get((role, pat), ())), clock)
        if is_port
        else (role, pat, roots, clock)
        for (role, pat, roots, clock), is_port in found
    ]


def mixed_port_drops(mixed: MixedPorts) -> set[tuple[str, str, str]]:
    """The *drop* of :func:`_declared_safe_crossings` (#294): ``(constraint
    id, pattern, PORT id)`` of each sub-module match in *mixed*."""
    return {(tc_id, decl[1], port) for decl, subs in mixed.items() for tc_id, port, _u in subs}


def port_waivers(
    mixed: MixedPorts, objects: SdcObjects, waived: Iterable[tuple[str, str]]
) -> dict[ClockDecl, PortWaiver]:
    """The :data:`MixedPorts` objects that alone waive a crossing (#294):
    *waived* is ``(net, signal name)`` of each crossing declared safe that
    is not without the sub-module matches (:func:`mixed_port_drops`); each is
    counted for the objects whose sub-module ports name its net
    (:meth:`SdcObjects.roots`). Shared by both builders."""
    items = list(waived)
    if not items:
        return {}
    roots = {
        decl: [(objects.roots(port, "ports", decl[1]), unit) for _tc, port, unit in subs]
        for decl, subs in mixed.items()
    }
    units: dict[ClockDecl, set[str]] = defaultdict(set)
    names: dict[ClockDecl, set[str]] = defaultdict(set)
    counts: dict[ClockDecl, int] = defaultdict(int)
    for net, name in items:
        for decl, per in roots.items():
            hit = {unit for nets, unit in per if net in nets}
            if hit:
                units[decl] |= hit
                names[decl].add(name)
                counts[decl] += 1
    return {decl: (sorted(units[decl]), sorted(names[decl]), counts[decl]) for decl in counts}


def false_path_misses(
    constraints: Iterable[ConstraintRow],
    edges: Iterable[ConstraintEdge],
    objects: SdcObjects,
    black_box: Iterable[tuple[str, str, BlackBoxNet]] = (),
    skip: Container[ClockDecl] = (),
    flops: Container[str] = frozenset(),
    clocked: Container[str] = frozenset(),
    shapes: Callable[[], Shapes] | None = None,
) -> list[ClockDecl]:
    """The ``set_false_path`` objects that waive nothing (#281): a
    ``-from`` / ``-to`` / ``-through`` pattern with no clock or cell match
    whose PORT / SIGNAL matches name no net copy (:meth:`SdcObjects.roots`,
    as :func:`_declared_safe_crossings` applies them), and that is not a
    black-box pin bound to a net (#282, *black_box* as
    :func:`black_box_constraint_objects` gives it). Each is ``("set_false_path",
    pattern, file, line)``, or ``("get_clocks", ...)`` for a ``get_clocks``
    object (the constraint's ``clock_objects``), which names no clock (#298);
    those in *skip* (already said as a ``sdc_port`` entry) are left out.
    A synthesized register name (:data:`REGISTER_QUERY`, #316) names a net
    only when a clocked process drives it (one of *flops*,
    :func:`register_roots`). An object naming a hierarchical instance
    (#329) names something when a clocked process (one of *clocked*,
    :func:`clocked_processes`) is under it (:meth:`SdcObjects.processes`),
    or it is a ``-through`` object (undecided, not waiving nothing); else
    it is a ``("get_cells", ...)`` entry. An index out of the range of its net
    names nothing (#692, *shapes*). Shared by both builders."""
    from hdl_kgraph.graph.path_bits import named_bits

    constraints = list(constraints)
    through = {
        (tc_id, str(p)) for tc_id, attrs, _f, _l in constraints for p in attrs.get("through") or ()
    }
    named: set[tuple[str, str]] = set()
    cells: dict[tuple[str, str], set[str]] = defaultdict(set)
    for tc_id, query, pattern, target, kind, via in edges:
        if kind in (NodeKind.PORT, NodeKind.SIGNAL):
            roots = objects.roots(target, query, pattern, via)
            if roots and shapes and not named_bits(query, pattern, target, shapes):
                roots = set()
            if query in REGISTER_QUERIES:
                roots = {r for r in roots if r in flops}
            if roots:
                named.add((tc_id, pattern))
        elif kind is NodeKind.INSTANCE:
            cells[(tc_id, pattern)].add(target)
        else:  # a clock: not a net object, not checked here
            named.add((tc_id, pattern))
    instances: set[tuple[str, str]] = set()
    for key, insts in sorted(cells.items()):
        under, maybe = objects.processes(insts)
        if key in through or any(p in clocked for p in sorted(under | maybe)):
            named.add(key)
        else:
            instances.add(key)  # an instance with no flop (#329)
    for tc_id, pattern, box in black_box:
        if objects.roots(box.net, box.query, pattern, box.via):
            named.add((tc_id, pattern))
    out: set[ClockDecl] = set()
    for tc_id, attrs, file, line in constraints:
        if attrs.get("set_type") != "false_path":
            continue
        clock_objects = {str(p) for p in attrs.get("clock_objects") or ()}
        for role in BLACK_BOX_CONSTRAINT_ROLES["false_path"]:
            for pattern in attrs.get(role) or ():
                decl = ("set_false_path", str(pattern), file, line)
                if (tc_id, str(pattern)) in named or decl in skip:
                    continue
                if str(pattern) in clock_objects:
                    decl = ("get_clocks", *decl[1:])
                elif (tc_id, str(pattern)) in instances:
                    decl = ("get_cells", *decl[1:])
                out.add(decl)
    return sorted(out)


#: The ``path_misses`` command (:func:`false_path_misses`) of a ``-through``
#: instance object no crossing passes through (#340).
IDLE_THROUGH = "through_cells"


def idle_through_misses(
    index: CdcIndex, constraints: Iterable[ConstraintRow], idle: Iterable[tuple[str, str]]
) -> list[ClockDecl]:
    """The ``-through`` instance objects *idle* (:meth:`FalsePaths.idle_through`,
    #340) as ``(IDLE_THROUGH, pattern, file, line)`` misses, recorded in
    *index* (:attr:`CdcIndex.sdc_idle_through`) for :func:`note_through_passed`.
    Shared by both builders."""
    rows = {tc_id: (file, line) for tc_id, _attrs, file, line in constraints}
    index.sdc_idle_through = {
        (tc_id, pattern): (pattern, *rows[tc_id])
        for tc_id, pattern in sorted(idle)
        if tc_id in rows
    }
    return sorted({(IDLE_THROUGH, *v) for v in index.sdc_idle_through.values()})


def note_through_passed(index: CdcIndex, passed: Iterable[tuple[str, str]]) -> None:
    """Drop from *index*'s ``unmatched_names`` the entries of the ``-through``
    instance objects no CDC crossing passes through (#340) that an RDC
    crossing, in the RDC view, does (*passed*, :attr:`FalsePaths.passed`).
    Shared by both builders."""
    passed = set(passed)
    idle = index.sdc_idle_through
    still = {v for k, v in idle.items() if k not in passed}
    drop = {v for k, v in idle.items() if k in passed} - still
    if not drop:
        return
    index.unmatched = [
        r
        for r in index.unmatched
        if not (
            r["source"] == "set_false_path"
            and r.get("role") == "through"
            and (r["name"], r.get("file"), r.get("line")) in drop
        )
    ]


def clocked_processes(index: CdcIndex) -> set[str]:
    """The clocked processes of *index* (ambiguous ones included): the flops
    an instance object (#329) may stand for."""
    return {*index.proc_domain, *index.ambiguous}


def register_roots(index: CdcIndex) -> set[str]:
    """The net roots a clocked process of *index* drives: the flops a
    synthesized register name (#316) may name."""
    clocked = [*index.proc_domain, *index.ambiguous]
    return {root for proc in clocked for root, _c, _s in index.drives.get(proc, ())}


def port_direction_notes(
    constraints: Iterable[ConstraintRow], misdirected: Iterable[tuple[str, str, str]]
) -> list[tuple[str, str, int, str]]:
    """The ``set_false_path`` ``get_ports`` objects with a match of the
    wrong direction (:attr:`FalsePaths.misdirected`, #342), each
    ``(pattern, file, line, role)``. Shared by both builders."""
    rows = {tc_id: (file, line) for tc_id, _attrs, file, line in constraints}
    return sorted(
        (pattern, *rows[tc_id], role) for tc_id, role, pattern in misdirected if tc_id in rows
    )


def port_direction_applied_notes(
    constraints: Iterable[ConstraintRow],
    misdirected_applied: Mapping[tuple[str, str, str], Iterable[str]],
) -> list[tuple[str, str, int, str, list[str]]]:
    """The lone ``set_false_path -to [get_ports <input>]`` objects on a
    configured top that is also a sub-module
    (:attr:`FalsePaths.misdirected_applied`, #365), each
    ``(pattern, file, line, role, sorted configured-top names)``. Shared by
    both builders."""
    rows = {tc_id: (file, line) for tc_id, _attrs, file, line in constraints}
    return sorted(
        (pattern, *rows[tc_id], role, sorted(set(units)))
        for (tc_id, role, pattern), units in misdirected_applied.items()
        if tc_id in rows and units
    )


def _brace(obj: str) -> str:
    """*obj* as a Tcl word: braced unless it is a plain path (``u/q_reg/D``;
    ``{u[1]/q_reg/D}``, ``{u:1:q_reg/D}``)."""
    return obj if re.fullmatch(r"[\w/.]+", obj) else f"{{{obj}}}"


def noted_pins(row: Mapping[str, Any]) -> str:
    """`` (u/q)``: the pins that a ``sdc_pin_direction`` entry is about, when its
    object matches something else as well (#431), else ``""``."""
    pins = list(row.get("pins") or ())
    more = int(row.get("pin_count", len(pins))) - len(pins)
    return f" ({', '.join(pins)}{f', +{more} more' if more else ''})" if pins else ""


def half_false_path_notes(
    constraints: Iterable[ConstraintRow], uncovered: Container[str]
) -> list[tuple[str, str, int]]:
    """The half false paths of *constraints* that stay timed (*uncovered*,
    :func:`uncovered_false_paths`, #307), each ``(objects, file, line)``:
    *objects* its object patterns in role order (``from``, ``through``,
    ``to``), space-separated. Shared by both builders."""
    out: list[tuple[str, str, int]] = []
    for tc_id, attrs, file, line in constraints:
        if tc_id in uncovered:
            named = [str(p) for role in FALSE_PATH_ROLES for p in attrs.get(role) or ()]
            out.append((" ".join(dict.fromkeys(named)), file, line))
    return sorted(out)


def case_misses(decls: Iterable[CaseDecl], matched: Container[tuple[str, str]]) -> set[ClockDecl]:
    """The ``set_case_analysis`` objects (*decls*) that kept no net in
    :func:`case_analysis_ties` (*matched*), shaped like the decls of
    :func:`constraint_port_refs`: already said as ``set_case_analysis``
    entries, so :func:`port_object_notes` skips them (#281)."""
    return {
        ("set_case_analysis", pattern, file, line)
        for tc_id, pattern, file, line in decls
        if (tc_id, pattern) not in matched
    }


def graph_constraint_objects(
    g: nx.MultiDiGraph,
) -> tuple[list[ConstraintRow], list[ConstraintEdge]]:
    """The checked timing constraints of *g* (:data:`ConstraintRow`, #281)
    and their CONSTRAINS edges."""
    rows: list[ConstraintRow] = []
    edges: list[ConstraintEdge] = []
    for node, data in g.nodes(data=True):
        if data["kind"] is not NodeKind.TIMING_CONSTRAINT or not constraint_command(data["attrs"]):
            continue
        rows.append((node, data["attrs"], str(data.get("file") or ""), int(data["line_span"][0])))
        for _, target, attrs in _sdc_edges(g, node):
            edges.append(
                (
                    node,
                    str(attrs.get("query", "")),
                    str(attrs.get("pattern", "")),
                    target,
                    g.nodes[target]["kind"],
                    register_via(attrs),
                )
            )
    return rows, edges


#: The order :func:`unmatched_names` lists its sources in (#254; ``sdc_clock``
#: #264; ``sdc_port`` #271; ``set_false_path`` #281; ``sdc_guard`` #283).
UNMATCHED_SOURCES = (
    "static",
    "quasi_static",  # #827: the config lists first
    "same_clock",
    "clock_cells",  # #819: the config lists first
    "rdc_implies",  # #823
    "set_case_analysis",
    "sdc_same_clock",
    "sdc_clock",
    "sdc_clock_copies",
    "sdc_clock_source",
    "sdc_port",
    "set_false_path",
    "set_clock_groups",
    "sdc_guard",
    "sdc_port_waiver",
    "sdc_half_false_path",
    "sdc_undecided_false_path",
    "sdc_partial_false_path",
    "sdc_pin_feed_through",
    "sdc_generated_clock",
    "sdc_other_top",
    "sdc_port_direction",
    "sdc_pin_direction",
)

#: One ``-group`` object of a ``set_clock_groups`` that declares nothing (#531):
#: ``(pattern, file, line, clocks)``, *clocks* those a pattern matches.
GroupMiss = tuple[str, str, int, tuple[str, ...]]


def clock_group_misses(
    groups: Iterable[tuple[str, Mapping[str, Any], str, int]],
    names: Container[str],
    edges: Iterable[tuple[str, str, str]],
    inactive: SdcInactive,
) -> list[GroupMiss]:
    """The ``-group`` objects of the ``set_clock_groups`` in *groups* (``(id,
    attrs, file, line)``) that name none of the clocks *names* (#531): the group
    is read by name, so a typing error declared nothing without a word, and so
    does a glob. *edges* are the ``(id, pattern, clock name)`` pass 2 bound: what
    the glob matches. Shared by both builders."""
    bound: dict[tuple[str, str], set[str]] = defaultdict(set)
    for tc_id, pattern, clock in edges:
        bound[(tc_id, pattern)].add(clock)
    out: set[GroupMiss] = set()
    for tc_id, attrs, file, line in groups:
        if not (attrs.get("asynchronous") or attrs.get("exclusive")):
            continue  # it declares nothing, whatever it names
        for name in {
            str(n) for group in active_groups(tc_id, attrs, inactive) or () for n in group
        }:
            if name not in names:
                out.add((name, file, line, tuple(sorted(bound.get((tc_id, name), ())))))
    return sorted(out)


def graph_clock_group_misses(g: nx.MultiDiGraph, inactive: SdcInactive) -> list[GroupMiss]:
    """:func:`clock_group_misses` over a materialised graph."""
    return clock_group_misses(
        [
            (n, d["attrs"], str(d.get("file") or ""), int(d["line_span"][0]))
            for n, d in g.nodes(data=True)
            if d["kind"] is NodeKind.TIMING_CONSTRAINT
            and d["attrs"].get("set_type") == "clock_groups"
        ],
        {str(d["name"]) for _n, d in g.nodes(data=True) if d["kind"] is NodeKind.CLOCK},
        [
            (src, str(d["attrs"].get("pattern") or ""), str(g.nodes[dst]["name"]))
            for src, dst, d in _edges(g, EdgeKind.CONSTRAINS)
            if d["attrs"].get("role") == "group" and g.nodes[dst]["kind"] is NodeKind.CLOCK
        ],
        inactive,
    )


def false_path_notes(constraints: Iterable[ConstraintRow]) -> dict[str, tuple[str, str, int]]:
    """Each ``set_false_path`` of *constraints*, ``tc id -> (objects, file,
    line)``: *objects* its object patterns in role order (``from``,
    ``through``, ``to``), space-separated (#314). Shared by both builders."""
    out: dict[str, tuple[str, str, int]] = {}
    for tc_id, attrs, file, line in constraints:
        if attrs.get("set_type") == "false_path":
            named = [str(p) for role in FALSE_PATH_ROLES for p in attrs.get(role) or ()]
            out[tc_id] = (" ".join(dict.fromkeys(named)), file, line)
    return out


def note_undecided(index: CdcIndex, undecided: Iterable[str]) -> None:
    """Add to *index*'s ``unmatched_names`` (:attr:`CdcIndex.unmatched`) a
    ``sdc_undecided_false_path`` entry for each false path of *undecided*
    (#314): one whose options the graph cannot match together to a crossing
    (or a ``-through`` net on only some of its combinational paths, #327)
    it would otherwise waive (:meth:`FalsePaths.waives`), so the crossing
    stays listed; and a ``sdc_partial_false_path`` entry for each that waives some
    bits of a crossing only (:class:`UnsettledPaths`, #692). Each entry's
    ``name`` is the command's objects, with ``file`` / ``line``, and ``reason``, last,
    where one of :data:`UNDECIDED_REASONS` is why at every crossing (#590); the entries
    are sorted, and take their place in :data:`UNMATCHED_SOURCES` order
    (#322): after ``sdc_half_false_path``, before ``sdc_generated_clock``, the
    other entries keeping their order.
    Called by the CDC report and again with the RDC view's; shared by both
    builders."""
    partial = undecided.partial if isinstance(undecided, UnsettledPaths) else set()
    if not undecided and index.sdc_partial >= partial:
        return
    if isinstance(undecided, UnsettledPaths):
        for tc_id, why in undecided.reasons.items():
            index.sdc_undecided_why[tc_id] |= why
    index.sdc_undecided.update(undecided)
    index.sdc_partial |= partial
    rows = index.unmatched
    for source, found in (
        ("sdc_undecided_false_path", index.sdc_undecided),
        ("sdc_partial_false_path", index.sdc_partial),
    ):
        notes: dict[tuple[str, str, int], set[str]] = defaultdict(set)
        for tc in sorted(found & index.false_path_notes.keys()):
            known = index.sdc_undecided_why if source == "sdc_undecided_false_path" else {}
            notes[index.false_path_notes[tc]] |= known.get(tc) or {""}
        rows = [r for r in rows if r["source"] != source] + [
            {
                "source": source,
                "name": name,
                "file": file,
                "line": line,
                **({"reason": min(why)} if len(why) == 1 and "" not in why else {}),
            }
            for (name, file, line), why in sorted(notes.items())
        ]
    # A stable sort by source alone: each source keeps its own order (#322).
    rows.sort(key=lambda r: UNMATCHED_SOURCES.index(r["source"]))
    index.unmatched = rows


def fed_nets(
    paths: FalsePaths, listed: Iterable[FeedKey], name_of: Callable[[str], str]
) -> dict[FedPin, set[str]]:
    """Each ``-to`` / ``-from`` pin that some crossing of *listed* (the ones no
    declaration waives, by :func:`feed_key`) only passes
    (:attr:`FalsePaths.fed` of *paths*, #518), with the names of those
    crossings' nets. Shared by both builders, for the CDC and the RDC view."""
    out: dict[FedPin, set[str]] = defaultdict(set)
    for key in listed:
        for pin in paths.fed.get(key, ()):
            out[pin].add(name_of(base_id(key[0])))
    return out


def note_fed_through(index: CdcIndex, fed: Mapping[FedPin, Iterable[str]]) -> None:
    """Add to *index*'s ``unmatched_names`` a ``sdc_pin_feed_through`` entry
    for each ``-to`` / ``-from`` pin of a hierarchical instance in *fed*
    (:func:`fed_nets`, #518): its ``name`` the pin, with ``file`` / ``line``,
    ``role`` and ``listed``, the names of those crossings' nets (at most
    :data:`MAX_DECLARED_IN`, plus ``listed_signal_count`` past that), and
    ``reason`` when it is not that the flop is outside the instance (#522). The
    entries take their place in :data:`UNMATCHED_SOURCES` order. Called by the
    CDC report and again with the RDC view's; shared by both builders."""
    if not fed:
        return
    for pin, nets in fed.items():
        index.sdc_fed[pin].update(nets)
    source = "sdc_pin_feed_through"
    named: dict[tuple[str, str, int, str, str], set[str]] = defaultdict(set)
    for (tc_id, role, pattern, why), names in index.sdc_fed.items():
        if tc_id in index.false_path_notes:
            _objects, file, line = index.false_path_notes[tc_id]
            named[pattern, file, line, role, why] |= names
    rows = [r for r in index.unmatched if r["source"] != source]
    for (pattern, file, line, role, why), names in sorted(named.items()):
        row: dict[str, Any] = {"source": source, "name": pattern, "file": file, "line": line}
        row["role"] = role
        row["listed"] = sorted(names)[:MAX_DECLARED_IN]
        if len(names) > MAX_DECLARED_IN:
            row["listed_signal_count"] = len(names)
        if why:
            row["reason"] = why
        rows.append(row)
    rows.sort(key=lambda r: UNMATCHED_SOURCES.index(r["source"]))
    index.unmatched = rows


def listed_nets(row: Mapping[str, Any]) -> str:
    """The nets of a ``sdc_pin_feed_through`` entry (#518): ``w``, ``w, x`` or
    ``a, b, c, d, e, +3 more``."""
    nets = list(row.get("listed") or [])
    extra = int(row.get("listed_signal_count", len(nets))) - len(nets)
    return ", ".join(nets) + (f", +{extra} more" if extra > 0 else "")


#: Cap on the units an ``unmatched_names`` entry lists in ``declared_in``
#: (#269, #271); ``declared_in_count`` gives the rest.
MAX_DECLARED_IN = 5

#: Cap on the ``unmatched_names`` the clock payload lists (#254);
#: ``unmatched_name_count`` stays exact.
MAX_UNMATCHED_NAMES = 10
#: The readings an ambiguous flattened name lists in warnings and
#: ``unmatched_names`` (#351, #372).
MAX_FLAT_LISTED = 3


class FlatReadings(NamedTuple):
    """An ambiguous flattened object's readings (#372) and whether they
    are instance paths (a ``get_cells`` instance) or paths of a net, pin
    or register under one (#392, #396)."""

    paths: list[str]
    instance: bool = True


def flat_ambiguous_readings(
    rows: Iterable[tuple[str, Mapping[str, Any], str, int]],
) -> dict[tuple[str, str, int], FlatReadings]:
    """Ambiguous flattened readings recorded in pass 2 (#372) on the
    ``(id, attrs, file, line)`` *rows* of constraints (``set_false_path``,
    ``set_case_analysis``) and SDC clocks (#392), keyed by ``(pattern,
    file, line)``: the object a ``get_cells`` / ``get_pins`` / ``get_nets``
    query names, whole. A list value is instance paths (#372); a mapping
    ``{"paths": [...], "instance": false}`` a net, pin or register
    object's paths (#396). Shared by both builders."""
    out: dict[tuple[str, str, int], FlatReadings] = {}
    for _id, attrs, file, line in rows:
        by_pat = attrs.get("flat_ambiguous")
        if not isinstance(by_pat, Mapping):
            continue
        for pattern, value in by_pat.items():
            instance = True
            paths = value
            if isinstance(value, Mapping):
                paths = value.get("paths") or []
                instance = bool(value.get("instance", True))
            if paths:
                out[(str(pattern), file, line)] = FlatReadings([str(p) for p in paths], instance)
    return out


def add_flattened(row: dict[str, Any], found: FlatReadings) -> None:
    """Add the *found* readings of an ambiguous flattened object to its
    ``unmatched_names`` entry *row* (#372, #392)."""
    if not found.paths:
        return
    row["flattened"] = found.paths[:MAX_FLAT_LISTED]
    if len(found.paths) > MAX_FLAT_LISTED:
        row["flattened_count"] = len(found.paths)
    if not found.instance:  # a net, pin or register's paths (#396)
        row["flattened_instance"] = False


def unmatched_names(
    static: Iterable[str],
    decls: Iterable[CaseDecl],
    matched: Container[tuple[str, str]],
    groups: SameClock,
    sdc_groups: SameClock,
    misses: Iterable[tuple[int, str]],
    clock_misses: Iterable[ClockDecl] = (),
    case_ambiguous: Mapping[tuple[str, str], list[str]] | None = None,
    group_ambiguous: Mapping[tuple[int, str], list[str]] | None = None,
    clock_ambiguous: Mapping[ClockDecl, list[str]] | None = None,
    port_notes: Mapping[ClockDecl, PortNote] | None = None,
    constraint_port_notes: Mapping[ClockDecl, PortNote] | None = None,
    path_misses: Iterable[ClockDecl] = (),
    guard_misses: Iterable[GuardObject] = (),
    port_waivers: Mapping[ClockDecl, PortWaiver] | None = None,
    half_paths: Iterable[tuple[str, str, int]] = (),
    generated: Iterable[GeneratedMiss] = (),
    port_directions: Iterable[tuple[str, str, int, str]] = (),
    port_directions_applied: Iterable[tuple[str, str, int, str, list[str]]] = (),
    flat_ambiguous: Mapping[tuple[str, str, int], FlatReadings] | None = None,
    pin_directions: Iterable[PinNote] = (),
    group_misses: Iterable[GroupMiss] = (),
    clock_notes: Mapping[ClockDecl, ClockNote] | None = None,
    source_misses: Iterable[SourceMiss] = (),
    other_objects: Iterable[OtherObject] = (),
    unheld: Mapping[tuple[str, str], str] = MappingProxyType({}),
    quasi: QuasiStatic | None = None,
    cell_misses: Iterable[tuple[ClockCell, int]] = (),
    implies: ResolvedImplies | None = None,
) -> list[dict[str, Any]]:
    """The names that match no net (#254), sorted by source
    (:data:`UNMATCHED_SOURCES`), then name, deduplicated: each ``[cdc]
    static`` pattern (*static*, in the order :func:`config_case_refs` was
    given it) and SDC ``set_case_analysis`` object (*decls*) that kept no
    net in :func:`case_analysis_ties` (*matched*); each ``[cdc] same_clock``
    member and SDC generated-clock (#250) object (*misses* of
    :func:`same_clock_nets` over ``[*groups, *sdc_groups]``). Each entry is
    ``{source, name}``, plus ``group`` (the declared group) for the
    same-clock sources and ``file`` / ``line`` for ``set_case_analysis``.
    Each SDC clock object in *clock_misses* (:func:`clock_object_misses`,
    #264) is a ``sdc_clock`` entry with its ``clock`` and ``file`` /
    ``line``.

    A bare name that matched nets, none of them in a top-level unit (the
    *_ambiguous* maps, #269), adds ``declared_in`` (the units, at most
    :data:`MAX_DECLARED_IN`, plus ``declared_in_count`` past that), last.
    Each *port_notes* entry (:func:`port_object_notes`, #271) is a
    ``sdc_port`` entry with ``clock``, ``file`` / ``line`` and
    ``declared_in``, plus ``ambiguous: true`` when it names no net. Each
    *constraint_port_notes* entry (a ``set_false_path`` / ``set_case_analysis``
    ``get_ports`` object, #281) is the same ``sdc_port`` entry without
    ``clock``, with ``command`` (the SDC command) last. Each *path_misses*
    entry (:func:`false_path_misses`, #281) is a ``set_false_path`` entry
    with ``file`` / ``line``, plus ``query: "clocks"`` for a ``get_clocks``
    object that names no clock (#298), or ``flattened`` (at most
    :data:`MAX_FLAT_LISTED` readings, plus ``flattened_count`` past that)
    when a flattened ``get_cells`` name read as several instance paths
    (*flat_ambiguous*, #372), or a ``get_nets`` / ``get_pins`` / register
    object as several paths below them (#392), then ``flattened_instance:
    false`` for those (#396); a ``set_case_analysis``, a ``sdc_clock``
    (#392) and a ``sdc_same_clock`` entry (#413) carry ``flattened`` the
    same way. A tie in *unheld* (:func:`~hdl_kgraph.graph.ties.not_held`, #657) has
    ``not_apart: true``: its net is one with other instances'; or ``bits_unknown:
    true``: it is not known which bits it names (#693). Each
    object an SDC guard needs that does not exist (*guard_misses*,
    :attr:`SdcInactive.misses`, #283) is a ``sdc_guard`` entry with its
    ``query`` (``ports`` / ``cells``) and the ``file`` / ``line`` of the
    ``if``: the commands under it are not read.
    Each *port_waivers* entry (:func:`port_waivers`, #294: a ``set_false_path``
    ``get_ports`` object that matches a top-level port, but waives crossings
    only through sub-module ports of the same name) is a ``sdc_port_waiver``
    entry with ``file`` / ``line``, ``declared_in`` (the sub-modules),
    ``command``, ``waived`` (the signals, at most :data:`MAX_DECLARED_IN`,
    plus ``waived_signal_count`` past that) and ``waived_count`` (the
    crossings), last. Each *half_paths* entry (:func:`half_false_path_notes`,
    #307: a ``set_false_path`` with only one of ``-setup`` / ``-hold`` or
    ``-rise`` / ``-fall``, or a one-edge object, that no other false path
    completes) is a ``sdc_half_false_path`` entry, its ``name`` the
    command's objects, with ``file`` / ``line``. Each *generated* entry (:func:`generated_misses`,
    #311: a generated clock whose master is not known, while some
    ``get_clocks -include_generated_clocks`` object is read) is a
    ``sdc_generated_clock`` entry named by the clock, with ``file`` /
    ``line`` and ``reason`` (:data:`GENERATED_REASONS`). Each
    *port_directions* entry (:func:`port_direction_notes`, #342: a
    ``set_false_path`` ``-from`` object matching an output port, or ``-to``
    object matching an input port) is a ``sdc_port_direction`` entry with
    ``file`` / ``line`` and ``role`` (``from`` / ``to``). Each
    *pin_directions* entry (:func:`~hdl_kgraph.graph.pin_flops.pin_direction_notes`,
    #391: a ``-from`` / ``-to`` object matching an input or output pin of a hierarchical
    instance) is a ``sdc_pin_direction`` entry with ``file`` / ``line`` and
    :meth:`~hdl_kgraph.graph.pin_flops.PinNote.entry`. Shared by both
    builders. Each ``[cdc] clock_cells`` entry that passes no clock
    (*cell_misses*, :func:`cell_gates`, #819) is a ``clock_cells`` entry named by
    its cell pattern, with ``clock_in`` / ``clock_out`` and ``instances``, the
    instances of the cell found. Each ``[rdc] implies`` pattern that matches no
    net (*implies*, :func:`resolve_implies`, #823) is a ``rdc_implies`` entry
    with its ``pair``."""
    rows: dict[tuple[Any, ...], dict[str, Any]] = {}

    def add(
        source: str,
        name: str,
        units: list[str] | None = None,
        key_tail: tuple[str, ...] = (),
        **extra: Any,
    ) -> dict[str, Any]:
        key = (
            UNMATCHED_SOURCES.index(source),
            name,
            *(repr(v) for v in extra.values()),
            *key_tail,
        )
        row = {"source": source, "name": name, **extra}
        if units:
            row["declared_in"] = units[:MAX_DECLARED_IN]
            if len(units) > MAX_DECLARED_IN:
                row["declared_in_count"] = len(units)
        return rows.setdefault(key, row)

    case_ambiguous = case_ambiguous or {}
    group_ambiguous = group_ambiguous or {}
    clock_ambiguous = clock_ambiguous or {}
    flat_map = flat_ambiguous or {}

    def flat(row: dict[str, Any], pattern: str, file: str, line: int) -> None:
        found = flat_map.get((pattern, file, line))
        if found:
            add_flattened(row, found)

    for i, text in enumerate(static):
        key = (CONFIG_STATIC_ID.format(i), static_pattern(text))
        if key not in matched:
            row = add("static", text.strip(), case_ambiguous.get(key))
            if key in unheld:
                row[unheld[key]] = True
    if quasi is not None:  # #827
        for i, text in enumerate(quasi.patterns):
            key = (CONFIG_QUASI_ID.format(i), static_pattern(text))
            if key not in quasi.matched:
                add("quasi_static", text.strip(), quasi.ambiguous.get(key))
    for (cell, clock_in, clock_out), found in cell_misses:  # #819
        add("clock_cells", cell, clock_in=clock_in, clock_out=clock_out, instances=found)
    if implies is not None:  # #823
        for pair, text in implies.misses:
            add("rdc_implies", text, implies.ambiguous.get((pair, text)), pair=list(pair))
    for tc_id, pattern, file, line in decls:
        if (tc_id, pattern) not in matched:
            row = add(
                "set_case_analysis",
                pattern,
                case_ambiguous.get((tc_id, pattern)),
                file=file,
                line=line,
            )
            flat(row, pattern, file, line)
            if (tc_id, pattern) in unheld:
                row[unheld[tc_id, pattern]] = True
    for i, text in misses:
        units = group_ambiguous.get((i, text))
        if i < len(groups):
            add("same_clock", text, units, group=groups[i])
        else:
            row = add("sdc_same_clock", text, units, group=sdc_groups[i - len(groups)])
            for known in sorted(k for k in flat_map if k[0] == text)[:1]:  # #413
                flat(row, *known)
    for decl in clock_misses:
        clock, pattern, file, line = decl
        row = add(
            "sdc_clock", pattern, clock_ambiguous.get(decl), clock=clock, file=file, line=line
        )
        flat(row, pattern, file, line)
    for decl, (reason, _paths) in sorted((clock_notes or {}).items()):  # #532
        clock, pattern, file, line = decl
        source = "sdc_clock_copies" if reason == CLOCK_SHARED else "sdc_clock"
        add(source, pattern, clock=clock, file=file, line=line)
    for clock, pattern, file, line in source_misses:  # #533
        add("sdc_clock_source", pattern, clock=clock, file=file, line=line)
    for source, (clock, pattern, file, line), query in other_objects:  # #411
        add(source, pattern, clock=clock, file=file, line=line, query=query)
    for (clock, pattern, file, line), (units, named) in sorted((port_notes or {}).items()):
        row = add("sdc_port", pattern, units, clock=clock, file=file, line=line)
        if not named:
            row["ambiguous"] = True
    for (command, pattern, file, line), (units, named) in sorted(
        (constraint_port_notes or {}).items()
    ):
        row = add("sdc_port", pattern, units, (command,), file=file, line=line)
        if not named:
            row["ambiguous"] = True
        row["command"] = command
    for command, pattern, file, line in path_misses:
        if command == "get_clocks":
            add("set_false_path", pattern, file=file, line=line, query="clocks")
        elif command == "get_cells":
            add("set_false_path", pattern, file=file, line=line, query="cells")
        elif command == IDLE_THROUGH:  # #340
            add("set_false_path", pattern, file=file, line=line, query="cells", role="through")
        else:
            flat(add("set_false_path", pattern, file=file, line=line), pattern, file, line)
    for query, name, file, line, negate in guard_misses:
        if negate:
            add("sdc_guard", name, query=query, file=file, line=line, negate=True)
        else:
            add("sdc_guard", name, query=query, file=file, line=line)
    for (command, pattern, file, line), (units, signals, count) in sorted(
        (port_waivers or {}).items()
    ):
        row = add("sdc_port_waiver", pattern, units, (command,), file=file, line=line)
        row["command"] = command
        row["waived"] = signals[:MAX_DECLARED_IN]
        if len(signals) > MAX_DECLARED_IN:
            row["waived_signal_count"] = len(signals)
        row["waived_count"] = count
    for objects, file, line in half_paths:
        add("sdc_half_false_path", objects, file=file, line=line)
    for name, file, line, reason, _objects in generated:
        add("sdc_generated_clock", name, file=file, line=line, reason=reason)
    for name, file, line, role in port_directions:
        add("sdc_port_direction", name, file=file, line=line, role=role)
    for name, file, line, role, units in port_directions_applied:
        add("sdc_port_direction", name, units, file=file, line=line, role=role, applied=True)
    for note in pin_directions:
        add("sdc_pin_direction", note.pattern, file=note.file, line=note.line, **note.entry())
    for name, file, line, matched_clocks in group_misses:  # #531
        row = add("set_clock_groups", name, file=file, line=line)
        if matched_clocks:
            row["matches"] = list(matched_clocks[:MAX_DECLARED_IN])
            if len(matched_clocks) > MAX_DECLARED_IN:
                row["match_count"] = len(matched_clocks)
    return [rows[k] for k in sorted(rows)]


#: The ``unmatched_names`` sources whose object may name an instance array
#: by a plain step (#427): a false-path, case-analysis or clock object, or
#: one of a same-clock generated clock (#413).
_ARRAY_HINT_SOURCES = frozenset(
    {"set_false_path", "set_case_analysis", "sdc_clock", "sdc_same_clock"}
)

#: One identifier step of an SDC path (#427).
_PLAIN_STEP_RE = re.compile(rf"[A-Za-z_][A-Za-z0-9_$]*|{EXTENDED_ID}")


def array_dims(dims: object) -> int:
    """The number of dimensions of an INSTANCE ``array`` attr (``[1:0]`` ->
    1, ``[1:0][2:0]`` -> 2; 0 when empty or malformed, #427)."""
    return len(split_array_dims(dims) or ())


#: The generate blocks around an instance in its unit and the instance
#: itself, as path steps name them (#427): ``(names, loops, vhdl)``, the
#: names outermost first ending with the instance's (:func:`vhdl_name`),
#: ``loops[k]`` whether ``names[k]`` is a ``for`` loop.
ScopeChain = tuple[tuple[str, ...], tuple[bool, ...], bool]


@dataclass
class IndexedNames:
    """The names an SDC path step must index (#427): the instance arrays,
    name -> dimensions (the fewest, for a name several share), the
    :data:`ScopeChain` of each instance in a generate loop, and every
    instance's name (what a step before such a chain names). Built by
    :func:`add_indexed_names` in both builders."""

    arrays: dict[str, int] = field(default_factory=dict)
    chains: set[ScopeChain] = field(default_factory=set)
    instances: set[str] = field(default_factory=set)

    def loop_at(self, steps: list[str], i: int) -> bool:
        """Whether the step ``steps[i]`` (names, less their indexes) names
        a generate loop: the steps from the one naming the first block of
        some :data:`ScopeChain` to its instance spell that chain, with
        ``steps[i]`` on a loop, and the step before them, if any, names an
        instance (the parent). A path that skips a level, or a block that
        shares a loop's label elsewhere, is no such step."""
        for names, loops, vhdl in self.chains:
            for k, is_loop in enumerate(loops):
                start = i - k
                if not is_loop or start < 0 or start + len(names) > len(steps):
                    continue
                window = steps[start : start + len(names)]
                if vhdl:
                    window = [vhdl_name(w) for w in window]
                if tuple(window) != names:
                    continue
                parent = steps[start - 1] if start else ""
                if not start or parent in self.instances or vhdl_name(parent) in self.instances:
                    return True
        return False


def _step_name(token: str) -> str:
    """A path token less its index (``u[1]`` -> ``u``, ``g(0)`` -> ``g``)."""
    return re.split(r"[\[(]", token, maxsplit=1)[0]


def indexed_form(pattern: str, names: IndexedNames) -> str:
    """*pattern* with each plain step naming an instance array or a generate
    loop of *names* given an every-element index in the pattern's own style
    (#427): ``u/a_q`` -> ``u[*]/a_q``, ``u`` -> ``u[*]``, a 2-D array
    ``u[*][*]``, a loop ``g.u/a_q`` -> ``g[*].u/a_q``, Quartus ``u:a_q`` ->
    ``u:*:a_q``. A loop label is read as one only when the next step names
    what follows that loop (its next block or its instance), so a path that
    skips a level (``outer/u`` for ``outer[i].inner[j].u``) or a block that
    shares a loop's label gets none. A step that already has an index
    (``u[1]``, ``u:1``) or is a glob is left as it is. ``""`` when no step
    changes."""
    tokens: list[str] = []  # steps and separators, alternating
    buf: list[str] = []
    depth = 0
    for ch in pattern:
        if ch in "[(":
            depth += 1
        elif ch in "])":
            depth = max(0, depth - 1)
        if depth == 0 and ch in "/:.|":
            tokens += ["".join(buf), ch]
            buf = []
        else:
            buf.append(ch)
    tokens.append("".join(buf))
    changed = False
    steps = [_step_name(t) for t in tokens[::2]]
    for i in range(0, len(tokens), 2):
        step = tokens[i]
        if not _PLAIN_STEP_RE.fullmatch(step):
            continue
        after = tokens[i + 1] if i + 1 < len(tokens) else ""
        before = tokens[i - 1] if i else ""
        nxt = tokens[i + 2] if i + 2 < len(tokens) else ""
        if after == ":" and (nxt.isdigit() or nxt == "*"):
            continue  # a Quartus index ``u:1`` / ``u:*`` (#373)
        dims = names.arrays.get(step, 0) or int(names.loop_at(steps, i // 2))
        if not dims:
            continue
        quartus = after == ":" or (not after and before == ":")
        tokens[i] = step + (":*" if quartus else "[*]") * dims
        changed = True
    return "".join(tokens) if changed else ""


def note_array_steps(rows: list[dict[str, Any]], names: Callable[[], IndexedNames]) -> None:
    """Add ``indexed`` (last) to each false-path, case-analysis and clock
    ``unmatched_names`` entry of *rows* whose object names an instance array
    or a generate loop by a plain step (#427): the :func:`indexed_form` that
    names every element. *names* lists the design's arrays and loops, read
    only when some entry may need it. Shared by both builders."""
    candidates = [
        row for row in rows if row["source"] in _ARRAY_HINT_SOURCES and row.get("query") != "clocks"
    ]
    if not candidates:
        return
    known = names()
    if not known.arrays and not known.chains:
        return
    for row in candidates:
        form = indexed_form(str(row["name"]), known)
        if form:
            row["indexed"] = form


class BlockNet(NamedTuple):
    """A net or register declared in a generate block (#476)."""

    name: str
    vhdl: bool
    #: The unit declaring it: its node and its name.
    unit_id: str
    unit: str
    #: The blocks, outermost first; a loop's with ``[*]``.
    blocks: tuple[str, ...]
    #: Its node.
    id: str = ""


def _block_step(label: str, step: str, vhdl: bool) -> bool:
    """Whether the step *step* of a path names the generate block *label* (a
    loop's with ``[*]``): every iteration of a loop, as the graph holds their nets
    as one. A glob without an index stands for no block."""
    every = re.sub(r"(?:\[\*\]|\(\*\))$", "", step)
    name = label.removesuffix("[*]")
    if (every != step) != (name != label) or any(ch in every for ch in "*?["):
        return False
    return sdc_step_matches(name, every, vhdl)


@dataclass
class BlockNets:
    """The nets and registers declared in generate blocks (#476), and how to name
    one from the top level. Built by :func:`block_nets` in both builders."""

    nets: list[BlockNet] = field(default_factory=list)
    #: The units the instances of each name instantiate.
    units: dict[str, set[str]] = field(default_factory=dict)
    #: The instance paths down to a unit from the top level, ``""`` for one there.
    paths_to: Callable[[str], set[str]] = lambda _unit: set()
    #: The instances of a unit that the end of a path names, with the steps before.
    instances: Callable[[str, tuple[str, ...]], list[tuple[str, str, tuple[str, ...]]]] = (
        lambda _unit, _path: []
    )

    def at(
        self, pattern: str, is_top: Callable[[str], bool] | None = None
    ) -> dict[str, set[InstancePath]]:
        """The nets that *pattern* (``u/gg/a_q``), a name of a ``[cdc]`` list or of
        an SDC guard, names with their generate blocks, each with the chains of
        instances its other steps name (ids, outermost first; one empty chain
        without such a step). The first may be in any unit, or, with *is_top*, in
        those it says alone."""
        *above, _last = steps = tuple(pattern.split("/"))
        leaf, _glob = static_leaf(steps[-1])
        out: dict[str, set[InstancePath]] = {}
        for net in self.nets:
            n = len(net.blocks)
            if n > len(above) or not sdc_step_matches(net.name, leaf, net.vhdl):
                continue
            inside = above[len(above) - n :]
            if all(_block_step(b, s, net.vhdl) for b, s in zip(net.blocks, inside, strict=True)):
                path = tuple(above[: len(above) - n])
                if chains := self._chains(net.unit_id, path, is_top):
                    out[net.id] = chains
        return out

    def _chains(
        self, unit: str, path: tuple[str, ...], is_top: Callable[[str], bool] | None, depth: int = 0
    ) -> set[InstancePath]:
        if not path:
            return {()} if is_top is None or is_top(unit) else set()
        if depth > MAX_CONTEXT_DEPTH:
            return set()
        return {
            (*chain, inst)
            for inst, parent, rest in self.instances(unit, path)
            for chain in self._chains(parent, rest, is_top, depth + 1)
        }

    def _holds(self, step: str, net: BlockNet) -> bool:
        """Whether the path step *step* names an instance of the unit of *net*, by
        its name, a glob, or the end of its flattened name."""
        unit, low_unit = net.unit, vhdl_name(net.unit)
        for name, targets in self.units.items():
            if unit in targets or (net.vhdl and low_unit in set(map(vhdl_name, targets))):
                low = vhdl_name(name)
                if fnmatch.fnmatchcase(name, step) or fnmatch.fnmatchcase(low, vhdl_name(step)):
                    return True
                if step.endswith((f"_{name}", f"_{low}")):
                    return True
        return False

    def _above(self, net: BlockNet, leaf: str, above: list[str]) -> bool:
        """Whether the last step *leaf* (no register's suffix or pin) of an object
        and the steps *above* it, all without their indexes, name *net* but for
        blocks they leave out, or for the index of a loop."""
        if not sdc_step_matches(net.name, leaf, net.vhdl):
            low = vhdl_name(leaf) if net.vhdl else leaf
            if not low.endswith(f"_{net.name}"):
                return False
            above = [*above, leaf[: -len(net.name) - 1]]  # flattened
        labels = [re.sub(r"\[\*\]$", "", block) for block in net.blocks]
        while labels and above:
            step, label = above[-1], labels.pop()
            if sdc_step_matches(label, step, net.vhdl):
                above = above[:-1]
            elif (vhdl_name(step) if net.vhdl else step).endswith(f"_{label}"):
                above = [*above[:-1], step[: -len(label) - 1]]
        return not above or self._holds(above[-1], net)

    def named(self, pattern: str, registers: bool = True) -> tuple[list[str], list[str]]:
        """The nets the SDC object *pattern* would name with their generate blocks,
        as ``unit.block.name``, and how to write each from the top level. Without
        *registers* it is a net's name, no register's (``a_q_reg``)."""
        sep = object_separator(pattern)
        parts = split_sdc_path(pattern, sep)
        steps = [step for part in parts for step in re.split(r"\.(?![^\[]*\])", part)]
        at = len(steps) - 1
        cell = register_cell(steps[at]) if registers else None
        pin = registers and register_pin_name(steps[at]) in _ALL_REGISTER_PINS
        if cell is None and len(steps) > 1 and pin:
            cell = register_cell(steps[at - 1])
            at -= cell is not None
        leaf = cell["stem"] if cell else drop_bit_select(steps[at])
        rest = steps[at][len(leaf) :] + "".join(f"{sep}{step}" for step in steps[at + 1 :])
        above = [_FLAT_INDEX_RE.sub("", _step_name(step)) for step in steps[:at]]
        above = [step for step in above if step not in ("", "*") and not step.isdigit()]
        found: set[str] = set()
        names: set[str] = set()
        near: set[str] = set()  # those of an instance *pattern* names
        ends = "_".join(above)
        head = "_".join([*above, _FLAT_INDEX_RE.sub("", leaf)])
        for net in self.nets:
            flat = [leaf, _FLAT_INDEX_RE.sub("", leaf)]
            if any(self._above(net, name, above) for name in flat):
                inside = ".".join((*net.blocks, net.name))
                found.add(f"{net.unit}.{inside}")
                for path in self.paths_to(net.unit_id):
                    name = f"{path}/{inside}".lstrip("/").replace("/", sep) + rest
                    names.add(name)
                    low = re.sub(r"[/.]", "_", without_indexes(path))
                    if low and (head.startswith(f"{low}_") or fnmatch.fnmatchcase(low, ends)):
                        near.add(name)
        if pattern in names:
            return [], []  # it does; something else has the name too
        return sorted(found), sorted(near or names)


#: The index of a loop or an array in a flattened name (``lp_0__a_q``).
_FLAT_INDEX_RE = re.compile(r"_\d+_(?=_|$)")


def block_nets(
    nets: Iterable[tuple[str, str]],
    instances: Iterable[tuple[str, str]],
    h: Hierarchy,
    name_of: Callable[[str], str],
    tops: Iterable[str] = (),
) -> BlockNets:
    """The :class:`BlockNets` of a design: *nets*, the ``(id, name)`` of each
    SIGNAL in a generate block, and *instances*, the ``(name, target)`` of each
    INSTANCE, and ``(name, unit)`` of one that a VHDL binding binds to a unit (#686).
    Shared by both builders."""
    out = BlockNets()
    held = dict(nets)
    unit_of = {net: units[0] for net, units in h.declarers(held).items()}
    entity_of = {arch: found[0] for arch, found in h.implemented(set(unit_of.values())).items()}
    infos, vhdl = h.step_infos(held), h.vhdl(held)
    for net, name in sorted(held.items()):
        unit = unit_of.get(net)
        if unit is not None and net in infos:
            unit = entity_of.get(unit, unit)
            blocks = tuple(infos[net][4])
            out.nets.append(BlockNet(name, net in vhdl, unit, name_of(unit), blocks, net))
    if out.nets:
        for name, target in instances:
            out.units.setdefault(name, set()).add(target)
    is_top, found_tops = _is_top_unit(h, name_of, tops), _Tops(h)

    @functools.cache
    def paths_to(unit: str) -> set[str]:
        return _paths_down_to(unit, h, found_tops, is_top) | ({""} if is_top(unit) else set())

    def named_instances(unit: str, path: tuple[str, ...]) -> list[tuple[str, str, tuple[str, ...]]]:
        insts = h.instances_of([unit]).get(unit, [])
        steps, low, arrayed = h.step_infos(insts), h.vhdl(insts), h.arrayed(insts)
        found: list[tuple[str, str, tuple[str, ...]]] = []
        for inst, info in sorted(steps.items()):
            at = len(path) - 1 - len(info[4])
            if (
                at >= 0
                and _instance_step(info[0], path[-1], inst in low, arrayed.get(inst, 0))
                and all(
                    _block_step(b, s, inst in low)
                    for b, s in zip(info[4], path[at:-1], strict=True)
                )
            ):
                found.append((inst, found_tops.unit_of_instance(inst), path[:at]))
        return found

    out.paths_to, out.instances = paths_to, named_instances
    return out


def _instance_step(name: str, step: str, vhdl: bool, arrayed: int) -> bool:
    """Whether the step *step* of a path names the instance *name*, an array of
    *arrayed* dimensions (0: none) by all of its elements (``u[*]``)."""
    if arrayed:
        every = re.sub(r"(?:\[\*\]|\(\*\))+$", "", step)
        return every != step and sdc_step_matches(name, every, vhdl)
    return sdc_step_matches(name, step, vhdl)


def graph_block_nets(
    g: nx.MultiDiGraph, name_of: Callable[[str], str], tops: Iterable[str] = ()
) -> BlockNets:
    """:func:`block_nets` of *g* (#476)."""
    nodes = [(str(n), data) for n, data in g.nodes(data=True)]
    return block_nets(
        [
            (n, str(data["name"]))
            for n, data in nodes
            if data["kind"] is NodeKind.SIGNAL and data["attrs"].get("generate")
        ],
        [
            *(
                (str(data["name"]), str(data["attrs"].get("target") or ""))
                for _n, data in nodes
                if data["kind"] is NodeKind.INSTANCE
            ),
            *(
                (str(g.nodes[u]["name"]), str(g.nodes[v]["name"]))
                for u, v, data in _edges(g, EdgeKind.INSTANTIATES)
                if data["attrs"].get("bound_by")
            ),
        ],
        GraphHierarchy(g),
        name_of,
        tops,
    )


def _in_block_keys(found: tuple[list[str], list[str]]) -> dict[str, Any]:
    """The ``in_block`` keys of an ``unmatched_names`` entry (#476), of what
    :meth:`BlockNets.named` *found*."""
    nets, names = found
    if not nets:
        return {}
    out: dict[str, Any] = {"in_block": nets[:MAX_DECLARED_IN]}
    if len(nets) > MAX_DECLARED_IN:
        out["in_block_count"] = len(nets)
    if names:
        out["in_block_names"] = names[:MAX_FLAT_LISTED]
        if len(names) > MAX_FLAT_LISTED:
            out["in_block_name_count"] = len(names)
    return out


def note_block_nets(rows: list[dict[str, Any]], nets: Callable[[], BlockNets]) -> None:
    """Say of each entry of *rows* whose object matches no net because it leaves
    out the generate block of the net, or the ``[*]`` of a loop, last (#476):
    ``in_block``, where that net is, as ``unit.block.net`` (at most
    :data:`MAX_DECLARED_IN`, plus ``in_block_count`` past that), and
    ``in_block_names``, how to write it from the top level (at most
    :data:`MAX_FLAT_LISTED`, plus ``in_block_name_count``). An entry that says
    where the name is outside a block has none. Shared by both builders."""
    known: BlockNets | None = None
    for row in rows:
        config = row["source"] in ("static", "same_clock")
        guard = row["source"] == "sdc_guard" and row.get("query") in ("nets", "pins")
        cell = _is_register_object(row)
        if not (guard or config or cell or (row["source"] in _LOW_SOURCES and "query" not in row)):
            continue
        if any(row.get(key) for key in ("declared_in", "top_units", "copies", "below", "negate")):
            continue
        known = known or nets()
        name = f"{row['name']}/Q" if cell else str(row["name"])  # #411
        where, names = known.named(name, not (guard or config))
        if cell and row["source"] == "sdc_clock_source":  # the clock it divides (#533)
            names = [f"{name.removesuffix('/Q')}/C" for name in names]
        if guard:  # a condition on a glob, so on ``[*]``, is not read
            names = [name for name in names if "*" not in name]
        if found := _in_block_keys((where, names)):
            row.update(found)
            if row.get("reason") == CLOCK_NO_PORT:
                del row["reason"]  # the net's own name would not reach it either


def block_hint(row: Mapping[str, Any]) -> str:
    """The build-warning hint of an ``unmatched_names`` entry with ``in_block``
    (#476), ``""`` without one."""
    found = list(row.get("in_block") or ())
    if not found:
        return ""

    def listed(key: str, count: str, brace: Callable[[str], str]) -> str:
        shown = list(row.get(key) or ())
        more = int(row.get(count, len(shown))) - len(shown)
        return ", ".join(map(brace, shown)) + (f", +{more} more" if more > 0 else "")

    nets = listed("in_block", "in_block_count", str)
    names = listed("in_block_names", "in_block_name_count", _brace)
    write = f": write {names}" if names else ""
    name = _FLAT_INDEX_RE.sub("", str(row.get("object") or row["name"]))
    steps = {vhdl_name(step) for step in re.split(r"[/:.|_\[\]()]+", name)}
    loops = {
        vhdl_name(step[:-3])
        for net in found
        for step in net.split(".")[1:-1]
        if step.endswith("[*]")
    }
    if any(set(loop.split("_")) <= steps for loop in loops):
        where = "is" if len(found) == 1 else "are"
        every = f"{write} for all of them" if names else ""
        if not names and row["source"] == "sdc_guard":
            every = ", and a condition cannot name all of them: write the command outside it"
        return (
            f"; {nets} {where} declared in a generate loop, whose iterations are not told apart, "
            f"so a name of one, or without an index, reaches none{every}"
        )
    where = (
        "is declared in a generate block" if len(found) == 1 else "are declared in generate blocks"
    )
    return f"; {nets} {where}, which a name without the block does not reach{write}"


def note_low_objects(
    rows: list[dict[str, Any]],
    inactive: SdcInactive,
    place: Callable[[str], tuple[str, str, int]],
    flat: Callable[[str, str], list[str]],
) -> None:
    """Say of each entry of *rows* whose object only shares its name with
    instances or nets it does not name (:func:`low_objects`, #521, #582), or is
    a path that starts below the top level (#647), where
    they are, last: ``declared_in`` for nets (the units, at most
    :data:`MAX_DECLARED_IN`, plus ``declared_in_count`` past that) and ``below``,
    the paths that name them (at most :data:`MAX_FLAT_LISTED`, plus
    ``below_count`` past that); or ``top_units``, the configured tops the name
    may be meant for. A path has ``relative`` after those, and
    ``flattened_name_of`` where it is the flattened name of an object at the top
    level (*flat*, by query and pattern; at most :data:`MAX_FLAT_LISTED`).
    *place* gives the ``(name, file, line)`` of an SDC node. Shared by both
    builders."""
    low: dict[tuple[str, str, int], tuple[set[str], set[str], set[str]]] = {}
    paths_of: dict[tuple[str, str, int], set[str]] = defaultdict(set)  # its queries
    for (src, role, query, pattern), found in inactive.low_objects.items():
        if found.below or found.tops:
            _name, file, line = place(src)
            keys = [(pattern, file, line)]
            if role in ("clock_source", "master_source"):
                keys.append((pattern, "", 0))  # the entry of a group has no place (#250)
            for key in keys:
                held = low.setdefault(key, (set(), set(), set()))
                if found.path:
                    paths_of[key].add(query)
                for into, values in zip(held, (found.below, found.tops, found.units), strict=True):
                    into.update(values)
    for row in rows if low else ():
        if row["source"] not in _LOW_SOURCES or "query" in row:
            continue
        found_here = low.get((row["name"], row.get("file", ""), row.get("line", 0)))
        if found_here is None:
            continue
        below, tops, units = found_here
        row.pop("declared_in", None)
        row.pop("declared_in_count", None)
        queries = paths_of.get((row["name"], row.get("file", ""), row.get("line", 0)), set())
        if tops:
            row["top_units"] = sorted(tops)[:MAX_DECLARED_IN]
            if queries:
                row["relative"] = True
            continue
        if units:
            row["declared_in"] = sorted(units)[:MAX_DECLARED_IN]
            if len(units) > MAX_DECLARED_IN:
                row["declared_in_count"] = len(units)
        paths = sorted(below)
        row["below"] = paths[:MAX_FLAT_LISTED]
        if len(paths) > MAX_FLAT_LISTED:
            row["below_count"] = len(paths)
        if queries:
            row["relative"] = True
            if read := sorted({path for query in queries for path in flat(query, row["name"])}):
                row["flattened_name_of"] = read[:MAX_FLAT_LISTED]


def _named_nothing(rows: Iterable[Mapping[str, Any]]) -> set[tuple[Any, ...]]:
    """The objects, by ``(name, file, line)``, that an entry of *rows* says match no
    net."""
    return {
        (row["name"], row.get("file"), row.get("line"))
        for row in rows
        if row["source"] in _LOW_SOURCES and "query" not in row
    }


def note_other_tops(
    rows: list[dict[str, Any]],
    inactive: SdcInactive,
    place: Callable[[str], tuple[str, str, int]],
    constraints: Iterable[ConstraintRow],
    tops: Iterable[str],
) -> None:
    """Add to *rows* a ``sdc_other_top`` entry for each path that names something
    at the top level of one unit and fits only further down in another
    (:func:`_other_tops`, #647), in :data:`UNMATCHED_SOURCES` order: ``file`` /
    ``line``, ``command`` (``set_false_path`` / ``set_case_analysis``) or the
    ``clock`` (with ``role: "source"`` for a ``-source`` object), ``named_in``,
    the units it names something in (at most :data:`MAX_DECLARED_IN`, plus
    ``named_in_count`` past that), and ``below``, the paths that name the others
    (at most :data:`MAX_FLAT_LISTED`, plus ``below_count`` past that). Not for an
    object that an entry of *rows* says matches no net, and not with a configured
    top (*tops*), which says what the file is for. Shared by both builders."""
    if not inactive.other_tops or list(tops):
        return
    commands = {tc_id: constraint_command(attrs) for tc_id, attrs, _file, _line in constraints}
    said = _named_nothing(rows)
    found: dict[tuple[str, str, int, tuple[tuple[str, str], ...]], tuple[set[str], set[str]]] = {}
    for (src, role, pattern), other in inactive.other_tops.items():
        name, file, line = place(src)
        if not other.below or (pattern, file, line) in said:
            continue
        owner: tuple[tuple[str, str], ...]
        if src in commands:
            owner = (("command", commands[src]),)
        elif role == MASTER_SOURCE_ROLE:
            owner = (("clock", name), ("role", "source"))
        else:
            owner = (("clock", name),)
        units, below = found.setdefault((pattern, file, line, owner), (set(), set()))
        units.update(other.named_in)
        below.update(other.below)
    for (pattern, file, line, owner), (units, below) in sorted(found.items()):
        row: dict[str, Any] = {
            "source": "sdc_other_top",
            "name": pattern,
            "file": file,
            "line": line,
            **dict(owner),
            "named_in": sorted(units)[:MAX_DECLARED_IN],
        }
        if len(units) > MAX_DECLARED_IN:
            row["named_in_count"] = len(units)
        row["below"] = sorted(below)[:MAX_FLAT_LISTED]
        if len(below) > MAX_FLAT_LISTED:
            row["below_count"] = len(below)
        rows.append(row)
    rows.sort(key=lambda r: UNMATCHED_SOURCES.index(r["source"]))


def _listed(row: Mapping[str, Any], key: str, shown: Callable[[str], str] = str) -> str:
    """The values of *row* under *key*, and how many more ``<key>_count`` has."""
    values = list(row.get(key) or ())
    more = int(row.get(f"{key}_count", len(values))) - len(values)
    return ", ".join(map(shown, values)) + (f", +{more} more" if more > 0 else "")


def other_top_hint(row: Mapping[str, Any]) -> str:
    """What the object of a ``sdc_other_top`` entry names, and what to write
    (:func:`note_other_tops`, #647)."""
    return (
        f"names only what the top level of {_listed(row, 'named_in')} has: a path starts at the "
        "top level, and in another top-level unit this one fits only further down: write the full "
        f"path ({_listed(row, 'below', _brace)}), or set [build].top to the unit the file is for"
    )


def other_top_owner(row: Mapping[str, Any]) -> str:
    """The SDC command or clock whose object a ``sdc_other_top`` entry is."""
    if row.get("command"):
        return str(row["command"])
    if row.get("role") == "source":
        return f"generated clock {row.get('clock')!r} -source"
    return f"clock {row.get('clock')!r}"


def top_readings(
    cells: CellPaths,
    h: Hierarchy,
    name_of: Callable[[str], str],
    tops: Iterable[str],
    query: str,
    pattern: str,
) -> list[str]:
    """The paths from the top level that the SDC object *pattern* of a *query* is
    the flattened name of (:meth:`~hdl_kgraph.graph.cell_paths.CellPaths.flat_readings`,
    #647). Shared by both builders."""
    is_top, found = _is_top_unit(h, name_of, tops), _Tops(h)
    return cells.flat_readings(pattern, query, lambda inst: is_top(found.unit_of_instance(inst)))


#: The ``unmatched_names`` sources :func:`note_low_objects` reads.
_LOW_SOURCES = frozenset(
    {"set_false_path", "set_case_analysis", "sdc_clock", "sdc_same_clock", "sdc_clock_source"}
)


def low_clock_misses(
    inactive: SdcInactive, place: Callable[[str], tuple[str, str, int]]
) -> set[ClockDecl]:
    """The clocks' own objects that name nothing at the top level, though
    something below it has the name (:func:`low_objects`, #582)."""
    out: set[ClockDecl] = set()
    for (src, role, _query, pattern), found in inactive.low_objects.items():
        if role == "clock_source" and not found.kept:
            name, file, line = place(src)
            out.add((name, pattern, file, line))
    return out


def low_object_hint(row: Mapping[str, Any]) -> str:
    """What to write in place of the name of an ``unmatched_names`` entry with
    ``below`` or ``top_units`` (#521, #582), ``""`` without."""
    if row.get("top_units"):
        what = "one" if row["source"] != "set_false_path" else "an instance"
        if row.get("relative"):
            what = "something the path fits"
        else:
            what += " of that name"
        return (
            f"[build].top names {' and '.join(row['top_units'])}, one inside the other, and each "
            f"has {what}: set it to the unit the file is for"
        )
    if not row.get("below"):
        return ""
    paths = list(row["below"])
    more = int(row.get("below_count", len(paths))) - len(paths)
    listed = ", ".join(map(_brace, paths)) + (f", +{more} more" if more > 0 else "")
    if row.get("relative"):
        flat = ", ".join(map(_brace, row.get("flattened_name_of") or ()))
        return (
            "a path starts at the top level, and this one fits only further down: write the full "
            f"path ({listed}), or set [build].top to the unit the file is for"
            + (f"; if it is the flattened name of {flat}, write that" if flat else "")
        )
    if units := _declared_in(row):
        return (
            "without a path or -hierarchical it names the top level only, and that name is in "
            f"{units} further down: use -hierarchical, or a path ({listed}), or set [build].top "
            "to the unit the file is for"
        )
    return (
        "without a path or -hierarchical it names top-level instances only, and those of that "
        f"name are further down: use get_cells -hierarchical, or a path ({listed}), or set "
        "[build].top to the unit the file is for"
    )


def note_clock_objects(
    rows: Iterable[dict[str, Any]],
    notes: Mapping[ClockDecl, ClockNote],
    names: Callable[[], IndexedNames],
) -> None:
    """Say of each ``sdc_clock`` and ``sdc_clock_copies`` entry of *rows* with
    one of the *notes* (:func:`clock_object_notes`, #532) why, last: ``reason``,
    but for the second, and ``copies``, the paths of the copies it fits (at most
    :data:`MAX_FLAT_LISTED`, plus ``copy_count`` past that). *names* as for
    :func:`note_array_steps`. Shared by both builders."""
    known: IndexedNames | None = None
    for row in rows if notes else ():
        if row["source"] not in ("sdc_clock", "sdc_clock_copies"):
            continue
        reason, paths = notes.get((row["clock"], row["name"], row["file"], row["line"]), ("", ()))
        if not reason:
            continue
        if reason != CLOCK_SHARED:
            row["reason"] = reason
        if paths:
            known = known or names()
            shown = sorted({indexed_form(path, known) or path for path in paths})
            row["copies"] = shown[:MAX_FLAT_LISTED]
            if len(shown) > MAX_FLAT_LISTED:
                row["copy_count"] = len(shown)


def clock_object_hint(row: Mapping[str, Any]) -> str:
    """What to write in place of the object of a ``sdc_clock`` or
    ``sdc_clock_copies`` entry (#532), ``""`` for one with nothing to say."""
    name = row["name"]
    net = f"[get_nets {_brace(name)}]"
    if row.get("reason") == CLOCK_BARE:
        port = "" if has_object_path(name) else f"[get_ports {_brace(name)}], or "
        return f"a name without a query is not read: write {port}{net} for an internal net"
    if row.get("reason") == CLOCK_NO_PORT:
        return f"no port has the name: write {net} for the internal net"
    if not row.get("copies"):
        return ""
    paths = list(row["copies"])
    count = int(row.get("copy_count", len(paths)))
    more = f", +{count - len(paths)} more" if count > len(paths) else ""
    listed = f"{count} copies ({', '.join(map(_brace, paths))}{more})"
    how = "a longer path names one, a glob in the path all of them"
    if row["source"] == "sdc_clock_copies":
        return f"{listed} that are analysed as one, and is defined on each: {how}"
    return f"it fits {listed} and names none of them: {how}"


def _is_register_object(row: Mapping[str, Any]) -> bool:
    """Whether the ``unmatched_names`` entry *row* is a register's cell that a clock
    is put on or has as its ``-source`` (#411)."""
    return (
        row["source"] in ("sdc_clock", "sdc_clock_source")
        and row.get("query") == "cells"
        and _names_register(split_sdc_path(str(row["name"]))[-1])
    )


def other_object_hint(row: Mapping[str, Any]) -> str:
    """Why a cell or a clock (``query``) in place of a clock's net defines nothing,
    and what to write (#411), for a ``sdc_clock`` or ``sdc_clock_source`` entry."""
    source, name = str(row["source"]), str(row["name"])
    what = "a clock is defined on" if source == "sdc_clock" else "a generated clock names"
    if row["query"] == "clocks":
        return f"; {what} pins and ports, not a clock"
    if in_block := block_hint(row):
        return f"; {what} pins and ports, not a cell{in_block}"
    return register_object_hint(source, name) or f"; {what} pins and ports, not a cell"


def note_source_objects(
    rows: list[dict[str, Any]],
    generated: Iterable[GeneratedMiss],
    readings: Mapping[tuple[str, str, int], FlatReadings],
    names: Callable[[], IndexedNames],
    nets: Callable[[], BlockNets],
) -> None:
    """Add to each ``sdc_generated_clock`` entry of *rows* the first of its
    ``-source`` objects that names no net (*generated*) and that a hint
    says how to name (#413): ``object``, then ``flattened`` (*readings*),
    ``indexed`` and ``in_block`` (*nets*, #476) as for a clock's own object. Shared
    by both builders."""
    objects = {(n, f, line): patterns for n, f, line, _reason, patterns in generated if patterns}
    if not objects:
        return
    known: IndexedNames | None = None
    known_nets: BlockNets | None = None
    for row in rows:
        if row["source"] != "sdc_generated_clock":
            continue
        for pattern in objects.get((row["name"], row["file"], row["line"]), ()):
            hint: dict[str, Any] = {}
            if found := readings.get((pattern, row["file"], row["line"])):
                add_flattened(hint, found)
            known = known or names()
            if form := indexed_form(pattern, known):
                hint["indexed"] = form
            known_nets = known_nets or nets()
            hint.update(_in_block_keys(known_nets.named(pattern)))
            if hint or register_object_hint("sdc_generated_clock", pattern):
                row.update({"object": pattern, **hint})
                break


def add_indexed_names(
    out: IndexedNames, name: str, attrs: Mapping[str, Any], vhdl: bool = False
) -> None:
    """Add to *out* what the INSTANCE *name* with *attrs* brings (#427): its
    name, its dimensions when it is an instance array, and, when a generate
    loop is around it, its :data:`ScopeChain` (each block by its label, or
    its IEEE 1800 §27.6 name when unnamed, #393). Shared
    by both builders."""
    out.instances.add(name)
    if dims := array_dims(attrs.get("array")):
        out.arrays[name] = min(dims, out.arrays.get(name, dims))
    scopes = [str(scope) for scope in attrs.get("generate") or ()]
    if not any(scope.endswith("[]") for scope in scopes):
        return
    implicit = list(attrs.get("implicit_blocks") or ())
    labels = [
        scope.removesuffix("[]") or (str(implicit[at]) if at < len(implicit) else "")
        for at, scope in enumerate(scopes)
    ]
    if not all(labels):
        return  # an unnamed block whose §27.6 name is not recorded (#419)
    names = [*labels, name]
    if vhdl:
        names = [vhdl_name(n) for n in names]
    loops = (*(scope.endswith("[]") for scope in scopes), False)
    out.chains.add((tuple(names), loops, vhdl))


def graph_instance_arrays(g: nx.MultiDiGraph) -> IndexedNames:
    """The instance arrays and generate loops of *g* (:func:`add_indexed_names`,
    #427)."""
    out = IndexedNames()
    for _n, data in g.nodes(data=True):
        if data["kind"] is NodeKind.INSTANCE:
            vhdl = data.get("language") is Language.VHDL
            add_indexed_names(out, str(data.get("name") or ""), data["attrs"], vhdl)
    return out


def _array_hint(row: Mapping[str, Any]) -> str:
    """The build-warning hint of an ``unmatched_names`` entry with
    ``indexed`` (#427), ``""`` without one."""
    form = row.get("indexed")
    if not form:
        return ""
    return (
        "; it names an instance array or generate loop without an index, which names no element: "
        f"write {{{form}}} for every element"
    )


def shape_unmatched(index: CdcIndex) -> dict[str, Any]:
    """The ``unmatched_name_count`` / ``unmatched_names`` keys of the clock
    payload (#254), present only when some name matches no net; the list
    is cut at :data:`MAX_UNMATCHED_NAMES`. Shared by both builders."""
    if not index.unmatched:
        return {}
    return {
        "unmatched_name_count": len(index.unmatched),
        "unmatched_names": index.unmatched[:MAX_UNMATCHED_NAMES],
    }


#: The sources of ``unmatched_names`` that depend on the crossings.
_CROSSING_NOTES = (
    "sdc_port_waiver",
    "sdc_undecided_false_path",
    "sdc_partial_false_path",
    "sdc_pin_feed_through",
    "sdc_pin_direction",
)


def row_launchers(index: CdcIndex) -> Callable[[dict[str, Any]], set[str]]:
    """The processes, by id without instance path, that may launch a crossing of
    *index*, a suspect as a dict: those of its launch clock (#640)."""

    def launchers(row: dict[str, Any]) -> set[str]:
        root, _reader_root, net = row["roots"]
        return {base_id(reg) for reg in bridged_launchers(index, net).get(root, ())}

    return launchers


def join_compiles(
    index: CdcIndex, others: Iterable[CdcIndex], compiles: Sequence[Compile] = ()
) -> None:
    """Add to *index* what the *others*, the analyses of the compiles whose
    `` `ifdef `` branches connect other nets (#639), say beside their crossings: the
    notes about SDC objects that depend on crossings, the processes with no single
    clock (#212) and the crossings the clock-network cap hides (#227). A
    ``set_false_path`` object that matches in one of them has no note, nor has one that
    is undecided only where one of the *compiles*, those of the others, has the signals
    of several branches at once (#640). Shared by both builders."""
    others = list(others)
    for other, taken in zip(others, compiles, strict=False):
        if taken.joined:
            source = "sdc_undecided_false_path"
            other.unmatched = [row for row in other.unmatched if row["source"] != source]
    skipped = {base_id(proc) for proc in index.ambiguous_roots}
    capped = {(base_id(key[0]), base_id(key[2])) for key in index.capped}
    for other in others:
        for proc, roots in other.ambiguous_roots.items():
            if base_id(proc) not in skipped:
                index.ambiguous_roots.setdefault(proc, roots)
        fresh_keys = [k for k in other.capped if (base_id(k[0]), base_id(k[2])) not in capped]
        index.capped = [*index.capped, *fresh_keys]
        capped |= {(base_id(key[0]), base_id(key[2])) for key in fresh_keys}

    def key(row: Mapping[str, Any]) -> tuple[Any, ...]:
        return tuple(row.get(k) for k in ("source", "name", "file", "line", "role"))

    for other in others:
        missed = {key(row) for row in other.unmatched if row["source"] == "set_false_path"}
        index.unmatched = [
            row
            for row in index.unmatched
            if row["source"] != "set_false_path" or key(row) in missed
        ]
    known = set(map(key, index.unmatched))
    said = _named_nothing(index.unmatched)
    fresh: dict[tuple[Any, ...], dict[str, Any]] = {}
    for other in others:
        for row in other.unmatched:
            # What a path names at the top level (#647) is one for all, but the entry
            # is missing where the object matched no net.
            tops = row["source"] == "sdc_other_top" and key(row)[1:4] not in said
            if (tops or row["source"] in _CROSSING_NOTES) and key(row) not in known:
                fresh.setdefault(key(row), row)
    if fresh:
        rows = [*index.unmatched, *fresh.values()]
        index.unmatched = sorted(rows, key=lambda r: UNMATCHED_SOURCES.index(r["source"]))


def _declared_in(row: Mapping[str, Any]) -> str:
    """``"2 modules (board, leaf)"`` from an ``unmatched_names`` entry's
    ``declared_in`` (#269), ``""`` without one."""
    units = list(row.get("declared_in") or [])
    if not units:
        return ""
    count = int(row.get("declared_in_count", len(units)))
    more = f", +{count - len(units)} more" if count > len(units) else ""
    noun = "module" if count == 1 else "modules"
    return f"{count} {noun} ({', '.join(units)}{more})"


def _port_owners(row: Mapping[str, Any]) -> str:
    """``"a port of psub"`` / ``"ports of psub, xsub"`` from a ``sdc_port``
    entry's ``declared_in`` (#271)."""
    units = list(row.get("declared_in") or [])
    count = int(row.get("declared_in_count", len(units)))
    more = f", +{count - len(units)} more" if count > len(units) else ""
    return ("a port of " if count == 1 else "ports of ") + ", ".join(units) + more


def clock_group_miss(row: Mapping[str, Any]) -> str:
    """Why a ``set_clock_groups`` entry of ``unmatched_names`` declares nothing
    (#531)."""
    found = list(row.get("matches") or ())
    if not found:
        return "names no clock"
    more = int(row.get("match_count", len(found))) - len(found)
    named = " ".join(found) + (f" and {more} more" if more > 0 else "")
    return f"is a pattern, which is not read in a group: name the clocks it matches ({named})"


def unmatched_lines(payload: Mapping[str, Any]) -> list[str]:
    """One line per listed ``unmatched_names`` entry of a clock payload
    (#254), and one for those beyond the cap: the build warning text. ``[]``
    when every name matched."""
    rows = payload.get("unmatched_names") or []
    lines: list[str] = []
    # The half false paths that stay timed (#307) and the false paths the
    # graph cannot match (#314), one line per SDC file each.
    halves: dict[str, list[int]] = defaultdict(list)
    undecided: dict[tuple[str, str], list[int]] = defaultdict(list)  # by file and reason
    partial: dict[str, list[int]] = defaultdict(list)  # #692
    for row in rows:
        name = row["name"]
        source = row["source"]
        if source == "sdc_half_false_path":
            halves[str(row.get("file"))].append(int(row.get("line", 0)))
            continue
        if source == "sdc_undecided_false_path":
            why = str(row.get("reason") or "")
            undecided[(str(row.get("file")), why)].append(int(row.get("line", 0)))
            continue
        if source == "sdc_partial_false_path":
            partial[str(row.get("file"))].append(int(row.get("line", 0)))
            continue
        low = low_object_hint(row)
        units = "" if low else _declared_in(row)
        # A bare name declared only outside the top-level units (#269) is
        # said as such: the name is right, its scope is not.
        miss = (
            f"is declared in {units}, none of them top-level"
            if units and source != "sdc_port"
            else "matches no net"
        )
        if row.get("not_apart"):  # #657
            miss = "is one net with those of other instances, which are not analysed apart"
        if row.get("bits_unknown"):  # #693
            miss = "names no bits that are known to be of the net"
        hint = "; name one by its instance path" if units and source != "sdc_port" else ""
        if source != "sdc_generated_clock":  # its name is the clock's
            hint = hint or register_object_hint(source, name)  # #403
            hint = hint or _array_hint(row)  # #427
            hint += block_hint(row)  # #476
            if source in ("sdc_clock", "sdc_clock_source") and row.get("query"):
                hint = other_object_hint(row)  # #411
            if low:
                hint = f"; {low}"  # #521, #582
        if source == "static":
            lines.append(f"[cdc] static pattern {name!r} {miss}; it ties nothing{hint}")
        elif source == "quasi_static":  # #827
            lines.append(f"[cdc] quasi_static pattern {name!r} {miss}; it marks nothing{hint}")
        elif source == "same_clock":
            group = ", ".join(row.get("group", []))
            lines.append(f"[cdc] same_clock member {name!r} {miss} (group: {group}){hint}")
        elif source == "clock_cells":  # #819
            pins = f"{row.get('clock_in')} and {row.get('clock_out')}"
            found = int(row.get("instances", 0))
            seen = (
                "matches no instance"
                if not found
                else f"matches {found} instance(s), none with {pins} each "
                "connected by name to one net"
            )
            lines.append(f"[cdc] clock_cells cell {name!r} {seen}; it passes no clock")
        elif source == "rdc_implies":  # #823
            pair = " implies ".join(row.get("pair", []))
            lines.append(
                f"[rdc] implies pattern {name!r} {miss} (pair: {pair}); it implies nothing{hint}"
            )
        elif source == "set_case_analysis":
            where = f"{row.get('file')}:{row.get('line')}"
            lines.append(
                f"SDC set_case_analysis target {name!r} ({where}) {miss}; it ties nothing{hint}"
            )
        elif source == "sdc_same_clock":
            group = ", ".join(row.get("group", []))
            lines.append(f"SDC generated-clock object {name!r} {miss} (group: {group}){hint}")
        elif source == "sdc_clock":
            where = f"{row.get('file')}:{row.get('line')}"
            if why := clock_object_hint(row):  # #532
                hint = f"; {why}"
            lines.append(f"SDC clock {row.get('clock')!r} object {name!r} ({where}) {miss}{hint}")
        elif source == "sdc_clock_source":
            where = f"{row.get('file')}:{row.get('line')}"
            lines.append(
                f"SDC generated clock {row.get('clock')!r} -source object {name!r} "
                f"({where}) {miss}{hint}"
            )
        elif source == "sdc_clock_copies":
            where = f"{row.get('file')}:{row.get('line')}"
            lines.append(
                f"SDC clock {row.get('clock')!r} object {name!r} ({where}) fits "
                + clock_object_hint(row)
            )
        elif source == "sdc_guard":
            where = f"{row.get('file')}:{row.get('line')}"
            query = str(row.get("query"))
            needed = (
                "top-level port"
                if query == "ports"
                else f"{_GUARD_OBJECT_WORDS.get(query, query)} from a top-level unit"
            )
            head = f"SDC guard get_{query} -quiet {name!r} ({where})"
            if row.get("negate"):
                # An absence test or ``else`` branch whose object exists (#295).
                lines.append(
                    f"{head} matches a {needed}; the SDC commands that need it absent are not read"
                )
            else:
                lines.append(
                    f"{head} matches no {needed}; the SDC commands under it are not read{hint}"
                )
        elif source == "sdc_port_waiver":
            where = f"{row.get('file')}:{row.get('line')}"
            count = int(row.get("waived_count", 0))
            signals = list(row.get("waived") or [])
            extra = int(row.get("waived_signal_count", len(signals))) - len(signals)
            listed = ", ".join(signals) + (f", +{extra} more" if extra > 0 else "")
            crossings = "1 crossing" if count == 1 else f"{count} crossings"
            lines.append(
                f"SDC {row.get('command')} object {name!r} ({where}): get_ports matches a "
                f"top-level port and also {_port_owners(row)}; only the sub-module match "
                f"waives {crossings} ({listed}), not the top-level port "
                f"(if intended, name it with get_pins <instance>/{name})"
            )
        elif source == "sdc_generated_clock":
            where = f"{row.get('file')}:{row.get('line')}"
            why = GENERATED_REASONS.get(str(row.get("reason")), "its master is not known")
            text = (
                f"SDC generated clock {name!r} ({where}): {why}; "
                "get_clocks -include_generated_clocks does not add it"
            )
            if row.get("object"):  # a -source object with a hint (#413)
                obj = str(row["object"])
                why = register_object_hint(source, obj) or _array_hint(row)
                why += block_hint(row)
                text += f"; -source object {obj!r} matches no net{why}"
            lines.append(text)
        elif source == "sdc_other_top":
            lines.append(
                f"SDC {other_top_owner(row)} object {name!r} "
                f"({row.get('file')}:{row.get('line')}) {other_top_hint(row)}"
            )
        elif source == "sdc_port_direction":
            where = f"{row.get('file')}:{row.get('line')}"
            role = str(row.get("role"))
            if row.get("applied"):
                top_units = list(row.get("declared_in") or [])
                top_count = int(row.get("declared_in_count", len(top_units)))
                top_more = (
                    f", +{top_count - len(top_units)} more" if top_count > len(top_units) else ""
                )
                top_listed = ", ".join(top_units) + top_more
                noun = "configured top" if top_count == 1 else "configured tops"
                rel = (
                    "which is also a sub-module" if top_count == 1 else "which are also sub-modules"
                )
                lines.append(
                    f"SDC set_false_path -{role} object {name!r} ({where}) matches an input "
                    f"port of {noun} {top_listed}, {rel}; it is read as its net, waiving crossings "
                    "on it"
                )
            else:
                lines.append(
                    f"SDC set_false_path -{role} object {name!r} ({where}) "
                    f"{PORT_DIRECTION_MISS[role]}"
                )
        elif source == "sdc_pin_feed_through":
            where = f"{row.get('file')}:{row.get('line')}"
            role = str(row.get("role"))
            end, verb = ("endpoint", "ends") if role == "to" else ("startpoint", "starts")
            if row.get("reason") == FED_RESET:
                why = "does not cover a path that passes this pin and ends in the reset of a flop"
            elif row.get("reason") == FED_INOUT:
                why = (
                    "matches an inout pin of a hierarchical instance, which covers no path that "
                    "passes it and goes on through logic"
                )
            else:
                why = f"is no {end} of a path that passes this pin and {verb} outside the instance"
            lines.append(
                f"SDC set_false_path -{role} object {name!r} ({where}) {why}: the crossings on "
                f"{listed_nets(row)} stay listed; use -through to name such a path"
            )
        elif source == "sdc_pin_direction":
            where = f"{row.get('file')}:{row.get('line')}"
            role = str(row.get("role"))
            direction = str(row.get("direction"))
            end = "endpoint" if role == "to" else "startpoint"
            way = "into" if role == "to" else "out of"
            instead = pin_hint(row)
            hint = "; to waive a flop's crossings, name the flop"
            if row.get("clocks"):  # a clock pin (#430)
                hint = f", not those {way} the flops it clocks; name {instead}"
            elif row.get("flops"):
                hint = f", not those {way} the flops behind it; name those flops ({instead})"
            elif instead:
                hint = f", not those {way} the flop behind it; name that flop ({instead})"
            lines.append(
                f"SDC set_false_path -{role} object {name!r} ({where}) matches an {direction} "
                f"pin of a hierarchical instance{noted_pins(row)}, which is no path {end}: "
                f"{'the pin' if row.get('pins') else 'it'} is read as a "
                f"point on the path, waiving only the crossings on its net that pass it{hint}"
            )
        elif source == "set_clock_groups":
            lines.append(
                f"SDC set_clock_groups object {name!r} ({row.get('file')}:{row.get('line')}) "
                f"{clock_group_miss(row)}; it declares nothing"
            )
        elif source == "set_false_path":
            where = f"{row.get('file')}:{row.get('line')}"
            if row.get("query") == "clocks":
                miss = "names no clock"  # a get_clocks object (#298)
            elif row.get("query") == "cells" and row.get("role") == "through":
                miss = "names an instance no crossing passes through"  # #340
            elif row.get("query") == "cells":
                miss = "names an instance with no flop"  # #329
            lines.append(
                f"SDC set_false_path object {name!r} ({where}) {miss}; it waives nothing{hint}"
            )
        else:
            where = f"{row.get('file')}:{row.get('line')}"
            # A false path's or case analysis's get_ports object (#281), else
            # a clock's (#271).
            command = row.get("command")
            owner = f"SDC {command}" if command else f"SDC clock {row.get('clock')!r}"
            head = (
                f"{owner} object {name!r} ({where}): get_ports matches "
                f"no top-level port, only {_port_owners(row)}"
            )
            if row.get("ambiguous"):
                lines.append(
                    f"{head} in several instances; it names none of them "
                    f"(name one with get_pins <instance>/{name})"
                )
            else:
                what = {"set_false_path": "false path", "set_case_analysis": "case analysis"}
                lines.append(f"{head}; the {what.get(str(command), 'clock')} is applied to it")
    for file, numbers in halves.items():
        lines.append(
            f"{file}: {len(numbers)} set_false_path command(s) with only one of -setup/-hold "
            "or -rise/-fall, or with an object named only by -rise_* or only by -fall_* "
            f"options (line {', '.join(map(str, sorted(numbers)))}); the other check, "
            "transition or edge is still timed, so they waive no crossing (false paths on "
            "the same objects that together cover both do)"
        )
    for (file, why), numbers in undecided.items():
        if why in UNDECIDED_REASONS:  # #590
            lines.append(
                f"{file}: {len(numbers)} set_false_path command(s) the graph cannot match to a "
                f"crossing (line {', '.join(map(str, sorted(numbers)))}): "
                f"{UNDECIDED_REASONS[why]}, so the crossings they may waive stay listed"
            )
            continue
        lines.append(
            f"{file}: {len(numbers)} set_false_path command(s) the graph cannot match to a "
            f"crossing (line {', '.join(map(str, sorted(numbers)))}): a -from or -to net is one "
            "of several nets its register process drives, a -through net or instance is on "
            "only some of the combinational paths into the crossing net, or an instance object "
            "stands for flops it cannot tell from those of other instances, so the crossings "
            "they may waive stay listed"
        )
    for file, numbers in partial.items():
        lines.append(
            f"{file}: {len(numbers)} set_false_path command(s) that name only some of the bits a "
            f"crossing may take (line {', '.join(map(str, sorted(numbers)))}), so it stays listed"
        )
    more = int(payload.get("unmatched_name_count", len(rows))) - len(rows)
    if more > 0:
        lines.append(
            f"{more} more name(s) match no net "
            "(`hdl-kgraph query clock-domains --json`: unmatched_names)"
        )
    return lines


def black_box_case_refs(
    objects: Iterable[tuple[str, str, BlackBoxNet]], attrs_of: Callable[[str], Mapping[str, Any]]
) -> list[CaseRef]:
    """The :data:`CaseRef` of each ``set_case_analysis`` object on a black-box
    pin (#282), from :func:`black_box_constraint_objects` *objects*; the
    path of the pattern less its cell is checked by :func:`case_analysis_ties`
    (:data:`BLACK_BOX_QUERY`). One that names only some copies of its net
    (:attr:`BlackBoxNet.part`) ties nothing. Shared by both builders."""
    refs: list[CaseRef] = []
    for tc_id, pattern, box in objects:
        attrs = attrs_of(tc_id)
        if attrs.get("set_type") == "case_analysis" and not box.part:
            value = case_value(attrs.get("value", ""))
            refs.append((tc_id, box.query, pattern, box.net, value, box.via))
    return refs


def graph_case_analysis_refs(
    g: nx.MultiDiGraph, black_box: BlackBoxNets | None = None
) -> list[CaseRef]:
    """The :data:`CaseRef` of every net-tying ``set_case_analysis`` in *g*
    (#222), a black-box cell's pin naming the net bound to it (#282)."""
    refs: list[CaseRef] = []
    for tc_id, data in g.nodes(data=True):
        if data["kind"] is not NodeKind.TIMING_CONSTRAINT or not ties_net(data["attrs"]):
            continue
        for _, target, attrs in _sdc_edges(g, tc_id):
            if g.nodes[target]["kind"] in (NodeKind.PORT, NodeKind.SIGNAL):
                refs.append(
                    (
                        tc_id,
                        str(attrs.get("query", "")),
                        str(attrs.get("pattern", "")),
                        target,
                        case_value(data["attrs"].get("value", "")),
                        register_via(attrs),  # #387
                        bool(attrs.get("hierarchical")),  # #582
                    )
                )
    return refs + black_box_case_refs(
        graph_black_box_constraint_objects(g, black_box), lambda n: g.nodes[n]["attrs"]
    )


def build_domains(
    view: AliasView,
    clocked: Iterable[tuple[str, str, float]],
    name_of: Callable[[str], str],
    is_process: Callable[[str], bool],
    driven_of: Callable[[str], Iterable[str]],
) -> list[ClockDomain]:
    """The domain records from every CLOCKED_BY ``(src, clock, conf)``.

    Shared by :func:`clock_domains` and the SQL twin, which supply the lookups.
    Ids are reported as real nodes (:func:`base_id`): a per-instance copy of a
    process counts once per domain it lands in, not once per copy.
    """
    names: dict[str, set[str]] = {}
    contextual: set[str] = set()
    procs: dict[str, list[str]] = {}
    min_conf: dict[str, float] = {}
    for src, clock, conf in view.expand_edges(clocked, cap=True):
        root = view.find(clock)
        # A gated clock (#216) is listed as such, not as an alias of its source.
        nameset = names.setdefault(root, set())
        if view.gated_of(clock) is None:
            nameset.add(net_name(clock, name_of))
            if ctx_path(clock) is not None:
                contextual.add(root)
        if ctx_path(root) is not None:
            contextual.add(root)
        members = procs.setdefault(root, [])
        if src not in members:
            members.append(src)
        min_conf[root] = min(min_conf.get(root, 1.0), conf, view.copy_conf.get(root, 1.0))
    gated: dict[str, list[GatedClock]] = defaultdict(list)
    for key, gate in sorted(view.gated.items()):
        gated[view.find(key)].append(gate)
    domains: list[ClockDomain] = []
    # Root order, not insertion order, so equal headers sort identically on
    # both paths (the sort below is stable).
    for root, nameset in sorted(names.items()):
        driven: set[str] = set()
        for proc in procs[root]:
            real = base_id(proc)
            if not is_process(real):
                continue
            for sig in driven_of(real):
                driven.add(view.find(view.localize(proc, sig)))
        sites = view.collapses.get(root, [])
        aliases = sorted(nameset)
        if root in contextual or not aliases:
            # Per-instance copies contribute their formal names (``wr_clk_i``),
            # which are aliases only in one instance; lead with the name of the
            # net they resolved to, so the header names the clock (#180). So
            # does a source that clocks nothing but its gated clocks (#216).
            head = net_name(root, name_of)
            aliases = [head, *(n for n in aliases if n != head)]
        domains.append(
            ClockDomain(
                clock_id=base_id(root),
                clock_names=aliases,
                process_ids=sorted({base_id(p) for p in procs[root]}),
                signal_ids=sorted({base_id(sig) for sig in driven}),
                min_confidence=min_conf[root],
                collapsed=bool(sites),
                collapse_sites=sites,
                root_id=root,
                gated=gated.get(root, []),
            )
        )
    return sorted(domains, key=lambda d: d.clock_names[0])


def clock_domains(g: nx.MultiDiGraph, view: AliasView | None = None) -> list[ClockDomain]:
    """Every clock domain: nets named by CLOCKED_BY edges, alias-merged.

    A module instantiated on several clocks is analysed per instance (#180);
    a domain whose alias component still rests on a shared formal port is
    flagged ``collapsed`` (#176): it merges nets that are distinct in silicon,
    so its counts are wrong and crossings through it are invisible.
    """
    view = view or clock_view(g)
    return build_domains(
        view,
        [(u, v, d["confidence"]) for u, v, d in _edges(g, EdgeKind.CLOCKED_BY)],
        lambda n: g.nodes[n]["name"],
        lambda n: g.nodes[n]["kind"] is NodeKind.PROCESS,
        lambda n: [v for _, v, d in g.out_edges(n, data=True) if d["kind"] is EdgeKind.DRIVES],
    )


def reset_view(g: nx.MultiDiGraph, taken: Compile | None = None) -> AliasView:
    """:func:`alias_view` with the RESETS targets as roots (#201).

    The same machinery as :func:`clock_view`: collapse detection (#176), the
    per-top coexistence check, the per-instance expansion (#180), and the
    whole-net assigns that lie on a *reset* path (#198), with the same
    ``if``/``case`` generate and `` `ifdef `` exclusions. Clock and reset
    aliasing are separate views: a copy on a reset path never merges clocks.
    *taken* is as for :func:`clock_view`.
    """
    taken = taken or graph_compiles(g).default
    return alias_view(
        taken.bindings(alias_bindings(g)),
        [(u, v) for u, v, _d in _edges(g, EdgeKind.RESETS)],
        lambda: GraphHierarchy(g),
        assign_copies(g),
    )


#: ``(process, reset net, confidence, is_async)`` — one RESETS edge.
ResetEdge = tuple[str, str, float, bool]


def build_reset_groups(
    view: AliasView, resets: Iterable[ResetEdge], name_of: Callable[[str], str]
) -> list[ResetGroup]:
    """The reset groups from every RESETS edge, through :func:`reset_view`.

    Shared by :func:`reset_tree` and the SQL twin. Mirrors
    :func:`build_domains`: an edge of a module analysed per instance is copied
    per instance path, so a module instantiated on two resets puts each copy
    of its processes in the group of the reset *that instance* binds. Ids are
    reported as real nodes (:func:`base_id`); a copy's confidence is capped by
    the CONNECTS bindings of its path and by the reset-path copies merged into
    its group. A group still resting on a shared formal is ``collapsed``.
    """
    names: dict[str, set[str]] = {}
    contextual: set[str] = set()
    procs: dict[str, set[str]] = {}
    is_async: dict[str, bool] = {}
    min_conf: dict[str, float] = {}
    for src, reset, conf, flag in resets:
        for proc, net, c in view.expand_edges([(src, reset, conf)], cap=True):
            root = view.find(net)
            names.setdefault(root, set()).add(name_of(base_id(net)))
            if ctx_path(net) is not None or ctx_path(root) is not None:
                contextual.add(root)
            procs.setdefault(root, set()).add(base_id(proc))
            is_async[root] = is_async.get(root, False) or flag
            min_conf[root] = min(min_conf.get(root, 1.0), c, view.copy_conf.get(root, 1.0))
    groups: list[ResetGroup] = []
    for root, nameset in sorted(names.items()):
        aliases = sorted(nameset)
        if root in contextual:
            # As for clocks (#180): a copy contributes its formal name, an
            # alias in one instance only; lead with the net it resolved to.
            head = name_of(base_id(root))
            aliases = [head, *(n for n in aliases if n != head)]
        groups.append(
            ResetGroup(
                reset_id=base_id(root),
                reset_names=aliases,
                is_async=is_async[root],
                process_ids=sorted(procs[root]),
                min_confidence=min_conf[root],
                collapsed=bool(view.collapses.get(root)),
                root_id=root,
            )
        )
    return sorted(groups, key=lambda r: (r.reset_names[0], r.root_id))


def reset_tree(g: nx.MultiDiGraph, view: AliasView | None = None) -> list[ResetGroup]:
    """RESETS edges grouped by canonical reset net.

    Reset nets alias through the same shared formal ports as clocks, so a
    module instantiated on two different resets would over-merge its groups
    exactly as #176 describes. Since #201 resets run through the clocks'
    resolution (:func:`reset_view`): such a module is analysed per instance,
    and a whole-net ``assign rst_o = rst_i;`` on a reset path joins the two
    nets. A group the expansion could not separate stays ``collapsed``.
    """
    view = view or reset_view(g)
    return build_reset_groups(
        view,
        [
            (u, v, d["confidence"], bool(d["attrs"].get("is_async")))
            for u, v, d in _edges(g, EdgeKind.RESETS)
        ],
        lambda n: g.nodes[n]["name"],
    )


#: ``(signal, driver, driver_root, reader, reader_root, confidence)``.
Crossing = tuple[str, str, str, str, str, float]
#: A crossing's identity in :attr:`CdcIndex.capped` / :attr:`CdcIndex.static`:
#: ``(signal, driver root, reader, reader root)``.
_Key = tuple[str, str, str, str]


@dataclass
class CdcIndex:
    """The per-process facts :func:`cdc_crossings` derives, kept for
    :func:`classify_crossings` (#190). Ids may be per-instance copies."""

    #: process -> (domain root, CLOCKED_BY confidence); ambiguous ones absent.
    proc_domain: dict[str, tuple[str, float]]
    #: process -> [(net root, confidence, net id as read)].
    reads: dict[str, list[tuple[str, float, str]]]
    #: process -> [(net root, confidence, net id as driven)].
    drives: dict[str, list[tuple[str, float, str]]]
    #: net root -> processes reading it, sorted.
    readers: dict[str, list[str]]
    #: net root -> processes driving it, sorted.
    drivers: dict[str, list[str]]
    #: net root -> the processes left out of :attr:`readers`, which only look at it by
    #: a hierarchical name in a testbench (#571), each with the name of its unit.
    lookers: dict[str, dict[str, str]] = field(default_factory=dict)
    #: clocked processes skipped as multi-domain.
    ambiguous: set[str] = field(default_factory=set)
    #: ambiguous process -> the domain roots it is clocked by, sorted (#212).
    ambiguous_roots: dict[str, list[str]] = field(default_factory=dict)
    #: select-link pseudo-process -> (src root, dst root): a plain copy (#224).
    links: dict[str, tuple[str, str]] = field(default_factory=dict)
    #: The process of an expression on a port (#520) -> its transfer facts,
    #: ``None`` when none are recorded.
    expressions: dict[str, ProcFacts | None] = field(default_factory=dict)
    #: Crossings the clock-network cap hides (#227): ``(signal, driver root,
    #: reader, reader root)`` reported with the cap lifted and not with it,
    #: sorted. See :func:`_bridge_combinational`.
    capped: list[tuple[str, str, str, str]] = field(default_factory=list)
    #: The nets an SDC ``set_case_analysis`` ties (#222), real ids, sorted
    #: (:func:`case_analysis_targets`), without those the analysis does not tell
    #: apart from other instances' (#657), whose tie does not hold.
    static_nets: list[str] = field(default_factory=list)
    #: Crossings those ties hide (#222), whole :data:`Crossing` tuples,
    #: sorted: found with the tied nets handing their domains on, and not
    #: without (compared by the :attr:`capped` key). The builders pass them
    #: through ``synchronizers.refine_crossings`` (#224) like the listed
    #: ones (:func:`refine_static`), so only crossings the assignment facts
    #: do not refute are counted.
    static: list[Crossing] = field(default_factory=list)
    #: The value each of :attr:`static_nets` is tied to (``"0"`` / ``"1"``,
    #: ``""`` unknown), real ids (#236); a :class:`~hdl_kgraph.graph.ties.Ties`
    #: for those of a design (#657).
    static_values: Mapping[str, str] = field(default_factory=dict)
    #: The nets that have a value because plain copies and inversions hand on that of
    #: a tied net (#428, :func:`~hdl_kgraph.graph.tie_copies.carry_ties`), as
    #: :attr:`static_nets`.
    static_derived: list[str] = field(default_factory=list)
    #: process -> the net roots it no longer reads under the ties: those only
    #: a tied select's unpicked operands read (:func:`tied_drops`, #236).
    static_drops: dict[str, set[str]] = field(default_factory=dict)
    #: The net roots that hand no domain on (tied nets), those that hand none on
    #: into each other (resets, #641) and those a domain reaches through one
    #: combinational process at most (resets and the clock network), as
    #: :func:`_bridge_combinational` read them (#517, :func:`bridged_launchers`).
    held_nets: set[str] = field(default_factory=set)
    reset_nets: set[str] = field(default_factory=set)
    one_step_nets: set[str] = field(default_factory=set)
    #: The nets of which only bits are clocks (:meth:`AliasView.clock_parts`, #688).
    clock_parts: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    #: The nets each ``[cdc] same_clock`` group resolves to (#248), with their
    #: pattern's instance path, one sorted list per canonical group
    #: (:func:`same_clock_nets`), so the RDC view can match its own roots.
    same_clock_nets: list[list[SameClockNet]] = field(default_factory=list)
    #: The nets of each ``[rdc] implies`` pair (#823, :func:`resolve_implies`),
    #: for the RDC view to match in its own roots (:func:`implied_roots`).
    implies_nets: list[ImpliesNets] = field(default_factory=list)
    #: The domain roots each group matched in this view (#248), sorted.
    same_clock_roots: list[list[str]] = field(default_factory=list)
    #: The crossings the groups hide (#248): whole :data:`Crossing` tuples of
    #: crossings between two domains of one group, that would otherwise be
    #: listed (not SDC-declared safe), refined and classified like them.
    same_clock: list[Crossing] = field(default_factory=list)
    #: The groups SDC generated clocks declare one clock with their source
    #: (#250, :func:`sdc_same_clock_groups`), not already a configured group:
    #: they follow the configured groups in :attr:`same_clock_nets` and
    #: :attr:`same_clock_roots`.
    sdc_same_clock: list[list[str]] = field(default_factory=list)
    #: The ``[cdc] static`` patterns, ``[cdc] same_clock`` members and SDC
    #: ``set_case_analysis`` / generated-clock objects that match no net
    #: (#254), as :func:`unmatched_names` shapes them.
    unmatched: list[dict[str, Any]] = field(default_factory=list)
    #: The SDC facts whose guard fails (#283, :func:`sdc_inactive`): the RDC
    #: report does not read them either.
    sdc_inactive: SdcInactive = NO_INACTIVE
    #: Each ``set_false_path``'s objects, file and line (#314,
    #: :func:`false_path_notes`), for :func:`note_undecided`.
    false_path_notes: dict[str, tuple[str, str, int]] = field(default_factory=dict)
    #: The false paths noted as undecided so far (:func:`note_undecided`).
    sdc_undecided: set[str] = field(default_factory=set)
    #: Why, as :attr:`UnsettledPaths.reasons` has it (#590).
    sdc_undecided_why: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    #: Those noted as ``sdc_partial_false_path`` (#692).
    sdc_partial: set[str] = field(default_factory=set)
    #: The pins of hierarchical instances noted as only passed so far
    #: (:func:`note_fed_through`, #518), and the names of the nets listed.
    sdc_fed: dict[FedPin, set[str]] = field(default_factory=lambda: defaultdict(set))
    #: The ``-through`` instance objects no CDC crossing passes through
    #: (#340, :func:`idle_through_misses`), ``(constraint id, pattern) ->
    #: (pattern, file, line)``: their ``set_false_path`` entries are dropped
    #: again for those an RDC crossing passes (:func:`note_through_passed`).
    sdc_idle_through: dict[tuple[str, str], tuple[str, str, int]] = field(default_factory=dict)
    #: The source nets of the generated clocks (#311,
    #: :func:`generated_source_nets`), resolved with the configured tops
    #: when some ``-include_generated_clocks`` object is read, so the RDC
    #: view can match its own roots.
    generated_sources: GeneratedSources = field(default_factory=dict)
    #: The top-level ``get_ports`` matches of the false paths (#347,
    #: :class:`TopPorts`): the RDC view drops a lone misdirected one too.
    sdc_top_ports: Container[tuple[str, str, str]] = ()
    #: The view the crossings were judged in (#656): the caller's, with the
    #: modules in :attr:`cells` analysed per instance too
    #: (:func:`hdl_kgraph.graph.shared_cells.settle`).
    view: AliasView | None = None
    cells: frozenset[str] = frozenset()
    #: The modules that were split for them: :attr:`cells` less those above.
    apart: frozenset[str] = frozenset()
    #: What the classifiers of the crossings read of each process, plain and
    #: with inverters as copies, once for all of them.
    shapes: tuple[dict[str, Any], dict[str, Any]] = field(default_factory=lambda: ({}, {}))
    #: The variables of the generate loops around a process that select other bits in
    #: each iteration (``BitReach.fixed_genvars``, #773). For every classifier of the
    #: index, as they share :attr:`shapes`.
    fixed_genvars: Callable[[str], frozenset[str]] = lambda _proc: frozenset()
    #: Fills :attr:`capped` and :attr:`static`, when put off (#656).
    count_hidden: Callable[[], None] = lambda: None


def tied_drops(
    reads: Mapping[str, list[tuple[str, float, str]]],
    readers: Mapping[str, Iterable[str]],
    values: Mapping[str, str],
    facts: Any,
    expressions: Mapping[str, ProcFacts | None] = MappingProxyType({}),
    pins: Mapping[str, str] = MappingProxyType({}),
    clocked: Container[str] = (),
    constant: Mapping[str, Container[str]] = MappingProxyType({}),
    true: Mapping[str, str] = MappingProxyType({}),
) -> dict[str, set[str]]:
    """Process -> the net roots it no longer reads under the ties (#236).

    A process's ``select_drops`` facts (``(select, value, names)``) name what
    it reads only in the operands, branches or case items that a select tied
    to *value* does not pick. Only the readers of a tied root (*values*:
    alias root -> tied value) and of the nets behind a tied pin (*pins*: net as
    read -> value, #657; :class:`~hdl_kgraph.graph.ties.TiedNets`) are looked at; a select
    counts as tied when every root its name resolves to in the process is
    tied to that value. A root is dropped when every name it is read by is.
    *reads* are :attr:`CdcIndex.reads`, *facts* a
    :class:`~hdl_kgraph.graph.synchronizers.Facts`, *expressions* are
    :attr:`CdcIndex.expressions`. A process that is not *clocked* reads nothing
    behind a tied pin: a constant launches nothing. Nor does it read a net of which it
    has tied bits only (*constant*, #693). The conditions *true* (net as read ->
    ``"1"``) have a bit that is tied to 1
    (:func:`~hdl_kgraph.graph.tie_bits.constant_reads`). Shared by the CDC bridge
    and the RDC walk, and by both builders.
    """

    def facts_of(proc: str) -> ProcFacts | None:
        return expressions[proc] if proc in expressions else facts.proc(base_id(proc))

    def value_of(read: tuple[str, str]) -> str | None:
        root, sig = read
        return values.get(root) or pins.get(sig) or true.get(sig)

    def is_bit(sig: str) -> bool:
        net = facts.net(base_id(sig))
        return net is not None and not net.wide

    out: dict[str, set[str]] = {}
    behind: set[str] = set()  # the readers behind a tied pin
    if pins:
        for proc, read in reads.items():
            held = {root for root, _conf, sig in read if sig in pins}
            if held:
                behind.add(proc)
            if held and proc not in clocked:
                out[proc] = held - {root for root, _conf, sig in read if sig not in pins}
    for proc, roots in constant.items():
        if proc not in clocked:
            out[proc] = out.get(proc, set()) | {
                root for root, _c, _s in reads[proc] if root in roots
            }
    if facts is None or not any((*values.values(), *pins.values(), *true.values())):
        return {proc: gone for proc, gone in out.items() if gone}
    tied = {p for root, value in values.items() if value for p in readers.get(root, ())}
    if true:
        behind |= {p for p, read in reads.items() if any(sig in true for _r, _c, sig in read)}
    procs = sorted(tied | behind)
    prefetch = getattr(facts, "prefetch", None)  # the SQL facts batch their reads
    if prefetch is not None and procs:
        prefetch({base_id(p) for p in procs})
    procs = [p for p in procs if (pf := facts_of(p)) is not None and pf.select_drops]
    if prefetch is not None and procs:
        prefetch({base_id(s) for p in procs for _r, _c, s in reads.get(p, ())})
    for proc in procs:
        pf = facts_of(proc)
        assert pf is not None
        by_name: dict[str, set[str]] = defaultdict(set)
        selects: dict[str, set[tuple[str, str]]] = defaultdict(set)
        anonymous: set[str] = set()
        for read_root, _conf, sig in reads.get(proc, ()):
            net = facts.net(base_id(sig))
            if net is None:
                anonymous.add(read_root)
            else:
                by_name[net.name].add(read_root)
                selects[net.name].add((read_root, sig))
        gone: set[str] = set()
        some = {sel for sel, value, _names in pf.select_drops if value == SOME_BIT}
        for sel, value, names in pf.select_drops:
            sel_reads = selects.get(sel)
            if not sel_reads:
                continue
            if sel in some and not all(is_bit(sig) for _root, sig in sel_reads):
                value = {"1": "?", SOME_BIT: "1"}.get(value, value)  # of several bits (#693)
            if all(value_of(read) == value for read in sel_reads):
                gone.update(names)
        dropped = {r for name in gone for r in by_name.get(name, ())}
        dropped -= anonymous.union(*(by_name[n] for n in by_name if n not in gone))
        if dropped:
            out[proc] = out.get(proc, set()) | dropped
    return {proc: gone for proc, gone in out.items() if gone}


def cdc_crossings(
    view: AliasView,
    clocked: Iterable[tuple[str, str, float]],
    reads: Iterable[tuple[str, str, float]],
    drives: Iterable[tuple[str, str, float]],
    resets: Iterable[tuple[str, str, float]] = (),
) -> list[Crossing]:
    """The crossing core shared by :func:`cdc_suspects` and its SQL twin.

    Inputs are ``(process, net, confidence)`` edges whose src is a PROCESS,
    in real ids; the per-instance copies (#180) are introduced here. Output
    ids may be copies — callers map them back with :func:`base_id`.
    """
    return cdc_analysis(view, clocked, reads, drives, resets)[0]


def cdc_analysis(
    view: AliasView,
    clocked: Iterable[tuple[str, str, float]],
    reads: Iterable[tuple[str, str, float]],
    drives: Iterable[tuple[str, str, float]],
    resets: Iterable[tuple[str, str, float]] = (),
    static_nets: Iterable[str] | Mapping[str, str] = (),
    facts: Any = None,
    defer: bool = False,
    tops: Iterable[str] = (),
) -> tuple[list[Crossing], CdcIndex]:
    """:func:`cdc_crossings` plus the :class:`CdcIndex` it was computed from.

    *static_nets* are the nets an SDC ``set_case_analysis`` ties
    (:func:`case_analysis_targets`, #222), real ids. A tied net is
    quasi-static: it hands no domain on through combinational logic
    (:func:`_bridge_combinational`), so nothing it feeds is a
    crossing because of it. A clocked process reading the tied net itself is
    still a crossing, reported as before. The crossings the ties hide are kept
    in :attr:`CdcIndex.static`, found by rerunning the bridge without them
    (only when a tied net has a combinational reader, the only case they can
    act on).

    *static_nets* may map each net to the value it is tied to
    (:func:`case_analysis_ties`, #236). With *facts* (a
    :class:`~hdl_kgraph.graph.synchronizers.Facts`), a process whose tied
    select picks one operand of a ``?:``, an ``if``/``case`` or an AND/OR no
    longer reads what only the other operands read (:func:`tied_drops`):
    nothing it drives takes a domain from them, and a clocked process reading
    them only there no longer captures them. The clock network and the
    untied rerun read every net, so the crossings that hides are counted in
    :attr:`CdcIndex.static` too.

    *resets* are the RESETS edges whose src is a process (#213), without those
    of a part of a net only (``part``, #622), whose other parts may be data: a reset net,
    like a net of the clock network (:func:`clock_network`), takes a domain
    through one combinational process at most, as before, and hands none on to
    another reset net (:func:`_bridge_combinational`). A net that is still
    merged with data of another instance (:attr:`AliasView.reset_data`, #651)
    is no reset net. The gates of *view* (:attr:`AliasView.gates`)
    tell the clock network's clock terms from gate enables and selects (#227).
    The crossings that cap still hides — found when the bridge is rerun with
    the clock-network cap lifted, resets still capped — are kept in
    :attr:`CdcIndex.capped`; the rerun only happens when some clock-network
    net has a combinational driver, which is the only case the cap can act on.
    With *defer* the reruns wait for :attr:`CdcIndex.count_hidden`, for a caller
    that may drop the analysis (:func:`~hdl_kgraph.graph.shared_cells.settle`).
    *tops* are the configured top units, which are no testbenches
    (:func:`outside_readers`, #571).
    """
    from hdl_kgraph.graph import ties
    from hdl_kgraph.graph.tie_bits import constant_reads
    from hdl_kgraph.graph.tie_copies import carry_ties

    find = view.find
    # Process -> its unique domain (root, confidence); ambiguous ones skipped.
    proc_domain: dict[str, tuple[str, float]] = {}
    proc_roots: dict[str, set[str]] = defaultdict(set)
    clock_nets: set[str] = set()
    for proc, clock, conf in view.expand_edges(clocked, cap=True):
        root = find(clock)
        if not view.is_look(clock):
            clock_nets.add(root)
        proc_roots[proc].add(root)
        held = proc_domain.get(proc)
        if held is None:
            proc_domain[proc] = (root, conf)
        elif held[0] != root:
            proc_domain[proc] = ("", 0.0)  # multi-clock process: ambiguous
    clock_nets |= view.bit_nets()
    clock_parts = view.clock_parts()
    # Reset nets: the alias roots of RESETS targets (#213).
    # Not one still merged with data of another instance (#651).
    reset_nets = {
        find(net) for _proc, net, _conf in view.expand_edges(resets) if not view.is_look(net)
    }
    reset_nets -= {find(formal) for formal in view.reset_data}
    # Nets tied by SDC case analysis: the alias roots of every copy (#222).
    static_values = (
        static_nets if isinstance(static_nets, Mapping) else dict.fromkeys(set(static_nets), "")
    )
    tied = ties.held(view, static_values)
    static_roots = tied.roots.keys()
    ambiguous = {p for p, d in proc_domain.items() if not d[0]}
    proc_domain = {p: d for p, d in proc_domain.items() if d[0]}

    # (canonical signal, domain root, confidence, launching register) per register drive.
    launched: list[tuple[str, str, float, str]] = []
    reads_of_proc: dict[str, list[tuple[str, float]]] = {}
    drives_of_proc: dict[str, list[tuple[str, float]]] = {}
    read_facts: dict[str, list[tuple[str, float, str]]] = {}
    drive_facts: dict[str, list[tuple[str, float, str]]] = {}
    readers: dict[str, set[str]] = defaultdict(set)
    drivers: dict[str, set[str]] = defaultdict(set)
    # Select links (#224) run as combinational copies, in already-expanded ids.
    links = {lid: (find(src), find(dst)) for lid, src, dst, _c in view.links}
    link_reads = [(lid, src, conf) for lid, src, _dst, conf in view.links]
    link_drives = [(lid, dst, conf) for lid, _src, dst, conf in view.links]
    for proc, sig, conf in chain(view.expand_edges(reads), link_reads):
        net = find(sig)
        reads_of_proc.setdefault(proc, []).append((net, conf))
        read_facts.setdefault(proc, []).append((net, conf, sig))
        readers[net].add(proc)
    for proc, sig, conf in chain(view.expand_edges(drives), link_drives):
        net = find(sig)
        drives_of_proc.setdefault(proc, []).append((net, conf))
        drive_facts.setdefault(proc, []).append((net, conf, sig))
        drivers[net].add(proc)
        domain = proc_domain.get(proc)
        if domain is not None:
            root, dconf = domain
            launched.append((net, root, min(dconf, conf), proc))

    clocked_procs = proc_domain.keys() | ambiguous
    gates: dict[str, list[tuple[str, frozenset[str]]]] = defaultdict(list)
    for gproc, lhs, terms, _gconf in view.gates:
        gates[gproc].append((find(lhs), frozenset(find(t) for t in terms)))
    network = clock_network(
        clock_nets, clocked_procs, drivers, reads_of_proc, drives_of_proc, readers, gates
    )
    # Expressions on ports (#520), after the walk back along the clock network: a
    # net an expression reads is not put on it, which would cap its domains.
    for x in view.expressions:
        for sig, conf in x.reads:
            reads_of_proc.setdefault(x.id, []).append((find(sig), conf))
            read_facts.setdefault(x.id, []).append((find(sig), conf, sig))
            readers[find(sig)].add(x.id)
        for sig, conf in x.drives:
            drives_of_proc.setdefault(x.id, []).append((find(sig), conf))
            drive_facts.setdefault(x.id, []).append((find(sig), conf, sig))
            drivers[find(sig)].add(x.id)
    expressions = {x.id: x.facts for x in view.expressions}
    # What the tied selects no longer pick (#236): only the tied runs drop it.
    values, behind, derived = carry_ties(
        view, tied, static_values, read_facts, drive_facts, readers, drivers, facts
    )
    lookers = outside_readers(view, read_facts, tops)
    index = CdcIndex(
        proc_domain=proc_domain,
        reads=read_facts,
        drives=drive_facts,
        readers={k: sorted(v.difference(lookers.get(k, ()))) for k, v in readers.items()},
        drivers={k: sorted(v) for k, v in drivers.items()},
        lookers=lookers,
        ambiguous=ambiguous,
        ambiguous_roots={p: sorted(proc_roots[p]) for p in sorted(ambiguous)},
        static_nets=sorted(tied.nets),
        links=links,
        expressions=expressions,
        static_values=static_values,
        static_derived=derived,
        held_nets=set(static_roots),
        reset_nets=reset_nets,
        one_step_nets=set(reset_nets) | set(network.carrying),
        clock_parts=clock_parts,
    )
    reach = static_values.reach if tied.bits and isinstance(static_values, ties.Ties) else None
    constant, true = constant_reads(tied, reach and reach(index, view), readers, drivers)
    drops = index.static_drops = tied_drops(
        read_facts, readers, values, facts, expressions, behind, clocked_procs, constant, true
    )
    tied_reads = {
        **reads_of_proc,
        **{
            p: [(s, c) for s, c in reads_of_proc.get(p, []) if s not in gone]
            for p, gone in drops.items()
        },
    }
    # Canonical signal -> {domain root: (confidence, launching register id)}.
    sig_domain = _bridge_combinational(
        launched,
        clocked_procs,
        tied_reads,
        drives_of_proc,
        readers,
        reset_nets,
        network.carrying,
        static_roots,
        links,
    )
    # What reads a net with bits that are clocks may read another one (#688):
    # ``synchronizers.refine_crossings`` looks at its bits.
    no_data = clock_nets - clock_parts.keys()
    crossings = _reader_crossings(proc_domain, tied_reads, no_data, sig_domain)
    seen = {(c[0], c[2], c[3], c[4]) for c in crossings}

    def missed(
        rerun: Mapping[str, Mapping[str, tuple[float, str]]],
        reads: Mapping[str, list[tuple[str, float]]],
    ) -> list[Crossing]:
        """The crossings a rerun of the bridge finds and the real run does not."""
        return sorted(
            c
            for c in _reader_crossings(proc_domain, reads, no_data, rerun)
            if (c[0], c[2], c[3], c[4]) not in seen
        )

    def hidden(rerun: Mapping[str, Mapping[str, tuple[float, str]]]) -> list[_Key]:
        return sorted({(c[0], c[2], c[3], c[4]) for c in missed(rerun, tied_reads)})

    def count_hidden() -> None:
        if any(p not in clocked_procs for n in network.carrying for p in drivers.get(n, ())):
            # What the clock-network cap hides (#227): the crossings found with
            # it lifted (resets and case-analysis ties keep theirs) and not with
            # it, counted in the payload so a capped crossing is never a silent
            # "clean".
            index.capped = hidden(
                _bridge_combinational(
                    launched,
                    clocked_procs,
                    tied_reads,
                    drives_of_proc,
                    readers,
                    reset_nets,
                    static_nets=static_roots,
                    links=links,
                )
            )
        if drops or any(p not in clocked_procs for n in static_roots for p in readers.get(n, ())):
            # What the case-analysis ties hide (#222): the crossings found with
            # the tied nets handing their domains on and every operand of a tied
            # select read (#236; the clock-network cap kept), counted in the
            # payload like the capped ones.
            index.static = missed(
                _bridge_combinational(
                    launched,
                    clocked_procs,
                    reads_of_proc,
                    drives_of_proc,
                    readers,
                    reset_nets,
                    network.carrying,
                    links=links,
                ),
                reads_of_proc,
            )

    if defer:
        index.count_hidden = count_hidden
    else:
        count_hidden()
    return crossings, index


def outside_readers(
    view: AliasView, reads: Mapping[str, list[tuple[str, float, str]]], tops: Iterable[str]
) -> dict[str, dict[str, str]]:
    """Net root -> the processes that read it by hierarchical names only, in a unit
    nothing instantiates that is none of *tops*, each with the name of the unit
    (#571)."""
    tops = set(tops)
    outside = {
        net: unit
        for net, unit in chain(view.looks.outside.items(), view.waiting.items())
        if unit not in tops
    }
    found: dict[str, dict[str, str]] = defaultdict(dict)
    if outside:
        for proc, held in reads.items():
            for root in {root for root, _conf, _net in held}:
                units = {
                    outside.get(net) or outside.get(base_id(net))
                    for r, _conf, net in held
                    if r == root
                }
                if None not in units:
                    found[root][proc] = min(filter(None, units))
    return found


def _reader_crossings(
    proc_domain: Mapping[str, tuple[str, float]],
    reads_of_proc: Mapping[str, list[tuple[str, float]]],
    clock_nets: Container[str],
    sig_domain: Mapping[str, Mapping[str, tuple[float, str]]],
) -> list[Crossing]:
    """Every read by a clocked process of a net launched in another domain."""
    crossings: list[Crossing] = []
    for proc, (reader_root, reader_conf) in sorted(proc_domain.items()):
        # One entry per (reader, net): several READS edges onto one alias
        # component (two aliased names, or two read sites) are one crossing,
        # reported at the strongest read's confidence.
        strongest: dict[str, float] = {}
        for sig, rconf in reads_of_proc.get(proc, []):
            strongest[sig] = max(rconf, strongest.get(sig, rconf))
        for sig, rconf in sorted(strongest.items()):
            if sig in clock_nets or sig == reader_root:
                # Reading a clock net is not a data crossing. A net named in another
                # unit is none, but VHDL reads it in ``rising_edge`` all the same (#571).
                continue
            for root, (conf, driver) in sorted(sig_domain.get(sig, {}).items()):
                if root == reader_root:
                    continue
                crossings.append(
                    (sig, driver, root, proc, reader_root, min(conf, rconf, reader_conf))
                )
    return crossings


@dataclass
class ClockNetwork:
    """The nets that carry a clock to a clock pin, and the enables and selects
    beside them (:func:`clock_network`, #213, #227)."""

    #: The clock nets and every net that carries one to them through
    #: combinational processes: capped to one process by the CDC bridge.
    carrying: set[str]
    #: Non-clock terms of a gate with one clock term (``clk & en``) that
    #: carry no clock themselves: ordinary data to the bridge.
    enables: set[str] = field(default_factory=set)
    #: Non-clock terms of a gate with several clock terms (an AND-OR clock
    #: mux's select) that carry no clock themselves: ordinary data too.
    selects: set[str] = field(default_factory=set)


def clock_network(
    clock_nets: Iterable[str],
    clocked: Container[str],
    drivers: Mapping[str, Iterable[str]],
    reads_of_proc: Mapping[str, list[tuple[str, float]]],
    drives_of_proc: Mapping[str, list[tuple[str, float]]] | None = None,
    readers: Mapping[str, Iterable[str]] | None = None,
    gates: Mapping[str, list[tuple[str, frozenset[str]]]] | None = None,
) -> ClockNetwork:
    """The nets that carry a clock to a clock pin through combinational
    processes (#213): clock gates' clock terms, clock muxes' data inputs, PLL
    pass-throughs. Walks back from each clock net through the combinational
    processes driving it; a clocked process ends the walk.

    A gate (*gates*: process -> ``(lhs root, term roots)``, the #216
    ``gate_terms`` facts) is followed through its **clock terms** only
    (#227): the terms on a clock net — a clock, or a net some gate derives
    from one — or, when it has none, the terms some clock reaches through
    combinational logic (``mclk & en`` behind a ``?:`` mux). Its other terms
    are not clock-carrying: an **enable** when the gate has one clock term
    (``clk & en``, an ICG's ``clk_i & en_latch``), a **select** when it has
    several (an AND-OR clock mux). Neither they nor their fan-in join the
    network, so they take domains at any depth like any other data. A gate
    with no clock term at all, and every other process (a ``?:`` mux, whose
    select is not told from its data inputs, a PLL model), is followed
    through every net it reads, as before #227.
    """
    gates = gates or {}
    roots = set(clock_nets)
    derived = set(roots)
    grew = bool(gates)
    while grew:
        grew = False
        for facts in gates.values():
            for lhs, terms in facts:
                if lhs not in derived and terms & derived:
                    derived.add(lhs)
                    grew = True
    reached: list[set[str]] = []

    def reach() -> set[str]:
        """Nets a clock reaches through combinational processes (lazily)."""
        if not reached:
            seen = set(roots)
            todo = sorted(roots)
            while todo:
                net = todo.pop()
                for proc in (readers or {}).get(net, ()):
                    if proc in clocked:
                        continue
                    for out, _c in (drives_of_proc or {}).get(proc, ()):
                        if out not in seen:
                            seen.add(out)
                            todo.append(out)
            reached.append(seen)
        return reached[0]

    network = set(roots)
    side: dict[str, set[str]] = {"enable": set(), "select": set()}
    stack = sorted(network)
    while stack:
        net = stack.pop()
        for proc in drivers.get(net, ()):
            if proc in clocked:
                continue
            follow: set[str] | None = None
            on_net = [terms for lhs, terms in gates.get(proc, ()) if lhs == net]
            if on_net:
                follow = set()
                for terms in on_net:
                    clock_terms = (terms & derived) or (terms & reach())
                    if not clock_terms:
                        follow = None
                        break
                    follow |= clock_terms
                    side["enable" if len(clock_terms) == 1 else "select"] |= terms - clock_terms
            reads = (
                [read for read, _conf in reads_of_proc.get(proc, ())]
                if follow is None
                else sorted(follow)
            )
            for read in reads:
                if read not in network:
                    network.add(read)
                    stack.append(read)
    return ClockNetwork(network, side["enable"] - network, side["select"] - network)


#: How a domain gets to a net in :func:`_bridge_combinational`: the bottleneck
#: confidence, the processes that are no link (at most two counted), and whether
#: a reset net is on the way (#641).
_Level = tuple[float, int, bool]


def _bridge_combinational(
    launched: Iterable[tuple[str, str, float, str]],
    clocked: Container[str],
    reads_of_proc: Mapping[str, list[tuple[str, float]]],
    drives_of_proc: Mapping[str, list[tuple[str, float]]],
    readers: Mapping[str, set[str]],
    reset_nets: Container[str] = (),
    clock_nets: Container[str] = (),
    static_nets: Container[str] = (),
    links: Container[str] = (),
) -> dict[str, dict[str, tuple[float, str]]]:
    """Carry register-launch domains through combinational logic, to a fixpoint (#213).

    A process with no clock hands the domains of every net it reads to every
    net it drives, however many such processes are chained: ``assign masked =
    src_q & mask; assign irq = |masked;`` launches ``irq`` from ``src_q``'s
    domain exactly as ``assign irq = |(src_q & mask);`` does. A worklist
    revisits a process only when a net it reads gained evidence. Two things
    limit it:

    * a process with a clock passes nothing on — one clocked by several domains (ambiguous,
      skipped by the crossing check) included: a register's output is launched
      by its own clock, not combinationally from its inputs;
    * the fixpoint does not carry a domain *into* a reset net (*reset_nets*,
      the RESETS targets) beyond what the pre-#213 one-step bridge
      did: a register driving it directly, or through a single
      combinational process (a reset synchronizer's DFT output mux), so a
      reset deasserting in another domain is reported exactly as before.
      Through deeper logic, a reset tree (a PLL lock ANDed in, a JTAG-driven
      scan mux, synchronized resets ANDed together) would carry its
      launchers' domains to every flop it resets and every datapath it
      gates: on the validation SoC some 1 800 extra suspects, all on reset
      networks. Reset-domain crossings have their own analysis
      (:mod:`hdl_kgraph.graph.rdc`, #225); this one leaves them where they
      were. What a reset net did take it passes on into logic (#641): a
      soft-reset or enable register is read as data, too. Only no path leads
      from one reset net into another.

    The same depth cap applies to the clock network (*clock_nets*, the
    clock-carrying nets of :func:`clock_network`): a net carrying a clock to
    a clock pin through combinational logic takes a domain through one
    process at most, so a synchronized clock-switch enable does not ride the
    gated clock, the clock mux and a PLL's pass-through output to a PLL
    model that reads its own output clock. Such a net passes
    on what it took, too — a ``?:`` clock mux's select (``dft_scan_mode``) is on
    the network and read as data too, and its one-step crossings are kept.
    A gate's enable or AND-OR select is not on it (#227): it takes domains
    at any depth, and only the gated clock it drives is capped.

    A bit of a net on a port (*links*, #224) is a wire: it does not count
    towards the one process of a reset or clock-network net (#622), so a
    synchronizer writing ``rst[0]`` and a flop reset by it are paired as over a
    one-bit net. The paths are kept apart by how many processes they count.

    A net an SDC ``set_case_analysis`` ties (*static_nets*, #222) hands
    nothing on: it is constant in mission mode, so the logic it
    feeds takes no domain from it. It keeps the domains it takes itself.

    The result must not depend on edge order (the NetworkX and SQL paths feed
    edges in different orders). Per (net, domain) the reported evidence is the
    best path: the highest bottleneck confidence (the minimum along the path),
    then the fewest combinational processes, then the smallest launching
    register id — so a crossing one assign deep keeps the launcher it had
    before #213. Keeping only that best triple while propagating would *not*
    be order-independent: a cap ``min(conf, edge)`` can turn two different
    confidences into a tie that depth or id then breaks. So each (net, domain)
    keeps the best (depth, launcher) per bottleneck level instead. Capping maps
    levels onto levels and adds one to every depth alike, so that table is
    exactly the reduction of the set of all paths whatever order it is filled
    in; an entry only ever decreases, so loops terminate, and there are only a
    handful of distinct confidence values, so it stays small. It is seeded
    with every register drive (*launched*: net, domain, confidence, register),
    not just the strongest per net, since a cap can make a weaker launcher the
    best path. Returns net -> domain -> (confidence, launcher) for each table's
    best entry; on a net only registers drive, that is the strongest drive,
    ties to the smaller id.
    """
    # net root -> domain root -> level -> (depth, launching driver)
    levels: dict[str, dict[str, dict[_Level, tuple[int, str]]]] = {}
    for sig, root, conf, driver in launched:
        _keep_nearest(levels.setdefault(sig, {}).setdefault(root, {}), (conf, 0, False), 0, driver)
    comb = sorted(p for p in drives_of_proc if p not in clocked)
    is_comb = set(comb)
    pending = [
        p
        for p in comb
        if any(s in levels and s not in static_nets for s, _c in reads_of_proc.get(p, []))
    ]
    queued = set(pending)
    pending.reverse()  # pop() takes the smallest id first; order only affects cost
    while pending:
        proc = pending.pop()
        queued.discard(proc)
        inherited: dict[str, dict[_Level, tuple[int, str]]] = {}
        step = 0 if proc in links else 1
        for read_sig, rconf in reads_of_proc.get(proc, []):
            if read_sig in static_nets:
                continue  # a tied net gating logic does not launch data
            is_reset = read_sig in reset_nets
            for root, by_conf in levels.get(read_sig, {}).items():
                into = inherited.setdefault(root, {})
                for (conf, steps, reset), (depth, driver) in by_conf.items():
                    level = min(conf, rconf), min(steps + step, 2), reset or is_reset
                    _keep_nearest(into, level, depth + 1, driver)
        for sig, dconf in drives_of_proc[proc]:
            # A reset or clock-network net takes a domain through one process
            # at most, as before #213.
            into_reset = sig in reset_nets
            cap = 1 if into_reset or sig in clock_nets else None
            changed = False
            sig_levels = levels.setdefault(sig, {})
            for root, by_conf in inherited.items():
                into = sig_levels.setdefault(root, {})
                for (conf, steps, reset), (depth, driver) in by_conf.items():
                    if (cap is None or steps <= cap) and not (reset and into_reset):
                        level = min(conf, dconf), steps, reset
                        changed |= _keep_nearest(into, level, depth, driver)
            if changed:
                for reader in readers.get(sig, ()):
                    if reader in is_comb and reader not in queued:
                        queued.add(reader)
                        pending.append(reader)
    sig_domain: dict[str, dict[str, tuple[float, str]]] = {}
    for sig, by_root in levels.items():
        domains = sig_domain.setdefault(sig, {})
        for root, by_conf in by_root.items():
            if by_conf:  # empty when a capped reset net took nothing
                best = max(level[0] for level in by_conf)
                nearest = min(held for level, held in by_conf.items() if level[0] == best)
                domains[root] = (best, nearest[1])
    return sig_domain


def _keep_nearest(
    levels: dict[_Level, tuple[int, str]],
    level: _Level,
    depth: int,
    driver: str,
) -> bool:
    """Keep, at *level*, the shallowest path, then the smallest launcher id."""
    held = levels.get(level)
    if held is None or (depth, driver) < held:
        levels[level] = (depth, driver)
        return True
    return False


def bridged_launchers(index: CdcIndex, net: str) -> dict[str, dict[str, tuple[float, int]]]:
    """Launch root -> each register whose domain :func:`_bridge_combinational`
    carries to *net* -> the ``(bottleneck confidence, combinational
    processes)`` of its best path (#517). The bridge keeps the best register
    only; this is the same reduction walked back from one net: no net of
    :attr:`CdcIndex.held_nets` is passed, at most one process lies before one
    of :attr:`CdcIndex.one_step_nets`, and no way leads from one of
    :attr:`CdcIndex.reset_nets` into another (#641)."""
    found: dict[str, dict[str, tuple[float, int]]] = {}
    start = (net, 1 if net in index.one_step_nets else None, net in index.reset_nets)
    # (net, processes still allowed before it, whether it or a net after it is a
    # reset) -> confidence -> fewest processes
    levels: dict[tuple[str, int | None, bool], dict[float, int]] = {start: {1.0: 0}}
    todo = [(start, 1.0, 0)]
    while todo:
        (at, left, reset), conf, depth = todo.pop()
        if levels[at, left, reset].get(conf) != depth:
            continue  # a shorter way there was found since
        for proc in index.drivers.get(at, ()):
            driven = min(conf, max(c for r, c, _s in index.drives[proc] if r == at))
            if proc in index.proc_domain:
                root, clocked = index.proc_domain[proc]
                got = (min(driven, clocked), depth)
                regs = found.setdefault(root, {})
                held = regs.get(proc)
                if held is None or (-got[0], got[1]) < (-held[0], held[1]):
                    regs[proc] = got
                continue
            step = 0 if proc in index.links else 1
            if proc in index.ambiguous or (left is not None and left < step):
                continue
            gone = index.static_drops.get(proc, ())
            for read, rconf, _sig in index.reads.get(proc, ()):
                is_reset = read in index.reset_nets
                if read in index.held_nets or read in gone or (reset and is_reset):
                    continue
                allowed = None if left is None else left - step
                if read in index.one_step_nets:
                    allowed = 1 if allowed is None else min(allowed, 1)
                state = read, allowed, reset or is_reset
                into = levels.setdefault(state, {})
                level = min(driven, rconf)
                if any(c >= level and d <= depth + 1 for c, d in into.items()):
                    continue
                into[level] = depth + 1
                todo.append((state, level, depth + 1))
    return found


def crossing_register_names(
    index: CdcIndex, facts: Any, qual_of: Callable[[str], str]
) -> Callable[[str, str, str], dict[str, tuple[str, ...]]]:
    """``(net, launch root, reader) ->`` the ``source_registers`` and
    ``destination_registers`` of a crossing (#824), by qualified name, each
    present only when not empty. Shared by both builders."""
    from hdl_kgraph.graph import synchronizers

    walk = synchronizers.crossing_registers(index, facts, base_id)

    def names(sig: str, root: str, reader: str) -> dict[str, tuple[str, ...]]:
        sources, dests = walk(sig, root, reader)
        out: dict[str, tuple[str, ...]] = {}
        for key, ids in (("source_registers", sources), ("destination_registers", dests)):
            named = tuple(sorted({qual_of(i) for i in ids}))
            if named:
                out[key] = named
        return out

    return names


def launcher_label(
    proc: str, qual_of: Callable[[str], str], instance: Callable[[str], str | None]
) -> str:
    """How a payload names a launching register's process (#517): its
    qualified name, with its instance path when it is a per-instance copy:
    ``src.always@3 (top.u1)``. Shared by both builders."""
    path = instance(proc)
    return qual_of(base_id(proc)) + (f" ({path})" if path else "")


def timed_launchers(
    index: CdcIndex,
    crossings: list[Crossing],
    safe: DeclaredSafe,
    resets: Container[tuple[str, str]],
    launchers_of: Callable[[str], Mapping[str, Mapping[str, int]] | None],
    undecided: set[str],
    bits: BitReach | None = None,
) -> tuple[list[Crossing], dict[_Key, list[str]]]:
    """*crossings* with, for one whose launching register the false paths of
    *safe* waive while another of the same clock still reaches it, that other
    one as its launcher (#517); and the waived registers of each crossing
    left with one that is not, by :data:`_Key`.

    A crossing stands for every register of its launch clock that reaches its
    net, and names the nearest. A ``set_false_path -from`` one of them says
    nothing about the paths of the others, so the crossing is as it would be
    without the waived registers: gone when none is left (its launcher stays,
    and :func:`sdc_verdict` waives it), else the nearest of the rest launches
    it, at that path's confidence. The registers are those the bridge carries
    (:func:`bridged_launchers`) and the assignment facts do not refute
    (*launchers_of*, the cone walk of ``synchronizers.refine_crossings``), and
    where *bits* knows them only those that write a bit the reader takes (#722):
    ``a0`` in ``w[0]`` does not take the place of a waived ``a1`` in ``w[1]``.
    *undecided* collects the false paths the graph cannot match, as in
    :meth:`FalsePaths.waives`. Shared by both builders, before the crossings
    are classified."""
    covered, paths = safe.roots, safe.paths
    taken: dict[_Key, list[str]] = {}
    if not paths.joint:
        return crossings, taken
    out: list[Crossing] = []
    reach: dict[str, dict[str, dict[str, tuple[float, int]]]] = {}
    for crossing in crossings:
        net, driver, root, proc, reader_root, conf = crossing
        if net in covered:
            out.append(crossing)
            continue
        if net not in reach:
            bridged = bridged_launchers(index, net)
            cone = launchers_of(net)
            if cone is not None:
                bridged = {
                    r: {p: at for p, at in regs.items() if p in cone.get(r, {})}
                    for r, regs in bridged.items()
                }
            reach[net] = bridged
        regs = reach[net].get(root, {})
        if regs.keys() - {driver} and bits is not None:
            # As `refine_crossings` read them, when it chose *driver*.
            held = bits.reached(proc, net, data=True)
            if held is not None:
                near = held.get(root, {})
                regs = {reg: at for reg, at in regs.items() if reg in near}
        waived: set[str] = set()
        if regs.keys() - {driver}:
            for reg in sorted(regs.keys() | {driver}):
                ends = crossing_ends(
                    index,
                    net,
                    root,
                    reader_root,
                    reg,
                    (proc,),
                    (proc, net) in resets,
                    paths.through,
                )
                if paths.through_cells:
                    paths.passes(ends)  # #340
                if paths.waives(ends, covered, undecided):
                    waived.add(reg)
        left = {reg: at for reg, at in regs.items() if reg not in waived}
        if driver in waived and left:
            level, _depth, driver = min((-c, depth, reg) for reg, (c, depth) in left.items())
            read = max(c for r, c, _s in index.reads[proc] if r == net)
            conf = min(-level, read, index.proc_domain[proc][1])
        out.append((net, driver, root, proc, reader_root, conf))
        if waived and driver not in waived:
            taken[net, root, proc, reader_root] = sorted(waived)
    return out, taken


#: A name in the condition of an `` `ifdef `` branch.
_MACRO_RE = re.compile(r"[A-Za-z_]\w*")


class ApartBranches:
    """Which processes no compile has together (#737): one stands in an `` `ifdef ``
    branch of X, the other in one of a compile without X. *around* has the branches of
    the processes, by id without instance path, and *changed* the macros that the sources
    define or undefine: X may then be another in each file. In one design unit it is not,
    unless its file sets X behind a test of it: the second set of *changed* (#755).
    Shared by both builders."""

    def __init__(
        self,
        around: Mapping[str, Branches],
        changed: Callable[[], tuple[Container[str], Container[str]]],
    ) -> None:
        self.around = around
        self.changed = functools.cache(changed)
        self.same = functools.cache(self._same)

    def _same(self, condition: str, one_unit: bool) -> bool:
        """Whether *condition* is the same in every file, or in *one_unit*."""
        known = self.changed()[one_unit]
        return not any(name in known for name in ("*", *_MACRO_RE.findall(condition)))

    def __call__(self, one: str, other: str) -> bool:
        first = self.around.get(base_id(one))
        second = self.around.get(base_id(other)) if first else None
        if not first or not second:
            return False
        held = {test.condition: test.holds for test in first if test.condition}
        # The ids of the processes of a unit: `top.sv::process:top.always@7`.
        one_unit = base_id(one).rpartition(".")[0] == base_id(other).rpartition(".")[0]
        return any(
            held.get(test.condition, test.holds) != test.holds
            and self.same(test.condition, one_unit)
            for test in second
        )


def in_one_compile(
    index: CdcIndex, crossings: list[Crossing], apart: ApartBranches
) -> list[Crossing]:
    """*crossings* without those of which no compile has both ends (#737): the process
    that reads the net and any that launches the crossing are *apart*."""

    def has(crossing: Crossing) -> bool:
        net, driver, root, proc, _reader_root, _conf = crossing
        return not apart(driver, proc) or not all(
            apart(reg, proc) for reg in bridged_launchers(index, net).get(root, ())
        )

    return [crossing for crossing in crossings if has(crossing)] if apart.around else crossings


def _process_branches(g: nx.MultiDiGraph) -> dict[str, Branches]:
    """The `` `ifdef `` branches of the processes that stand in one, for
    :class:`ApartBranches`. SQL twin: ``storage.summaries._process_branches``."""
    return {
        node: read_branches(data["attrs"]["in_branches"])
        for node, data in g.nodes(data=True)
        if data["kind"] is NodeKind.PROCESS and data["attrs"].get("in_branches")
    }


def _changed_macros(g: nx.MultiDiGraph) -> tuple[set[str], set[str]]:
    """The macros that the sources define or undefine; ``"*"``: maybe any, as an
    `` `undefineall `` or a header that is not found. And those that a file sets
    behind a test of them (#755). SQL twin: ``storage.summaries._changed_macros``."""
    found: set[str] = set()
    retested: set[str] = set()
    for _node, data in g.nodes(data=True):
        kind, unresolved = data["kind"], data["attrs"].get("unresolved")
        if kind is NodeKind.MACRO and not unresolved:
            found.add(data["name"])
        elif kind is NodeKind.INCLUDE_FILE and unresolved:
            found.add("*")
        elif kind is NodeKind.FILE:
            found.update(data["attrs"].get("undefines") or ())
            retested.update(data["attrs"].get("retested") or ())
    return found, retested


def apart_branches(g: nx.MultiDiGraph) -> ApartBranches:
    """SQL twin: ``storage.summaries._apart_branches``."""
    return ApartBranches(_process_branches(g), lambda: _changed_macros(g))


def waived_by_ports(
    index: CdcIndex,
    waived: Iterable[tuple[Crossing, bool]],
    safe: DeclaredSafe,
    resets: Container[tuple[str, str]],
    launchers_of: Callable[[str], Mapping[str, Mapping[str, int]] | None],
    async_groups: str,
    bits: BitReach | None = None,
) -> list[str]:
    """The nets of the *waived* crossings (each with whether it counts as
    unsynchronized) that *safe*, the declarations without the sub-module
    matches of a ``get_ports`` object (:func:`mixed_port_drops`), do not waive
    (#294). A crossing is waived when every launching register is (#517), so
    one register that only the port waives is enough (#585):
    :func:`timed_launchers` finds it. Shared by both builders."""
    rows = list(waived)
    again, _taken = timed_launchers(
        index, [crossing for crossing, _unsync in rows], safe, resets, launchers_of, set(), bits
    )
    out: list[str] = []
    for (net, driver, root, proc, reader_root, _conf), (_crossing, unsynchronized) in zip(
        again, rows, strict=True
    ):
        ends = (
            crossing_ends(
                index,
                net,
                root,
                reader_root,
                driver,
                (proc,),
                (proc, net) in resets,
                safe.paths.through,
            )
            if safe.paths.joint
            else None
        )
        if not sdc_verdict(safe, net, root, reader_root, unsynchronized, async_groups, ends)[0]:
            out.append(net)
    return out


def capped_count(index: CdcIndex) -> int:
    """``clock_capped_count`` of the clock payload (#227): the crossings the
    clock-network cap hides (:attr:`CdcIndex.capped`), per-instance copies
    (#180) counted once, as their real ids. Shared by both builders."""
    return len({tuple(base_id(n) for n in key) for key in index.capped})


def refine_static(index: CdcIndex, facts: Any, bits: Any = None) -> None:
    """Refine :attr:`CdcIndex.static` in place like the listed crossings (#224).

    ``synchronizers.refine_crossings`` drops a crossing whose assignment
    facts show no path from its launch domain. Whether it does depends on
    the crossing's net and domains only, not on its launcher, so a crossing
    hidden by a case-analysis tie (#222) is counted exactly when the untied
    run would have listed it: ``cdc_suspect_count + cdc_suppressed_count +
    static_suppressed_count`` is the untied count. Shared by both builders.
    """
    from hdl_kgraph.graph import synchronizers

    if index.static:
        index.static = synchronizers.refine_crossings(index, index.static, facts, base_id, bits)
    if index.clock_parts:  # a clock read as data is no crossing that the cap hides (#688)
        index.capped = [
            key
            for key in index.capped
            if key[0] not in index.clock_parts
            or (bits is not None and bits.reads_data(key[2], key[0]))
        ]


#: Cap on the tied nets and on the hidden crossings' nets the clock payload
#: names (#222); the counts stay exact.
MAX_STATIC_NAMES = 5


def shape_static(
    index: CdcIndex,
    qual_of: Callable[[str], str],
    name_of: Callable[[str], str],
    labels: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """The case-analysis keys of the clock payload (#222), each present only
    when non-empty: ``static_net_count`` and ``static_nets``, the nets an SDC
    ``set_case_analysis`` ties (qualified names; a copy tied on its own,
    #296, reads ``top.u0.sel``, in a generate block ``top.g1.u.sel``, #420, from
    *labels*; two that still read alike are counted, too); ``static_suppressed_count``,
    the crossings those ties hide (:attr:`CdcIndex.static`), counted per
    instance path like ``cdc_suspect_count``, so that the two add up to the
    count without the ties (unlike :func:`capped_count`); and
    ``static_suppressed``, the qualified names of the nets those crossings
    are on, most crossings first, then by name. Lists are capped at
    :data:`MAX_STATIC_NAMES`. Shared by both builders."""
    out: dict[str, Any] = {}
    nets = sorted({qualified_label(n, qual_of, name_of, labels) for n in index.static_nets})
    if nets:
        out["static_net_count"] = len(set(index.static_nets))
        out["static_nets"] = nets[:MAX_STATIC_NAMES]
    if index.static:
        per_net: dict[str, int] = defaultdict(int)
        for key in index.static:
            per_net[qual_of(base_id(key[0]))] += 1
        out["static_suppressed_count"] = len(index.static)
        ranked = sorted(per_net.items(), key=lambda kv: (-kv[1], kv[0]))
        out["static_suppressed"] = [name for name, _n in ranked[:MAX_STATIC_NAMES]]
    return out


#: Cap on the skipped multi-clock processes the clock payload names (#212);
#: ``ambiguous_process_count`` stays exact.
MAX_AMBIGUOUS_PROCESSES = 5


def shape_ambiguous(
    index: CdcIndex, qual_of: Callable[[str], str], name_of: Callable[[str], str]
) -> tuple[int, list[dict[str, Any]]]:
    """``(ambiguous_process_count, ambiguous_processes)`` of the clock payload (#212).

    A process clocked by two or more domains has no single domain, so
    :func:`cdc_analysis` skips it: nothing it drives or reads is checked for
    crossings. Per-instance copies (#180) count once, as their real process;
    each listed entry names the process and the clocks (bare names) it saw.
    Shared by the NetworkX and SQL builders, so order and cap cannot drift.
    """
    clocks_of: dict[str, set[str]] = defaultdict(set)
    for proc, roots in index.ambiguous_roots.items():
        clocks_of[base_id(proc)].update(net_name(root, name_of) for root in roots)
    rows = sorted(
        ({"process": qual_of(proc), "clocks": sorted(names)} for proc, names in clocks_of.items()),
        key=lambda row: (row["process"], row["clocks"]),
    )
    return len(rows), rows[:MAX_AMBIGUOUS_PROCESSES]


def suspect_sort_key(
    synchronizer: Any,
    signal_name: str,
    reader_id: str,
    driver_domain: str,
    reader_inst: str | None,
    driver_inst: str | None,
    signal_id: str,
    driver_id: str,
    conditional: Any = None,
) -> tuple[str, ...]:
    """The CDC list order, shared by both paths: crossings counted as
    unsynchronized first (#190, #193), then by name. The trailing keys only
    break ties — instance paths (#180), then ids — so the order is total and
    never falls back on edge iteration order, which the two paths do not share."""
    from hdl_kgraph.graph.synchronizers import counts_unsynchronized

    return (
        "0" if counts_unsynchronized(synchronizer, conditional) else "1",
        signal_name,
        reader_id,
        driver_domain,
        reader_inst or "",
        driver_inst or "",
        signal_id,
        driver_id,
    )


#: The constraint id of the ``i``-th ``[cdc] static`` config pattern (#237):
#: one pseudo ``set_case_analysis`` per pattern. Never a graph node; it only
#: keys :func:`case_analysis_targets`' grouping, which also keys on the
#: pattern, so the result does not depend on it.
CONFIG_STATIC_ID = "config:cdc.static:{}"
#: The constraint id of a ``[cdc] quasi_static`` pattern (#827), by its index.
CONFIG_QUASI_ID = "config:cdc.quasi_static:{}"


@dataclass(frozen=True)
class QuasiStatic:
    """The ``[cdc] quasi_static`` nets (#827): the *patterns* of the config list,
    the alias *roots* of the nets they name in a view, and, for the patterns that
    name no net, what :func:`unmatched_names` needs (*matched*, *ambiguous*)."""

    patterns: tuple[str, ...] = ()
    roots: frozenset[str] = frozenset()
    matched: frozenset[tuple[str, str]] = frozenset()
    ambiguous: Mapping[tuple[str, str], list[str]] = field(default_factory=dict)


def quasi_static_nets(
    patterns: Iterable[str],
    nets_named: Callable[[str, bool], Iterable[str]],
    hierarchy: Callable[[], Hierarchy],
    name_of: Callable[[str], str],
    tops: Iterable[str],
    view: AliasView,
    objects: SdcObjects,
    black_box: BlackBoxLookup | None = None,
    blocks: Callable[[], BlockNets] | None = None,
) -> QuasiStatic:
    """The ``[cdc] quasi_static`` nets of *view* (#827). Each pattern names nets by
    the ``[cdc] static`` rules (:func:`config_case_refs`, narrowed to the copies a
    path names, :meth:`SdcObjects.tied`), but ties nothing: an unsynchronized
    crossing on one of them is listed with ``quasi_static``, and every other
    crossing reads as without it. Shared by the NetworkX and SQL paths."""
    patterns = tuple(patterns)
    if not patterns:
        return QuasiStatic()
    refs = config_case_refs(patterns, nets_named, CONFIG_QUASI_ID, black_box, blocks)
    matched: set[tuple[str, str]] = set()
    ambiguous: dict[tuple[str, str], list[str]] = {}
    nets = case_analysis_ties(
        refs, hierarchy, name_of, tops, matched, ambiguous, narrow=objects.tied
    )
    roots = frozenset(root for net in nets for root in view.roots_of(net))
    return QuasiStatic(patterns, roots, frozenset(matched), ambiguous)


def quasi_marked(
    quasi: QuasiStatic, view: AliasView, sig: str, unsynchronized: bool, declared_safe: bool
) -> bool:
    """Whether a crossing on *sig* is listed as ``quasi_static`` (#827): it counts as
    unsynchronized, is not declared safe, and *sig* is a ``[cdc] quasi_static``
    net. Shared by the NetworkX and SQL paths."""
    return unsynchronized and not declared_safe and view.find(sig) in quasi.roots


def static_pattern(text: str) -> str:
    """A ``[cdc] static`` entry as the ``get_nets`` pattern it stands for
    (#237): ``.`` is accepted as the hierarchy separator, like ``/``."""
    return text.strip().replace(".", "/")


def static_leaf(pattern: str) -> tuple[str, bool]:
    """``(leaf net name, is a glob)`` of a ``[cdc] static`` pattern: the name
    pass 2 resolves an SDC ``get_pins`` / ``get_nets`` object by (the last
    path element without its bit select, as ``builder._pin_leaf``), and
    whether it carries a glob metacharacter (``builder._is_glob``)."""
    leaf = drop_bit_select(pattern.rsplit("/", 1)[-1])
    return leaf, any(ch in leaf for ch in "*?[")


def config_case_refs(
    patterns: Iterable[str],
    nets_named: Callable[[str, bool], Iterable[str]],
    tc_format: str = CONFIG_STATIC_ID,
    black_box: BlackBoxLookup | None = None,
    blocks: Callable[[], BlockNets] | None = None,
) -> list[CaseRef]:
    """The :data:`CaseRef` of the ``[cdc] static`` config list (#237).

    Each pattern stands for ``set_case_analysis 0 [get_nets <pattern>]``:
    its candidates are the nets pass 2 would resolve that SDC object to —
    ``nets_named(leaf, is_glob)``, every parsed PORT/SIGNAL whose name is
    the leaf (or matches it as a glob) — and :func:`case_analysis_targets`
    then applies the same path / bare-name / top rules to both. A pattern
    with an instance path also names the nets *black_box* (:class:`BlackBoxNets`,
    #271) binds to a black-box cell's pin, under :data:`BLACK_BOX_QUERY` or
    :data:`BLACK_BOX_CELL_QUERY`, and a net in a generate block that it names with
    the blocks (``u/gg.a_q``, *blocks*, #476), under :data:`CONFIG_BLOCK_QUERY`.
    Shared by the NetworkX and SQL paths.
    """
    refs: list[CaseRef] = []
    for i, text in enumerate(patterns):
        pattern = static_pattern(text)
        leaf, glob = static_leaf(pattern)
        if not leaf:
            continue
        tc_id = tc_format.format(i)
        refs.extend(
            (tc_id, "nets", pattern, net, "0") for net in sorted(set(nets_named(leaf, glob)))
        )
        if black_box is not None and has_object_path(pattern):
            refs.extend(
                (tc_id, box.query, pattern, box.net, "0", box.via)
                for box in black_box(pattern)
                if not box.part
            )
        if blocks is not None and has_object_path(pattern):
            refs.extend(
                (tc_id, CONFIG_BLOCK_QUERY, pattern, net, "0", via)
                for net, chains in sorted(blocks().at(pattern).items())
                for via in sorted(chains)
            )
    return refs


def graph_nets_named(g: nx.MultiDiGraph, any_case: bool = True) -> Callable[[str, bool], list[str]]:
    """The ``nets_named`` lookup of :func:`config_case_refs` over *g*: the
    PORT/SIGNAL nodes pass 2 can resolve an SDC object to (parsed nodes —
    not resolution stubs nor nodes added by enrichment, which runs after).
    With *any_case*, a VHDL net matches in any case, as an SDC path's leaf
    names it (:func:`sdc_step_matches`, #423), and none in a generate block does
    (#476); a black-box binding's expression (#271) is looked up as written, in
    blocks too (``any_case=False``)."""
    by_name: dict[str, list[str]] = defaultdict(list)
    by_low: dict[str, list[str]] = defaultdict(list)  # VHDL nets (#423)
    vhdl: set[str] = set()
    for node_id, data in g.nodes(data=True):
        if data["kind"] not in (NodeKind.PORT, NodeKind.SIGNAL):
            continue
        attrs = data.get("attrs") or {}
        if not is_named(attrs) or attrs.get("source") == "elaborated":
            continue
        if any_case and attrs.get("generate"):
            continue
        name = str(data["name"])
        by_name[name].append(node_id)
        if any_case and data.get("language") is Language.VHDL:
            by_low[name].append(node_id)  # as pass 1 stores it
            vhdl.add(node_id)

    def nets_named(leaf: str, glob: bool) -> list[str]:
        if not glob:
            exact = list(by_name.get(leaf, ()))
            low = vhdl_name(leaf)
            if low == leaf:
                return exact
            return exact + [n for n in by_low.get(low, ()) if n not in exact]
        return [
            n
            for name, ids in by_name.items()
            for n in ids
            if sdc_step_matches(name, leaf, n in vhdl)
        ]

    return nets_named


#: The constraint id of pattern ``j`` of ``[cdc] same_clock`` group ``i``
#: (#248), as :data:`CONFIG_STATIC_ID`: it only keys the grouping of
#: :func:`case_analysis_targets`.
CONFIG_SAME_CLOCK_ID = "config:cdc.same_clock:{}:{}"

#: Cap on the ``same_clock`` groups the clock payload names, and on the
#: domains one group names (#248); ``same_clock_group_count`` and each
#: group's ``domain_count`` stay exact.
MAX_SAME_CLOCK_GROUPS = 5
MAX_SAME_CLOCK_DOMAINS = 5

SameClock = list[list[str]]


def same_clock_groups(groups: Iterable[Iterable[str]]) -> SameClock:
    """The canonical form of a ``[cdc] same_clock`` list (#248): each group
    stripped, deduplicated and sorted, empty ones dropped, the groups
    deduplicated and sorted. What the build stores and every builder reads,
    so order in the config never changes the payload. Idempotent."""
    canon = {tuple(sorted({p.strip() for p in group if p.strip()})) for group in groups}
    return [list(group) for group in sorted(canon) if group]


#: One net a ``[cdc] same_clock`` pattern resolves to (#248): ``(real net
#: id, the instance names of the pattern's path)``; with a last ``True``, the
#: path is the instance ids a black-box pin is told by (#416,
#: :attr:`BlackBoxNet.via`). The id is that of a bit (``bits.bit_id``) if the
#: pattern names one (#661).
#: One an SDC generated clock's object names (#250) is a :class:`ClockObject`,
#: read like the clock's own objects (#413).
SameClockNet = tuple[str, tuple[str, ...]] | tuple[str, tuple[str, ...], bool] | ClockObject


#: ``create_generated_clock`` attrs (the SDC pass 1, ``parser.tcl``) that
#: change a generated clock's waveform beyond a ratio (#250).
SDC_WAVEFORM_ATTRS = ("invert", "edges", "edge_shift", "duty_cycle")


def _ratio_is_one(value: object) -> bool:
    try:
        return float(str(value)) == 1.0
    except ValueError:
        return False


def is_sdc_same_clock(attrs: Mapping[str, Any]) -> bool:
    """Whether a CLOCK node's *attrs* are a ``create_generated_clock`` that is
    its source's own clock (#250): ``-combinational``, or ``-divide_by 1`` /
    ``-multiply_by 1``, with every ratio given 1 and no ``-invert``,
    ``-edges``, ``-edge_shift`` or ``-duty_cycle``."""
    if not attrs.get("generated") or any(k in attrs for k in SDC_WAVEFORM_ATTRS):
        return False
    ratios = [attrs[k] for k in ("divide_by", "multiply_by") if k in attrs]
    if not all(map(_ratio_is_one, ratios)):
        return False
    return bool(ratios) or bool(attrs.get("combinational"))


def sdc_same_clock_groups(clocks: Iterable[tuple[Mapping[str, Any], Iterable[str]]]) -> SameClock:
    """The ``[cdc] same_clock`` groups SDC declares (#250), canonical
    (:func:`same_clock_groups`), from each CLOCK node's ``(attrs, the
    patterns of its own objects)``: a generated clock that is its source's
    own clock (:func:`is_sdc_same_clock`) makes one group of its ``-source``
    objects and its own, resolved like configured patterns. A clock with no
    source or no object of its own makes none. Shared by both builders."""
    groups: list[list[str]] = []
    for attrs, targets in clocks:
        if not is_sdc_same_clock(attrs):
            continue
        sources = [str(p) for p in attrs.get("sources") or ()]
        own = [str(p) for p in targets if p]
        if sources and own:
            groups.append([*sources, *own])
    return same_clock_groups(groups)


def merge_sdc_same_clock(groups: SameClock, sdc: SameClock) -> SameClock:
    """The SDC-declared groups (#250) not already configured in *groups*."""
    return [group for group in sdc if group not in groups]


@dataclass
class SdcSameClock:
    """The same-clock groups SDC generated clocks declare (#250), from
    :func:`sdc_same_clock`."""

    #: The groups not already configured, canonical.
    groups: SameClock = field(default_factory=list)
    #: Per group, the nets its objects name.
    nets: list[list[SameClockNet]] = field(default_factory=list)
    #: ``(group index, pattern)`` of each object that names no net copy.
    misses: list[tuple[int, str]] = field(default_factory=list)
    #: The units of those whose nets are only outside a top-level unit
    #: (#269), or that name several copies of a net and so none (#413).
    ambiguous: dict[tuple[int, str], list[str]] = field(default_factory=dict)


def sdc_same_clock(
    generated: GeneratedObjects,
    configured: SameClock,
    objects: SdcObjects,
    hierarchy: Callable[[], Hierarchy],
    name_of: Callable[[str], str],
    tops: Iterable[str] = (),
) -> SdcSameClock:
    """The groups the clocks of *generated* declare (#250,
    :func:`sdc_same_clock_groups`) and are not in *configured*, with the
    nets their objects name. The ``-source`` objects and the clock's own
    are read alike (#413): as pass 2 bound them, a bare name only on a
    top-level unit (:func:`placed_objects`), and only the net copy the path
    names (:meth:`SdcObjects.roots`). An object that names no copy, or
    cannot say which, adds nothing, so it merges nothing. Shared by both
    builders."""
    tops = list(tops)
    own = {
        clock: sorted(generated.own.get(clock, ()))
        for clock, attrs in sorted(generated.attrs.items())
        if is_sdc_same_clock(attrs)
    }
    group_of = {
        clock: groups[0]
        for clock, patterns in own.items()
        if (groups := sdc_same_clock_groups([(generated.attrs[clock], patterns)]))
    }
    out = SdcSameClock(merge_sdc_same_clock(configured, same_clock_groups(group_of.values())))
    for i, group in enumerate(out.groups):
        nets: set[ClockObject] = set()
        named: set[str] = set()
        units: dict[str, set[str]] = defaultdict(set)
        for (clock, _source, pattern), found in sorted(generated.nets.items()):
            if group_of.get(clock) != group:
                continue
            held: dict[tuple[str, str], list[str]] = {}
            placed = placed_objects(found, hierarchy, name_of, tops, ambiguous=held)
            roots = object_roots(placed, objects)
            for obj in placed:
                if roots[obj]:
                    nets.add(obj)
                    named.add(pattern.strip())
                elif unit := objects.unplaced_unit(obj):
                    units[pattern.strip()].add(name_of(unit))
            units[pattern.strip()].update(*held.values())
        out.nets.append(list(sorted(nets)))
        for pattern in group:
            if pattern not in named:
                out.misses.append((i, pattern))
                if units.get(pattern):
                    out.ambiguous[(i, pattern)] = sorted(units[pattern])
    return out


def same_clock_nets(
    groups: SameClock,
    nets_named: Callable[[str, bool], Iterable[str]],
    hierarchy: Callable[[], Hierarchy],
    name_of: Callable[[str], str],
    tops: Iterable[str] = (),
    unmatched: list[tuple[int, str]] | None = None,
    black_box: BlackBoxLookup | None = None,
    ambiguous: dict[tuple[int, str], list[str]] | None = None,
    roots: bool = False,
    blocks: Callable[[], BlockNets] | None = None,
) -> list[list[SameClockNet]]:
    """The nets each ``[cdc] same_clock`` group resolves to (#248), one sorted
    list per group of *groups* (:func:`same_clock_groups`), each net with the
    instance path of the pattern that named it.

    A pattern resolves exactly like a ``[cdc] static`` entry
    (:func:`config_case_refs`, :func:`case_analysis_targets`): the leaf by
    name or glob, a hierarchical path from the leaf up, an ambiguous bare
    name only on a top-level unit. *hierarchy* is called once at most.
    *unmatched*, when given, collects ``(group index, pattern)`` of every
    pattern that resolved to no net (#254), and *ambiguous* the units of
    those that only named nets outside a top-level unit (#269,
    :func:`case_analysis_ties`, which also reads *roots*). A pin of a
    black-box cell resolves through *black_box* (#271); its net's path is
    the pattern's less the cell. Shared by the NetworkX and SQL paths."""
    tops = list(tops)
    cached: list[Hierarchy] = []

    def hierarchy_once() -> Hierarchy:
        if not cached:
            cached.append(hierarchy())
        return cached[0]

    out: list[list[SameClockNet]] = []
    for i, group in enumerate(groups):
        nets: set[SameClockNet] = set()
        for j, text in enumerate(group):
            pattern = static_pattern(text)
            tc_id = CONFIG_SAME_CLOCK_ID.format(i, j)
            refs = config_case_refs([pattern], nets_named, tc_id, black_box, blocks)
            held: dict[tuple[str, str], list[str]] = {}
            found = 0
            for query in ("nets", BLACK_BOX_QUERY, BLACK_BOX_CELL_QUERY, CONFIG_BLOCK_QUERY):
                path = tuple(object_path(query, pattern))
                here = [r for r in refs if r[1] == query]
                hits = case_analysis_ties(
                    here,
                    hierarchy_once,
                    name_of,
                    tops,
                    ambiguous=held,
                    roots=roots,
                )
                found += len(hits)
                chained = {(r[3], r[5]) for r in here if len(r) > 5 and r[5] and r[3] in hits}
                bit = bit_select(query, pattern)  # #661
                nets.update((_named_bits(net, bit), via, True) for net, via in chained)  # #416
                plain = hits.keys() - {net for net, _via in chained}
                nets.update((_named_bits(net, bit), path) for net in plain)
            if not found and unmatched is not None:
                unmatched.append((i, text))
                if ambiguous is not None and (tc_id, pattern) in held:
                    ambiguous[(i, text)] = held[(tc_id, pattern)]
        out.append(sorted(nets))
    return out


#: The nets of one ``[rdc] implies`` pair (#823): those of the asserting reset,
#: then those of the reset it asserts (:func:`same_clock_nets` of each).
ImpliesNets = tuple[list[SameClockNet], list[SameClockNet]]


@dataclass
class ResolvedImplies:
    """The ``[rdc] implies`` pairs (#823) resolved (:func:`resolve_implies`)."""

    #: One entry per pair, in the order given.
    nets: list[ImpliesNets] = field(default_factory=list)
    #: ``(pair, pattern)`` of each pattern that matches no net.
    misses: list[tuple[tuple[str, str], str]] = field(default_factory=list)
    #: The units of those that only named nets outside a top-level unit (#269).
    ambiguous: dict[tuple[tuple[str, str], str], list[str]] = field(default_factory=dict)


def resolve_implies(
    pairs: Sequence[tuple[str, str]],
    nets_named: Callable[[str, bool], Iterable[str]],
    hierarchy: Callable[[], Hierarchy],
    name_of: Callable[[str], str],
    tops: Iterable[str] = (),
    black_box: BlackBoxLookup | None = None,
    blocks: Callable[[], BlockNets] | None = None,
) -> ResolvedImplies:
    """The nets of each ``[rdc] implies`` pair (#823), each pattern resolved like
    a ``[cdc] same_clock`` member (:func:`same_clock_nets`). Shared by both
    builders."""
    out = ResolvedImplies()
    if not pairs:
        return out
    misses: list[tuple[int, str]] = []
    held: dict[tuple[int, str], list[str]] = {}
    found = same_clock_nets(
        [[text] for pair in pairs for text in pair],
        nets_named,
        hierarchy,
        name_of,
        tops,
        misses,
        black_box,
        held,
        blocks=blocks,
    )
    out.nets = [(found[2 * i], found[2 * i + 1]) for i in range(len(pairs))]
    for i, text in misses:
        key = (pairs[i // 2], text)
        out.misses.append(key)
        if (i, text) in held:
            out.ambiguous[key] = held[(i, text)]
    return out


def implied_roots(
    pairs: Iterable[ImpliesNets],
    view: AliasView,
    name_of: Callable[[str], str],
    objects: SdcObjects,
) -> dict[str, set[str]]:
    """Reset root -> the roots in *view* whose assertion asserts it, by the
    ``[rdc] implies`` pairs (#823; :func:`same_clock_roots` of their nets)."""
    out: dict[str, set[str]] = defaultdict(set)
    for asserting, asserted in pairs:
        sources = {r for net in asserting for r in same_clock_roots(view, net, name_of, objects)}
        for net in asserted:
            for root in same_clock_roots(view, net, name_of, objects):
                out[root] |= sources - {root}
    return {root: found for root, found in out.items() if found}


def _named_bits(net: str, select: str) -> str:
    return bit_id(net, select) if select else net


def same_clock_roots(
    view: AliasView, net: SameClockNet, name_of: Callable[[str], str], objects: SdcObjects
) -> set[str]:
    """The alias roots in *view* of the per-instance copies (#180) of a
    ``[cdc] same_clock`` net (#248) that its pattern's path names: a copy
    whose instance path does not end like the pattern's path (instance
    name globs, compared from the leaf up as far as both go) is another
    instance of the module (``u_cpu_pll_sub`` for ``u_pll_sub/core_clk``).
    A path of instance ids (#416) is compared by id; where it names some
    elements of an array or loop the analysis does not split, it names no
    copy (as :meth:`SdcObjects.roots` with *strict*). An SDC generated
    clock's object (:class:`ClockObject`, #413) is read by *objects*, those
    of *view*."""
    if isinstance(net, ClockObject):
        return objects.roots(*net, strict=True)
    node, path = net[:2]
    node, select = split_bit_id(node)
    by_id = len(net) > 2
    part = by_id and any(ELEM_SEP in inst for inst in path)
    if view.contexts is None:
        return set() if part else {view.find(bit) for bit in view.bits_of(node, select)}
    out: set[str] = set()
    for copy in view.contexts.copies(node):
        ctx = ctx_path(copy)
        if ctx is None and part:
            continue
        if ctx is not None and by_id:
            n = min(len(ctx), len(path))
            if not _ends_with(ctx[len(ctx) - n :], path[len(path) - n :]) or any(
                ELEM_SEP in inst for inst in path[: len(path) - n]
            ):
                continue
        elif ctx is not None and path:
            n = min(len(ctx), len(path))
            insts = [step_id(inst) for inst in ctx[len(ctx) - n :]]
            names = [name_of(inst) for inst in insts]
            vhdl = [inst in view.contexts.vhdl for inst in insts]  # #423
            if not all(map(sdc_step_matches, names, path[len(path) - n :], vhdl)):
                continue
        out.update(view.find(bit) for bit in view.bits_of(copy, select))
    return out


#: The ``create_generated_clock`` source nets of each generated clock
#: (#311): CLOCK id -> the nets its ``-source`` objects name
#: (:func:`generated_source_nets`).
GeneratedSources = dict[str, list[ClockObject]]

#: Why a generated clock's master is not known (#311), by ``reason``: its
#: ``-source`` objects carry no clock (or it has none), its
#: ``-master_clock`` names no clock, or its masters are generated clocks
#: whose own chain never reaches a ``create_clock`` (a loop).
GENERATED_REASONS = {
    "source": "its -source objects carry no clock",
    "master_clock": "its -master_clock names no clock",
    "chain": "its master chain never reaches a create_clock",
}

#: One generated clock whose master is not known (#311): ``(name, file,
#: line, reason, the -source patterns that name no net)``
#: (:data:`GENERATED_REASONS`, :func:`unplaced_sources`).
GeneratedMiss = tuple[str, str, int, str, tuple[str, ...]]


def includes_generated(
    tc_id: str, attrs: Mapping[str, Any], inactive: SdcInactive = NO_INACTIVE
) -> bool:
    """True for TIMING_CONSTRAINT *tc_id* / *attrs* with a ``get_clocks
    -include_generated_clocks`` object that is read (#311): the command's
    guard holds and, for a ``set_clock_groups``, so does the guard of a
    group with such an object (*inactive*, #283, #325). Shared by both
    builders."""
    if tc_id in inactive.nodes or not attrs.get("include_generated_clocks"):
        return False
    if attrs.get("set_type") == "clock_groups":
        return any(group_generated(attrs, tc_id, inactive))
    return True


def group_generated(attrs: Mapping[str, Any], tc_id: str, inactive: SdcInactive) -> list[list[str]]:
    """Per active group of a ``set_clock_groups`` (:func:`active_groups`),
    the clocks named with ``-include_generated_clocks`` (#311)."""
    flagged = [list(map(str, p)) for p in attrs.get("include_generated_clocks") or ()]
    n = len(attrs.get("groups") or ())
    flagged = (flagged + [[] for _ in range(n)])[:n]
    off = inactive.groups.get(tc_id) or frozenset()
    return [pats for i, pats in enumerate(flagged) if i not in off]


def false_path_generated(attrs: Mapping[str, Any]) -> set[tuple[str, str]]:
    """The ``(role, pattern)`` clock objects of a ``set_false_path`` named
    with ``-include_generated_clocks`` (#311)."""
    return {(str(r), str(p)) for r, p in attrs.get("include_generated_clocks") or ()}


@dataclass
class GeneratedObjects:
    """The objects of the generated clocks of an SDC (#413), as pass 2 bound
    them: a register's output pin, a flattened or Quartus name, an array
    element or a generate scope resolves for a ``-source`` object as for a
    clock's own. Built by :func:`generated_objects`."""

    #: CLOCK id -> its attrs.
    attrs: dict[str, Mapping[str, Any]] = field(default_factory=dict)
    #: CLOCK id -> the patterns of its own objects that matched something.
    own: dict[str, set[str]] = field(default_factory=dict)
    #: ``(CLOCK id, whether the object is a -source, pattern)`` -> its nets.
    nets: dict[tuple[str, bool, str], set[ClockObject]] = field(default_factory=dict)


def generated_objects(
    clocks: Iterable[tuple[str, Mapping[str, Any]]],
    edges: Iterable[tuple[str, str, ClockObject, bool]],
    black_box: BlackBoxLookup,
) -> GeneratedObjects:
    """The :class:`GeneratedObjects` of the generated clocks *clocks* ``(id,
    attrs)`` (#413), from their CONSTRAINS *edges* ``(id, role, object,
    whether it is a PORT/SIGNAL)`` and the pins of black-box cells their
    objects name (#271). Shared by both builders."""
    out = GeneratedObjects(attrs=dict(clocks))
    for clock, role, obj, is_net in edges:
        source = role == MASTER_SOURCE_ROLE
        if not source:
            out.own.setdefault(clock, set()).add(obj.pattern)
        clock_pin = register_pin(obj.pattern) in REGISTER_SOURCE_PINS
        if source and clock_pin:  # #533
            obj = obj._replace(query=_CLOCK_OF.get(obj.query, obj.query))
        if is_net:
            out.nets.setdefault((clock, source, obj.pattern), set()).add(obj)
    for key in ("objects", "sources"):
        source = key == "sources"
        for clock, pattern, box in black_box_objects(out.attrs.items(), black_box, key):
            if not source:
                out.own.setdefault(clock, set()).add(pattern)
            out.nets.setdefault((clock, source, pattern), set()).add(
                ClockObject(box.net, box.query, pattern, box.via)
            )
    return out


def placed_objects(
    found: Iterable[ClockObject],
    hierarchy: Callable[[], Hierarchy],
    name_of: Callable[[str], str],
    tops: Iterable[str] = (),
    roots: bool = False,
    ambiguous: dict[tuple[str, str], list[str]] | None = None,
) -> list[ClockObject]:
    """The nets of *found*, those pass 2 bound one generated-clock object to
    (#413), that the object may name (:func:`case_analysis_ties`): pass 2
    resolves a bare name on every unit that declares it, and it names the
    top-level one's net. Which copy of a net a path names is read per view
    (:meth:`SdcObjects.roots`). Shared by both builders."""
    found = sorted(found)
    hits = case_analysis_ties(
        [
            (
                "",
                _REGISTER_OF.get(o.query, o.query),
                o.pattern,
                o.net,
                "",
                o.via,
            )
            for o in found
        ],
        hierarchy,
        name_of,
        tops,
        ambiguous=ambiguous,
        roots=roots,
    )
    return [o for o in found if o.net in hits]


def object_roots(found: Iterable[ClockObject], objects: SdcObjects) -> dict[ClockObject, set[str]]:
    """The alias roots of the copies each of *found*, the objects of one
    generated clock, names (:meth:`SdcObjects.roots`, strict). A ``-source``
    clock pin that fits registers of several clocks (``{*/div_reg/CK}``) does
    not say which is the master, so it names none (#533); one that names a
    register of each of several top-level units names the clock of each."""
    out = {obj: objects.roots(*obj, strict=True) for obj in found}
    clocks: dict[str, set[str]] = defaultdict(set)
    for obj, roots in out.items():
        if obj.query in _REGISTER_OF and objects.names_registers(obj.pattern):
            clocks[obj.pattern] |= roots
    for obj in out:
        if obj.query in _REGISTER_OF and len(clocks.get(obj.pattern, ())) > 1:
            out[obj] = set()
    return out


def generated_source_nets(
    generated: GeneratedObjects,
    hierarchy: Callable[[], Hierarchy],
    name_of: Callable[[str], str],
    tops: Iterable[str] = (),
) -> GeneratedSources:
    """The source nets of each clock of *generated* (#311), read like the
    clock's own objects (#413): as pass 2 bound them, an ambiguous bare name
    only on a top-level unit. Shared by both builders."""
    tops = list(tops)
    out: GeneratedSources = {}
    for (clock, source, _pattern), found in sorted(generated.nets.items()):
        if source and (nets := placed_objects(found, hierarchy, name_of, tops, roots=True)):
            out.setdefault(clock, []).extend(nets)
    return out


#: One ``-source`` object of a generated clock that matches no net (#533):
#: ``(clock name, pattern, file, line)``.
SourceMiss = ClockDecl


def source_misses(
    generated: GeneratedObjects,
    place: Callable[[str], tuple[str, str, int]],
    hierarchy: Callable[[], Hierarchy],
    name_of: Callable[[str], str],
    tops: Iterable[str],
    said: Iterable[GeneratedMiss],
) -> list[SourceMiss]:
    """The ``-source`` objects of the clocks of *generated* that match no net
    (#533), read as :func:`generated_source_nets` does. Left out are those of a
    clock that is its source's own, which are members of its group (#250), and of
    one *said* to have no master. Shared by both builders."""
    known = {(name, file, line) for name, file, line, *_rest in said}
    out: set[SourceMiss] = set()
    for clock, attrs in generated.attrs.items():
        name, file, line = place(clock)
        if is_sdc_same_clock(attrs) or (name, file, line) in known:
            continue
        for pattern in map(str, attrs.get("sources") or ()):
            found = generated.nets.get((clock, True, pattern), ())
            if not placed_objects(found, hierarchy, name_of, tops, roots=True):
                out.add((name, pattern, file, line))
    return sorted(out)


def unplaced_sources(
    attrs: Mapping[str, Any], nets: Iterable[ClockObject], objects: SdcObjects
) -> tuple[str, ...]:
    """The ``-source`` patterns of the generated clock with *attrs* that
    name no net copy (#413); *nets* are its source nets
    (:func:`generated_source_nets`)."""
    placed = {o.pattern for o, roots in object_roots(nets, objects).items() if roots}
    return tuple(p for p in map(str, attrs.get("sources") or ()) if p not in placed)


@dataclass(frozen=True)
class GeneratedClocks:
    """The generated-clock chains of an SDC (#311): which clocks each clock
    is the master of, resolved in one alias view. ``get_clocks
    -include_generated_clocks NAME`` matches NAME and every clock generated
    from it, directly or through a chain of generated clocks. Shared by
    both builders."""

    #: CLOCK id -> the generated clock ids it is a master of.
    children: Mapping[str, frozenset[str]]
    #: The generated clock ids whose chain reaches a ``create_clock``.
    resolved: frozenset[str]
    #: CLOCK name -> ids.
    by_name: Mapping[str, frozenset[str]]
    #: CLOCK id -> the alias roots of its own nets.
    roots: Mapping[str, frozenset[str]]
    #: ``(generated clock id, reason)`` of those whose master is not known.
    unresolved: tuple[tuple[str, str], ...] = ()

    def generated_from(self, ids: Iterable[str]) -> set[str]:
        """The resolved generated clocks reached from *ids* (not *ids*
        themselves unless a chain loops back), cycle-safe."""
        seen: set[str] = set()
        todo = list(ids)
        while todo:
            for child in self.children.get(todo.pop(), ()):
                if child not in seen:
                    seen.add(child)
                    todo.append(child)
        return seen & self.resolved

    def roots_from(self, ids: Iterable[str]) -> set[str]:
        """The alias roots of the clocks generated from *ids*."""
        return set().union(*(self.roots.get(c, frozenset()) for c in self.generated_from(ids)))

    def roots_named(self, names: Iterable[str]) -> set[str]:
        """The alias roots of the clocks generated from the clocks named *names*."""
        return self.roots_from(i for n in names for i in self.by_name.get(n, ()))


#: No ``-include_generated_clocks`` object (#311).
NO_GENERATED = GeneratedClocks({}, frozenset(), {}, {})


def generated_clocks(
    clocks: Iterable[tuple[str, str, Mapping[str, Any]]],
    own_roots: Mapping[str, set[str]],
    source_roots: Mapping[str, set[str]],
) -> GeneratedClocks:
    """The :class:`GeneratedClocks` of *clocks* ``(id, name, attrs)`` (#311).

    A generated clock's masters are the clocks its ``-master_clock`` names
    when given, else every other clock defined on a net its ``-source``
    objects resolve to (*source_roots*, alias roots in the view of
    *own_roots*), across SDC files. It is resolved when a chain of masters
    reaches a ``create_clock``; one that is not (an unknown source, an
    unknown ``-master_clock``, or a loop) is never added and is listed in
    :attr:`GeneratedClocks.unresolved`. Shared by both builders."""
    rows = sorted((str(i), str(n), a) for i, n, a in clocks)
    by_name: dict[str, set[str]] = defaultdict(set)
    on_root: dict[str, set[str]] = defaultdict(set)
    for cid, name, _attrs in rows:
        by_name[name].add(cid)
        for root in own_roots.get(cid, ()):
            on_root[root].add(cid)
    masters: dict[str, set[str]] = {}
    unresolved: dict[str, str] = {}
    resolved: set[str] = set()
    for cid, _name, attrs in rows:
        if not attrs.get("generated"):
            resolved.add(cid)
            continue
        master = attrs.get("master_clock")
        if master:
            found = set(by_name.get(str(master), ())) - {cid}
            reason = "master_clock"
        else:
            found = set().union(*(on_root.get(r, set()) for r in source_roots.get(cid, ())))
            found.discard(cid)
            reason = "source"
        if found:
            masters[cid] = found
        else:
            unresolved[cid] = reason
    roots_ = {cid: frozenset(own_roots.get(cid, ())) for cid, _n, _a in rows}
    changed = True
    while changed:
        changed = False
        for cid, found in masters.items():
            if cid not in resolved and found & resolved:
                resolved.add(cid)
                changed = True
    for cid in masters:
        if cid not in resolved:
            unresolved[cid] = "chain"
    children: dict[str, set[str]] = defaultdict(set)
    for cid, found in masters.items():
        for m in found:
            children[m].add(cid)
    return GeneratedClocks(
        {m: frozenset(c) for m, c in children.items()},
        frozenset(c for c in resolved if c in masters),
        {n: frozenset(i) for n, i in by_name.items()},
        roots_,
        tuple(sorted(unresolved.items())),
    )


def generated_source_roots(sources: GeneratedSources, objects: SdcObjects) -> dict[str, set[str]]:
    """The alias roots, in the view of *objects*, of the net copies each
    generated clock's ``-source`` objects name (#311, #413)."""
    return {
        cid: set().union(*object_roots(nets, objects).values()) for cid, nets in sources.items()
    }


def generated_misses(
    gen: GeneratedClocks,
    decl_of: Callable[[str], tuple[str, str, int]],
    unplaced: Callable[[str], tuple[str, ...]],
) -> list[GeneratedMiss]:
    """The :data:`GeneratedMiss` of each generated clock of *gen* whose
    master is not known (#311); *decl_of* gives a clock id's ``(name, file,
    line)``, *unplaced* its :func:`unplaced_sources`."""
    return sorted(
        {
            (*decl_of(cid), reason, unplaced(cid) if reason == "source" else ())
            for cid, reason in gen.unresolved
        }
    )


def same_clock_classes(
    group_nets: Iterable[Iterable[SameClockNet]],
    view: AliasView,
    name_of: Callable[[str], str],
    objects: SdcObjects,
) -> tuple[dict[str, str], list[set[str]]]:
    """``(root -> class, roots per group)`` of the ``[cdc] same_clock``
    groups (#248) in *view*: the alias roots of a group's nets
    (:func:`same_clock_roots`) are one class; groups sharing a root are one
    class too. Two domains are one clock when both have a class and it is
    the same."""
    uf = _UnionFind()
    per_group: list[set[str]] = []
    for nets in group_nets:
        roots: set[str] = set()
        for net in nets:
            roots |= same_clock_roots(view, net, name_of, objects)
        per_group.append(roots)
        ordered = sorted(roots)
        for root in ordered[1:]:
            uf.union(ordered[0], root)
    return {r: uf.find(r) for roots in per_group for r in roots}, per_group


def one_clock(classes: Mapping[str, str], a: str, b: str) -> bool:
    """Whether domain roots *a* and *b* are one declared clock (#248)."""
    held = classes.get(a)
    return held is not None and held == classes.get(b)


def domain_roots(index: CdcIndex) -> set[str]:
    """Every clock-domain root a process of *index* is clocked by."""
    roots = {root for root, _conf in index.proc_domain.values()}
    return roots.union(*index.ambiguous_roots.values())


def shape_same_clock(
    index: CdcIndex,
    groups: SameClock,
    name_of: Callable[[str], str],
    rdc_hidden: int = 0,
    labels: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """The ``[cdc] same_clock`` keys of the clock payload (#248), each present
    only when non-empty, appended last: ``same_clock_suppressed_count``, the
    crossings between two domains of one group that are not listed
    (:attr:`CdcIndex.same_clock`), counted per instance path like
    ``cdc_suspect_count``, so the two add up to the count without the
    declaration; ``rdc_same_clock_suppressed_count``, likewise the (reset,
    launcher, domain pair) reset-domain crossings (*rdc_hidden*);
    ``same_clock_group_count`` and ``same_clock``, the declared groups (at
    most :data:`MAX_SAME_CLOCK_GROUPS`), each ``{clocks, domain_count,
    domains}``: its patterns, how many clock domains (per instance path)
    they matched, and those domains as the CDC list names them (the first
    :data:`MAX_SAME_CLOCK_DOMAINS`; absent when none). The configured
    groups come first, then the ones SDC generated clocks declare
    (:attr:`CdcIndex.sdc_same_clock`, #250), which alone carry
    ``"source": "sdc"``. Shared by both builders."""
    out: dict[str, Any] = {}
    if index.same_clock:
        out["same_clock_suppressed_count"] = len(index.same_clock)
    if rdc_hidden:
        out["rdc_same_clock_suppressed_count"] = rdc_hidden
    every = [*groups, *index.sdc_same_clock]
    if every:
        rows: list[dict[str, Any]] = []
        for i, group in enumerate(every):
            roots = index.same_clock_roots[i] if i < len(index.same_clock_roots) else []
            names = sorted({display_name(r, name_of, labels) for r in roots})
            row: dict[str, Any] = {"clocks": group, "domain_count": len(set(roots))}
            if names:
                row["domains"] = names[:MAX_SAME_CLOCK_DOMAINS]
            if i >= len(groups):
                row["source"] = "sdc"
            rows.append(row)
        out["same_clock_group_count"] = len(rows)
        out["same_clock"] = rows[:MAX_SAME_CLOCK_GROUPS]
    return out


def apply_same_clock(
    index: CdcIndex,
    group_nets: list[list[SameClockNet]],
    view: AliasView,
    name_of: Callable[[str], str],
    objects: SdcObjects,
) -> dict[str, str]:
    """Record the ``[cdc] same_clock`` groups' nets and matched domain roots
    in *index* (#248); the root -> class map for :func:`one_clock`."""
    classes, per_group = same_clock_classes(group_nets, view, name_of, objects)
    domains = domain_roots(index)
    index.same_clock_nets = [list(nets) for nets in group_nets]
    index.same_clock_roots = [sorted(roots & domains) for roots in per_group]
    return classes


def add_sdc_same_clock(
    index: CdcIndex,
    configured: list[list[SameClockNet]],
    declared: SdcSameClock,
    view: AliasView,
    name_of: Callable[[str], str],
    objects: SdcObjects,
    misses: list[tuple[int, str]],
    ambiguous: dict[tuple[int, str], list[str]],
) -> dict[str, str]:
    """:func:`apply_same_clock` of the *configured* groups' nets, then the
    ones SDC declares (*declared*, #250), whose misses are added to *misses*
    and *ambiguous* under their index past the configured groups. Shared by
    both builders."""
    n = len(configured)
    misses += [(n + i, pattern) for i, pattern in declared.misses]
    ambiguous.update({(n + i, p): units for (i, p), units in declared.ambiguous.items()})
    nets = [*configured, *declared.nets]
    return apply_same_clock(index, nets, view, name_of, objects) if nets else {}


def generated_masters(
    generated: GeneratedObjects,
    view: AliasView,
    objects: SdcObjects,
    hierarchy: Callable[[], Hierarchy],
    name_of: Callable[[str], str],
    tops: Iterable[str] = (),
) -> dict[str, set[str | None]]:
    """The alias root of each net SDC puts a generated clock on -> those of the
    clock's ``-source`` nets, ``None`` for one that is not known (#625). The
    objects are read as for :func:`sdc_same_clock`; the clock may be on any net
    of an object that names no copy. Shared by both builders."""
    tops = list(tops)
    named: dict[tuple[str, bool], set[str | None]] = defaultdict(set)
    for (clock, source, _pattern), found in sorted(generated.nets.items()):
        roots: set[str | None] = set()
        for obj in placed_objects(found, hierarchy, name_of, tops):
            roots |= objects.roots(*obj, strict=True)
        if not roots:
            roots = {None} if source else {r for obj in found for r in view.roots_of(obj.net)}
        named[clock, source] |= roots
    out: dict[str, set[str | None]] = defaultdict(set)
    for clock, attrs in sorted(generated.attrs.items()):
        masters = set(named.get((clock, True), ()))
        read = {pattern for held, source, pattern in generated.nets if held == clock and source}
        if (
            not masters
            or attrs.get("other_sources")
            or any(str(p).strip() not in read for p in attrs.get("sources") or ())
        ):
            masters.add(None)
        for root in named.get((clock, False), ()):
            if root is not None:
                out[root] |= masters
    return out


def element_reads(
    design: Design,
    index: CdcIndex,
    view: AliasView,
    name_of: Callable[[str], str],
    classes: Mapping[str, str],
    masters: Mapping[str, set[str | None]],
    facts: Facts,
) -> ElementReads:
    """What tells the one element of a wide register that crosses (#548).
    Two domains of one declared clock (*classes*, #248) capture as one; a clock
    generated by SDC is made of its *masters* (#625, :func:`generated_masters`)."""
    ctx = view.contexts

    def pairs(inst: str, formal: str, actual: str) -> list[tuple[str, str]]:
        return [(formal, actual)] if ctx is None else ctx.pairs([(inst, formal, actual, 1.0)])

    gates: dict[str, list[tuple[str, frozenset[str]]]] = defaultdict(list)
    for proc, lhs, terms, _conf in view.gates:
        gates[proc].append((view.find(lhs), frozenset(view.find(term) for term in terms)))

    def selects(proc: str) -> frozenset[str]:
        held = facts.proc(proc)
        values: dict[str, set[str]] = defaultdict(set)
        for select, value, _names in held.select_drops if held is not None else ():
            values[select].add(value)
        return frozenset(select for select, picks in values.items() if {"0", "1"} <= picks)

    @functools.cache
    def members() -> dict[str, list[str]]:
        out: dict[str, list[str]] = defaultdict(list)
        for net in view.uf.nodes():
            out[view.find(net)].append(net)
        return out

    return ElementReads(
        design,
        index,
        base_id,
        name_of,
        view.find,
        view.roots_of,
        view.copy_instances,
        pairs,
        view.unlinked,
        lambda a, b: a == b or one_clock(classes, a, b),
        lambda net: gate.clock_id if (gate := view.gated_of(net)) is not None else None,
        view.gates_of,
        members,
        gates,
        masters,
        selects,
    )


class GraphDesign:
    """:class:`~hdl_kgraph.graph.elements.Design` over a materialised graph."""

    def __init__(self, g: nx.MultiDiGraph) -> None:
        self._g = g
        self._by_name: dict[str, list[Decl]] | None = None
        self._bodies: dict[str, list[Decl]] | None = None

    def named(self, name: str) -> list[Decl]:
        if self._by_name is None:
            self._by_name = defaultdict(list)
            for nid, d in self._g.nodes(data=True):
                self._by_name[d["name"]].append(
                    decl_from(
                        nid,
                        d["kind"].value,
                        d["name"],
                        d["qualified_name"],
                        d["file"],
                        d["language"].value,
                        d["attrs"],
                        d.get("unit") or d["file"],
                    )
                )
        return self._by_name.get(name, [])

    def imports(self, scope: str) -> list[tuple[str, str]]:
        return [
            (str(self._g.nodes[package]["name"]), str(d["attrs"].get("symbol") or "*"))
            for _u, package, d in self._g.out_edges(scope, data=True)
            if d["kind"] is EdgeKind.IMPORTS
        ]

    def uses(self, unit: str) -> list[tuple[str, str]]:
        return [
            (package, str(d["attrs"].get("symbol") or "all"))
            for _u, package, d in self._g.out_edges(unit, data=True)
            if d["kind"] is EdgeKind.USES_PACKAGE
        ]

    def architectures(self, entity: str) -> list[Decl]:
        if self._bodies is None:
            self._bodies = defaultdict(list)
            self.named("")
            for held in (self._by_name or {}).values():
                for d in held:
                    if d.kind is NodeKind.ARCHITECTURE:
                        self._bodies[str(d.attrs.get("of_entity"))].append(d)
        return self._bodies.get(entity, [])

    def instances(self, unit: str) -> set[str]:
        g = self._g
        units = {n for n, d in g.nodes(data=True) if d["qualified_name"] == unit}
        return {
            u
            for n in units
            for u, _n, d in g.in_edges(n, data=True)
            if d["kind"] is EdgeKind.INSTANTIATES and not u.startswith("elab:")
        }

    def overrides(self, unit: str) -> list[list[Any]]:
        held = [self._g.nodes[u]["attrs"] for u in self.instances(unit)]
        return [overrides_of(attrs.get("param_overrides"), attrs.get("cut")) for attrs in held]

    def port_reads(self) -> Iterator[PortRead]:
        for inst, net, d in _edges(self._g, EdgeKind.READS):
            attrs = d["attrs"]
            if attrs.get("derived") == "connects":
                held = self._g.nodes[inst]["attrs"]
                name = str(self._g.nodes[net]["name"])
                rest = (attrs.get("expr_text"), attrs.get("select"), held.get("array"))
                for formal in _formal_ports(self._g, inst, str(attrs.get("via_port", ""))):
                    yield port_read_from(
                        inst, formal, net, name, *rest, held.get("cut"), held.get("loop_vars")
                    )

    def odd_connections(self) -> Iterator[tuple[str, str]]:
        for inst, port, d in _edges(self._g, EdgeKind.CONNECTS):
            dst, src, attrs = self._g.nodes[port], self._g.nodes[inst], d["attrs"]
            held = dst["attrs"]
            row = odd_connection(
                src["qualified_name"],
                src["name"],
                attrs.get("expr_text"),
                attrs.get("port_name"),
                (dst["kind"].value, held.get("unresolved"), held.get("direction")),
            )
            if row is not None:
                yield row

    def connections(self) -> Iterator[tuple[str, str, Any]]:
        for inst, port, d in _edges(self._g, EdgeKind.CONNECTS):
            if not inst.startswith("elab:"):
                yield inst, port, d["attrs"].get("expr_text")

    def parameters(self, unit: str) -> Iterator[tuple[str, dict[str, Any]]]:
        for _n, d in self._g.nodes(data=True):
            name = str(d["name"])
            if d["kind"] is NodeKind.PARAMETER and decl_scope(d["qualified_name"], name) == unit:
                yield name, d["attrs"]

    def nets(self, scope: str) -> list[str]:
        return [
            n
            for n, d in self._g.nodes(data=True)
            if d["kind"] in (NodeKind.SIGNAL, NodeKind.PORT)
            and decl_scope(d["qualified_name"], d["name"]) == scope
        ]

    def all_nets(self) -> Iterator[tuple[str, str, str]]:
        for n, d in self._g.nodes(data=True):
            if d["kind"] in (NodeKind.SIGNAL, NodeKind.PORT):
                yield n, str(d["qualified_name"]), str(d["name"])

    def unseen(self) -> Iterator[tuple[str, Any, Any, Any]]:
        for _n, d in self._g.nodes(data=True):
            found = [d["attrs"].get(key) for key in UNSEEN_ATTRS]
            if any(found):
                yield str(d["qualified_name"]), found[0], found[1], found[2]

    def uncertain(self) -> tuple[bool, bool]:
        nodes = [d for _n, d in self._g.nodes(data=True)]
        return (
            any(d["attrs"].get("defparam") for d in nodes),
            any(d["kind"] is NodeKind.PACKAGE and d["attrs"].get("unresolved") for d in nodes),
        )


def cdc_suspects(
    g: nx.MultiDiGraph, view: AliasView | None = None, tops: Iterable[str] = ()
) -> list[CdcSuspect]:
    """Signals driven in one domain and read by a process in another
    (:func:`cdc_report` without its :class:`CdcIndex`)."""
    return cdc_report(g, view, tops)[0]


def cdc_report(
    g: nx.MultiDiGraph,
    view: AliasView | None = None,
    tops: Iterable[str] = (),
    static: Iterable[str] = (),
    same_clock: Iterable[Iterable[str]] = (),
    async_groups: str = DEFAULT_ASYNC_GROUPS,
    taken: Compile | None = None,
    apart: Iterable[str] = (),
    reset_mode: str = DEFAULT_RESET_READS,
    quasi_static: Iterable[str] = (),
    clock_cells: Sequence[ClockCell] = (),
    implies: Sequence[tuple[str, str]] = (),
) -> tuple[list[CdcSuspect], CdcIndex]:
    """Signals driven in one domain and read by a process in another, plus the
    :class:`CdcIndex` they came from (its ``ambiguous`` processes were skipped).

    A crossing an SDC constraint declares safe (``set_clock_groups
    -asynchronous`` / ``set_false_path``) is still returned, flagged
    ``declared_safe`` — the report partitions it out of the active list (M10).
    A crossing inside a per-instance copy (#180) names its instance path.
    The nets an SDC ``set_case_analysis`` ties hand no domain on (#222); the
    crossings that hides are counted in :attr:`CdcIndex.static`. *static* is
    the ``[cdc] static`` config list (#237), tied like those. *same_clock* is
    the ``[cdc] same_clock`` list (#248): a crossing between two domains of
    one group is not returned, unless declared safe; it is kept in
    :attr:`CdcIndex.same_clock` after the classification, so every other
    crossing reads exactly as without the declaration. A generated clock SDC
    declares its source's own clock (#250, :func:`sdc_same_clock`) is
    one more group (:attr:`CdcIndex.sdc_same_clock`). *async_groups* is the
    ``[cdc] async_groups`` mode (#276, :func:`sdc_verdict`): by default an
    unsynchronized crossing between clocks SDC declares asynchronous is
    listed, flagged ``declared_async``, not declared safe. *taken* is the
    compile of *view* (#639, :func:`clock_view`), *apart* the shared cells
    to analyse per instance from the start (#656, :attr:`CdcIndex.apart`).
    *reset_mode* is the ``[cdc] reset_reads`` mode (#820): ``"rdc"`` leaves
    a net read only as a process's asynchronous reset test out of the CDC
    list (:func:`reset_test_reads`). *clock_cells* is the ``[cdc] clock_cells``
    list (#819, :func:`cell_gates`): an instance of a cell it declares passes its
    input clock to its output. *implies* is the ``[rdc] implies`` list (#823): its
    nets go to :attr:`CdcIndex.implies_nets` for the RDC report.
    """
    tops = list(tops)
    static = list(static)
    groups = same_clock_groups(same_clock)
    # The SDC facts whose guard fails (#283) are not read: *g* without them.
    # Nor do their objects expand a module per instance (#296).
    inactive = graph_sdc_inactive(g, tops)
    taken = taken or graph_compiles(g).default
    view = view or clock_view(g, inactive, taken)
    sdc = sdc_active(g, inactive)
    # The generated clocks' source nets, for -include_generated_clocks (#311).
    sources = graph_generated_sources(sdc, tops, inactive)
    constraints, constraint_edges = graph_constraint_objects(sdc)
    # The top-level get_ports matches, for a lone misdirected one (#347).
    top = top_ports(
        constraints,
        constraint_edges,
        lambda: GraphHierarchy(g),
        lambda n: str(g.nodes[n]["name"]),
        tops,
        graph_port_bindings(g),
    )
    black_box = graph_black_box_nets(g, inactive)

    def rows(kind: EdgeKind, whole: bool = False) -> list[tuple[str, str, float]]:
        return [
            (u, v, d["confidence"])
            for u, v, d in process_edges(g, kind)
            if not (whole and d["attrs"].get("part"))
        ]

    def name_of(node_id: str) -> str:
        return str(g.nodes[node_id]["name"])

    def qual_of(node_id: str) -> str:
        data = g.nodes.get(node_id) or {}
        return str(data.get("qualified_name") or data.get("name") or node_id)

    def sdc_place(node_id: str) -> tuple[str, str, int]:
        data = g.nodes[node_id]
        return str(data["name"]), str(data.get("file") or ""), int(data["line_span"][0])

    from hdl_kgraph.graph import shared_cells, synchronizers, ties

    def node_facts(node_id: str, key: str) -> tuple[str, dict[str, Any]] | None:
        data = g.nodes.get(node_id)
        if not data:
            return None
        head = data["language"].value if key == "language" else str(data["name"])
        return head, data.get("attrs") or {}

    facts = synchronizers.MappingFacts(
        lambda n: node_facts(n, "language"), lambda n: node_facts(n, "name")
    )
    in_blocks = functools.cache(lambda: graph_block_nets(g, name_of, tops))
    # Input ports an SDC set_input_delay -clock launches in its clock (#822).
    delay_clocked, delay_drives = input_delay_launchers(
        graph_input_delays(sdc), graph_clock_object_refs(sdc), graph_port_directions(g)
    )
    clocked = rows(EdgeKind.CLOCKED_BY) + delay_clocked
    # With `[cdc] reset_reads = "rdc"`, a net read only as the process's own
    # asynchronous reset test is left to the RDC view (#820).
    reset_tests = reset_test_reads(graph_reset_uses(g)) if reset_mode == "rdc" else set()
    reads = [r for r in rows(EdgeKind.READS) if (r[0], r[1]) not in reset_tests]
    drives = rows(EdgeKind.DRIVES) + delay_drives
    resets_whole = rows(EdgeKind.RESETS, whole=True)
    case_refs = graph_case_analysis_refs(sdc, black_box) + (
        config_case_refs(static, graph_nets_named(g), black_box=black_box, blocks=in_blocks)
        if static
        else []
    )

    from hdl_kgraph.graph.bit_reach import BitReach
    from hdl_kgraph.graph.shapes import Shapes
    from hdl_kgraph.graph.tie_bits import tie_bits
    from hdl_kgraph.graph.tie_copies import OpenNets

    bindings = bit_bindings(taken.bindings(alias_bindings(g)), view.bits)
    linked = [
        *taken.bindings(select_bindings(g)),
        *expression_operands(taken.expressions(expression_bindings(g))),
    ]
    # The modules with a tied net on some instances only (#657).
    named: dict[str, set[Naming]] = {}
    bit_facts = GraphBitFacts(g)
    shapes = functools.cache(lambda: Shapes(bit_facts.design, bit_facts.names))
    case_values = {ref[0]: ref[4] for ref in case_refs}
    first = case_analysis_ties(case_refs, lambda: GraphHierarchy(g), name_of, tops, named=named)
    scope = ties.tie_scope(
        named,
        bindings,
        linked,
        lambda: GraphHierarchy(sdc),
        name_of,
        lambda: graph_port_directions(g),
        tie_bits(first, named, case_values, shapes),
        OpenNets(lambda: graph_sourceless_pins(g), lambda: GraphHierarchy(g)),
    )
    if ties.apart(scope.modules, view):
        view = clock_view(g, inactive, taken, scope.modules)
    # A declared clock cell passes its input clock to its output (#819).
    celled, cell_misses = cell_gates(clock_cells, cell_pins(g, clock_cells))
    if celled:
        view = clock_view(g, inactive, taken, scope.modules, celled)
    # A clock mux whose select is tied passes the clock it picks (#819).
    pins = [n for n, by in named.items() if scope.pin(n, by)]
    held = ties.Ties(first, pins, scope).held(view).roots
    tied = tied_muxes(view, taken.driving(assign_muxes(g)), held)
    muxed = (*celled, *tied)
    if tied:
        view = clock_view(g, inactive, taken, scope.modules, muxed)

    reach: list[BitReach] = []

    def reach_of(index: CdcIndex, view: AliasView) -> BitReach:
        if not reach:
            reach.append(BitReach(bit_facts, index, view, facts))
        return reach[0].again(index, view)

    def analyse(view: AliasView) -> shared_cells.Analysis:
        half_ids: set[str] = set()
        matched: set[tuple[str, str]] = set()
        case_ambiguous: dict[tuple[str, str], list[str]] = {}
        safe = _declared_safe_crossings(
            g, view, inactive, sources=sources, uncovered=half_ids, top=top, shapes=shapes
        )
        objects = SdcObjects(view, lambda: GraphHierarchy(sdc), name_of, black_box)
        namings: dict[str, set[Naming]] = {}
        unread: set[tuple[str, str]] = set()
        tied = case_analysis_ties(
            case_refs,
            lambda: GraphHierarchy(g),
            name_of,
            tops,
            matched,
            case_ambiguous,
            narrow=objects.tied,
            named=namings,
        )
        crossings, index = cdc_analysis(
            view,
            clocked,
            reads,
            drives,
            resets_whole,
            ties.Ties(
                tied,
                (n for n, by in namings.items() if scope.pin(n, by)),
                scope,
                tie_bits(tied, namings, case_values, shapes, unread),
                reach_of,
                unread,
            ),
            facts,
            defer=True,
            tops=tops,
        )
        bits = safe.paths.reach = reach_of(index, view)
        crossings = synchronizers.refine_crossings(index, crossings, facts, base_id, bits)
        unheld = ties.not_held(namings, index, matched)
        return shared_cells.Analysis(
            crossings, index, safe, objects, half_ids, matched, case_ambiguous, bits, unheld
        )

    # The modules whose instances the verdicts have to tell apart (#656).
    settled = shared_cells.settle(
        view,
        lambda cells: clock_view(g, inactive, taken, [*scope.modules, *cells], muxed),
        analyse,
        bindings,
        linked,
        facts,
        lambda: GraphHierarchy(g),
        apart,
    )
    view, found = settled.view, settled.analysis
    crossings, index, safe, objects = found.crossings, found.index, found.safe, found.objects
    quasi = quasi_static_nets(  # #827
        quasi_static,
        graph_nets_named(g),
        lambda: GraphHierarchy(g),
        name_of,
        tops,
        view,
        objects,
        black_box,
        in_blocks,
    )
    index.view, index.cells, index.apart = view, settled.cells, settled.apart
    index.count_hidden()
    labels = path_labels(view)

    def instance(node_id: str) -> str | None:
        path = ctx_path(node_id)
        return None if path is None else context_label(path, qual_of, name_of, labels)

    refine_static(index, facts, found.bits)
    # The joint false paths (#314) read each crossing's ends; those they
    # cannot match are noted.
    joint = bool(safe.paths.joint)
    resets = (
        reset_reads(view, rows(EdgeKind.RESETS))
        if joint or safe.paths.hier_pins  # #391: a pin note's flop
        else set()
    )
    undecided = UnsettledPaths()
    cones = synchronizers.launch_cones(index, facts, base_id)
    crossings, waived = timed_launchers(
        index, crossings, safe, resets, cones, undecided, found.bits
    )
    crossings = in_one_compile(index, crossings, apart_branches(g))
    sites = CrossingSites(view, qual_of, name_of, tops)
    generated = graph_generated_objects(sdc, black_box)
    declared = sdc_same_clock(
        generated,
        groups,
        objects,
        lambda: GraphHierarchy(g),
        name_of,
        tops,
    )
    sdc_groups = index.sdc_same_clock = declared.groups
    misses: list[tuple[int, str]] = []
    group_ambiguous: dict[tuple[int, str], list[str]] = {}
    configured = (
        same_clock_nets(
            groups,
            graph_nets_named(g),
            lambda: GraphHierarchy(g),
            name_of,
            tops,
            misses,
            black_box,
            group_ambiguous,
            blocks=in_blocks,
        )
        if groups
        else []
    )
    classes = add_sdc_same_clock(
        index, configured, declared, view, name_of, objects, misses, group_ambiguous
    )
    implied = resolve_implies(
        implies,
        graph_nets_named(g),
        lambda: GraphHierarchy(g),
        name_of,
        tops,
        black_box,
        in_blocks,
    )
    index.implies_nets = implied.nets
    masters = generated_masters(generated, view, objects, lambda: GraphHierarchy(g), name_of, tops)
    elements = element_reads(GraphDesign(g), index, view, name_of, classes, masters, facts)
    syncs, unsyncs = synchronizers.classify_with_reasons(
        index, crossings, facts, base_id, elements, settled.joined, found.bits
    )
    branches = synchronizers.branch_alternatives(crossings, syncs, facts, base_id)
    clock_ambiguous: dict[ClockDecl, list[str]] = {}
    clock_misses = clock_object_misses(
        graph_clock_decls(sdc),
        [*groups, *sdc_groups],
        graph_nets_named(g),
        lambda: GraphHierarchy(g),
        name_of,
        tops,
        decided_box_nets(black_box, objects),
        clock_ambiguous,
        chained_clock_objects(graph_clock_object_refs(sdc), objects)  # #388
        | graph_hierarchical_clock_objects(sdc),
    )
    clock_misses = sorted({*clock_misses, *low_clock_misses(inactive, sdc_place)})
    port_notes = port_object_notes(
        graph_clock_port_refs(sdc),
        objects,
        lambda: GraphHierarchy(g),
        name_of,
        tops,
        set(clock_misses),
    )
    clock_notes = clock_object_notes(
        graph_clock_rows(sdc),
        graph_clock_object_refs(sdc),
        objects,
        clock_patterns_said(graph_black_box_objects(sdc, black_box), misses, port_notes),
        clock_misses,
    )
    case_decls_ = graph_case_decls(sdc)
    constraint_notes = port_object_notes(
        constraint_port_refs(constraints, constraint_edges),
        objects,
        lambda: GraphHierarchy(g),
        name_of,
        tops,
        case_misses(case_decls_, found.matched),
    )
    path_misses = false_path_misses(
        constraints,
        constraint_edges,
        objects,
        graph_black_box_constraint_objects(sdc, black_box),
        set(constraint_notes),
        register_roots(index),
        clocked_processes(index),
        shapes,
    )
    # The crossings waived only through the sub-module matches of a get_ports
    # object that also matches a top-level port (#294).
    mixed = mixed_port_objects(
        constraints,
        constraint_edges,
        lambda: GraphHierarchy(g),
        name_of,
        tops,
        graph_port_bindings(g),
    )
    sub_safe = (
        _declared_safe_crossings(
            g, view, inactive, mixed_port_drops(mixed), sources, top=top, shapes=shapes
        )
        if mixed
        else safe
    )
    sub_safe.paths.reach = found.bits
    all_waived: list[tuple[Crossing, bool]] = []
    index.sdc_inactive = inactive
    index.generated_sources = sources
    index.sdc_top_ports = top
    suspects: list[CdcSuspect] = []
    listed: list[FeedKey] = []  # #518
    cells = shared_cells.launch_names(crossings, index, view, GraphHierarchy(g), qual_of, instance)
    registers = crossing_register_names(index, facts, qual_of)  # #824
    for crossing, sync, unsync, branch, cell in zip(
        crossings, syncs, unsyncs, branches, cells, strict=True
    ):
        sig, driver, root, proc, reader_root, conf = crossing
        node = g.nodes[base_id(sig)]
        # ``root`` is the driver (launch) domain, ``reader_root`` the reader
        # (capture) domain: a directional false path must match the (driver,
        # reader) order; clock groups suppress both ways (#276: a synchronized
        # crossing only, unless `[cdc] async_groups = "all"`).
        unsynchronized = synchronizers.counts_unsynchronized(sync, branch)
        ends = (
            crossing_ends(
                index,
                sig,
                root,
                reader_root,
                driver,
                (proc,),
                (proc, view.find(sig)) in resets,
                safe.paths.through,
            )
            if joint
            else None
        )
        declared_safe, declared_async = sdc_verdict(
            safe, sig, root, reader_root, unsynchronized, async_groups, ends, undecided
        )
        if not declared_safe and one_clock(classes, root, reader_root):
            index.same_clock.append(crossing)  # one declared clock (#248, #250)
            continue
        if not declared_safe:
            listed.append(feed_key(sig, root, (proc,), reader_root))
        else:
            all_waived.append((crossing, unsynchronized))
        suspects.append(
            CdcSuspect(
                signal_id=base_id(sig),
                signal_name=node["name"],
                file=node["file"],
                line=node["line_span"][0],
                driver_id=base_id(driver),
                driver_domain=display_name(root, name_of, labels),
                reader_id=base_id(proc),
                reader_domain=display_name(reader_root, name_of, labels),
                confidence=conf,
                declared_safe=declared_safe,
                driver_instance=instance(driver),
                reader_instance=instance(proc),
                synchronizer=None if sync is None else sync.labelled(qual_of),
                unsynchronized=None if unsync is None else unsync.labelled(qual_of),
                conditional=branch,
                site=sites.site(driver, proc, root, reader_root),
                placement=sites.placement(driver, proc, root, reader_root),
                declared_async=declared_async,
                waived_launchers=tuple(
                    launcher_label(reg, qual_of, instance)
                    for reg in waived.get((sig, root, proc, reader_root), ())
                    if not declared_safe
                ),
                cell=cell,
                roots=(root, reader_root, sig),
                paths=(ctx_path(driver), ctx_path(proc)),
                quasi_static=quasi_marked(quasi, view, sig, unsynchronized, declared_safe),
                **registers(sig, root, proc),
            )
        )
    path_misses += idle_through_misses(index, constraints, safe.paths.idle_through())
    generated_miss = graph_generated_misses(sdc, view, sources, inactive)
    readings = flat_ambiguous_readings([*constraints, *graph_clock_rows(sdc)])
    by_ports = (
        waived_by_ports(index, all_waived, sub_safe, resets, cones, async_groups, found.bits)
        if mixed
        else []
    )
    index.unmatched = unmatched_names(
        static,
        case_decls_,
        found.matched,
        groups,
        sdc_groups,
        misses,
        clock_misses,
        found.case_ambiguous,
        group_ambiguous,
        clock_ambiguous,
        port_notes,
        constraint_notes,
        path_misses,
        inactive.misses,
        port_waivers(mixed, objects, [(n, name_of(base_id(n))) for n in by_ports]),
        half_false_path_notes(constraints, safe.paths.settle(found.half_ids)),
        generated_miss,
        port_direction_notes(constraints, safe.paths.misdirected),
        port_direction_applied_notes(constraints, safe.paths.misdirected_applied),
        readings,
        pin_direction_notes(
            constraints,
            safe.paths,
            index,
            name_of,
            crossings,
            view,
            resets,
            facts,
            in_blocks,
        ),
        graph_clock_group_misses(sdc, inactive),
        clock_notes,
        source_misses(
            generated, sdc_place, lambda: GraphHierarchy(g), name_of, tops, generated_miss
        ),
        other_clock_objects(graph_clock_rows(sdc)),
        unheld=found.unheld,
        quasi=quasi,
        cell_misses=[(clock_cells[i], n) for i, n in cell_misses],
        implies=implied,
    )
    note_array_steps(index.unmatched, lambda: graph_instance_arrays(g))  # #427
    note_low_objects(
        index.unmatched,
        inactive,
        sdc_place,
        lambda query, name: top_readings(
            black_box.cells, GraphHierarchy(g), name_of, tops, query, name
        ),
    )
    note_other_tops(index.unmatched, inactive, sdc_place, constraints, tops)
    note_clock_objects(index.unmatched, clock_notes, lambda: graph_instance_arrays(g))
    note_block_nets(index.unmatched, in_blocks)
    note_source_objects(
        index.unmatched, generated_miss, readings, lambda: graph_instance_arrays(g), in_blocks
    )  # #413
    index.false_path_notes = false_path_notes(constraints)
    note_undecided(index, undecided)
    note_fed_through(index, fed_nets(safe.paths, listed, name_of))
    ordered = sorted(
        suspects,
        key=lambda s: suspect_sort_key(
            s.synchronizer,
            s.signal_name,
            s.reader_id,
            s.driver_domain,
            s.reader_instance,
            s.driver_instance,
            s.signal_id,
            s.driver_id,
            s.conditional,
        ),
    )
    return ordered, index
