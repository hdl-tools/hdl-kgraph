"""fastmcp server over the knowledge graph (M6).

Design notes:

* **Read-only by construction** — every tool delegates to
  :class:`~hdl_kgraph.storage.query.GraphQuery`, which only ever reads; the
  build/update pipeline is never imported, so neither stdio nor HTTP mode can
  mutate the database.
* **Bounded reads, no cache** — :class:`GraphContext` holds a ``GraphQuery``
  and opens a *fresh read connection per call*, hydrating only the subgraph a
  query touches instead of loading the whole graph. A concurrent
  ``update``/``watch`` swap (atomic ``os.replace``) is therefore always
  observed with no staleness window. Whole-design reports (clock domains, UVM
  topology) are read from precomputed summary rows, not recomputed.
* **LLM-sized responses** — list-returning tools wrap results in a
  ``{total, offset, count, truncated, items}`` envelope with a clamped
  ``limit``; the hierarchy tool caps depth and node count and reports what
  it omitted.
* The ``_impl`` helpers hold the response-shaping logic and are shared by
  ``GraphQuery`` (which runs them on a hydrated subgraph) and tested without
  fastmcp; :func:`create_server` only wraps the tools in typed closures.
* **Fast handshake** — importing this module and building the server touches
  neither the database nor networkx/the graph-analysis stack; they load on the
  first tool call. An assistant spawns the server at every session start and
  drops it if ``initialize`` is slow, so that cost must not precede the
  handshake (#181).
"""

from __future__ import annotations

import sqlite3
from collections import Counter, deque
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hdl_kgraph.schema import CONFIDENCE_RESOLVED, EdgeKind, NodeKind

if TYPE_CHECKING:  # pragma: no cover - typing only
    import networkx as nx
    from fastmcp import FastMCP

    from hdl_kgraph.storage.query import GraphQuery
    from hdl_kgraph.storage.sqlite_store import FileMeta

MAX_LIMIT = 500


class McpUnavailableError(RuntimeError):
    """fastmcp is not installed (the ``[mcp]`` extra)."""


class GraphContext:
    """Runs bounded, index-backed queries without ever loading the whole graph.

    Each tool call goes straight to :class:`~hdl_kgraph.storage.query.GraphQuery`,
    which hydrates only the subgraph the query touches (so a 10–100+ GB design no
    longer pays a full in-memory load per call). A fresh read connection per call
    means a concurrent ``update``/``watch`` swap is always observed — no caching
    or staleness check needed. :meth:`run` reproduces the previous full-load
    error contract (missing/busy/incompatible database).
    """

    def __init__(self, db_path: Path, error: type[Exception] = RuntimeError) -> None:
        self.db_path = db_path
        #: What a storage problem is raised as. :func:`create_server` passes
        #: fastmcp's ``ToolError``: an *expected* error (database missing, busy,
        #: incompatible) is then logged as one line instead of a multi-KB rich
        #: traceback on stderr per call — on Windows' ~4 KB pipe buffer, a
        #: client slow to drain stderr would otherwise stall the server (#181).
        self.error = error
        self._query: GraphQuery | None = None

    @property
    def query(self) -> GraphQuery:
        """The reader, built on first use so the storage/networkx imports happen
        on the first tool call rather than before the MCP handshake."""
        if self._query is None:
            from hdl_kgraph.storage.query import GraphQuery

            self._query = GraphQuery(self.db_path)
        return self._query

    def run(self, fn: Any) -> Any:
        """Invoke ``fn(self.query)``, translating storage errors for the client.

        The answer gets a ``database_warning`` when an ``update`` of the database
        did not finish or is running, before or after the read (#524)."""
        from hdl_kgraph.cli.render import with_database_warning
        from hdl_kgraph.storage.sqlite_store import SchemaVersionError

        try:
            self.db_path.stat()
        except FileNotFoundError:
            raise self.error(
                f"graph database not found: {self.db_path}; run `hdl-kgraph build` first"
            ) from None
        try:
            warn = self.query.unfinished_update_warning
            warning = warn()
            answer = fn(self.query)
            return with_database_warning(answer, warning or warn())
        except SchemaVersionError as exc:
            raise self.error(str(exc)) from None
        except sqlite3.OperationalError as exc:
            # A concurrent `update`/`watch` may be rebuilding the database.
            raise self.error(
                f"graph database is busy ({exc}); a rebuild may be in progress — retry shortly"
            ) from None


