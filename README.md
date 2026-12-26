# hdl-kgraph

[![CI](https://github.com/hdl-tools/hdl-kgraph/actions/workflows/ci.yml/badge.svg)](https://github.com/hdl-tools/hdl-kgraph/actions/workflows/ci.yml)

**A knowledge graph for your HDL design.** hdl-kgraph parses SystemVerilog,
Verilog, and VHDL into a local SQLite graph of modules, instances, ports,
signals, classes, and packages — plus the relationships between them: design
hierarchy, connectivity, clock domains, and more. Query it from the CLI, from
scripts, or from an AI assistant over MCP.

It also links SV `DPI-C` imports/exports to their C/C++ definitions, and cocotb
testbenches to the DUTs they drive.

> **v2.4.0 — stable.** M1–M8 shipped. v2.0 made it scale to 10–100+ GB designs:
> no `query` command loads the whole graph, whole-design reports are precomputed
> at build with an out-of-core SQL fallback, and `update` re-links and rewrites
> only the rows a change touched.
> [Roadmap](#roadmap) · [Docs](docs/README.md)

## Why

HDL codebases *are* graphs, but the tools that understand them are locked inside
simulators and synthesis flows. hdl-kgraph extracts that structure into a
local-first database you can actually query. The architecture follows
[code-review-graph](https://github.com/tirth8205/code-review-graph), adapted for
hardware.

```mermaid
flowchart LR
    subgraph IN["Sources"]
        direction TB
        hdl["SV / Verilog / VHDL"]
        fl[".f filelists<br/>hdl-kgraph.toml"]
        side["C/C++ DPI · cocotb<br/>SDC / Tcl / UPF"]
    end
    p1["<b>Pass 1 — parse</b><br/>tree-sitter, one FileIR<br/>per file, in parallel"]
    p2["<b>Pass 2 — link</b><br/>cross-file resolution,<br/>confidence-scored edges"]
    en["<b>--enrich</b> (opt-in)<br/>pyslang / GHDL overlay"]
    db[("<b>graph.db</b> (SQLite)<br/>+ precomputed summaries")]
    subgraph OUT["Consumers"]
        direction TB
        cli["CLI: query · tree · tools"]
        mcp["MCP server (serve)"]
        viz["visualize → HTML"]
        exp["export → GraphML / GEXF / JSON"]
    end
    IN --> p1 --> p2 --> en --> db
    p2 --> db
    db --> OUT
```

## Quickstart

```bash
pip install hdl-kgraph

hdl-kgraph build ./rtl            # parse sources -> ./rtl/.hdl-kgraph/graph.db
hdl-kgraph build -f sim/tb.f      # or drive the build from a vendor filelist
hdl-kgraph status                 # files, parse errors, node/edge counts
hdl-kgraph tree soc_top           # design hierarchy from a top module
hdl-kgraph query instances-of fifo
hdl-kgraph query unresolved       # what couldn't be resolved (vendor IP, macros)
```

Most commands take `--json`. Unresolved targets render as `[?]` and ambiguous
matches as `[~0.6]`: every cross-file edge carries a confidence score — the
graph's honest contract about what was *proven* syntactically versus *inferred*
by name ([extraction](docs/internals/extraction.md)).

## Benchmark

A 69-file RV32I SoC (~21k lines of RTL), single laptop core:

| | |
|---|---|
| Full build | **3.1 s** → 5,013 nodes, 13,403 edges, 11 MB database |
| Incremental `update` after a one-file edit | **0.9 s** (68 files re-linked, not re-parsed) |
| `find_module` / `who_instantiates` | **1–2 ms** |
| `clock_domains`, whole-design | **0.6 ms** (precomputed at build) |

Reproduce with `hdl-kgraph build <rtl>` and `hdl-kgraph status`. Localized
queries track the size of the *answer*, not of the design — which is what makes
the tool usable well beyond this size.

**Is querying the graph actually cheaper than grepping it?** `hdl-kgraph bench`
measures that on *your* design rather than asking you to take it on faith. Run
live through Claude Code over 32 runs, the graph was **51.6% faster** with 46.8%
fewer tokens at the median — but **two of the four tasks lost**, and the docs say
which and why. (One of them, `port-map`, has had a compact answer since #182, which
the live runs below do not have yet.) → [benchmarks](docs/scale/benchmarks.md)

<img src="docs/img/bench-live-ab.svg" alt="Live A/B per task: who-instantiates +56.6% time / +60.1% tokens; impact +74.0% / +70.1%; clock-domains −45.3% / −34.1%; port-map −29.9% / −37.6%" width="720">

## How this differs

The closest free alternatives are *full elaborators*: **Verible**,
**Surelog/UHDM**, **Verilator `--xml-only`**. They are excellent, and they need
a complete, compilable design. hdl-kgraph's default tier is *syntactic*
(tree-sitter), so it builds a graph from incomplete or in-progress RTL that an
elaborator would reject — then `--enrich` overlays a real frontend
(pyslang/GHDL) where one is available.

| | Verible | Surelog/UHDM | Verilator | hdl-kgraph |
|---|---|---|---|---|
| Parses incomplete / broken sources | partial | no | no | **yes** |
| Dependencies | C++ build | C++ build | C++ build | **pip, pure-Python** |
| Output store | Kythe graph | UHDM model | XML AST | **local SQLite** |
| AI / MCP query surface | — | — | — | **yes** |
| Full elaboration | — | yes | yes | opt-in (`--enrich`) |

So it sits *alongside* these rather than against them, and a native elaborator
can plug in as an [enrichment backend](docs/internals/enrichment.md).

## Features

- **Real-world build inputs** — `.f` filelists, defines, include dirs, VHDL
  library mapping, `hdl-kgraph.toml`, per-file parse diagnostics.
  → [build-inputs](docs/usage/build-inputs.md)
- **Incremental updates** — `update` re-parses only changed files and their
  include/macro dependents; `watch` does it on every save burst.
  `detect-changes` and `impact` answer "what changed, and what does it affect?"
  in CI. → [incremental](docs/usage/incremental.md)
- **Database merge & subtree caching** — assemble per-block databases into one
  SoC graph, byte-identical to a monolithic build, and rebuild only the block
  that changed. → [merge](docs/usage/merge-design.md)
- **Mixed Verilog/VHDL** links into one hierarchy in both directions;
  cross-language matches score ≤0.8, never 1.0.
  → [extraction](docs/internals/extraction.md)
- **Analyses** — clock domains, reset trees, CDC suspects, signal
  drivers/readers, UVM topology, lint checks, metrics, and a self-contained
  interactive HTML visualization. CDC and RDC are SDC/XDC-aware: clock
  groups, false paths (joint `-from`/`-through`/`-to`, one-sided clocks),
  generated clocks, register names and case analysis; what a constraint
  cannot apply is listed in `unmatched_names`.
  → [analyses](docs/usage/analyses.md#sdcxdc-support-at-a-glance)
- **AI assistants over MCP** — `hdl-kgraph setup` configures installed
  assistants and seeds their instruction files; `serve` exposes thirteen read-only,
  paginated tools, starting with `mental_model`: a one-call design overview with
  a trust header, sized for an agent's context. No MCP? The same tools are JSON-printing commands under
  `hdl-kgraph tools …`. → [mcp](docs/usage/mcp.md)
- **Review digest** — `review` emits counts only, never identifiers, so it is
  safe to export from an air-gapped tree and diffs cleanly across builds.
  → [review](docs/usage/review.md)

<img src="docs/img/viz-hierarchy.png" alt="hdl-kgraph visualize: hierarchy view of tests/fixtures, showing ambiguous [~0.6] and unresolved [?] instances" width="720">

<sub>`hdl-kgraph visualize` on this repo's test fixtures — one self-contained HTML file, no network needed.</sub>

## What gets extracted

- **Design units** — modules, interfaces, packages, programs; VHDL entities,
  architectures, packages, configurations
- **Structure** — instances with port connections and parameter overrides,
  `include`/`define` relationships, filelists
- **Verification** — SV classes (UVM hierarchies via inheritance), constraints,
  covergroups, assertions/properties/sequences, clocking blocks
- **Dataflow** — signal drivers/readers (process-, assign-, and instance-level),
  clock and reset trees, CDC-suspect crossings

Modports, checkers, and generate blocks are *not* extracted yet.

The core of the schema (a subset — the full list is in [ROADMAP.md](ROADMAP.md#edge-kinds)):

```mermaid
flowchart LR
    FILE -- DECLARES --> MODULE
    MODULE -- DECLARES --> INSTANCE
    MODULE -- DECLARES --> PORT
    MODULE -- DECLARES --> SIGNAL
    MODULE -- DECLARES --> PROCESS
    INSTANCE -- INSTANTIATES --> MODULE
    INSTANCE -- CONNECTS --> PORT
    MODULE -- IMPORTS --> PACKAGE
    PROCESS -- "DRIVES / READS" --> SIGNAL
    PROCESS -- "CLOCKED_BY / RESETS" --> SIGNAL
    ARCHITECTURE -- IMPLEMENTS --> ENTITY
    CLASS -- EXTENDS --> CLASS
    TEST["test / UVM test / cocotb"] -- TEST_COVERS --> MODULE
    SVF["SV FUNCTION (DPI-C import)"] -- FOREIGN_BINDS --> CFUNC["C FUNCTION"]
```

Every cross-file edge carries a confidence score:

| Score | Meaning | Rendered |
|---|---|---|
| `1.0` | resolved (same-file definition, or unique match with imports honored) | — |
| `0.8` | unique cross-file name match (or cross-language match) | — |
| `0.6` | ambiguous — multiple candidates, one edge per candidate | `[~0.6]` |
| `0.4` | heuristic (e.g. `CLOCKED_BY` inferred from `clk`/`clock` naming) | — |
| unresolved | stub node (vendor IP, encrypted models, missing includes) | `[?]` |

`--enrich` upgrades edges a native frontend confirms to `1.0`.

Where an analysis is blind, it says so rather than staying silent: a module
instantiated on more than one clock is analysed per instance path, and a clock
merge that still cannot be separated is reported `degraded`, not as having no
clock crossings
([#176](https://github.com/hdl-tools/hdl-kgraph/issues/176),
[#180](https://github.com/hdl-tools/hdl-kgraph/issues/180)). Full list and
details: [extraction](docs/internals/extraction.md).

## Roadmap

| Milestone | Theme |
|---|---|
| M1–M3 (v0.1–0.3) | SV/Verilog graph + CLI; preprocessor and `.f` filelists; VHDL + mixed-language linking |
| M4–M6 (v0.4–0.6) | Incremental updates and watch mode; clock/reset/CDC analyses, lint, visualization; MCP server |
| M7–M8 (v0.7–v1.x) | Semantic enrichment (pyslang + GHDL); C/C++/Python boundary (DPI-C, cocotb) |
| M9–M10 (v1.x) | Chisel/FIRRTL, Amaranth, SpinalHDL; Tcl/SDC/UPF constraints, Perl, SLN |
| v2.0–v2.2 | Out-of-core reads, precomputed summaries, dirty-closure incremental link — delivered |

Details and acceptance criteria: [ROADMAP.md](ROADMAP.md).

## Development

```bash
git clone https://github.com/hdl-tools/hdl-kgraph
cd hdl-kgraph
pip install -e .[dev]
ruff check . && ruff format --check . && mypy && pytest
```

See [CONTRIBUTING.md](CONTRIBUTING.md). The single most useful contribution
right now: the smallest HDL file that breaks extraction.

## License

[MIT](LICENSE)
