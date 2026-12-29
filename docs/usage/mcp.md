# MCP server — AI assistants over the knowledge graph

`hdl-kgraph serve --mcp` exposes the graph to AI assistants via the
[Model Context Protocol](https://modelcontextprotocol.io). The server is
**read-only**: it answers each tool from `.hdl-kgraph/graph.db` and never builds
or updates it. Every call opens a fresh read connection and hydrates only the
bounded subgraph the query needs through the SQLite indices — it never loads the
whole graph (v0.9), so queries stay fast even on a 10–100+ GB design and a
rebuild by `hdl-kgraph build`/`update` is observed automatically with no
staleness window. The whole-design reports (`clock_domains`, `uvm_topology`) are
precomputed at build time and read as a small blob. See
[docs/scale/scalability.md](../scale/scalability.md).

**The graph is the design's mental model.** An agent working on the design needs
one source of truth for its structure — hierarchy, connectivity, clock/reset/power
structure — and needs to know which parts of it were proven versus inferred. The
graph is that source of truth, built deterministically (no LLM in the build), with
every inferred edge scored. `mental_model` is the entry point: one capped call
that returns the overview plus a `trust` header, so an agent orients itself
before it drills in with the specific tools below.

Requires the `mcp` extra:

```sh
pip install 'hdl-kgraph[mcp]'
```

## One-command setup

```sh
hdl-kgraph build ./rtl        # if you haven't already
hdl-kgraph setup
```

`setup` detects installed assistants and writes the server entry into their
config:

| Assistant | Detection | Config written |
|---|---|---|
| Claude Code | `claude` CLI on PATH (or `CLAUDECODE` env) | project-scope `.mcp.json` in the current directory |
| Claude Desktop | the platform's `Claude/` config directory exists | `claude_desktop_config.json` (with a one-time `.bak` backup) |
| Cursor | `~/.cursor/` (or a project `.cursor/`) exists | project-scope `.cursor/mcp.json` |
| Codex CLI | `codex` on PATH or `~/.codex/` exists | `~/.codex/config.toml` `[mcp_servers.hdl-kgraph]` (one-time `.bak`; comments preserved) |
| Windsurf | `~/.codeium/windsurf/` exists | `~/.codeium/windsurf/mcp_config.json` (one-time `.bak`) |
| Gemini CLI | `gemini` on PATH or `~/.gemini/` exists | `~/.gemini/settings.json` (one-time `.bak`) |
| VS Code (Copilot) | `code` on PATH (or a project `.vscode/`) | project-scope `.vscode/mcp.json` (`servers` key, `"type": "stdio"`) |

Re-running is safe: the `hdl-kgraph` entry is updated in place and every
other key in the file is preserved (Codex's TOML is edited textually, so
comments survive too). Useful flags: `--list` (report detection only),
`--dry-run` (print the resulting file content without writing), `--yes`
(skip prompts), `--assistant NAME` (restrict targets), `--db PATH` (point
at a specific database), `--no-instructions` (skip the instruction-file
seeding described next).

### Instruction files

Besides the MCP config, `setup` also seeds each assistant's **instruction
file** with notes telling it the graph exists, to prefer it over grepping raw
RTL for structural questions, and how to call it — both the MCP tools and the
`hdl-kgraph tools …` CLI fallback (see [Using the graph without MCP](#using-the-graph-without-mcp)):

| Assistant | Instruction file |
|---|---|
| Claude Code | `CLAUDE.md` |
| Codex | `AGENTS.md` |
| Gemini CLI | `GEMINI.md` |
| Cursor | `.cursor/rules/hdl-kgraph.mdc` (always-applied rule) |
| Windsurf | `.windsurf/rules/hdl-kgraph.md` |
| VS Code (Copilot) | `.github/copilot-instructions.md` |
| Claude Desktop | — (no project-memory file) |

The notes live inside a managed block delimited by `<!-- hdl-kgraph:start -->`
and `<!-- hdl-kgraph:end -->`. Only that block is rewritten on a re-run —
anything you keep around it is preserved, and the file is created if absent.
Each instruction prompt is separate from the config prompt (so you can decline
one and accept the other); pass `--no-instructions` to skip them entirely.

## Manual configuration

For Claude Code, the CLI equivalent of what `setup` writes:

```sh
claude mcp add hdl-kgraph -- hdl-kgraph serve --mcp --db /path/to/repo/.hdl-kgraph/graph.db
```

For Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "hdl-kgraph": {
      "command": "hdl-kgraph",
      "args": ["serve", "--mcp", "--db", "/path/to/repo/.hdl-kgraph/graph.db"]
    }
  }
}
```

Any other MCP client works with the same command line. For clients that
prefer HTTP:

```sh
hdl-kgraph serve --mcp --http 127.0.0.1:8000   # streamable HTTP at /mcp
```

### HTTP authentication

By default the HTTP transport has **no authentication**. Require a bearer
token with `--token` (or the `HDL_KGRAPH_MCP_TOKEN` environment variable so
the secret stays off the process command line):

```sh
export HDL_KGRAPH_MCP_TOKEN=$(openssl rand -hex 32)
hdl-kgraph serve --mcp --http 0.0.0.0:8000      # now requires the token
```

Clients then send it as a standard bearer credential:

```text
Authorization: Bearer <token>
```

Requests without a valid token are rejected. The token gates HTTP only;
stdio is a local pipe and ignores it.

> **Security:** the graph exposes your design's structure (module names,
> hierarchy, files). When the HTTP transport runs **without** a token, keep it
> bound to a loopback address (`127.0.0.1`, `localhost`, or `[::1]`) — the CLI
> warns when you bind any other host without `--token`. Only bind a routable
> address when every host on the network is trusted, you set a `--token`, or
> you put an authenticating reverse proxy in front.

### Startup and a missing or busy database

Assistants spawn the server at the start of every session and start the session
without it if the handshake is slow, so `serve` answers `initialize` before it
touches the database or loads the graph stack (#181). The database is opened per
tool call, and problems are reported there, as tool errors, while the server
keeps running:

- **missing** (`--db` points at a file that does not exist yet): `serve` warns on
  stderr and starts; each call reports `graph database not found … run
  hdl-kgraph build first` until the database appears;
- **locked** by a concurrent writer: the call waits up to 5 s, then reports
  `graph database is busy … retry shortly`; the next call retries;
- **incompatible schema**: the call reports the schema-version message (rebuild
  or run `hdl-kgraph update`).

If an `update` was cut off after it wrote the graph, or is writing right now, the
summaries can be of an older design. The answer is then given with one more key,
its last, `database_warning` (#524), and `mental_model` lists the text first in
`trust.warnings`. No answer from a good database has the key. See
[incremental updates](incremental.md#update).

With no `--db` and no `.hdl-kgraph/graph.db` above the working directory there is
nothing to serve, and `serve` still exits with an error. The server writes only
JSON-RPC to stdout (diagnostics go to stderr), and turns off fastmcp's startup
banner and its PyPI update check — a blocking network request — unless you set
`FASTMCP_SHOW_SERVER_BANNER` / `FASTMCP_CHECK_FOR_UPDATES` yourself.

## Tools

Every list-returning tool paginates: responses carry
`{total, offset, count, truncated, items}`, with `limit` clamped to 500.
Confidence scores follow the project convention (1.0 resolved, 0.8 unique
cross-file match, 0.6 ambiguous, 0.4 heuristic); VHDL names match
case-insensitively everywhere, except an extended identifier (`\N\`), which
matches as written.

| Tool | Arguments | Answers |
|---|---|---|
| `mental_model` | `top`, `depth` (default 2), `max_nodes` (default 100), `max_items` (default 25) | **start here** — one call: `trust` (edge-confidence tiers, unresolved stubs, plain-language `warnings` such as a degraded or partial CDC analysis or parse errors), file/graph shape, top-level units ranked by direct instances, a compact hierarchy under the main top (or `top`), condensed clock/reset/UVM/power/protocol summaries, the subsystems with their strongest relations, and suggested `next` calls. Every list capped; never a full graph load (~3k tokens on a 28k-node design) |
| `find_module` | `name` (glob ok), `limit` | "is there a module called X?" — with port/parameter/instantiation counts |
| `get_hierarchy` | `top`, `depth` (default 3), `max_nodes` (default 500) | top-level units, or the instance tree under `top` (depth- and node-capped, omissions reported). An instance in a generate block carries `scope` (`B`, `g[*]` for every iteration of a loop, `g[0]` for an elaborated copy), and one in an `if`/`case` generate branch that `--enrich` did not confirm taken `conditional: true`, both last and present only then; after `--enrich` an unrolled instance is listed as its elaborated copies and one in a branch not taken is left out (#826) |
| `who_instantiates` | `name`, `limit`, `offset` | every instantiation site of a unit |
| `port_map` | `module`, `instance`, `verbose` | ports/parameters in declaration order, one line each; with `instance`, its connections; the full records with `verbose` ([forms](#port-map)) |
| `impact_of_change` | `target` (file or unit), `max_depth`, `limit`, `offset` | "what breaks if this changes?" — summary first, then affected units nearest-first |
| `clock_domains` | — | clock domains with alias nets, the declaring scope (`qualified_name`/`file`/`line`, so identically-named domains stay distinguishable), process/signal counts, plus CDC suspects and `cdc_analysis` (`complete`/`partial`/`degraded`). A module instantiated on more than one clock is analysed per instance path, as is one whose net an SDC clock, `set_false_path` or net-tying `set_case_analysis` object names by the path of some of its instances only (#279, #296; not an object under a failed guard) (the modules are listed in `instance_contexts`), and the report is grouped by site: a `domains` entry is one clock-net declaration with its per-instance copies counted in `instance_count` and listed in `instances`, except that one clock declared under several tops (each testbench's own `tck_i` driving the SoC's) is one entry with `declarations` — every `{qualified_name, file, line}`, plus `instance_count` / `instances` for a per-instance copy and `min_confidence` where it differs — in place of `qualified_name` / `file` / `line`; only copies that clock the same processes, reach the same ports and never coexist in one elaboration fold, so same-named nets of unrelated testbenches stay separate (see [analyses](analyses.md)); a `cdc_suspects` entry is one distinct crossing with `occurrence_count` instance paths, its domains named by its `scope` module's own clock nets; a scoped entry's `clock_pairs` maps each real clock pair it connects, by declaration (`"soc_top.cpu_gated_clk -> soc_top.core_clk"`), to its occurrence count. `instances` lists up to 4 distinct uses, spread across parents, with paths that differ only by top collapsed to the design-relative path (`soc_top.u_cpu_axi_cdc...`) and the configured `[build].top` preferred; a step in a generate block reads with its blocks, so two copies never share a label (`top.g1.u` / `top.g2.u`, `top.g[*].u` for every iteration of a loop's copy, an unnamed block by its IEEE 1800 §27.6 name `top.genblk1.u`; two same-named `` `ifdef `` alternatives `top.u` / `top.u@12`, two definitions of one module `u_core` / `u_core@sram_model.sv:24`), as in `instance_contexts` and `launcher_instances` (#393); `instances_truncated` / `clock_pairs_truncated` are `true` when a list is cut. Each use of one synchronizer cell is judged by its own connections (#656): the equal safe uses are one entry, `sources` naming up to 4 of the nets they cross on (`source_count` when there are more), and one that differs has its own ([analyses](analyses.md#cdc-shared-synchronizer)). `cdc_suspect_count`/`unsynchronized_count` count occurrences, `cdc_group_count`/`unsynchronized_group_count` entries, `cdc_site_count` distinct (signal, driver, reader). `degraded` means some collapse could not be resolved that way (e.g. a recursive instantiation), so `cdc_suspect_count` is a lower bound and not a clean bill of health; `alias_collapses` names the remaining ports and nets. `partial` means processes clocked by more than one domain were skipped, so the counts are a lower bound too: `ambiguous_process_count` counts them and `ambiguous_processes` names the first 5 as `{process, clocks}`, both present only then (see [analyses](analyses.md)). `unread_statements` (first 5, `unread_statement_count` counts the files), present only then, holds the build warnings that name the nets of SystemVerilog statements with a syntax error, over which crossings may be missing (#774, see [build inputs](build-inputs.md#unread-statements)). `macro_clocks` (first 5, `macro_clock_count` counts them), present only then, holds the places where a macro picks the clock and has another text in another build, as `{file, line, macro, clock, other, compiles}`: the crossings that only that build has are not listed (see [build inputs](build-inputs.md#clock-macros)). `clock_capped_count`, present only when above 0, counts crossings not listed because they are launched more than one combinational process before a net carrying a clock to a clock pin (a gated clock, a clock mux's inputs, a PLL pass-through, a `?:` clock mux's select); clock-gate enables and AND-OR clock-mux selects are followed at any depth (see [analyses](analyses.md)). `static_nets` names the nets an SDC `set_case_analysis 0|1` or the `[cdc] static` config list ties (first 5; `static_net_count` counts them; a copy tied on its own, by an SDC path naming one instance, reads `top.u0.sel`, #296), present only when some net is tied; a tied net hands no domain on through logic, a mux or AND/OR gate it selects passes only the operand its value picks, and `static_suppressed_count` (present only when above 0) counts the crossings that hides, per instance path like `cdc_suspect_count`, with `static_suppressed` naming the nets they are on (at most 5); a flop reading the tied net itself stays listed (see [analyses](analyses.md)). Reset-domain crossings are a separate view, never counted in `cdc_suspect_count` (#225): `rdc_count` / `rdc_flop_count` / `rdc_crossings`, present only when some asynchronous reset launched by registers of one domain (through any depth of logic) resets flops of another with no reset synchronizer (2-flop async assert / sync de-assert) there; each entry has `why` (`logic_after_sync`, `sync_in_other_domain`, `no_synchronizer`), `launchers` (first 3, `launcher_count`: the registers reaching the same flops through the same resets), `launch_domains`, `reset_domains`, `resets` (first 3, `reset_count`), `flop_count`, `depth` and `via` (the process driving the reset, absent at depth 0); at most 20 are listed, cut round-robin over reasons (`rdc_crossings_truncated`, `rdc_crossings_omitted`), and `rdc_static_suppressed_count` (present only when above 0) counts the crossings a `set_case_analysis` or `[cdc] static` tie hides; since #238 a synchronous reset launched two or more combinational processes away (which the CDC report does not follow) is listed with `why` `sync_reset_no_synchronizer`, an entry involving a multi-clock launcher or flop carries `ambiguous: true` (counted in `rdc_ambiguous_count`), an entry whose launchers are analysed per instance names their paths (`launcher_instances`, first 3; `launcher_instance_count`), and `rdc_suppressed_count` counts the crossings an SDC `set_false_path` / `set_clock_groups` declares safe, all present only when non-empty (see [analyses](analyses.md)). Data paths between flops of one clock under different asynchronous resets, where the source's reset does not also assert the reader's, are listed in `rdc_data_crossings` (`launcher`, `reader`, `signals`, `clock`, `source_resets`, `reader_resets`, `via`, and `instances` / `instance_count` for processes analysed per instance; at most 20, `rdc_data_crossings_truncated`; `qualifier`, last and present only when found, names the register net that holds the capture off while the source resets assert) with `rdc_data_count`, after the other `rdc_*` keys and present only when non-empty (#823, see [analyses](analyses.md#reset-data-crossings)); `rdc_data_implied_count`, after them and present only when above 0, counts the entries an `[rdc] implies` declaration hides (see [analyses](analyses.md#reset-data-implies)). Each suspect carries `synchronizer` (`null`, or `{kind, stages, confidence, evidence}` with kind `n_flop` / `gray` / `handshake` (with `via`, last, naming the request's synchronizer process by declaration) / `async_fifo` (data read out of a FIFO memory whose pointers cross as `gray` both ways; that the reader respects `empty` is not checked), or the unsafe `multi_bit_n_flop`); `unsynchronized_count` counts the `null` and unsafe ones, which are listed first. A `null` entry says why in `why` — `logic_before_sync` (logic or a mux drives the crossing net, so it can glitch; `via` names that process), `logic_in_chain`, `no_synchronizer` or `unknown` (see [analyses](analyses.md#unsynchronized-reasons)). `conditional` marks a crossing that exists only in an `` `ifdef `` alternative kept with no defines; when `alternative` names a synchronizer of the same crossing in the selected branch, it is not counted (`conditional_excluded_count`) (see [analyses](analyses.md#caveats--reports-not-gates)). At most 50 entries are listed — unsynchronized first, then synchronized, then the not-counted `` `ifdef `` alternatives — and `cdc_suspects_truncated: true` marks a cut list; a cut takes each next entry from the launch process listed least, then from the (clock pair, `why`) group listed least, configured-top groups first on a tie, so one wide fan-out cannot crowd other launchers out (#234), and `cdc_suspects_omitted` maps each group with unsynchronized entries left out to how many (`"soc_top.core_clk -> soc_top.cpu_clk: no_synchronizer": 12`). A clock gated from a single source clock (an ICG module's output, `assign gclk = clk & en;`, transitively) is a member of its source's domain: the entry's `gated` lists each as `{clock, from, via}` (`count` when one ICG module repeats in the domain), and crossings between a gated clock and its source are neither listed nor counted; a mux of two clocks, a divider or a PLL output stays its own domain (see [analyses](analyses.md)). An SDC `set_clock_groups` or clock-to-clock `set_false_path` suppresses only the synchronized crossings it covers: an unsynchronized one stays listed and counted with `declared_async: true`, last in its entry (also on `rdc_crossings` entries, where it suppresses none), present only when true; each entry names its `source_registers` (the launch clock's registers whose values reach it) and `destination_registers` (those the reader loads from it), qualified names, at most 5 each (`source_register_count` / `destination_register_count` past that), appended last and present only when not empty (#824, see [analyses](analyses.md#cdc-registers)); an unsynchronized crossing on a `[cdc] quasi_static` register (#827) stays listed with `quasi_static: true`, last in its entry, is not counted in `unsynchronized_count` / `unsynchronized_group_count` and is counted in `quasi_static_count`, appended last to the payload and present only when above 0 (see [analyses](analyses.md#cdc-quasi-static)); a crossing that a `set_false_path` waives for some of its launching registers only stays listed under one that is timed, with the others' processes in `waived_launchers` (first 5, `waived_launcher_count` past that), last in its entry (#517); a synchronizer whose first stage a testbench reads by a hierarchical name keeps its kind and lists the testbench units in `read_by_name` (first 5, `read_by_name_count` past that, #571); a net/endpoint `set_false_path` suppresses everything it covers, and `[cdc] async_groups = "all"` restores the earlier behaviour (#276, see [analyses](analyses.md)). Keys holding their default are left out: absent `scope` / `conditional` mean `null`, `declared_safe` / `collapsed` `false`, `instance_count` / `instances` `0` / `[]`, `gated` `[]`, and `aliases` `[clock]`. The `[cdc] same_clock` config (#248) declares groups of clock nets one domain, for a pass-through the tool keeps apart (a PLL stub, a clock mux tied to one input): a crossing between two domains of one group is neither listed nor counted in `cdc_suspect_count`, but counted in `same_clock_suppressed_count` (per instance path, so the two add up to the undeclared count; an SDC-declared-safe crossing stays in `cdc_suppressed`), and a reset-domain crossing between them in `rdc_same_clock_suppressed_count`; `same_clock` lists the declared groups as `{clocks, domain_count, domains}` (the patterns, and the clock domains they matched as the CDC list names them, first 5), at most 5 (`same_clock_group_count`); all are appended last and present only when non-empty (see [analyses](analyses.md)). `only_with` (#639), last in a `cdc_suspects` or `rdc_crossings` entry and present only then, names the defines a crossing needs that the compile without defines does not have, where `` `ifdef `` branches connect different clocks or resets to an instance; `ifdef_compiles` lists the choices analysed and `ifdef_compiles_left_out` (`{count, with, instances, instance_count}`) those that were not (see [build inputs](build-inputs.md#ifdef-clocks)). A bit of a clock vector that is a clock of its own (#661) is a domain named `ck[1]`; `undecided_clock_bits` (`{count, pins}`), last in the payload and present only then, names the clock pins on a bit that is not known (`ck[sel]`): the bits of that net are one clock there (see [analyses](analyses.md#clock-vector-bits)). `static_derived` (first 5, `static_derived_count` counts them), after it and present only when non-empty, names the nets that plain copies and inversions (`assign sel = ~scan_mode;`) hand the value of a tied net on to (#428, see [analyses](analyses.md#sdc-tie-copies)). An SDC `create_generated_clock` with `-divide_by 1` / `-multiply_by 1` (no `-invert`, `-edges`, `-edge_shift` or `-duty_cycle`) or `-combinational` declares one more group, of its `-source` objects and its own (#250): it follows the configured groups in `same_clock` and alone carries `"source": "sdc"`, last in its entry. `unmatched_name_count` / `unmatched_names` (#254), appended last and present only when some name matches no net, list the `[cdc] static` patterns, `[cdc] same_clock` members and SDC `set_case_analysis` / generated-clock objects that do nothing, at most 10, as `{source, name}` (`source` `static` / `same_clock` / `set_case_analysis` / `sdc_same_clock` / `sdc_clock`; `group` on the same-clock ones, `file` / `line` on `set_case_analysis`; a `[cdc] clock_cells` entry that passes no clock is a `clock_cells` entry (`name` the cell pattern, `clock_in`, `clock_out`, `instances`), after the `same_clock` ones (#819, see [analyses](analyses.md#cdc-clock-cells)), then an `[rdc] implies` pattern that matches no net as a `rdc_implies` entry with its `pair` (#823, see [analyses](analyses.md#reset-data-implies)); since #264 every SDC clock's own objects are checked, a `sdc_clock` entry carrying `clock`, `file` and `line`, and `reason` with `copies` when some net has the name but the clock is defined on none, and a `sdc_clock_copies` entry when it is defined on every copy its path fits, #532; a `sdc_clock_source` entry for a `-source` object that matches no net, #533; `in_block`, last, on a `[cdc]` name, SDC object or `sdc_guard` net whose name only generate blocks have, as `unit.block.net`, first 5, `in_block_count` past that, then `in_block_names`, how to write it, first 3, `in_block_name_count` past that, #476); a bare name that matches nets only outside the top-level units carries `declared_in` (the units, first 5; `declared_in_count` past that) last (#269), and an SDC clock's `get_ports` object that matches only sub-module ports is a `sdc_port` entry (`clock`, `file`, `line`, `declared_in`, and `ambiguous: true` when it names no net) (#271); since #281 a `set_false_path` or net-tying `set_case_analysis` `get_ports` object is checked the same way, its `sdc_port` entry carrying `file`, `line`, `declared_in`, `ambiguous` and, last, `command` (`set_false_path` / `set_case_analysis`) in place of `clock`, and a `set_false_path` object that waives nothing is a `set_false_path` entry (`file`, `line`, and, last, `query: "clocks"` for a `get_clocks` object that names no clock, #298, or `query: "cells"` for a `get_cells` object naming an instance with no flop under it, #329, plus `role: "through"`, last, for a `-through` instance no crossing passes through, #340; or `flattened` (at most 3 readings, `flattened_count` past that) for an object whose flattened name reads as several paths, #372, #392, then `flattened_instance: false` when those are paths of a net, pin or register rather than instance paths, #396); since #427 a `set_false_path`, `set_case_analysis` or `sdc_clock` entry whose object names an instance array or a generate loop with no index, which names no element, carries `indexed`, last: the object with an every-element index in its own style (`u[*]/a_q`, `g[*].u/a_q`, `u:*:a_q`); since #521 a `set_false_path` entry whose `get_cells` name without a path has instances below the top level only carries `below`, last (at most 3 paths that name them, `below_count` past that), or `top_units` (the units `[build].top` names, one inside the other, that each hold one), and since #582 so does the entry of a register, pin or net name without a path (`set_false_path`, `set_case_analysis`, `sdc_clock`, `sdc_same_clock`), after `declared_in`, the modules that have one; since #647 so does the entry of a path whose first step is only further down than the top level (these sources and `sdc_clock_source`), then `relative: true` and, where the object also reads as a flattened name from the top level, `flattened_name_of` (those paths); since #413 a `sdc_same_clock` entry carries `indexed` too, and `flattened`, after `sdc_port`; an object an SDC `if {[llength [get_ports -quiet NAME]] > 0}` guard needs that does not exist (no top-level port, or no `get_cells` path from a top-level unit) is a `sdc_guard` entry (`query` `ports` / `cells`, `file`, and the `line` of the `if`): the commands under it are not read (#283); since #295 `query` may also be `nets` / `pins`, and an object an absence test or `else` branch needs absent that exists carries `negate: true`, last; a `set_false_path` `get_ports` object that matches a top-level port but waives some crossing only through sub-module ports of the same name (no top-level match and no other declaration waives it; a sub-module port bound to a matched port of its parent counts as top-level) is a `sdc_port_waiver` entry (`file`, `line`, `declared_in`, `command`, `waived` (first 5 signals, `waived_signal_count` past that) and `waived_count`, the crossings), after `sdc_guard` (#294); a `set_false_path` with only one of `-setup` / `-hold` or `-rise` / `-fall`, or a one-edge object, that the false paths of all SDC files (by any name of the same net) leave uncovered is a `sdc_half_false_path` entry (`name`: the command's objects, `file`, `line`), after `sdc_port_waiver` (#307); a `set_false_path` with several `-from` / `-through` / `-to` options the graph cannot match to a crossing, which stays listed, is a `sdc_undecided_false_path` entry (`name`, `file`, `line`), after `sdc_half_false_path` in the source order (#314), and one on some bits of a vector whose crossing takes others, too, stays listed for them as a `sdc_partial_false_path` entry (the same keys), right after it (#692), as is one with a `-through` net on only some of the combinational paths into the crossing (#327) or an instance object it cannot match (#329; a `-through` instance, or a pin of one, on only some of those paths, #340, #515); a generated clock whose master is not known while some `get_clocks -include_generated_clocks` object is read is a `sdc_generated_clock` entry (`file`, `line`, `reason`, and, last, `object` with its `flattened` / `indexed` for a `-source` object that names no net and that a hint says how to write, #413), after `sdc_undecided_false_path` (#311); a path that names something at the top level of one unit and fits only further down in another one, with no `[build].top`, is a `sdc_other_top` entry (`file`, `line`, `command` or `clock`, `role: "source"` for a `-source` object, `named_in` / `named_in_count`, `below` / `below_count`), after `sdc_generated_clock` (#647); a `get_ports` object of a false path with several options that matches a `-from` output port or a `-to` input port (no path startpoint / endpoint, so that match waives nothing) is a `sdc_port_direction` entry (`file`, `line`, `role`), after `sdc_generated_clock` (#342), as is, since #347, the `-from` object of a single-option false path that matches a top-level output port, and, since #348, a `-through` object that matches an output port (`role: "through"`; alone, a top-level one), through which no flop-to-flop path passes; a `-to` input pin or `-from` output pin of a hierarchical instance that the path of a listed crossing only passes is a `sdc_pin_feed_through` entry (`file`, `line`, `role`, `listed`: the names of the crossings' nets, at most 5, plus `listed_signal_count` past that), after `sdc_undecided_false_path` (#518), and since #522 so is a pin whose path ends in the reset of a flop (`reason: "reset"`, last) or a `-from` inout pin before logic (`reason: "inout"`); a `-to` object matching an output pin of a hierarchical instance (`get_pins u/q`), or a `-from` object an input pin, is a `sdc_pin_direction` entry (`file`, `line`, `role`, `direction`, and `flop`, the object naming the flop behind the pin, when one captures or launches a crossing; plus `pins`, and `pin_count` past three, the pins it is about, when a glob matches something else as well, #431), last (#391): it is read as a point on the path, alone and joint, so it waives only the crossings on its net that pass it (#515) and none into or out of that flop; a `-group` object of a `set_clock_groups` that names no clock is a `set_clock_groups` entry (`file`, `line`, and `matches`, the clocks a pattern matches, at most 3, `match_count` past that), after the `set_false_path` ones (#531). The payload lists the entries in that source order, then by name; the `sdc_undecided_false_path` entries, found while the crossings are matched, take their place in it too (#322) (see [analyses](analyses.md#sdcxdc-support-at-a-glance)) |
| `find_signal_drivers` | `signal`, `module`, `readers`, `limit`, `offset` | "what drives signal X in module Y?" (`readers=true` for the readers); `v` of a package also finds the units that say `pk::v` (#573), and `q` those that say `u.q` (#571) |
| `uvm_topology` | — | UVM components by role and testbench→DUT `TEST_COVERS` links |
| `power_domains` | — | UPF power domains with their resolved element instances and isolation/retention/level-shifter strategies |
| `protocols` | — | bus/handshake protocols recognised from port-name families per module/entity/interface — `axi`, `axi-lite`, `apb`, `ahb`, `valid-ready` — with role (`master`/`slave`/`source`/`sink`; per-modport roles on an SV interface), member ports, missing required signals and confidence (0.4 partial, 0.6 complete signal set, 0.8 confirmed by a declared modport). Counts exact, list capped at 100 |
| `subsystems` | `limit` (default 50), `offset` | the design's "organize" layer: each direct child instance of a top-level unit (`top/instance`) with the unit it instantiates and its sub-tree size (`unit_count`, `instance_count`, `depth`), plus relations between sibling subsystems — `connected` (share a data net in the parent), `shared_clock` / `shared_reset` (bound to the same clock/reset net, by the clock / reset reports' resolved aliasing), `shared_protocol` (same protocol family). `weight` counts shared nets/families; `confidence` is the strongest evidence, each evidence the min of its edges (1.0 named binding, 0.8 `.*`; protocols 0.4/0.6/0.8). Exact counts; `relations` are those touching the page, capped at 100 |
| `search_nodes` | `name` glob, `kinds` (e.g. `module`, `signal`, `class`), `file` glob, `limit`, `offset` | anything else — the general node search |

## Using the graph without MCP

If the MCP server cannot be configured in your environment (or you'd rather an
agent shell out than speak MCP), the same tools are available as plain
commands under `hdl-kgraph tools`, printing the **identical** JSON envelope to
stdout. These use the same bounded, index-backed reader the MCP server does —
not a full-graph load — so they stay fast on large designs, and they need only
the base install (no `[mcp]` extra):

```sh
hdl-kgraph tools mental-model                    # one-call overview
hdl-kgraph tools find-module 'fifo*' --limit 5
hdl-kgraph tools hierarchy                       # top-level units
hdl-kgraph tools hierarchy df_top --depth 2
hdl-kgraph tools find-signal-drivers stage --module df_top
hdl-kgraph tools impact adder | jq '.summary'
hdl-kgraph tools search-nodes '*' --kind signal --file 'rtl/*'
```

<a id="port-map"></a>**The two forms of `port_map` / `tools port-map` (#182).** By default a port, a
parameter and a connection are one line each, as the declaration reads, with the type before the
name for VHDL too:

```json
{"units": [{"name": "fifo", "kind": "module", "file": "rtl/fifo.sv", "line": 3,
  "parameters": ["DEPTH=16", "type T=logic [7:0]"], "localparams": ["PTR_W=$clog2(DEPTH)"],
  "ports": ["input logic clk", "input T d", "output logic [PTR_W:0] level", "bus_if.slave bus"],
  "instances": [{"name": "top.u_fifo", "file": "rtl/top.sv", "line": 40,
    "connections": [".clk(clk)", ".d(rx_d)", ".level()", ".* (bus)"]}]}]}
```

- `localparams` is there only when the unit has some, `instances` only with `instance`.
- `.level()` is left open. The ports that a `.*` connects are one line. A connection that is not
  certain ends in its confidence, `.nope(x) (confidence 0.6)`: here, the module has no such port.
- ``(only in an `ifdef branch not taken)`` marks a port or parameter that the build does not have,
  ``(another value in another `ifdef branch)`` a default that a define changes.
- `verbose=true`, or `--verbose` on the command line, gives a record for each instead, with `id`,
  `line`, `index`, `attrs` and each binding's `confidence`: the only form up to 2.6.0. A script that
  reads `.units[].ports[].name` needs it.

Subcommand names and options mirror the tools above
(`find-module`, `hierarchy`, `who-instantiates`, `port-map`, `impact`,
`clock-domains`, `find-signal-drivers`, `uvm-topology`, `search-nodes`); pass
`--db` to point at a specific `graph.db`. Pipe through `jq` to slice the result.

Two other MCP-free fallbacks exist:

- **HTTP transport** — `hdl-kgraph serve --mcp --http 127.0.0.1:8000` exposes the
  same tools over streamable HTTP (see [HTTP authentication](#http-authentication)).
  Still the MCP protocol, so the client must speak MCP-over-HTTP.
- **Static export** — `hdl-kgraph export --format json` dumps the whole graph to a
  node-link JSON file an agent can read directly (loads everything; best for
  whole-design-in-context rather than per-query lookups).

## Cold-checkout walkthrough

The M6 acceptance flow, from nothing to answers:

```sh
git clone <your-design-repo> && cd <your-design-repo>
pip install 'hdl-kgraph[mcp]'
hdl-kgraph build .
hdl-kgraph setup --yes
```

Then ask your assistant, e.g.:

- *"What drives signal `stage` in module `df_top`?"* →
  `find_signal_drivers(signal="stage", module="df_top")`
- *"What breaks if I change `adder`'s ports?"* →
  `impact_of_change(target="adder")` (or `port_map` first for the current
  shape)