def _jsonable(value: Any) -> Any:
    """``cli.render.jsonable``, imported on first use (it pulls in networkx)."""
    from hdl_kgraph.cli.render import jsonable

    return jsonable(value)


def _page(items: list[Any], limit: int, offset: int) -> dict[str, Any]:
    """The pagination envelope every list-returning tool uses, bound to this
    server's ``MAX_LIMIT`` (the shared implementation lives in ``cli.render``)."""
    from hdl_kgraph.cli.render import page

    return page(items, limit, offset, MAX_LIMIT)


def _find_module_impl(g: nx.MultiDiGraph, name: str, limit: int) -> dict[str, Any]:
    from hdl_kgraph.graph import analysis

    matches = analysis.search_nodes(g, name=name, kinds=list(analysis.INSTANTIABLE_KINDS))
    for record in matches:
        unit_id = record["id"]
        counts = Counter(
            g.nodes[child]["kind"]
            for _, child, d in g.out_edges(unit_id, data=True)
            if d["kind"] is EdgeKind.DECLARES
        )
        record["port_count"] = counts[NodeKind.PORT]
        record["parameter_count"] = counts[NodeKind.PARAMETER]
        record["instantiation_count"] = analysis.instantiation_count(g, unit_id)
    return _page(matches, limit, 0)


def _count_tree(node: dict[str, Any]) -> int:
    return 1 + sum(_count_tree(child) for child in node["children"])


def _prune_tree(root: dict[str, Any], max_nodes: int) -> int:
    """Keep the first *max_nodes* nodes in BFS order; return how many were cut."""
    budget = max_nodes - 1
    omitted = 0
    queue = deque([root])
    while queue:
        node = queue.popleft()
        kept: list[dict[str, Any]] = []
        for child in node["children"]:
            if budget > 0:
                budget -= 1
                kept.append(child)
                queue.append(child)
            else:
                omitted += _count_tree(child)
        if len(kept) < len(node["children"]):
            node["truncated"] = True
            node["children"] = kept
    return omitted


def _impact_impl(
    g: nx.MultiDiGraph,
    files: list[FileMeta],
    target: str,
    max_depth: int,
    limit: int,
    offset: int,
) -> dict[str, Any]:
    from hdl_kgraph.graph import analysis

    seeds = analysis.impact_seeds(g, files, target)
    if not seeds:
        raise ValueError(
            f"{target!r} matches no file or design unit in the graph; "
            "try search_nodes to find the right name"
        )
    records = analysis.impact_radius(g, seeds, max_depth=max_depth)
    summary = {
        "affected_units": len(records),
        "affected_files": len({r.file for r in records if r.file}),
        "by_kind": dict(Counter(r.kind.value for r in records)),
        "max_depth_seen": max((r.depth for r in records), default=0),
    }
    return {"target": target, "seed_count": len(seeds), "summary": summary} | _page(
        records, limit, offset
    )


def _uvm_impl(g: nx.MultiDiGraph) -> dict[str, Any]:
    from hdl_kgraph.graph import summary

    return summary.uvm_summary(g)


def _power_domains_impl(g: nx.MultiDiGraph) -> dict[str, Any]:
    from hdl_kgraph.graph import summary

    return summary.power_summary(g)


def _protocols_impl(g: nx.MultiDiGraph) -> dict[str, Any]:
    from hdl_kgraph.graph import summary

    return summary.protocol_summary(g)


def _validate_kinds(kinds: list[str] | None) -> list[NodeKind] | None:
    """Parse the ``search_nodes`` kind filter, with a helpful error on a typo."""
    if not kinds:
        return None
    try:
        return [NodeKind(k) for k in kinds]
    except ValueError:
        valid = ", ".join(sorted(k.value for k in NodeKind))
        raise ValueError(f"unknown node kind in {kinds!r}; valid kinds: {valid}") from None


def _port_line(port: dict[str, Any]) -> str:
    """One port as its declaration reads: ``output logic [7:0] q [0:3]``. The type comes
    before the name for VHDL too (``in std_logic d``)."""
    attrs = port["attrs"]
    type_text, direction = attrs.get("type_text") or "", port["direction"] or ""
    if direction in type_text.split(None, 1)[:1]:
        direction = ""  # an ANSI port's type has it already
    words = [direction, type_text, port["name"], attrs.get("unpacked_dims") or ""]
    return " ".join(word for word in words if word) + _conditional_mark(attrs)


def _parameter_line(parameter: dict[str, Any]) -> str:
    """One parameter or generic: ``W=8``, ``type T=logic``, ``integer w=8``."""
    attrs = parameter["attrs"]
    type_text = "type" if attrs.get("is_type") else attrs.get("type_text")
    line = f"{type_text} {parameter['name']}" if type_text else str(parameter["name"])
    if attrs.get("default") is not None:
        line += f"={attrs['default']}"
    if attrs.get("branches"):
        return line + " (another value in another `ifdef branch)"
    return line + _conditional_mark(attrs)


def _conditional_mark(attrs: dict[str, Any]) -> str:
    return " (only in an `ifdef branch not taken)" if attrs.get("conditional") else ""


def _connection_lines(bindings: list[dict[str, Any]]) -> list[str]:
    """The connections of one instance as named ones, ``.d(a_q)``; those of a ``.*`` are
    one line, ``.* (clk, rst_n)``. A connection that is not certain says how sure it is."""
    lines: list[str] = []
    wild: list[str] = []
    for binding in bindings:
        port = binding["port"]
        sure = binding["confidence"] >= CONFIDENCE_RESOLVED
        if binding["wildcard"] and sure and port:
            wild.append(port)
            continue
        name = f".{port}" if port else f"position {binding['position']}: "
        line = f"{name}({binding['actual'] or ''})"
        lines.append(line if sure else f"{line} (confidence {binding['confidence']:g})")
    return [*lines, f".* ({', '.join(wild)})"] if wild else lines


def _compact_unit(unit: dict[str, Any]) -> dict[str, Any]:
    """A unit of :func:`analysis.port_map` with one line for each port, parameter and
    connection (#182): about a sixth of the tokens of the records."""
    out: dict[str, Any] = {key: unit[key] for key in ("name", "kind", "file", "line")}
    parameters = unit["parameters"]
    out["parameters"] = [_parameter_line(p) for p in parameters if not p["is_localparam"]]
    if local := [_parameter_line(p) for p in parameters if p["is_localparam"]]:
        out["localparams"] = local
    out["ports"] = [_port_line(port) for port in unit["ports"]]
    if "instances" in unit:
        out["instances"] = [
            {
                "name": instance["qualified_name"],
                "file": instance["file"],
                "line": instance["line"],
                "connections": _connection_lines(instance["bindings"]),
            }
            for instance in unit["instances"]
        ]
    if "instances_truncated" in unit:
        out["instances_truncated"] = unit["instances_truncated"]
    return out


def _port_map_impl(
    g: nx.MultiDiGraph, module: str, instance: str | None, verbose: bool = False
) -> dict[str, Any]:
    from hdl_kgraph.graph import analysis

    units = analysis.port_map(g, module, instance=instance)
    if not units:
        raise ValueError(f"no module or entity named {module!r} in the graph")
    for unit in units:
        instances = unit.get("instances")
        if instances is not None and len(instances) > 20:
            unit["instances"] = instances[:20]
            unit["instances_truncated"] = len(instances) - 20
    if not verbose:
        units = [_compact_unit(unit) for unit in units]
    return {"units": _jsonable(units)}


_INSTRUCTIONS = """\
Knowledge graph of an HDL design (SystemVerilog/Verilog/VHDL), extracted by
hdl-kgraph. Edges carry a confidence score: 1.0 = syntactically resolved,
0.8 = unique cross-file name match, 0.6 = ambiguous match, 0.4 = naming
heuristic. VHDL names are stored lowercase and match case-insensitively.
Unresolved references appear as stub nodes flagged `unresolved`. The server
is read-only; rebuild the database with `hdl-kgraph build`/`update`.
Start with mental_model() for a one-call overview of the design (read its
`trust.warnings` first), then get_hierarchy() or find_module() to drill in.
An answer with `database_warning` may be out of date: say so when you use it.
"""


def create_server(db_path: Path, *, token: str | None = None) -> FastMCP:
    """Build the fastmcp server with all thirteen tools over *db_path*.

    When *token* is given, the HTTP transport requires it as a bearer token
    (clients send ``Authorization: Bearer <token>``); requests without it are
    rejected. stdio is a local pipe with no network surface, so it needs none.
    See issue #69 and docs/usage/mcp.md.
    """
    try:
        from fastmcp import FastMCP
    except ImportError:
        raise McpUnavailableError(
            "fastmcp is not installed; install the MCP extra: pip install 'hdl-kgraph[mcp]'"
        ) from None

    auth = None
    if token is not None:
        from fastmcp.server.auth.providers.jwt import StaticTokenVerifier

        # One accepted opaque token mapped to a fixed identity — enough to gate
        # the read-only HTTP surface without standing up an OAuth/JWT provider.
        auth = StaticTokenVerifier({token: {"client_id": "hdl-kgraph", "scopes": []}})

    from fastmcp.exceptions import ToolError

    ctx = GraphContext(db_path, error=ToolError)
    mcp: FastMCP = FastMCP(name="hdl-kgraph", instructions=_INSTRUCTIONS, auth=auth)

    @mcp.tool
    def mental_model(
        top: str | None = None, depth: int = 2, max_nodes: int = 100, max_items: int = 25
    ) -> dict[str, Any]:
        """One-call overview of the whole design: trust header (edge confidence,
        unresolved stubs, warnings), file/graph shape, top-level units, the
        hierarchy below the main top (or `top`), condensed subsystems with their
        strongest relations, and condensed clock/reset/UVM/
        power summaries. Call this FIRST to orient yourself, read `trust.warnings`
        before relying on the rest, then drill down with the specific tools listed
        in `next`. Every list is capped at `max_items`; the tree at `max_nodes`."""
        return ctx.run(lambda q: q.mental_model(top, depth, max_nodes, max_items))

    @mcp.tool
    def find_module(name: str, limit: int = 20) -> dict[str, Any]:
        """Find design units (modules/entities/interfaces) by exact name or glob
        pattern, with port/parameter/instantiation counts."""
        return ctx.run(lambda q: q.find_module(name, limit))

    @mcp.tool
    def get_hierarchy(
        top: str | None = None, depth: int = 3, max_nodes: int = 500
    ) -> dict[str, Any]:
        """Design hierarchy. Without `top`, lists the top-level (never
        instantiated) units; with `top`, returns the instance tree below it,
        capped at `depth` levels and `max_nodes` nodes."""
        if top is None:
            return ctx.run(
                lambda q: {
                    "tops": q.top_modules(),
                    "hint": "call again with top=<name> for the tree",
                }
            )
        return ctx.run(lambda q: q.hierarchy(top, depth, max_nodes))

    @mcp.tool
    def who_instantiates(name: str, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        """All instantiation sites of the design unit named `name`."""
        return ctx.run(lambda q: q.who_instantiates(name, limit, offset))

    @mcp.tool
    def port_map(module: str, instance: str | None = None, verbose: bool = False) -> dict[str, Any]:
        """Ports and parameters of `module` in declaration order, one line each
        (`input logic [7:0] d`, `WIDTH=8`); with `instance`, also that
        instance's connections (`.d(a_q)`). `verbose` gives a record for each
        instead, with node id, line and all attributes."""
        return ctx.run(lambda q: q.port_map(module, instance, verbose))

    @mcp.tool
    def impact_of_change(
        target: str, max_depth: int = 0, limit: int = 100, offset: int = 0
    ) -> dict[str, Any]:
        """What breaks if `target` (a file path or design-unit name) changes:
        summary plus the transitively affected units, nearest first.
        `max_depth` 0 means unlimited."""
        return ctx.run(lambda q: q.impact_of_change(target, max_depth, limit, offset))

    @mcp.tool
    def clock_domains() -> dict[str, Any]:
        """Clock domains (alias nets, declaring scope, process/signal counts)
        and clock-domain-crossing suspects.

        Read `cdc_analysis` BEFORE `cdc_suspect_count`. `"complete"` means the
        crossing list is the full name-level result. A module instantiated on
        more than one clock is analysed once per instance path (listed in
        `instance_contexts`). `"degraded"` means some clock aliasing could NOT
        be separated that way (e.g. a recursive instantiation), so the
        affected domains are wrong and crossings through them are invisible.
        `cdc_suspect_count` is then a LOWER BOUND: do not report "no CDC
        issues" from it. The remaining ports and nets are listed in
        `alias_collapses`, and each affected domain carries `collapsed: true`;
        read the RTL for those clocks instead. `"partial"` means some
        processes are clocked by more than one domain (e.g. two real clocks
        in one sensitivity list), have no single domain, and were SKIPPED:
        crossings into or out of them are missing, so the counts are again a
        LOWER BOUND. `ambiguous_process_count` says how many and
        `ambiguous_processes` names the first 5 as `{process, clocks}`; both
        are present only then. Read those processes in the RTL.
        `unread_statements`, present only then, holds the build warnings that
        name the nets of SystemVerilog statements with a syntax error (first 5
        files, `unread_statement_count` counts them): those statements are not
        in the graph, so crossings over these nets may be missing. Read them
        in the RTL.
        `macro_clocks`, present only then, holds the places where a macro
        picks the clock and has another text in another build (first 5,
        `macro_clock_count` counts them): `clock` is what this graph has,
        `other` what it is `compiles` ("with FPGA"). Crossings that only that
        build has are not listed; they need a build with its defines.
        `clock_capped_count`, present only when above 0, counts crossings NOT
        listed because they are launched more than one combinational process
        before a net that carries a clock to a clock pin (a gated clock, a
        clock mux's inputs, a PLL pass-through): such a net takes a launch
        through one process at most. Clock-gate enables and AND-OR clock-mux
        selects are not capped; a `?:` clock mux's select is.
        `static_nets`, present only when an SDC `set_case_analysis 0|1` or
        the `[cdc] static` config list ties some net (a DFT scan-mode
        control), names the tied nets: they hand no
        domain on through logic, and a `?:` / `if` / `case` / AND they select
        passes only the operand their value picks. `static_suppressed_count`, present only when
        above 0, counts the crossings NOT listed for that (per instance path,
        like `cdc_suspect_count`); `static_suppressed` names the nets they are
        on. A flop reading a tied net itself is still listed. `static_derived`, last
        and present only when non-empty, names the nets that plain copies and
        inversions hand a tied value on to (#428; `static_derived_count` counts them).
        Reset-domain crossings are a separate view, NOT in
        `cdc_suspect_count`: `rdc_count` (entries), `rdc_flop_count` and
        `rdc_crossings`, present only when some reset launched
        by registers of one domain (through any depth of logic) resets flops
        of another without a reset synchronizer (2-flop async assert / sync
        de-assert) there. Each entry: `why` (`logic_after_sync`: logic after
        a synchronizer of the flops' domain mixes the foreign register in;
        `sync_in_other_domain`: synchronized, but to the launch domain;
        `no_synchronizer`), `launchers` (registers reaching the same flops
        through the same resets, first 3; `launcher_count`),
        `launch_domains`, `reset_domains`, `resets` (first 3; `reset_count`),
        `flop_count`, `depth` and `via` (the process driving the reset). At
        most 20 are listed (`rdc_crossings_truncated`,
        `rdc_crossings_omitted` per reason). A case-analysis tie stops the
        walk back from a reset, which skips the operand a tied select does
        not pick; `rdc_static_suppressed_count` counts what that hides. A
        synchronous reset launched two or more combinational processes away
        (the CDC report follows one) is listed as
        `sync_reset_no_synchronizer`; `ambiguous: true` marks an entry with a
        multi-clock launcher or flop (`rdc_ambiguous_count`);
        `launcher_instances` / `launcher_instance_count` name the instance
        paths of per-instance launchers; `rdc_suppressed_count` counts the
        crossings SDC `set_false_path` / `set_clock_groups` declare safe.
        The `[cdc] same_clock` config declares groups of clocks one domain
        (a PLL stub or a clock mux that passes its input through): a
        crossing between two of them is NOT listed, counted in
        `same_clock_suppressed_count` (per instance path, like
        `cdc_suspect_count`) and, for reset-domain crossings,
        `rdc_same_clock_suppressed_count`; `same_clock` lists the declared
        groups (`clocks`, `domain_count`, `domains`), first 5
        (`same_clock_group_count`). All present only when non-empty. An SDC
        `create_generated_clock -divide_by 1` / `-multiply_by 1` (no
        `-invert`, `-edges`, `-edge_shift`, `-duty_cycle`) or
        `-combinational` is one more group, of its `-source` and its own
        objects, after the configured ones and marked `"source": "sdc"`.

        Entries are grouped. A `domains` entry is one clock net
        declaration; the copies of it inside a per-instance module are counted
        in `instance_count` and the first few listed in `instances`. One
        clock declared under several tops (each testbench's own `tck_i`
        driving the DUT's) is one entry with `declarations` in place of
        `qualified_name` / `file` / `line`: every `{qualified_name, file,
        line}`, with `instance_count` / `instances` for a per-instance copy and
        `min_confidence` where it differs. Only copies that clock exactly the
        same processes and never coexist in one elaboration are folded;
        same-named nets of unrelated testbenches stay separate. A
        `cdc_suspects` entry is one distinct crossing found at
        `occurrence_count` instance paths. When `scope` is set, the domains
        are named by that module's own clock nets (e.g. a FIFO's `wr_clk_i ->
        rd_clk_i`), and `clock_pairs` maps the real clocks they resolve to,
        by declaration (`"soc_top.cpu_gated_clk -> soc_top.core_clk"`), to
        occurrence counts. `instances` lists up to 4 distinct uses, spread
        across parents: paths that differ only by the top above them are one
        use, shown relative to the design (`soc_top.u_cpu_axi_cdc.u_w_fifo`),
        and a configured `[build].top` is preferred. `instances_truncated` /
        `clock_pairs_truncated` are present and `true` when a list is cut, so
        do not count instances from a truncated list. The equal safe uses of
        one synchronizer cell (#656) are one entry, whose `sources` names up to
        4 of the nets they cross on (`source_count` when there are more); a
        use that differs has its own. A clock gated from one
        source clock (an ICG output, `assign gclk = clk & en;`, gated from
        gated) is in its source's domain, not a domain of its own: the entry's
        `gated` lists each as `{clock, from, via}` (via = the gating process,
        `count` when one ICG module repeats), and no crossing between a gated
        clock and its source is reported or counted. A mux of two clocks, a
        divider or a PLL output stays its own domain.
        Counts: `cdc_suspect_count` / `unsynchronized_count` are per
        occurrence; `cdc_group_count` / `unsynchronized_group_count` count
        entries; `cdc_site_count` counts distinct (signal, driver, reader).

        Each entry carries `synchronizer`: `null`, or `{kind, stages,
        confidence, evidence}` with kind `n_flop` (2+ back-to-back flops in
        the reader's domain), `gray` (multi-bit gray-coded, e.g. async FIFO
        pointers), `handshake` (data captured under a synchronized req/ack),
        `async_fifo` (data read out of a FIFO memory whose pointers cross as
        `gray` both ways; reading only while not empty is not checked) or
        `multi_bit_n_flop` (a bus synchronized bit by bit: UNSAFE).
        `unsynchronized_count` counts `null` plus `multi_bit_n_flop`; those are
        listed first and are the ones to review. A `null` entry gives the
        reason in `why`: `logic_before_sync` (logic, a mux or a second
        register drives the crossing net, so it can glitch; `via` names that
        process, e.g. `timer.assign@230`), `logic_in_chain` (the reader uses
        the net in logic, or a first-stage flop feeds logic or fans out),
        `no_synchronizer` (a single flop, no second stage) or `unknown` (no
        register-transfer facts: an older IR, or a VHDL process that is
        not understood). These are findings
        about the RTL, not tool gaps. Evidence `attribute`/`name`
        (ASYNC_REG, `*_sync`/`*_meta`) is capped at 0.6. `conditional` is
        `null`, or `{alternative}` for a crossing that exists only in an
        `` `ifdef `` branch kept because no defines were given: when
        `alternative` names a synchronizer, the selected branch synchronizes
        the same crossing and it is NOT counted (`conditional_excluded_count`).
        At most 50 entries are listed: unsynchronized, then synchronized, then
        those not-counted alternatives; `cdc_suspects_truncated: true` marks a
        cut list, whose entries are spread over (clock pair, `why`) groups,
        and `cdc_suspects_omitted` counts the unsynchronized entries left out
        per group (`"a -> b: logic_in_chain": 12`). Keys holding their
        default are left out: absent `scope` / `conditional` mean `null`,
        `declared_safe` / `collapsed` `false`, `instance_count` / `instances`
        `0` / `[]`, `aliases` `[clock]`. `declared_async: true` (#276) marks a
        listed crossing between clocks SDC declares asynchronous
        (`set_clock_groups`, clock-to-clock `set_false_path`) that has no
        recognized synchronizer: only synchronized ones are suppressed.
        `waived_launchers` (#517) names launching registers whose paths a
        `set_false_path` waives; those from `driver_id` are still timed.
        `only_with` (#639) names the defines a crossing needs, when `` `ifdef ``
        branches connect other clocks or resets to an instance; the compiles
        analysed are in `ifdef_compiles`, those that were not in
        `ifdef_compiles_left_out`. `ck[1]` as a domain is one bit of a
        clock vector (#661); `undecided_clock_bits` names clock pins on a bit
        that is not known (`ck[sel]`), whose net counts as one clock.
        A summary from an older build has no `synchronizer` keys: treat every
        suspect as unsynchronized until `hdl-kgraph update` refreshes it."""
        return ctx.run(lambda q: q.clock_domains())

    @mcp.tool
    def find_signal_drivers(
        signal: str,
        module: str | None = None,
        readers: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """What drives (or, with readers=true, reads) signals named `signal`,
        optionally only inside design unit `module`."""
        return ctx.run(lambda q: q.find_signal_drivers(signal, module, readers, limit, offset))

    @mcp.tool
    def uvm_topology() -> dict[str, Any]:
        """UVM components by role (via EXTENDS chains to uvm_* bases) and
        testbench-to-DUT TEST_COVERS links."""
        return ctx.run(lambda q: q.uvm_topology())

    @mcp.tool
    def power_domains() -> dict[str, Any]:
        """UPF power domains with their resolved element instances and
        isolation/retention/level-shifter strategies."""
        return ctx.run(lambda q: q.power_domains())

    @mcp.tool
    def protocols() -> dict[str, Any]:
        """Bus/handshake protocols recognised from port-name families
        (axi, axi-lite, apb, ahb, valid-ready) per module/entity/interface, with
        role (master/slave/source/sink) and confidence: 0.4 partial, 0.6 complete
        signal set, 0.8 confirmed by a declared SV modport. List capped at 100."""
        return ctx.run(lambda q: q.protocols())

    @mcp.tool
    def subsystems(limit: int = 50, offset: int = 0) -> dict[str, Any]:
        """The design's subsystems — each direct child instance of a top-level
        unit (`top/instance`), with the unit it instantiates and its sub-tree size
        (`unit_count` distinct units, `instance_count` elaborated instances,
        `depth`) — and the relations between sibling subsystems: `connected`
        (share a data net in the parent), `shared_clock` / `shared_reset` (bound
        to the same clock/reset net), `shared_protocol` (both speak the same
        protocol family). Relation `confidence` is the strongest evidence, each
        evidence the min of the edges it comes from (1.0 named binding, 0.8 `.*`
        binding; protocols 0.4/0.6/0.8); `weight` counts shared nets/families.
        Derived from the hierarchy (deterministic), not from clustering. Pages
        subsystems with `limit`/`offset`; `relations` are those touching the
        page, strongest first (capped at 100)."""
        return ctx.run(lambda q: q.subsystems_page(limit, offset))

    @mcp.tool
    def search_nodes(
        name: str = "*",
        kinds: list[str] | None = None,
        file: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Search graph nodes by name glob, node kind (e.g. module, signal,
        class), and/or file glob."""
        kind_enums = _validate_kinds(kinds)
        return ctx.run(lambda q: q.search_nodes(name, kind_enums, file, limit, offset))

    return mcp
