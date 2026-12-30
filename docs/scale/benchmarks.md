# Benchmarks

The first two sections measure the *tool* (how fast it builds and reads). The
last measures the *claim* — that routing design questions through the graph
costs an AI assistant fewer tokens than grepping the RTL, and answers correctly
where grep does not. That one ships as a command, `hdl-kgraph bench`, so a user
can check it against their own design instead of trusting a table here.

## Headline numbers

Every figure below is recorded in full, with its corpus and caveats, in the
section named alongside it. Read the section before quoting the number.

| what | measured | where |
|---|---|---|
| Incremental update, 1 file edited in a 2000-file design | **1.29 s** (budget < 1.8 s) | [M4 target](#m4-target-incremental-update-of-1-file-in-a-2k-file-design-1-s) |
| Localized query on 140 940 nodes / 323 831 edges | **0.7–3.7 ms**, vs ~5000 ms for a full load | [Read latency](#read-latency-bounded-queries-vs-a-full-graph-load) |
| Whole-design `clock_domains` / `uvm_topology` | **<0.5 ms** (precomputed at build) | [Read latency](#read-latency-bounded-queries-vs-a-full-graph-load) |
| Offline context saving, RV32I SoC | **97.9% median** per question — but **82.4% mean**, and one question is −32.8% ([+83.4% since #182](#re-measured-2026-12-26-port-map-after-182)) | [Context savings](#context-savings-what-an-assistant-pays-per-question) |
| Live agent A/B through Claude Code | **51.6%** faster, 46.8% fewer tokens (32 runs, 30 valid) — **2 of 4 tasks lost** | [Live agent A/B](#live-agent-ab-opt-in-spends-api-budget) |

Two things the table cannot convey, and which the sections say plainly:
**localized query latency tracks the answer size, not the design size** (so it
does not degrade as the graph grows), and **the graph loses on some questions** —
the clock-domains task costs about 45% more with the graph, with no reliable speedup
([live re-run after #193](#live-re-run-after-193)), and `port-map` on hand-written RTL was
cheaper to grep until its answer became compact
([#182](#re-measured-2026-12-26-port-map-after-182)). The offline figures are an upper bound
on the saving, not a prediction of it: a live agent greps far more cleverly than
any scripted baseline.

## M4 target: incremental update of 1 file in a 2k-file design < 1 s

Procedure (fully scripted):

```bash
pip install -e .
python scripts/bench_incremental.py --files 2000
```

`scripts/gen_corpus.py` generates a synthetic 2000-file SystemVerilog design
(a `top` → mid → leaf instantiation tree; ~10% of leaves include a shared
header, ~10% of mids import a shared package), `bench_incremental.py` times a
full `build`, edits one leaf module, and times the `update`. The script exits
non-zero when the target is missed.

### Recorded results

| version | machine | corpus | full build | update (1 leaf edited) | target |
|---|---|---|---|---|---|
| v0.4 (M4) | Linux container, Python 3.11 | 2000 files, 11 992 nodes, 18 364 edges | 1.36 s | **0.85 s** | < 1 s ✅ |
| v0.5 (M5) | Linux container, Python 3.11 | 2000 files, 14 086 nodes, 32 341 edges | 1.94 s | **1.29 s** | < 1.5 s ✅ |

**Budget bump to < 1.8 s (precomputed summaries).** The whole-design reports
(clock domains / CDC, UVM topology) cannot be answered from a bounded subgraph,
so the build computes them once — while the graph is in memory — and persists
them, letting the MCP `clock_domains`/`uvm_topology` tools read O(1) at any
design size (see [scalability.md](scalability.md)). That adds a fixed
whole-design pass to each build/update (~0.25 s on the M5 corpus), so
`bench_incremental.py` now defaults to `--target-s 1.8`.

**Why the M5 number is higher:** dataflow extraction grew the same corpus's
graph by ~76% more edges (DRIVES/READS/CLOCKED_BY/RESETS plus SIGNAL and
PROCESS nodes), and every edge is re-linked and re-saved on each update
(steps 2–4 below scale with graph size, not with the edit). The M4
acceptance (< 1 s) was met and recorded at M4; the M5 budget was < 1.5 s —
the threshold at which a `--no-dataflow` build flag or a partitioned
re-link (see the escape hatch) becomes worth its complexity. The precomputed
summaries (above) then raised the current budget to < 1.8 s, and
`bench_incremental.py` defaults to `--target-s 1.8` accordingly.

### Where the update time goes

On the default (bounded) path an `update` costs:

1. re-hash every file to detect changes (one `discover` pass);
2. replay the macros of the clean units and parse the dirty ones;
3. re-link the dirty closure from SQLite, and write the rows it changes;
4. **refresh what is computed from the whole design**: the `TEST_COVERS`
   edges, the SDC `create_clock` evidence, and the stored summaries
   (clocks / CDC / RDC, subsystems, power, protocols, UVM).

Steps 1 to 3 follow the number of files and the size of the edit. Step 4
does not: it reads the whole design however small the edit is, and it grows
with clocking, SDC and hierarchy, not with the file count. The < 1.8 s budget
above is for the synthetic 2000-file corpus, which has no clocks. A real SoC
with a quarter of its files takes several times as long (below).

`--no-bounded-link`, VHDL and `--enrich` re-link more than the dirty closure,
with the prior graph or every stored unit in memory, and compute the summaries
from that graph.

#### Real SoC: the summary refresh (#454)

claude_verilog_test@4f243795 without `pnr/`, `micro_p/`, `sim/` and
`slpp_all/`: 435 files, 12,046 nodes, 31,427 edges; with the SoC's SDC
(`sky130_soc.sdc`) 436 files, 12,095 nodes, 31,900 edges. `run_update` after an
edit of `rtl/npu/npu_weight_mem.sv`, three runs each, the two versions in turn,
on a shared 4-core machine (compare the columns, not the exact seconds):

| edit | SDC | before | after |
|---|---|---|---|
| a comment at the end of the file | no | 7.5–7.9 s | **0.6–0.8 s** |
| a comment at the end of the file | yes | 9.2–10.0 s | **0.7–1.2 s** |
| a new register | no | 6.9–9.1 s | 6.5–7.8 s |
| a new register | yes | 8.3–8.8 s | 7.6–8.2 s |

- **An edit that changes no `nodes` or `edges` row keeps the summaries.** A
  comment, white space or a constant the graph does not record skips step 4.
  An edit that moves a line is not one of those: the summaries list line
  numbers.
- **The refresh scans the design once.** The clock view, and the binding,
  copy, gate and select scans under it, were built again for each summary
  that reads them. The clock, RDC and subsystem summaries now share them, so
  an edit that changes logic pays for three alias views and not four, and for
  the binding scan once and not four times. That is about 1 s of the
  subsystem summary; as the table shows, not much more than the noise.
- What remains is the CDC and RDC analysis itself (`clock_summary_sql`, 4
  to 6 s of an update that changes logic).

`bench_incremental.py` adds an assign to one leaf, so the time it checks
against the budget includes the refresh, and then times a comment-only edit:
1.2–1.6 s and 0.4–0.5 s in three runs.

#### Real SoC with `pnr/`: wildcard SDC names (#600)

The runs above leave out `pnr/`, `micro_p/` and `sim/`. The whole repository
is 686 parsed files, 17,904 nodes and 82,859 edges. Two of its SDC files hold
`get_cells -hierarchical {*ex1a_ex1b_reg_q*}` and `{*ex1c_ex1b_reg_q*}`, which
may be flattened netlist names: each is compared with the flattened name of
every instance chain. `hdl-kgraph update` after adding a comment to
`dft/tessent/mbist/rtl/mbist_eval_top.sv`, on a shared 4-core machine:

| | time |
|---|---|
| before: the names are built again for each wildcard | 8.5–9.5 s |
| after: they are built once per link | **2.9–3.5 s** |

The SDC names are resolved on every link, also when no SDC file changed.
Designs without such names are as fast as before.

#### Real SoC: an update without WAL (#494)

The same SoC without the SDC and without WAL (SQLite's `unix-dotfile` VFS), a
comment edit of `rtl/npu/npu_weight_mem.sv`. The files are all `files` rows,
skipped ones included; the time is one run on a loaded machine:

| | nodes | edges | files | CDC suspects | `update` |
|---|---|---|---|---|---|
| `build` | 12,046 | 31,427 | 644 | 1,191 | – |
| `update` before | 2,263 | 2,245 | 210 | **0** | 1.7 s |
| `update` after (a full rebuild) | 12,046 | 31,427 | 644 | 1,191 | 19.5 s |

With WAL the results and the path are the same before and after.

### Escape hatch if a larger design misses the target

The full-rewrite save and whole-graph re-link are the first things to
revisit: per-file `DELETE`/`INSERT` of nodes and edges plus a scoped re-link
of only the affected name partitions would cut steps 3–4 to near zero, at
the cost of real invalidation bookkeeping. Measure first — the benchmark
script accepts `--files N`.

## Read latency: bounded queries vs a full graph load

```bash
python scripts/bench_query.py --files 20000
```

`bench_query.py` builds a large synthetic design and times each MCP tool
through `GraphQuery` (`hdl_kgraph/storage/query.py`), which answers from a
*bounded subgraph* hydrated through the SQLite indices rather than loading the
whole graph. It contrasts that with one `SqliteStore.load()` — the cost the old
read path paid on *every* call. As of v2.2.0 the CLI `query` subcommands answer
through this same bounded reader, so these numbers apply to the CLI too — no
`query` command full-loads the graph.

### Recorded results

| corpus | full `load()` | find_module | port_map | get_hierarchy (subtree) | impact_of_change | clock_domains / uvm (precomputed) |
|---|---|---|---|---|---|---|
| 20 000 files, 140 940 nodes, 323 831 edges | ~5000 ms | **0.9 ms** | **0.7 ms** | **3.7 ms** | **120 ms** | **<0.5 ms** |

A localized query is **1000–16000×** faster than the old per-call load, and —
crucially — its latency tracks the *answer* size, not the design size, so it
does not grow as the graph scales toward 10–100+ GB (where a full load no
longer fits in memory at all).

**Whole-design queries stay O(design).** A query whose answer *is* most of the
graph — `search_nodes("*")`, `get_hierarchy` of a top that directly contains
the whole design, `find_signal_drivers` of a net present in every module —
necessarily touches the whole graph and is not faster than a load. These are
reported separately by the script; the target covers the localized tools.

## Per-phase timing: gauging the parallel-build / merge payoff

`hdl-kgraph build --timings` prints a per-phase wall-clock breakdown:

```bash
hdl-kgraph build path/to/design --timings
```

```text
  timings:
      discover            0.41s  (  3.0%)
      parse (pass 0+1)    9.80s  ( 71.0%)
      link (pass 2)       2.90s  ( 21.0%)
      persist             0.70s  (  5.0%)
      parallelizable      10.21s ( 74.0%)  [discover+parse: split across partitions]
      serial link          2.90s ( 21.0%)  [paid once at merge]
```

The split answers whether a *distributed build + database merge* would pay off.
A merge runs discovery and pass 0+1 (preprocess + parse) independently on each
partition — that is the `parallelizable` line — and pays pass 2 (link) **once**
over the combined IRs at merge time (the `serial link` line). When parse
dominates (as above), splitting across machines / IP blocks and merging cuts
wall-clock roughly in proportion to the parallelizable share divided by the
worker count; when the link dominates, merging saves little, because the link is
not parallelized by splitting the build.

Note pass 0 (preprocess) and pass 1 (parse) are fused in `parse`: the pipeline
streams parse tasks to the worker pool as it preprocesses each unit, so they
cannot be timed apart without serializing them. Pass 1 is *already*
`--jobs`-parallel on one machine, so the unique wins a multi-invocation merge
adds are (a) parallelizing the otherwise-serial pass 0 across partitions and
(b) scaling pass 0+1 beyond one box's cores.

Measure on a representative design (or generate one with
`python scripts/gen_corpus.py`) before committing to the merge feature.

### Enrichment phase breakdown

On large designs `--enrich` (pass 3, native-frontend elaboration) is the
dominant phase — and a database merge **cannot** parallelize it, since
elaboration is whole-design and runs once over the full source. When the
`enrich (pass 3)` line dominates, optimize *it*, not the parallelizable split.

To see where elaboration spends its time, `--timings` breaks pass 3 down further
whenever it ran:

```text
  enrich phases (% of pass 3):
      slang:enrich        2252.036s  ( 99.4%)
      slang:apply            1.444s  (  0.1%)
        slang/walk_tree     2208.899s ( 97.5%)
        slang/walk_members   447.123s ( 19.7%)
        slang/walk_hierpath   43.405s (  1.9%)
        slang/parse_trees     33.835s (  1.5%)
        slang/reconcile        4.088s (  0.2%)
        slang/summarize        2.067s (  0.1%)
        slang/elaborate_root   0.950s (  0.0%)
        walk_instances     2,379,941  (928.13 us/instance)
```

Top-level spans (`slang:enrich`, `slang:apply`) tile the pass and sum to
`enrich (pass 3)`; the indented `slang/...` rows detail `slang:enrich`:

- `slang/parse_trees` — `SyntaxTree.fromFile` + `addSyntaxTree` per file;
- `slang/elaborate_root` — `Compilation.getRoot()`. Measured at well under a
  second even on multi-million-node designs: slang elaborates **lazily**, so
  `getRoot()` is nearly free and the real elaboration happens on demand during
  the walk below;
- `slang/walk_tree` — the Python-side recursion over the elaborated instance
  tree, the dominant cost (cost grows with elaborated instance count, i.e.
  generate unrolling). Split into:
  - `slang/walk_members` — iterating each scope's members (`list(scope)`), which
    forces the lazy elaboration;
  - `slang/walk_hierpath` — reading each instance's `hierarchicalPath` (a string
    reconstructed by walking up the parent chain — the suspected super-linear
    term);
  - the residual (`walk_tree − members − hierpath`) is pure Python recursion;
- `walk_instances` — elaborated instances recorded, with the derived
  per-instance cost (`walk_tree / walk_instances`). Measured flat across designs
  (~0.6–1.1 ms/instance on a small CPU block and a multi-million-instance SoC
  alike, the spread being machine/cache variance), so the walk is **linear in
  elaborated-instance count** — the cost is inherent slang elaboration paid
  through the binding, not an algorithmic blowup;
- `slang/summarize` — folding per-instance children into the multiplicity map;
- `slang:apply` — applying the delta (upgrades, elaborated nodes) to the graph.

`slang/walk_hierpath` is consistently ~2% — reconstructing `hierarchicalPath`
is **not** the bottleneck. The dominant residual is the lazy elaboration forced
by touching each instance (`.definition`, `.body`).

A cheap optimization was attempted and **rejected**: skipping re-descent into
instance bodies already walked (slang canonicalizes identical bodies in C++).
Measured on two real designs it never fired — pyslang returns a fresh wrapper
object per `.body` access, so identity-based deduplication finds no shared
bodies (`walk_instances == unique bodies` on both). The walk is therefore the
inherent floor of the pyslang path; a real reduction would need a C++-side slang
visitor or fewer elaborated instances, not a Python-level dedup.

The breakdown is collected by `hdl_kgraph.enrich._profile` via near-free
`perf_counter` accumulators on the real code path (the hot walk uses bare
accumulators rather than a per-node context manager, so the instrumentation does
not distort the per-instance measurement), so the numbers reflect production
behaviour, not a separate harness.

## Subtree caching: re-parse only the changed block

```bash
python scripts/bench_merge.py --files 2000 --blocks 4
```

`bench_merge.py` splits a synthetic corpus into N blocks, builds each into its
own cached database, and merges them. It then edits one block-private file,
rebuilds **only that block**, and re-merges — reusing the other blocks' cached
per-file IRs. It asserts the re-merged graph is byte-identical to a fresh
monolithic build and that the cached rebuild re-parses only the changed block.

### Recorded results

| corpus | full build | full parse | changed block | block parse | re-merge link |
|---|---|---|---|---|---|
| 2000 files, 14 086 nodes (4 blocks) | 2.75 s | 0.92 s | 502 files (25%) | **0.23 s** | **0.53 s** |

*Recorded on a Linux CI container, `--files 2000 --blocks 4`.* The headline:
**parse cost scales with the change** — editing a quarter of the design re-parses
a quarter of it (0.23 s ≈ ¼ of the 0.92 s full parse), not the whole tree — while
the pass-2 link is **paid once** over the unioned IRs (`merge` prints
`linked in …s`). Caching trades a re-parse of the unchanged blocks for a re-read
of their cached IRs plus that single link, so it wins whenever parse dominates
(large syntactic designs); on a tiny corpus the O(design) IR re-load can swamp
the parse saving, so the script gates on the parse-cost claim, not end-to-end
wall-clock. The same caveats as the merge command apply (same-root, syntactic
graph only, preprocessing-self-contained blocks) — see
[merge-design.md](../usage/merge-design.md).

## Context savings: what an assistant pays per question

```bash
hdl-kgraph bench context              # human table
hdl-kgraph bench context --json       # machine-readable, includes every recipe
hdl-kgraph bench fidelity             # where grep gets the answer wrong
```

`hdl-kgraph setup` writes a claim into every assistant's instruction file —
"query the graph instead of grepping the raw RTL" — and until now nothing in
the project measured it. `bench context` prices each design question twice:
once as the JSON envelope an MCP tool returns, once as the grep output plus
the files a no-graph agent would have to read.

Questions are derived from the graph itself (the biggest top-level unit, the
most-instantiated modules, the most-driven signals), ordered by `(-count,
name)`, so the command runs on any design with no hand-written fixtures and
two runs over the same database produce identical numbers.

### The baseline, and why you can trust it

The result is only as honest as the thing the graph is compared against. Five
rules are enforced in code and reprinted under every report:

1. **Same corpus, both arms.** The baseline searches exactly the HDL files the
   graph indexed, read from the `files` table. A real agent greps the whole
   tree — in the SoC below that is 1.2 GB of Verilator objects and P&R
   netlists next to 807 KB of RTL — so this makes the baseline *stronger* than
   reality.
2. **Bounded reads.** `--baseline-max-files` (default 10) caps how many hit
   files the baseline ingests. Rows where the cap binds are flagged `capped`,
   because those rows flatter the baseline.
3. **Published recipe.** Every `rg` command and every file read is listed in
   `--json`, so the search can be reproduced or disputed by hand.
4. **Losses are shown.** Questions where grep is *cheaper* are printed, not
   suppressed — `port-map` was consistently one of them until #182.
5. **Cost only.** Correctness is not scored here; the graph would be both
   contestant and judge. That is what `bench fidelity` is for.

A sixth guard is applied per row: if the graph's answer is **empty**, the row
is shown but excluded from the headline. Pricing a 20-token non-answer against
a 40 000-token grep would manufacture a 99.9% "saving" out of a failure.

Two further notes. The scan is **pure Python, never `rg`**, even where ripgrep
is installed — a dual implementation would make the byte counts depend on the
machine, and ripgrep is not universally present. And the default token count is
a `chars/4` heuristic, named in every report; since the same estimator prices
both arms the *ratio* is robust, and `--tokenizer tiktoken`
(`pip install 'hdl-kgraph[bench]'`) gives exact counts.

### Recorded results

Design: an RV32I + GPU-lite SoC (`claude_verilog_test`). Heuristic tokenizer,
`--baseline-max-files 10`. Two regimes are recorded because the answer differs
between them, and both commands are reproducible as written.

**A. Hand-written RTL and testbenches only** — 84 indexed files, 1 018 929
bytes. Reading the whole design costs ~248 300 tokens; no baseline can exceed
that.

```bash
hdl-kgraph build . --exclude 'pnr/**' --exclude 'micro_p/**' \
                   --exclude 'sim/**' --exclude 'slpp_all/**'
hdl-kgraph bench context
```

| question | target | graph | grep | saved tok | saved % | capped |
|---|---|---|---|---|---|---|
| `hierarchy` | tb_axi_lite_interconnect | 247 | 49 077 | 48 830 | 99.5% | 10/23 |
| `who-instantiates` | rv32i_clock_gate | 456 | 48 944 | 48 488 | 99.1% | |
| `impact` | cdc_2ff_sync | 562 | 58 193 | 57 631 | 99.0% | 10/13 |
| `clock-domains` | *(whole design)* | 401 | 38 277 | 37 876 | 99.0% | 10/48 |
| `who-instantiates` | cdc_2ff_sync | 722 | 37 122 | 36 400 | 98.1% | |
| `who-instantiates` | apb4_register_bank | 634 | 29 566 | 28 932 | 97.9% | |
| `find-signal-drivers` | SLV_PERIPH | 1 015 | 37 104 | 36 089 | 97.3% | |
| `find-signal-drivers` | prdata | 1 132 | 38 739 | 37 607 | 97.1% | 10/17 |
| `impact` | apb4_register_bank | 925 | 29 566 | 28 641 | 96.9% | |
| `port-map` | cdc_2ff_sync | 572 | 1 283 | 711 | 55.4% | |
| `port-map` | apb4_register_bank | 1 947 | 1 466 | **−481** | **−32.8%** | |
| **TOTAL** | | **8 613** | **369 337** | **360 724** | **97.7%** | 4/11 |
| **MEAN / question** | | 783 | 33 576 | 32 793 | **82.4%** | |
| **MEDIAN / question** | | 634 | 37 122 | 36 400 | **97.9%** | |

- **Worst single question by absolute cost avoided:** `impact cdc_2ff_sync` —
  562 vs 58 193, i.e. **57 631 tokens** saved on one question (99.0%).
- **Worst single question by percentage:** `port-map apb4_register_bank` —
  1 947 vs 1 466, i.e. the graph costs **32.8% more**.

**Mean-% and median-% diverge sharply here — 82.4% against 97.9%.** One row
(`port-map`) drags the mean down fifteen points. Neither statistic is wrong,
which is exactly why the tool prints both and refuses to pick: a token-savings
distribution is long-tailed, and any single headline number hides something.
For context budgeting the **aggregate (97.7%)** is the one that matters,
because it is token-weighted.

**What that means in practice.** Those 11 questions cost 8 613 tokens through
the graph and 369 337 without — more than a 200 k context window holds. So the
un-graphed session cannot even ask all 11 questions; the graphed one spends
~4% of its context on them. Put differently: reading the *entire* RTL corpus
costs ~248 300 tokens, so past roughly seven grep-and-read questions you would
have been better off pasting in every file.

**B. The whole tree, including P&R netlists** — 453 indexed files, 12 537 314
bytes, ~3 123 600 tokens to read in full (`hdl-kgraph build`, no exclusions).

| question | target | graph | grep | saved tok | saved % |
|---|---|---|---|---|---|
| `find-signal-drivers` | regs_o | 6 468 | 665 104 | 658 636 | 99.0% |
| `impact` | sky130_fd_sc_hd__mux2_1 | 2 058 | 170 003 | 167 945 | 98.8% |
| `find-signal-drivers` | s_axil_arready | 6 735 | 412 857 | 406 122 | 98.4% |
| `impact` | sky130_fd_sc_hd__fa_1 | 3 046 | 89 748 | 86 702 | 96.6% |
| `who-instantiates` | sky130_fd_sc_hd__mux2_1 | 6 722 | 170 003 | 163 281 | 96.0% |
| `who-instantiates` | sky130_fd_sc_hd__conb_1 | 6 759 | 169 913 | 163 154 | 96.0% |
| `hierarchy` | csa32_8 | 50 806 | 1 178 791 | 1 127 985 | 95.7% |
| `who-instantiates` | sky130_fd_sc_hd__fa_1 | 6 572 | 89 748 | 83 176 | 92.7% |
| `port-map` | sky130_fd_sc_hd__mux2_1 | 50 384 | 227 862 | 177 478 | 77.9% |
| `port-map` | sky130_fd_sc_hd__fa_1 | 55 911 | 227 953 | 172 042 | 75.5% |
| `clock-domains` | *(whole design)* | 13 039 | 40 761 | 27 722 | 68.0% |
| **TOTAL** | | **208 500** | **3 442 743** | **3 234 243** | **93.9%** |
| **MEAN / question** | | 18 955 | 312 977 | 294 022 | **90.4%** |
| **MEDIAN / question** | | 6 735 | 170 003 | 167 945 | **96.0%** |

- **Worst single question by absolute cost avoided:** `hierarchy csa32_8` —
  50 806 vs 1 178 791, i.e. **1 127 985 tokens** saved on one question (95.7%).
- **Worst single question by percentage:** `clock-domains` at 68.0% — the
  graph's weakest row here is still a better-than-3× win.
- **All 11 rows hit the read cap**, so the grep column is a floor and the real
  un-graphed cost is higher than shown.

Absolute numbers grow on both sides across a 12× jump in corpus size, but the
ratio barely moves. That is the point: the graph's cost tracks the *answer*,
the baseline's tracks the *design*.

**Where the graph loses.** `port-map` costs *more* than grep (until #182, see
[below](#re-measured-2026-12-26-port-map-after-182)). The
question localizes perfectly — `rg '^\s*module foo\b'` finds one file, and
reading it is cheap — while the graph returns every port and parameter as
structured JSON, which is more verbose than the declaration it came from. The
graph wins where an answer is *scattered* (who instantiates this, what drives
that, what breaks if this changes) and loses where it is already in one place.
That is the honest shape of the result. Note it flips in regime B, where the
same question wins ~77% — not because the graph got better, but because a P&R
netlist is a large file to read for one port list.

#### Re-measured 2026-12-26: port-map after #182

`port_map` now gives one line for each port and parameter (`"input logic [7:0] d"`, `"WIDTH=8"`),
and the records with `verbose` only. On regime A of the same SoC, a later commit of it, so that the
grep column differs a little from the table above:

| question | target | records | compact | grep | saved before | saved now |
|---|---|---|---|---|---|---|
| `port-map` | cdc_sync | 897 | 129 | 1 562 | 42.6% | **91.7%** |
| `port-map` | apb4_register_bank | 1 978 | 246 | 1 479 | **−33.7%** | **83.4%** |

The compact answer was smaller than the module's file for each of 75 modules of that SoC; the
records were larger than it for 27 of them. The live runs further down are from before #182 and
have not been repeated.

**The saving scales with the design, and on a small one it inverts.** Run
against a 200-file synthetic corpus from `scripts/gen_corpus.py` — 39 KB
total, ~9 800 tokens to read *in full* — the same command reports a median of
58% but an **aggregate of −35%**: the graph's `hierarchy` answer for that
design is ~15 500 tokens, larger than the entire source. When a design fits
comfortably in context, reading it beats querying it, and this tool is not
worth its build step. The numbers above come from a real SoC because that is
the regime the graph is for; if your design is small, run the benchmark and
expect it to tell you so.

## Answer fidelity: what grep gets wrong

```bash
hdl-kgraph bench fidelity
```

Cost is only half the claim. `bench fidelity` asks both arms the same question
("which design units instantiate X?") against **hand-authored** ground truth —
written by reading the sources, never read back from the graph — over a small
suite bundled in `hdl_kgraph/bench/suite/`. `--suite PATH` runs your own cases.

| case | graph | grep | why |
|---|---|---|---|
| macro-hidden instantiation | correct | **incomplete** | the call site reads `` `MAKE_FIFO(u_fifo) ``; `_` is a word character, so no `\bfifo\b` search matches it |
| comment / string mention | correct | **false positive** | nothing instantiates `sram_ctrl`; grep reports the module that names it in a TODO and a `$display` |
| VHDL case-insensitive name | correct | **incomplete** | the entity written `alu` is legally `ALU`; a literal search for `ALU` matches nothing |
| plain instantiation | correct | correct | the control case, kept so the suite is not a rigged scoreboard |

Graph 4/4, grep 1/4 — but this is a **qualitative catalogue, not a score**. A
different case mix gives a different ratio, and the ratio is not the point: the
four failure modes are.

## Live agent A/B (opt-in, spends API budget)

```bash
hdl-kgraph bench agent --tasks tasks.txt --repeat 3 --model claude-opus-5
```

Runs each task through Claude Code twice — arm A with exactly one MCP server
(hdl-kgraph), arm B with none — and reports the token usage the CLI itself
returns. Verified against Claude Code 2.1.224.

Both arms are isolated identically: `--strict-mcp-config` with an inline
per-arm config, `--setting-sources user,local` so the project `CLAUDE.md`
cannot tell the control arm to prefer a tool it does not have, a
benchmark-owned `CLAUDE_CONFIG_DIR`, and `--tools 'Read,Grep,Glob'`. Bash is
dropped entirely rather than deny-listed: `Bash(hdl-kgraph *)` is prefix
matched and trivially evaded (`cd rtl && hdl-kgraph …`, `python -m hdl_kgraph`,
`sh -c '…'`), so the control arm would silently regain the graph. Every run's
`init` event is recorded and the arms are *asserted* to differ only in MCP.

Read the caveats before quoting any number from this tier:

- **No determinism exists.** Claude Code exposes no seed and no temperature.
  A single-run delta is noise; use `--repeat` and read the spread.
- **Prompt caching favours whichever arm runs second.** Arm order is
  alternated per repetition, and cache-creation/cache-read tokens are reported
  as separate series rather than folded into one cost number.
- **The environment floor can dwarf the signal.** On a machine with many
  installed slash commands, agents, and hooks, a trivial prompt cost ~22 k
  tokens before the task began — hence the clean config directory.
- **`total_cost_usd` is a list-price estimate** under subscription auth, not
  billed spend. It is reported as an estimate, never as "dollars saved".
- Exit code is not a success signal: an auth failure exits 0 with
  `is_error: true`. The runner gates on the result object instead.

### Recorded results (live, Claude Code 2.1.224, Opus 5)

Reproduce with the exact task list that produced these numbers:

```bash
hdl-kgraph bench agent --tasks docs/examples/agent-tasks.txt \\
                       --repeat 4 --model claude-opus-5 --max-turns 12
```

4 design questions x 4 repetitions x 2 arms = **32 runs**, 30 valid, on the
84-file RTL corpus. Total spend **$5.22**.

| | graph | no-graph |
|---|---|---|
| median wall clock | **14 437 ms** | **29 855 ms** |
| median billable tokens (in+out) | 1 126 | 2 115 |
| median turns | 3 | 7 |
| median cost | $0.080 | $0.150 |

**Median time saving 51.6%; median token saving 46.8%.**

Per task, median of 4 repetitions:

| task | graph wall | grep wall | time | graph tok | grep tok | tokens |
|---|---|---|---|---|---|---|
| who instantiates `cdc_2ff_sync` | 7 762 ms | 17 875 ms | **+56.6%** | 494 | 1 239 | +60.1% |
| impact of changing `apb4_register_bank` | 8 748 ms | 33 684 ms | **+74.0%** | 683 | 2 287 | +70.1% |
| clock domains + crossings | 46 685 ms | 32 125 ms | **-45.3%** | 3 318 | 2 475 | -34.1% |
| ports/params of `apb4_register_bank` | 15 482 ms | 11 920 ms | **-29.9%** | 1 146 | 832 | -37.6% |

**Two of four tasks lose.** That is the result, not a caveat buried under one.

- `port-map` loses by 30% on wall clock and 38% on tokens (measured before #182) — exactly
  what tier 1 predicts offline (-32.8%). The answer already lives in one file; fetching it
  as structured JSON is more expensive than reading the declaration.
- `clock-domains` loses by 45%, and gets *worse* with more samples (an earlier
  3-task run measured -8%). The graph arm ran 4-8 tool calls over 10-14 turns
  against the control's 7: having the graph invited it to explore. When an
  answer is genuinely whole-design, the graph does not bound the work.

  **Fixing the reset-classification bug this benchmark uncovered did not
  recover the loss.** Re-measured on a rebuilt graph after that fix (8 runs,
  $3.12): **-45.6% wall clock and -50.4% tokens**, against -45.3% / -34.1%
  before — unchanged on time, worse on tokens. The fix removed wrong data
  (reset nets are no longer reported as clock domains) without supplying the
  right data: `clock_domains` still returns four domains all headed `"clk"`
  with nothing to tell them apart, and still zero CDC suspects, because of the
  separate multi-instance aliasing limitation documented in
  `graph/clocks.py`. Inspecting the transcripts, the graph arm called the tool
  4 times, could not use the answer, and reconstructed the domains from source
  anyway — paying for both. Both arms ended up correct; only the graph arm paid
  twice.

  **So `clock_domains` should not be relied on for "which signals cross"** on a
  design that instantiates a module on more than one clock. That was the
  honest scope of the tool at the time of this run (#180 below changes it),
  and it is why this row is kept in the table.

  **The tool now says so itself (#176).** It detects the collapse and reports
  `cdc_analysis: "degraded"` with the offending ports and nets, instead of a
  bare `cdc_suspect_count: 0`. On the validation SoC that turns one silently
  wrong answer into ten named collapse sites — including the
  `cdc_gray_fifo.wr_clk_i binds async_axi_fifo.{m,s}_clk_i` pair this issue was
  filed about. That converts a silent false negative into a visible gap; it
  does **not** recover the crossings, which still needs elaboration. The
  −45.6% figure above predates the change, and
  there is no reason to expect it to improve: removing a wrong answer is not
  the same as supplying a right one. Re-measure before quoting a new number.

  **The crossings are now recovered (#180)** — a module instantiated on more
  than one clock is analysed per instance path (see
  [analyses](../usage/analyses.md#caveats--reports-not-gates)). On the same
  design (regime A build, `claude_verilog_test@756b694`) the report goes from
  `degraded` — 55 domains, 20 collapse sites, **1** suspect — to `complete`:
  88 domains, **155** instance-level suspects at 52 distinct sites, including
  the pointer crossings of every `cdc_gray_fifo` inside `async_axi_fifo`
  (`async_axi_fifo.u_ar_fifo` … `u_w_fifo`, both directions, at the 0.8/0.6
  confidence of their port bindings). The right answer costs more tokens than
  the wrong one: re-measured offline with `bench context
  --baseline-max-files 10`, the tier-1 `clock-domains` row goes from
  5 415 → **15 789** graph tokens against a 27 909-token grep baseline, i.e.
  **80.6% → 43.4%** saved. (The 401-token row in table A above predates the
  #175/#176 payload changes.) The live A/B was
  [re-measured 2026-12-19](#re-measured-2026-12-19-clock-domains-after-180-and-190):
  correct answers, no speedup.

  **The suspects are now classified by synchronizer (#190)** (see
  [analyses](../usage/analyses.md#caveats--reports-not-gates)). Same build
  (regime A, `claude_verilog_test@756b694`, no defines, so `` `ifdef ``
  both-branches mode): of the 155 suspects, **59 are recognized** — 11
  `n_flop`, 18 `gray`, 30 `handshake` (11 of the 52 sites) — and **96
  remain unsynchronized** (`unsynchronized_count`, 41 sites). NetworkX and SQL agree (stored summary == SQL
  fallback, 0.29 s).

  | | suspects | sites | what it is |
  |---|---|---|---|
  | `gray` | 18 | 2 | every `cdc_gray_fifo` write/read pointer into its `cdc_sync`, both directions, all 9 instance paths |
  | `n_flop` | 11 | 3 | `apb_cdc_bridge` `req_q`/`ack_q` into `cdc_sync` (5 paths each); the `snitch_latch_repro` `sync2` control |
  | `handshake` | 30 | 6 | `apb_cdc_bridge` command (`cmd_p*_q`, captured under `d_start` = f(synchronized `req_m`)) and response (`resp_p*_dq`, under synchronized `ack_s`) |
  | unsynchronized: sim-only `cdc_sync` delay model | 56 | 8 | `` `ifdef SIMULATION `` random-delay model, kept by both-branches mode: the `d_prev_q` single-flop capture (28) and the `stage0_d` mux in front of the first stage (28) |
  | unsynchronized: other | 40 | 33 | gated or derived clocks the name-level analysis does not trace (SRAM macro models on a clock-gate output, `pll_ref_clk`, the FPGA debug path), a reset-synchronizer output read as an async reset, FIFO memory read-out, FPGA output-pad registers |

  **Spot check, against the RTL.** Recognized, 10 checked, 0 false
  positives: the `cdc_gray_fifo` pointers (gray code from
  `(bin >> 1) ^ bin`, registered, into a 2-stage `cdc_sync`), `req_q`/`ack_q`
  (1-bit level signals into `cdc_sync`), the bridge's `cmd_*` / `resp_*`
  payloads (captured only on the synchronized handshake; the classifier does
  not verify they are held stable — the bridge's comments say they are), and
  `sync2` in the CDC-tool reproducer. Unsynchronized, 10 checked: none is a
  synchronizer the rules should have found **in the synthesized design**; the
  two closest are conservative by design — the `stage0_d` crossings (56 with
  `d_prev_q`) exist only under `` `ifdef SIMULATION ``, where a random-delay
  mux really does sit before the first flop, and `mem_collar`'s
  negedge→posedge retime of a *combinational* compare (logic before the first
  stage, rejected). Most of the other 40 are not real crossings at all but
  clock-derivation artefacts (gated clocks, `assign`ed clock outputs), which
  #190 does not try to fix. Defining the simulation macro away (`-D`) would
  remove the 56 model crossings; not re-measured.

  **Tokens:** `bench context --baseline-max-files 10`, tier-1 `clock-domains`
  row: 15 789 → **16 211** graph tokens (43.4% → **41.9%** saved). The payload
  grows (each listed suspect carries its `synchronizer`), so classification
  does not make the answer cheaper; what it changes is that the capped list
  now leads with the 96 crossings worth reviewing and `unsynchronized_count`
  says how many there are. The live A/B was
  [re-measured 2026-12-19](#re-measured-2026-12-19-clock-domains-after-180-and-190).

  **The report is grouped by site, and `` `ifdef `` alternatives are marked
  (#193)** (see [analyses](../usage/analyses.md#caveats--reports-not-gates)).
  Re-measured on `claude_verilog_test@4f243795`, regime A build as above, no
  defines (both-branches mode), offline `bench context --baseline-max-files
  10`; the "before" column is `main` at the time (it reproduces #193's
  figures exactly). The corpus grew since `756b694`: 171 indexed files.

  | | before | after | after, `-D SYNTHESIS` |
  |---|---|---|---|
  | `domains` entries | 182 | **88** (111 per-instance copies merged) | 85 |
  | CDC suspects (occurrences) / sites | 610 / 57 | 610 / 57 | 270 / 33 |
  | `cdc_suspects` entries before the cap | 610 | **58** | 33 |
  | `unsynchronized_count` (occurrences) | 407 | **175** | 67 |
  | unsynchronized entries | — | 34 | 20 |
  | `` `ifdef `` alternatives left out | — | 232 of 244 marked | 0 |
  | clock-domains row, graph vs grep tokens | 25 987 vs 22 160 (−17.3%) | **21 123** vs 22 160 (**+4.7%**) | 16 781 vs 22 160 (+24.3%) |

  The `SYNTHESIS` column's counts equal #193's workaround figures (270 / 33 /
  67), i.e. with explicit defines nothing is marked; its token count drops
  from 22 402 to 16 781 by the grouping alone. The other ten rows are
  unchanged (median saving 94.0%; aggregate 83.9% → 85.2%).

  *Grouping.* The 440 suspects four tops contributed under `soc_top` and the
  copies of `cdc_gray_fifo`, `apb_cdc_bridge`, `cdc_sync`, the cache tag
  collars and the MBIST crossing modules across the testbenches collapse to
  one entry per crossing; e.g. `rd_gray_q` `rd_clk_i -> wr_clk_i`
  (`cdc_gray_fifo`, gray) is one entry with 41 occurrences: it was 41
  entries, and would still be 13 if grouped by the absolute clock names, which
  differ per testbench. 57 sites become 58 entries: `mem_collar`'s `ev0_w`
  crossing occurs both inside `rv32i_dcache` and inside `rv32i_icache`, and
  the two scopes are kept apart.

  *`` `ifdef ``.* All 244 crossings #193 attributes to `cdc_sync`'s
  `` `ifdef SIMULATION `` delay model are marked `conditional`; 232 have a
  recognized synchronizer on the same crossing in the `` `else `` branch and are
  left out. The other 12 (`sw_rst_n` into `dft_ctrl`'s synchronizer,
  `timer_irq` into `soc_top`'s) stay counted, because their selected-branch
  crossing is itself unrecognized — the alternative duplicates a finding that
  is already counted, and is labelled as such rather than dropped.

  *Tokens.* The payload is pretty-printed JSON, so every listed instance path
  costs tokens: with 8 paths per entry the row was 23 687 (−6.9%); entries and
  `instance_contexts` list 4 (counts stay exact). The margin over grep on the
  no-defines build is small (+4.7%), and the grep baseline is capped at 10 of
  85 hit files, which flatters it. What remains in the payload is mostly the
  88 domain entries (~8 k tokens, many of them reset nets the name-level
  analysis treats as clocks, and per-testbench `clk` nets that are genuinely
  distinct) and the 50 listed entries' ids. Live result:
  [live re-run after #193](#live-re-run-after-193).

  **Grouped entries name their real clocks and list distinct uses (#196,
  #197).** Same build and benchmark; "before" is `main` at 90f1135.

  | | before | after, no defines | before, `-D SYNTHESIS` | after, `-D SYNTHESIS` |
  |---|---|---|---|---|
  | `cdc_suspects` entries before the cap | 58 | 58 | 33 | 33 |
  | clock-domains row, graph vs grep tokens | 21 123 vs 22 160 (+4.7%) | **21 705** vs 22 160 (**+2.1%**) | 16 781 vs 22 160 (+24.3%) | **17 117** vs 22 160 (**+22.8%**) |

  With `[build].top = ["soc_top"]` the rows are 21 689 and 17 100. The other
  ten rows are unchanged. `cdc_gray_fifo`'s `wr_gray_q` entry (41
  occurrences) now reads `clock_pairs` `soc_top.cpu_gated_clk ->
  soc_top.core_clk` 12, `soc_top.core_clk -> soc_top.cpu_gated_clk` 8,
  `soc_mbist.tck_i -> soc_mbist.core_clk_i` 5, `soc_top.tck_i ->
  soc_top.core_clk` 4 (more, marked), and lists
  `soc_mbist.u_xing_core…`, `soc_mbist.u_xing_cpu…`,
  `soc_top.u_cpu_axi_cdc.u_ar_fifo…` and `soc_top.u_mbist.u_xing_core…`
  with `instances_truncated: true`; before, all four were siblings under
  `ecp5_timing_harness.u_soc.u_cpu_axi_cdc`, which holds five FIFOs. With
  `soc_top` configured the list is `u_cpu_axi_cdc.u_ar_fifo`, `u_aw_fifo` and
  both MBIST crossings, all relative to `soc_top`. Each pair costs about 13
  tokens of pretty-printed JSON, so the pairs are a compact
  `"driver -> reader": count` map and the truncation marks appear only when
  true; the shorter design-relative paths pay back part of it. The no-defines
  margin over grep is now small (+2.1%, with the grep baseline capped at 10
  of 85 files). The live A/B is not re-run (API budget).

  **Unsynchronized entries say why (#203).** Same build and benchmark;
  "before" is `main` at 82b83a7 (#200 merged). Each `synchronizer: null` entry
  gains `"why": <reason>`, and `"via": <process>` for `logic_before_sync`.

  | | before, no defines | after, no defines | before, `-D SYNTHESIS` | after, `-D SYNTHESIS` |
  |---|---|---|---|---|
  | clock-domains row, graph vs grep tokens | 22 917 vs 22 160 (-3.4%) | 23 337 vs 22 160 (-5.3%) | 16 166 vs 22 160 (+27.0%) | **16 312** vs 22 160 (**+26.4%**) |
  | `unsynchronized_count` / `unsynchronized_group_count` / `cdc_group_count` | 129 / 26 / 50 | 129 / 26 / 50 | 28 / 12 / 25 | 28 / 12 / 25 |

  Reasons over the unsynchronized (counted) occurrences, entries in
  parentheses: no defines `logic_in_chain` 102 (16), `logic_before_sync` 25
  (8), `no_synchronizer` 2 (2); `-D SYNTHESIS` `logic_in_chain` 18 (5),
  `logic_before_sync` 8 (5), `no_synchronizer` 2 (2); no `unknown`. The
  `timer_irq` entry into `cdc_sync` now reads `"why": "logic_before_sync",
  "via": "timer.assign@230"` (`assign irq_o = irq_en & irq_pending_q;`)
  next to `pmu_cpu_iso_en`'s `n_flop` on the same module; the other
  `logic_before_sync` drivers are the `always_comb` APB read mux and output
  logic, `spi_sclk_o`'s idle mux and `cdc_reset_sync`'s scan-mode mux. The
  addition costs about 150 tokens with `-D SYNTHESIS` and 420 with no defines
  (more null entries listed). A first form, `unsync_reason` / `unsync_via`
  with the full process id, cost about 600 tokens on the no-defines row
  before #200; the one-word keys and the qualified name (`timer.assign@230`,
  not `rtl/periph/timer.sv::process:timer.assign@230`) are the terse form.
  The no-defines row was already behind grep after #200 and is not addressed
  here. The live A/B is not re-run (API budget).

  **Default-valued keys left out; the cap cuts not-counted alternatives
  first (#207).** Same build and benchmark; "before" is `main` at 0136700
  (#206 and #208 merged). Tokens are the bench's `chars/4` over the
  pretty-printed payload.

  | | before, no defines | after, no defines | before, `-D SYNTHESIS` | after, `-D SYNTHESIS` |
  |---|---|---|---|---|
  | `domains` (94 / 91 entries) | 8 737 | 7 022 | 8 188 | 6 449 |
  | `cdc_suspects` (50 / 25 entries) | 11 556 | 10 927 | 5 548 | 5 169 |
  | `instance_contexts` (20) | 1 348 | 1 348 | 1 278 | 1 278 |
  | other keys | 90 | 90 | 89 | 89 |
  | clock-domains row, graph vs grep tokens | 23 337 vs 22 160 (−5.3%) | **20 779** vs 22 160 (**+6.2%**) | 16 312 vs 22 160 (+26.4%) | **13 995** vs 22 160 (**+36.8%**) |

  Every count is unchanged: no defines 564 suspects, 129 unsynchronized,
  50 entries (26 unsynchronized), 49 sites, 232 `` `ifdef `` occurrences
  not counted, 96 domain copies; `-D SYNTHESIS` 231 / 28 / 25 (12) / 25 / 0
  / 56. With the defaults filled back in, the listed entries are the same
  ones; only the no-defines order moves (the 11 not-counted alternatives
  now follow the synchronized entries). Per key, the domains' `collapsed`
  (always `false` on a complete result), `instance_count: 0` with
  `instances: []` and single-name `aliases` were about 1 900 tokens with
  no defines; the CDC entries' `declared_safe: false` (implied by the list),
  `conditional: null` and `scope: null` about 680.

  Measured and not applied: summarising the 11 not-counted alternatives as
  a count and a list of names would save another 2 966 tokens with no
  defines (nothing with `-D SYNTHESIS`), but drops their per-entry detail
  and changes what `query cdc` prints, so they stay listed and are cut
  first instead. Folding the per-top copies of one clock (the testbenches'
  `tck_i` / `scan_clk_i` / `mbist_rst_tck_n`, and same-count `clk` nets)
  into one entry with a list of declarations would save about 1 160 / 1 230
  tokens (no defines / `-D SYNTHESIS`), but those are distinct declarations
  with their own file and line, and telling them apart is what #180 added;
  it is left for a follow-up. Dropping `occurrence_count: 1` saves only 87.
  A token budget instead of the 50-entry cap would change nothing here: the
  no-defines list has exactly 50 entries, so the cap does not bind. The live
  A/B is not re-run (API budget).

  **Per-top copies of one clock folded (#210).** Same build and benchmark
  (offline `bench context`, grep baseline capped at 10 of 85 files); "before"
  is `main` at 9049684 (#209 merged). A clock declared once per top is one
  `domains` entry with a `declarations` list, folded only when the copies
  clock the same processes, reach the same ports of the expanded design and
  never coexist in one elaboration (see
  [analyses](../usage/analyses.md)).

  | | before, no defines | after, no defines | before, `-D SYNTHESIS` | after, `-D SYNTHESIS` |
  |---|---|---|---|---|
  | `domains` entries | 94 | 80 | 91 | 77 |
  | `domains` tokens | 7 022 | 6 617 | 6 449 | 6 044 |
  | `cdc_suspects` / `instance_contexts` tokens | 10 927 / 1 348 | 10 927 / 1 348 | 5 169 / 1 278 | 5 169 / 1 278 |
  | clock-domains row, graph vs grep tokens | 20 779 vs 22 160 (+6.2%) | **20 328** vs 22 160 (**+8.3%**) | 13 995 vs 22 160 (+36.8%) | **13 545** vs 22 160 (**+38.9%**) |

  In both modes 21 entries fold into 7: `tck_i` and `scan_clk_i` of
  `ecp5_timing_harness`, `tb_soc_pll`, `tb_soc_top` and the SoC's own port
  under `nexys_video_top` (which ties it to `1'b0`); the same two clocks of the
  three block-level MBIST testbenches, which drive `dft_ctrl` directly and
  so reach other ports (a separate entry each); those testbenches'
  `mbist_rst_tck_n`; and `m_clk` / `s_clk` of the two APB CDC bridge
  testbenches. Every count is unchanged (no defines 564 / 129 / 50 (26) / 49
  / 232 / 96 domain copies; `-D SYNTHESIS` 231 / 28 / 25 (12) / 25 / 0 /
  56), and unfolded, the entries are exactly the #207 ones. The ~1 160 /
  1 230 tokens estimated in #207 assumed every same-count copy folds; the
  structural test saves 451 / 450. Left apart, correctly: the testbenches'
  `clk` nets (different registers), `rv32i_icache.data_gclk` and
  `rv32i_dcache.data_gclk` (and `tag_gclk`), which clock one shared SRAM
  model but coexist in every top, `tb_asap7_cpu_check.clk_i` /
  `tb_sky130_cpu_check.clk_i` (different netlists), the four ASAP7 cell
  `CLK`s, and `soc_top.mbist_rst_tck_n` (a net inside the SoC, not the
  testbenches' port). Keying on processes alone would also have folded the
  MBIST testbenches' `tck_i` / `scan_clk_i` into the SoC-level entry (599 /
  599 tokens), but processes alone cannot tell a clock from its sibling when
  a module is instantiated on both clocks in mirrored order (pinned by
  `tests/fixtures/clock_fold_tops.sv`), so the ports are part of the key.
  The live A/B is not re-run (API budget).

  **Resets no longer read as clocks (#212).** Same build and benchmark
  (offline `bench context`, grep baseline capped at 10 of 85 files); "before"
  is `main` at 5780531 (#211 merged). Sixteen processes reset by
  `rst_tck_n` (`jtag_tap`), `rst_a_n` (`mbist_ctrl`, `bad_cdc`),
  `rst_tck_n_i` (`mbist_status_sync`) and `soft_rst_q` (`bad_cdc`) had the
  reset read as a second clock, so they were skipped as multi-clock and the
  reset nets headed clock domains. One of them (`bad_cdc`'s process reset
  by `soft_rst_q`) is recognised only by the `if`-template, the other 15 by
  the wider name rule too; the template also classifies the `SETN` of an
  ASAP7 set/reset flop model (a 0.4 clock candidate before, so that process
  was skipped too; not counted above).

  | | before, no defines | after, no defines | before, `-D SYNTHESIS` | after, `-D SYNTHESIS` |
  |---|---|---|---|---|
  | `cdc_analysis` | complete | complete | complete | complete |
  | `domains` entries (reset-named) | 80 (6) | 73 (0) | 77 (6) | 70 (0) |
  | `domain_instance_count` | 96 | 66 | 56 | 26 |
  | `cdc_suspect_count` / `unsynchronized_count` | 564 / 129 | 585 / 149 | 231 / 28 | 245 / 41 |
  | `cdc_group_count` / `unsynchronized_group_count` | 50 / 26 | 54 / 29 | 25 / 12 | 29 / 15 |
  | reset-tree groups (async) | 61 (37) | 66 (42) | 59 (37) | 64 (42) |
  | `dft_ctrl.sw_rst_n` occurrences (`tck_i -> pin_test_clk`) | 1 | 8 | 1 | 8 |
  | clock-domains row, graph vs grep tokens | 20 328 vs 22 160 (+8.3%) | **19 282** vs 22 160 (**+13.0%**) | 13 545 vs 22 160 (+38.9%) | **13 584** vs 22 160 (**+38.7%**) |

  With `-D SYNTHESIS` the counts are exactly the issue's hand-corrected ones
  (245 / 41 / 29 / 15): `sw_rst_n` back to 8, `soc_top.dft_scan_mode`
  `tck_i -> core_clk` (4) and the `bad_cdc` self-test's `src_q` (2) and
  `soft_rst_q` (1), which were silent. The token row moves both ways: with
  `-D SYNTHESIS` four more crossings cost 39 tokens more than the seven
  false domains saved; with no defines the list was already at its 50-entry
  cap, so the extra crossings only set `cdc_suspects_truncated` while the
  domains shrink. No process is skipped on this design, so `"partial"` does
  not appear. The 20 / 25 `sdc_create_clock` promotions of `main` drop to 0
  / 5: the false reset domains had picked up `nexys_video.xdc`'s
  `create_clock` on `nexys_video_top.clk` through the module-level port
  aliasing (see the #212 PR). The live A/B is not re-run (API budget).

  **Gated clocks share their source's domain (#216).** Same build and
  benchmark; "before" is `main` at a6f7b36 (#214 merged). The SoC gates its
  clocks through `rv32i_clock_gate` (`u_cpu_cg`: `cpu_core_clk` →
  `cpu_gated_clk`, `u_gpu_cg`: `core_clk` → `gpu_gated_clk`, the caches'
  `u_tag_cg` / `u_data_cg`: `clk` → `tag_gclk` / `data_gclk`), whose arms
  are a behavioural latch + AND, a `BUFGCE` model and ASAP7 / sky130 ICG cell
  models — all gates of the one input clock, so they agree.

  | | before, no defines | after, no defines | before, `-D SYNTHESIS` | after, `-D SYNTHESIS` |
  |---|---|---|---|---|
  | `domains` entries | 73 | 65 | 70 | 67 |
  | `domain_instance_count` | 66 | 18 | 26 | 18 |
  | `cdc_suspect_count` / `unsynchronized_count` | 585 / 149 | 489 / 53 | 245 / 41 | 245 / 41 |
  | `cdc_group_count` / `unsynchronized_group_count` | 54 / 29 | 42 / 17 | 29 / 15 | 29 / 15 |
  | clock-domains row, graph vs grep tokens | 19 282 vs 22 160 (+13.0%) | **17 293** vs 22 160 (**+22.0%**) | 13 584 vs 22 160 (+38.7%) | **13 352** vs 22 160 (**+39.7%**) |

  With no defines the 96 removed occurrences are all between a gated clock
  and its own source; the list is no longer cut (42 entries), so
  `timer_irq` and `soft_rst_q` are listed. With `-D SYNTHESIS` no gated pair
  crossed on `main` (the cache gates exist only in the `SRAM_ASAP7` arm), so
  only the domains shrink. Measured together with the combinational fixpoint
  of #213 (PR #215, not merged at the time): 1 521 / 1 081 → 840 / 400 with
  no defines and 1 017 / 813 → 490 / 286 with `-D SYNTHESIS`. The live A/B is
  not re-run (API budget).

  **Async FIFO read data recognized from the memory (#218).** Same build and
  benchmark (offline `bench context`, grep baseline capped at 10 of 85
  files); "before" is `main` at a6f7b36. The data `cdc_gray_fifo` reads out
  of `mem_q` is now `async_fifo`: its write and read index registers
  (`wr_bin_q`, `rd_bin_q`) are the binary pointers whose gray codes
  (`wr_gray_q`, `rd_gray_q`, from `(bin_d >> 1) ^ bin_d`) cross through
  `cdc_sync` each way. The FIFO registers `empty_q` and its readers use the
  data in logic, which is why the read was `logic_in_chain` before. On `main`
  the memory's crossings are `mbist_xing.rd_data_w` only (the one-step
  combinational bridge stops there).

  | | before, no defines | after, no defines | before, `-D SYNTHESIS` | after, `-D SYNTHESIS` |
  |---|---|---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 585 / 149 | 585 / **135** | 245 / 41 | 245 / **27** |
  | `cdc_group_count` / `unsynchronized_group_count` | 54 / 29 | 54 / **28** | 29 / 15 | 29 / **14** |
  | launched by `cdc_gray_fifo`'s memory: occurrences (unsynchronized) | 14 (14) | 14 (**0**) | 14 (14) | 14 (**0**) |
  | clock-domains row, graph vs grep tokens | 19 282 vs 22 160 (+13.0%) | 19 304 vs 22 160 (+12.9%) | 13 584 vs 22 160 (+38.7%) | 13 606 vs 22 160 (+38.6%) |

  The token row grows by 22: the entry now carries a synchronizer record
  instead of a `why`. The pointers keep `gray` (82 occurrences either way).
  With #213's combinational fixpoint (PR #215, not merged; measured on a
  scratch merge of both), the memory launches 126 occurrences with no
  defines and 78 with `-D SYNTHESIS` (AXI read data and responses of
  `async_axi_fifo`, followed into the instruction and data caches): all 78
  are `async_fifo` with `-D SYNTHESIS` (`unsynchronized_count` 813 → 735,
  groups 231 → 214), and 110 of 126 with no defines (1 081 → 971, groups
  297 → 272). The other 16 reach the data cache's tag SRAM, which is clocked
  by the gated `tag_gclk`; that is a domain of its own in the current model,
  so no pointer synchronizer connects it to the FIFO's write clock and they
  stay unsynchronized. The token row does not move with #215 (its capped
  list is all unsynchronized entries either way). The live A/B is not re-run
  (API budget).

  **A cut CDC list keeps every kind of crossing (#217).** Same build and
  benchmark; "main" is ca565e6 (#216 and #218 merged), "#215" is PR #215 at
  2fdfde6 (CDC through any depth of logic, #213) merged with that `main` in
  a scratch tree, each without and with this change. Groups are the
  (clock pair, `why`) groups of the unsynchronized entries.

  | | main | main + #217 | #215 | #215 + #217 |
  |---|---|---|---|---|
  | no defines: unsynchronized entries / groups | 16 / 10 | 16 / 10 | 89 / 22 | 89 / 22 |
  | no defines: groups with a listed entry | 10 | 10 | 20 | **22** |
  | no defines: listed of `ext_irq`, `timer_irq`, `soft_rst_q`, `sw_rst_n`, `dft_scan_mode` | 4 (not `ext_irq`) | 4 (not `ext_irq`) | 2 (`ext_irq`, `dft_scan_mode`) | **4** (not `sw_rst_n`) |
  | no defines: clock-domains row, graph vs grep tokens | 17 315 vs 22 160 (+21.9%) | 17 315 vs 22 160 (+21.9%) | 17 621 vs 22 160 (+20.5%) | 17 621 vs 22 160 (+20.5%) |
  | `-D SYNTHESIS`: unsynchronized entries / groups | 14 / 9 | 14 / 9 | 74 / 20 | 74 / 20 |
  | `-D SYNTHESIS`: groups with a listed entry | 9 | 9 | 19 | **20** |
  | `-D SYNTHESIS`: listed of the five | 4 (not `ext_irq`) | 4 (not `ext_irq`) | 2 (`ext_irq`, `dft_scan_mode`) | **all 5** |
  | `-D SYNTHESIS`: clock-domains row, graph vs grep tokens | 13 374 vs 22 160 (+39.6%) | 13 374 vs 22 160 (+39.6%) | 16 940 vs 22 160 (+23.6%) | 16 945 vs 22 160 (+23.5%) |

  On `main` neither list is cut (42 and 29 entries), so the payload is
  byte-identical. With #215 the list is cut inside the unsynchronized tier:
  every group now has an entry listed, and `cdc_suspects_omitted` (9 / 5
  groups, 39 / 24 entries) says what is left, for +0 / +5 tokens. With
  `-D SYNTHESIS` all five crossings are listed, `ext_irq` and `timer_irq`
  included. With no defines `sw_rst_n` is the third of 4 entries in
  `soc_top.tck_i -> soc_top.scan_clk_i: logic_before_sync`, so with 22 groups
  for 50 slots it stays out (its group is counted in the omitted map). On the
  earlier `main` a6f7b36 (before #216), whose no-defines list was cut among
  the not-counted alternatives, the change cost 28 tokens there.

  **Crossings behind any depth of combinational logic (#213).** Same build
  and benchmark (offline `bench context`, grep baseline capped at 10 of 85
  files); "before" is `main` at aa2f3b2 (#216 gated clocks, #217 listing by
  clock pair and reason and #218 async FIFO read data merged). Launch domains
  now cross any number of combinational processes, to a fixpoint. Clocked
  processes and reset nets pass none on; a reset net, and a net of the clock
  network, takes one through one process at most, as before (see
  [analyses](../usage/analyses.md)).

  | | before, no defines | after, no defines | before, `-D SYNTHESIS` | after, `-D SYNTHESIS` |
  |---|---|---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 489 / 39 | 720 / 154 | 245 / 27 | 378 / 96 |
  | `cdc_group_count` / `unsynchronized_group_count` | 42 / 16 | 117 / 62 | 29 / 14 | 78 / 47 |
  | `cdc_site_count` / `conditional_excluded_count` | 42 / 232 | 102 / 236 | 29 / 0 | 68 / 0 |
  | listed entries (tokens) / omitted (clock pair, reason) keys | 42 (7 817) / 0 | 50 (7 751) / 4 (12 occurrences) | 29 (5 053) / 0 | 50 (7 360) / 0 |
  | `ext_irq` · `timer_irq` · `soft_rst_q` · `sw_rst_n` · `dft_scan_mode` listed | – · ✓ · ✓ · ✓ · ✓ | ✓ · ✓ · ✓ · ✓ · ✓ | – · ✓ · ✓ · ✓ · ✓ | ✓ · ✓ · ✓ · ✓ · ✓ |
  | clock-domains row, graph vs grep tokens | 17 315 vs 22 160 (+21.9%) | **17 197** vs 22 160 (**+22.4%**) | 13 374 vs 22 160 (+39.6%) | **16 084** vs 22 160 (**+27.4%**) |

  No crossing reported before is lost or re-attributed. `soc_top.ext_irq`,
  three processes deep, is now `core_clk -> cpu_core_clk`,
  `logic_before_sync` via `interrupt_controller.assign@158`, like
  `timer_irq`. Of the 231 / 133 new suspects, 112 / 64 are async FIFO read
  data (`async_fifo`, synchronized) reaching the readers behind the FIFO's
  output logic; of the 119 / 69 new unsynchronized ones, 76 / 44 are
  launched by one `jtag_tap` register (`tck_i`) through `dft_ctrl`'s scan
  mode (`dft_ctrl.assign@141`) into functional logic: the AES key path, the
  register banks' write ports, the DFT reset muxes and the reset
  synchronizers' scan mux in front of `cdc_sync` inputs. That is real
  structure but quasi-static in mission mode; `dft_scan_mode` itself was
  already reported. The rest, checked by tracing each path: `ext_irq` (and
  the other `cdc_sync` inputs behind logic, from `apb4_register_bank`,
  `timer` and `pmu`); the MBIST testbenches' `mbist_ctrl` driving the SRAM
  collars on the other clock; the APB CDC bridge's state machines
  (`s_state_d`, `state_d`); `pwm_o` into the board top; and the clock
  switch's own enable latch `en_a_q`, which feeds its designed synchronizer.

  Two propagations are cut, both measured. Followed to a fixpoint, the reset
  trees (`core_rst_n` through the PLL lock and the scan-reset mux, the AND
  of the CPU domain's synchronized resets) would have added about 1 800
  suspects with no defines (before #216), all on reset networks. Through
  the clock network, a synchronized clock-switch enable rode
  `dft_clk_switch` → `dft_clk_mux` → `pll_clkgen_stub`'s pass-through to
  `pll_clk_w`, which the RNM PLL model (the other generate branch) reads as
  its own output clock: 32 data "crossings" in both modes, plus 88 / 80 more
  from the scan mode riding the reset synchronizers' scan mux into clock-gate
  enables and FIFO pointer logic. Capping the clock network loses nothing
  `main` reports; sealing it as well (as reset nets are) would also drop
  `dft_scan_mode` and `sw_rst_n`, which are selects and resets read as data,
  so it only caps. Multi-clock processes no longer pass domains on either
  (no process on this design is one since #212).

  The no-defines row is 118 tokens cheaper (more, shorter single-site
  entries) and the `-D SYNTHESIS` row 2 710 dearer, because its list now
  fills its 50-entry cap; both still beat grep. CDC analysis (NetworkX, no
  defines) takes 1.2 → 1.4 s; a full build is unchanged within noise (about
  6 s). The live A/B is not re-run (API budget).

  **SDC clock evidence per instance path (#223).** Same build and benchmark;
  "before" is `main` at c88df37 (#213 merged). An SDC `create_clock` now
  backs a CLOCKED_BY edge only through the per-instance aliasing the clock
  domains use, and only when the clock is the constrained net in every
  instance path under the constraint's top.

  | | before, no defines | after, no defines | before, `-D SYNTHESIS` | after, `-D SYNTHESIS` |
  |---|---|---|---|---|
  | `sdc_create_clock` promotions | 5 | 4 | 0 | 0 |
  | domains whose `min_confidence` changed | – | 19 (0.8 → 0.6) | – | 0 |
  | `cdc_suspect_count` / `unsynchronized_count` | 720 / 154 | 720 / 154 | 378 / 96 | 378 / 96 |
  | `cdc_group_count` / `unsynchronized_group_count` | 117 / 62 | 117 / 62 | 78 / 47 | 78 / 47 |
  | clock-domains row, graph vs grep tokens | 17 197 vs 22 160 | 17 197 vs 22 160 | 16 084 vs 22 160 | 16 084 vs 22 160 |

  The dropped promotion is `cdc_sync`'s `ifdef SIMULATION` delay flop
  (`always_ff @(posedge clk_i ...)`, 0.6 as an alternative in both-branches
  mode): `cdc_sync` is instantiated on many clocks. Under
  `nexys_video_top` 3 of its 38 instance paths are clocked by
  `soc_top.scan_clk_i`, `pll_ref_clk` and `cpu_pll_ref_clk`, which no
  constrained net reaches (16 more such paths lie under testbench tops the
  ambiguous `get_ports clk` below also matches). The edge goes back to 0.6, which is where the 19 domains'
  `min_confidence` comes from. The 4 kept are the GLS testbenches'
  `tb_asap7_cpu_check` / `tb_sky130_cpu_check` processes on `clk_i`, which
  drives `rv32i_core.clk` through `rv32i_cpu_top.clk_i` (clock ports only).
  The aliasing is right, but the constraint is not theirs: the XDC's
  `get_ports clk` resolves (at 0.6, ambiguous) to every port named `clk` in
  the corpus, `rv32i_core.clk` among them, not only the top's. With
  `-D SYNTHESIS` there was nothing to drop. Building the per-instance view
  once more costs about 0.4 s of a 7 s build.
  **Crossings into a clock-gate enable at any depth (#227).** Same build and
  benchmark; "before" is `main` at c88df37 (#213 merged). The clock network
  the bridge caps at one process now holds only the nets that carry a clock:
  a gate's enables and an AND-OR clock mux's selects (the #216 `gate_terms`
  facts) and their fan-in take domains at any depth (see
  [analyses](../usage/analyses.md)).

  | | before, no defines | after, no defines | before, `-D SYNTHESIS` | after, `-D SYNTHESIS` |
  |---|---|---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 720 / 154 | 808 / 242 | 378 / 96 | 458 / 176 |
  | `cdc_group_count` / `unsynchronized_group_count` | 117 / 62 | 136 / 81 | 78 / 47 | 97 / 66 |
  | `cdc_site_count` | 102 | 110 | 68 | 76 |
  | `clock_capped_count` | – | 32 | – | 32 |
  | domain entries | 65 | 65 | 67 | 67 |
  | clock-domains row, graph vs grep tokens | 17 197 vs 22 160 (+22.4%) | **17 340** vs 22 160 (**+21.8%**) | 16 084 vs 22 160 (+27.4%) | **16 624** vs 22 160 (**+25.0%**) |

  No crossing is lost. Every new one (88 / 80 occurrences, 9 distinct
  (signal, reader) pairs with `-D SYNTHESIS`) is launched by the `jtag_tap`
  scan-mode register (`jtag_tap.always@380`, `tck_i`) — the scan-mode
  crossings #213 measured as cut by the cap, left for case analysis (#222):
  `soc_top.cpu_iso_clamp` (`tck_i -> cpu_core_clk`, through the reset
  synchronizer's scan mux into `cpu_gated_clk_en`, the CPU ICG's enable),
  the CPU AXI CDC FIFOs' pointer logic behind it (`cdc_gray_fifo.wr_en`,
  `wr_bin_d`, `wr_gray_d`, `rd_bin_d`, `rd_gray_d`), and the clock switch's
  enable latch `dft_clk_switch.en_a_q` into its own synchronizer
  (`tck_i -> scan_clk_i`). No `pll_clk_w` crossing returns: all 32 capped
  crossings are `pll_clk_w` read by the RNM PLL model, the false crossings
  the cap is for. Measured separately: capping the AND-OR selects as well
  would hide 12 / 4 of the new ones (`en_a_q` into `cdc_sync`), and lifting
  the cap on `?:` clock-mux selects (`dft_scan_mode` into `dft_clk_mux`,
  recognized by which reads a clock reaches) changes no count, so those stay
  capped. A gated clock stays in its source's domain (domain entries
  unchanged). The NetworkX clock summary (no defines) takes 1.9 s before and
  after, the second bridge pass for the count included.

  **Bit-select port actuals linked to their net (#224).** Same build and
  benchmark; "before" is `main` at 233f431 (#223, #226 and #227 merged;
  #223 changes no CDC figure here). Constant and genvar select actuals
  (`.q_o(irq_src_sync_q[s])`) are now directed links in the CDC core; a
  crossing whose cone holds another recognized FIFO's read data can be
  `async_fifo`; and each crossing is checked against the assignment facts
  before it is classified.

  | | before, no defines | after, no defines | before, `-D SYNTHESIS` | after, `-D SYNTHESIS` |
  |---|---|---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 799 / 233 | 1 191 / 312 | 449 / 167 | 771 / 212 |
  | `cdc_group_count` / `unsynchronized_group_count` | 133 / 78 | 253 / 115 | 94 / 63 | 193 / 89 |
  | `cdc_site_count` / `clock_capped_count` | 108 / 32 | 207 / 42 | 74 / 32 | 159 / 42 |
  | domain entries | 65 | 65 | 67 | 67 |
  | clock-domains row, graph vs grep tokens | 17 381 vs 22 160 (+21.6%) | **17 133** vs 22 160 (**+22.7%**) | 16 605 vs 22 160 (+25.1%) | **16 382** vs 22 160 (**+26.1%**) |

  `interrupt_controller.irq_src_sync_q` had no driver; it is now driven by
  the `cdc_sync` outputs of its generate loop and in `soc_top.core_clk` (the
  interrupt controller's clock; launcher `cdc_sync.always@114`, confidence
  0.6, the genvar-select connection's). `ext_irq`'s entries are unchanged —
  still `core_clk -> cpu_core_clk`, `logic_before_sync` via
  `interrupt_controller.assign@158`, launched by `apb4_register_bank`: that
  path is 0.8, so it stays the strongest of the two now known.

  The links first gave 1 307 / 432 and 847 / 292. 116 / 76 of those were
  launched by the CPU AXI bridge's FIFO memories (`cdc_gray_fifo.mem_q`)
  and read by the crossbar, the SRAM controller, the boot ROM and the SRAM
  macros as `logic_in_chain`: `bus_mem_awvalid`, `xbar_s_wvalid`,
  `xbar_s_bready`, the SRAM `addr0` / `csb0` / `web0`. None is a crossing.
  The crossbar's write engine is one `always_comb` that routes the masters'
  write data (`_s_wdata = m_wdata[wsel]`) and drives `_s_awvalid` from its
  own `wstate` alone; the process-grained bridge handed `awvalid` the domain
  of every FIFO behind `m_wdata`, and the D-cache's SRAM address likewise
  "inherited" the read-response FIFO through the cache's `always_comb`.
  Traced through the assignments, none of the 116 / 76 reaches a register
  of the CPU clock. The check drops them, gives the crossbar's
  `aw_unmapped` (4) the AW FIFO instead of the AR FIFO as launcher (now
  `async_fifo`), and on `main` drops 4 crossings of the same kind
  (`crypto_accel.hw_wen_i` from `jtag_tap`: the bank's write enables come
  from the cores' done flags and the wipe pulse, only the write data from
  the scan path). 2 of 973 (1 of 736) crossing nets pass a process without
  assignment facts and stay as reported. The check takes about 0.1 s.

  Of the 398 / 328 new suspects, 313 / 277 are not counted as
  unsynchronized: `async_fifo` (the FIFOs' read data through the crossbar
  into the slaves, DMA and GPU masters), 5 `n_flop`, and 4 `ifdef`-guarded
  ones with no defines. The 85 / 51 counted ones (the counted total rises
  by 79 / 45: 4 crypto crossings go, and 2 `nexys_video_top` pad outputs,
  `spi_cs_n_o` / `spi_mosi_o`, change reason only, `no_synchronizer` →
  `logic_in_chain`), all real:

  * 44 / 36 from `ecp5_timing_harness`, the FPGA timing wrapper. One shift
    register on `clk_i` (`in_sr`) drives every SoC input through bit
    selects, and every output lands in one bus (`soc_out`) registered on
    `clk_i`; the wrapper's own header says these are real cross-domain
    paths in its netlist. They are `scan_mode_i` / `scan_rst_ni` through
    the DFT reset muxes into the CPU-clock AXI FIFO pointers and
    `cpu_iso_clamp` (static in function mode: case analysis, #222), the
    APB inputs into `apb_cdc_bridge` (`no_synchronizer` for address and
    data: the bridge's handshake is not recognized), `tdi_i` / `tms_i` into
    the TAP, `gpio_in_i` into its 32-bit `cdc_sync` (`multi_bit_n_flop`),
    and 5 launch domains into `soc_out`. All bits of `in_sr` are one
    register in one domain, so linking the whole net instead of each bit
    changes no launcher; the links run the right way (into each input
    formal, out of each output formal).
  * 39 / 13 from `mbist_ctrl` into `mbist_status_sync`, which puts each
    bit of the 69-bit status through its own `cdc_sync`
    (`.d_i(status_i[gb])`). 13 / 13 are `logic_before_sync`, one per
    status block and top. The bus is decoded logic in part: `st_done =
    (st_q == S_DONE)`, `st_busy`, `|fail_q` and the `cfg_rd_sel` muxes of
    the failure records reach the synchronizers combinationally. The
    module's own rule asks for flop outputs or `rd_sel` selects. A per-bit
    view would clear the plain flop bits (`mask_q`, `fail_pad`,
    `cfg_err_q`) but not the decoded `done` / `busy` bits, and the report
    is per `cdc_sync` context, not per bit, so the verdict would be the
    same. The other 26 with no defines are the simulation-only random-delay
    model inside `cdc_sync` (`stage0_d`, `d_prev_q`, under `SIMULATION`),
    reported for every other `cdc_sync` on `main` already.
  * 2: the `nexys_video_top` reason changes above.

  The listed entries keep `ext_irq`, `soft_rst_q` and `dft_scan_mode` in
  both modes; with `-D SYNTHESIS`, `timer_irq` and `sw_rst_n` are listed
  again (39 omitted groups). With no defines they are not (65 omitted
  groups): the list is cut at 50 in the established order, and new real
  entries (`d_i`, the harness's `soc_out`) sort before them; their groups
  are counted in `cdc_suspects_omitted`. A union of the select actuals
  instead — the first attempt, on c88df37 — gave 1 565 / 888 with no
  defines: `ecp5_timing_harness` binds every output of the SoC to one bus
  `soc_out`, which merged all of them inside the SoC. The reset tree
  (365 / 306 groups) and `subsystems` are byte-identical.

  **Quasi-static controls tied by SDC case analysis (#222).** Same build and
  benchmark (`bench context --baseline-max-files 10`); "main" is e60bc2b
  (#223, #227 and #224 merged). The constraints are added to a scratch copy
  of the corpus as one `.sdc` file at its root (the corpus itself is
  unchanged; its own SDC sits under the excluded `pnr/`). **scan mode**:
  `set_case_analysis 0 [get_pins u_dft_ctrl/scan_mode_o]`, the
  `dft_ctrl.assign@141` combiner output (`soc_top.dft_scan_mode`).
  **functional view**: that, plus `set_case_analysis 0` on
  `u_dft_ctrl/u_tap/{serial_o,parallel_o,rst_assert_o,scan_en_o}`, the other
  scan-side outputs of the same `jtag_tap` register process (0 whenever the
  TAP is not in its SCAN instruction; the design's own functional-view CDC
  SDC ties `tap_serial`).

  | no defines | main | branch, no constraint | scan mode | functional view |
  |---|---|---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 1 191 / 312 | 1 191 / 312 | 1 175 / 296 | 1 063 / 184 |
  | `cdc_group_count` / `unsynchronized_group_count` | 253 / 115 | 253 / 115 | 249 / 111 | 218 / 80 |
  | `cdc_site_count` | 207 | 207 | 203 | 190 |
  | `static_suppressed_count` (`static_net_count`) | – | – | 16 (1) | 128 (5) |
  | `clock_capped_count` | 42 | 42 | 33 | 33 |
  | `jtag_tap.always@380` occurrences | 157 | 157 | 141 | 5 |
  | clock-domains row, graph vs grep tokens | 17 133 vs 22 160 (+22.7%) | 17 133 (+22.7%) | 17 213 (+22.3%) | 17 286 (+22.0%) |

  | `-D SYNTHESIS` | main | branch, no constraint | scan mode | functional view |
  |---|---|---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 771 / 212 | 771 / 212 | 755 / 196 | 667 / 108 |
  | `cdc_group_count` / `unsynchronized_group_count` | 193 / 89 | 193 / 89 | 189 / 85 | 166 / 62 |
  | `cdc_site_count` | 159 | 159 | 155 | 145 |
  | `static_suppressed_count` (`static_net_count`) | – | – | 16 (1) | 104 (5) |
  | `clock_capped_count` | 42 | 42 | 33 | 33 |
  | `jtag_tap.always@380` occurrences | 117 | 117 | 101 | 5 |
  | clock-domains row, graph vs grep tokens | 16 382 vs 22 160 (+26.1%) | 16 382 (+26.1%) | 16 360 (+26.2%) | 15 901 (+28.2%) |

  Without a constraint the payload is byte-for-byte main's. In every
  constrained run `cdc_suspect_count + static_suppressed_count` is main's
  count, so nothing is lost unreported: the crossings the ties hide go
  through #224's `refine_crossings` like the listed ones, so a crossing the
  assignment facts refute is not counted as hidden either (without that, the
  untied re-run's process-grained bridge would over-count). Tying the
  scan-mode net alone hides the fan-out the issue lists
  (`crypto_accel.key_eff_w`, `hw_wdata_i`, `aes128_core.rk_next_w`,
  `s_adv_w`; `hw_wen_i` is already refuted on main), but most of the
  `jtag_tap` share comes from the same register process's other outputs:
  `rst_assert_o` through `dft_scan_rst_n` into the reset synchronizers' scan
  mux (`cdc_reset_sync.assign@74`, then `m_alive_fast_s`, `cpu_iso_clamp`
  and the CPU AXI FIFOs' pointer logic) and `serial_o` into the clock
  switch. The analysis does not evaluate that mux with its select tied, so
  those outputs need their own tie. With the functional view the `jtag_tap`
  share drops to the direct `dft_scan_mode` crossing
  (`tck_i -> soc_top.core_clk`, 4 occurrences, one entry), which stays
  listed because a flop reads the tied net itself, plus the TAP's functional
  `tdo_o` into the timing harness's `soc_out` register (`tck_i -> clk_i`,
  a #224 bit-select link), which no scan-side tie covers. The clock switch's
  handshake (`dft_clk_switch.en_a_q`, `stage0_d` into `cdc_sync`) stays
  reported, launched by the switch's own TCK flops instead of the TAP (the
  same crossings, so not counted as hidden). `clock_capped_count` is
  measured with the ties in place: 9 distinct capped crossings (the
  scan-mode fan-out into `aes128_core` / `apb4_register_bank`, and
  `pll_clk_w` into the RNM PLL model) exist only through the tied net, so
  they leave the capped count; they are not in main's listed count either.
  `ext_irq`, `soft_rst_q` and `dft_scan_mode` are in the 50 listed entries
  in every run; `timer_irq` and `sw_rst_n` too with `-D SYNTHESIS` and in
  the functional view (with no defines on main and with the scan-mode tie
  alone they are counted but not among the 50 listed entries). The SQL
  fallback is byte-identical on the constrained
  databases.

  **Reset-domain crossings as their own view (#225).** Same build and
  benchmark; "main" is c932595 (#222 merged). The RDC keys are appended to
  the `clock_domains` payload; every other key is byte-identical to main's
  in both modes (CDC counts unchanged: 1 191 / 312 and 771 / 212,
  `clock_capped_count` 42). **functional view** is #222's scratch copy with
  the five scan-side ties.

  | | main, no defines | branch, no defines | main, `-D SYNTHESIS` | branch, `-D SYNTHESIS` | branch, functional view (no defines / `SYNTHESIS`) |
  |---|---|---|---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 1 191 / 312 | 1 191 / 312 | 771 / 212 | 771 / 212 | 1 063 / 184 · 667 / 108 (as main with the ties) |
  | `rdc_count` / `rdc_flop_count` | – | 11 / 43 | – | 11 / 42 | 10 / 43 · 10 / 42 |
  | `rdc_static_suppressed_count` | – | – | – | – | 90 · 90 |
  | clock-domains row, graph vs grep tokens | 17 133 vs 22 160 (+22.7%) | 18 607 (+16.0%) | 16 382 (+26.1%) | 17 856 (+19.4%) | 18 581 (+16.2%) · 17 196 (+22.4%) |

  Following resets through every level of logic as *data* gave about 1 800
  extra CDC suspects (#213); as one view per reset, grouped by the
  registers that launch it, the same structure is 11 entries, each a
  source to review (no defines; `-D SYNTHESIS` lists the same 11):

  - `pll_rnm.always@85` / `@101` and `pll_clkgen_stub.always@55` — the PLL
    models' lock registers, in the reference clock: `core_rst_n` (and
    `gpu_domain_rst_n`, the AND with the PMU reset) is `rst_n_i &
    pll_locked` through the DFT reset mux, so it de-asserts on the lock
    flag and resets 22 `core_clk` flops raw (`no_synchronizer`, depth 2 via
    `dft_rst_mux.assign@17`); the same registers reach `cpu_core_rst_n` /
    `mb_cpu_ctl_rst_n` and the MBIST controller resets, which a
    synchronizer of the flops' clock also drives through an AND or the
    scan mux (`logic_after_sync`, 9 flops).
  - `nexys_video_top.always@94` / `@96` — the board's 2-flop reset
    synchronizers in `clk_sys_i` / `clk_cpu_i`: their output becomes
    `rst_n_i` / `cpu_rst_n_i`, hence `core_rst_n` / `pll_rst_n`, used raw in
    the PLL clocks (`sync_in_other_domain`, 27 and 5 flops), and mixed after
    a `core_clk` synchronizer into `cpu_core_rst_n` and the MBIST resets
    (`logic_after_sync`, two entries).
  - `ecp5_timing_harness.always@37` — the timing harness drives every SoC
    input from one `clk_i` shift register, the reset and the scan-reset pin
    included: the same `core_rst_n` / `gpu_domain_rst_n` / `pll_rst_n`
    structure (`no_synchronizer`, one entry with the TAP below, 27 flops),
    and through `scan_rst_ni` into the scan mux after every
    `cdc_reset_sync` (`logic_after_sync`, 10 resets, 17 flops).
  - `jtag_tap.always@380` — the TAP register whose `scan_mode_o` /
    `rst_assert_o` select and drive every DFT reset mux: the scan mux after
    each `cdc_reset_sync` (`cdc_reset_sync.assign@74`, 13 resets, 17 flops,
    `logic_after_sync`) and the `dft_rst_mux` on `core_rst_n` and its
    siblings (`no_synchronizer`, with the harness).
  - `cdc_reset_sync.always@52` / `@60` — `u_dft_ctrl.u_sw_rst`, a reset
    synchronizer in `tck_i`, whose `mbist_rst_tck_n` resets flops in
    `scan_clk_i` (`sync_in_other_domain`; the same in four MBIST/DFT
    testbenches).
  - `bad_cdc.always@36` — the self-test's deliberate `soft_rst_q`
    (`clk_a` register as a `clk_b` async reset, depth 0).

  With the functional-view ties the TAP's scan-mode and `rst_assert`
  outputs launch nothing: both `jtag_tap.always@380` entries go (90
  (reset, launcher, domain pair) crossings counted in
  `rdc_static_suppressed_count`), and the harness's `no_synchronizer` entry
  is left on its own; the harness's scan-reset pin is not tied, so its
  `logic_after_sync` entry stays. The analysis adds about 1.5 s to a 6.6 s
  build (no defines: 8.1 s vs 6.6 s; it builds a second alias view, with
  the reset targets as roots, and walks every async reset). The SQL fallback is byte-identical on every database above.

  **Gate primitives, task outputs and subroutine bodies (#239).** Same build
  and benchmark; "main" is 2f899ae (#225 merged). The SoC has no gate
  primitives and three files with tasks; the only new edges are five READS
  from `sram_fi_core.always@167`, the cocotb SRAM fault-injection model,
  of the signals its `rd()` function and `wr()` task read (`mem`, `tw`,
  `fi_a_bit`, `fi_dir`, `fi_ret_t`) — all in that block's own `negedge clk0`
  domain or set by cocotb, so no crossing. The `clock_domains` payload is
  byte-identical to main's in both modes, as are `ext_irq`, `timer_irq`,
  `soft_rst_q`, `sw_rst_n` and `dft_scan_mode` (listed as before).

  | | main, no defines | branch, no defines | main, `-D SYNTHESIS` | branch, `-D SYNTHESIS` |
  |---|---|---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 1 191 / 312 | 1 191 / 312 | 771 / 212 | 771 / 212 |
  | `cdc_group_count` / `unsynchronized_group_count` | 253 / 115 | 253 / 115 | 193 / 89 | 193 / 89 |
  | `rdc_count` / `rdc_flop_count` | 11 / 43 | 11 / 43 | 11 / 42 | 11 / 42 |
  | edges (gate processes) | 31 419 | 31 424 (0) | 30 299 | 30 304 (0) |
  | clock-domains row, graph vs grep tokens | 18 607 vs 22 160 (+16.0%) | 18 607 (+16.0%) | 17 856 (+19.4%) | 17 856 (+19.4%) |

  A first cut read every free name in a subroutine body, so a function
  comparing against a package constant (`AXI_RESP_SLVERR` in
  `axi4_to_axilite`, `SRAM_BASE` in `sram_controller`) made four
  unresolved signal stubs; only the unit's own ports, nets and variables
  are followed now.

  **The APB CDC bridge's handshake (#235).** Same build and benchmark
  (`bench context --baseline-max-files 10`); "main" is 2f899ae. The #224
  note above ("`no_synchronizer` for address and data: the bridge's
  handshake is not recognized") misread those entries: the bridge's own
  handshake is recognized, and has been since #190 — its command
  (`cmd_p*_q`, captured under `d_start` = f(synchronized `req_m`)) and
  response (`resp_p*_dq`, under the synchronized `ack_s`) are `handshake`
  in all 14 instance paths. The `no_synchronizer` entries are
  `apb_paddr_i` / `apb_pwdata_i` / `apb_pwrite_i` from the harness's
  `in_sr` (`clk_i`) into the bridge's **source** face
  (`apb_cdc_bridge.always@203`, `core_clk`, the PLL output), captured
  into `cmd_*_q` under `s_psel_i && !s_penable_i` — the raw select from
  the same `clk_i` shift register (itself listed, `logic_in_chain`). No
  synchronized request qualifies that capture, so it is not a handshake
  and stays `no_synchronizer`, as the issue's own negative case requires;
  `soc_top` asks for the `apb_*` ports to be driven synchronously to
  `core_clk`, and the harness drives them from `clk_i`. What #235 changes
  is narrower: a `handshake` now names its request's synchronizer
  (`via: "cdc_sync.always@114"` on the six bridge entries), and a capture
  under a registered edge detect of the request is recognized (none on the
  SoC). A first cut that also followed logic before that register turned
  the harness's `tdi_i` into the TAP into a `handshake` through the
  instruction decode `dec_*_q` ← `ir_d`, and one that let a gray pointer
  load the register made a registered FIFO `empty` qualify a read at the
  write pointer (the #218 negative); both were narrowed: the register must
  load straight from a single-bit synchronized request.

  | | main, no defines | #235, no defines | main, `-D SYNTHESIS` | #235, `-D SYNTHESIS` |
  |---|---|---|---|---|
  | `cdc_suspect_count` | 1 191 | 1 191 | 771 | 771 |
  | `unsynchronized_count` | 312 | 312 | 212 | 212 |
  | `cdc_group_count` / unsynchronized | 253 / 115 | 253 / 115 | 193 / 89 | 193 / 89 |
  | `handshake` entries (with `via`) | 6 (0) | 6 (6) | 6 (0) | 6 (6) |
  | `rdc_count` | 11 | 11 | 11 | 11 |
  | bench `clock-domains` (graph tokens vs grep 22 160) | 18 607 | 18 607 | 17 856 | 17 856 |

  Every entry keeps its reason in both modes, and the 50 listed entries are
  byte-identical (the six handshakes are not among them): `ext_irq`,
  `soft_rst_q` and `dft_scan_mode` listed in both modes, `timer_irq` and
  `sw_rst_n` with `-D SYNTHESIS` only, as before.

  **The `[cdc] static` config list (#237).** Same build and benchmark;
  "main" is 2f899ae (#225 merged). **SDC** is #222's functional-view scratch
  copy (one `case_analysis.sdc` at the root with the five ties); **config**
  is a scratch copy of the untouched corpus with an `hdl-kgraph.toml`
  holding the same five nets as `[cdc] static` (`u_dft_ctrl/scan_mode_o`,
  `u_dft_ctrl/u_tap/{serial_o,parallel_o,rst_assert_o,scan_en_o}`).

  | no defines · `-D SYNTHESIS` | main | branch, no tie | branch, SDC | branch, config |
  |---|---|---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 1 191 / 312 · 771 / 212 | 1 191 / 312 · 771 / 212 | 1 063 / 184 · 667 / 108 | 1 063 / 184 · 667 / 108 |
  | `cdc_group_count` / `unsynchronized_group_count` | 253 / 115 · 193 / 89 | 253 / 115 · 193 / 89 | 218 / 80 · 166 / 62 | 218 / 80 · 166 / 62 |
  | `static_suppressed_count` (`static_net_count`) | – | – | 128 (5) · 104 (5) | 128 (5) · 104 (5) |
  | `rdc_count` / `rdc_static_suppressed_count` | 11 / – · 11 / – | 11 / – · 11 / – | 10 / 90 · 10 / 90 | 10 / 90 · 10 / 90 |
  | clock-domains row, graph vs grep tokens | 18 607 (+16.0%) · 17 856 (+19.4%) | same | 18 581 (+16.2%) · 17 196 (+22.4%) | 18 581 (+16.2%) · 17 196 (+22.4%) |

  The config run's stored `clock_domains` payload is byte-identical to the
  SDC run's in both modes (and to main's SDC run); without a tie the
  branch's payload is main's, and main ignores the `[cdc]` section. The SQL
  fallback is byte-identical on the config databases (it reads the list
  from the `cdc_static` meta key). Building the config copy with
  `--no-config` and then running `update` with the config applies the list
  without re-parsing anything (5.2 s, the summaries recomputed out of core)
  and gives the full build's payload byte for byte. `ext_irq`, `timer_irq`,
  `soft_rst_q`, `sw_rst_n` and `dft_scan_mode` are among the 50 listed
  entries in every tied run.

  **RDC view: synchronous resets, multi-clock processes, SDC exceptions
  (#238).** Same build and benchmark; "main" is fa6265f (#239 merged).
  **functional view** is #222's scratch copy with the five scan-side ties.
  Every key outside `rdc_*` is byte-identical to main's in both modes and in
  the functional view; the SQL fallback is byte-identical to the stored
  payload.

  | | main, no defines | branch, no defines | main, `-D SYNTHESIS` | branch, `-D SYNTHESIS` | functional view, main → branch (no defines · `SYNTHESIS`) |
  |---|---|---|---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 1 191 / 312 | 1 191 / 312 | 771 / 212 | 771 / 212 | unchanged: 1 063 / 184 · 667 / 108 |
  | `cdc_group_count` / `unsynchronized_group_count` | 253 / 115 | 253 / 115 | 193 / 89 | 193 / 89 | unchanged |
  | `rdc_count` / `rdc_flop_count` | 11 / 43 | 15 / 141 | 11 / 42 | 15 / 143 | 10 / 43 → 14 / 141 · 10 / 42 → 14 / 143 |
  | of which `sync_reset_no_synchronizer` | – | 4 | – | 4 | – → 4 · – → 4 |
  | `rdc_static_suppressed_count` | – | – | – | – | 90 → 98 · 90 → 98 |
  | `rdc_ambiguous_count` / `rdc_suppressed_count` | – | – | – | – | – |
  | clock-domains row, graph vs grep tokens | 18 607 vs 22 160 (+16.0%) | 19 578 (+11.7%) | 17 856 (+19.4%) | 18 828 (+15.0%) | 18 581 → 19 368 · 17 196 → 17 984 |

  The four new entries are the launchers of the asynchronous entries
  above, reaching two processes away through `dft_rst_mux.assign@17` the
  flops that use the same resets *synchronously* (`if (!rst_n)` inside
  `always_ff @(posedge clk)`): `soc_top.core_rst_n` in the peripherals and
  accelerators (`uart_controller`, `crypto_accel`, `npu_top`, `axi4_crossbar`,
  …), `soc_top.cpu_core_rst_n` in the `rv32i_*` CPU, and
  `pll_subsystem.rst_n_regs` in `apb4_register_bank.always@82`:

  - `nexys_video_top.always@96` (`clk_cpu_i` → `cpu_core_clk`,
    `cpu_pll_ref_clk`, 36 flops) and `@94` (`clk_sys_i` → `core_clk`,
    `pll_ref_clk`, 63 flops), the board's reset synchronizers — the
    `rst_n_regs` crossing from `@96` into `apb4_register_bank` is the one
    #226 had dropped from the CDC report;
  - `pll_rnm.always@85` / `@101` and `pll_clkgen_stub.always@55`, the PLL
    lock registers (98 flops);
  - `jtag_tap.always@380` with `ecp5_timing_harness.always@37` (98 flops),
    the TAP scan-mode register and the harness's shift register — the
    other 8 `rst_n_regs` occurrences #226 dropped. The functional-view ties
    hide the TAP's share (8 more in `rdc_static_suppressed_count`) and leave
    the harness's.

  They are real in the same sense as the asynchronous entries: each reset
  de-asserts on a register of another clock and is sampled by these flops
  with no synchronizer of their clock in between. The SoC has no
  multi-clock launcher or flop in the RDC view, and its SDC exceptions
  match no reset crossing (as none matches a CDC one: `cdc_suppressed_count`
  is 0). Entries
  whose launchers are analysed per instance now name their paths
  (`launcher_instances`): that and the four entries cost the clock-domains
  answer 971 tokens (no defines; 557 for the entries, 414 for the paths),
  still 11.7% under the grep baseline. `clock_summary_sql` takes the same
  time as main's on the SoC database (2.9 s vs 3.0 s, best of 3): the
  synchronous resets reuse the RDC view and its walk. Not done: sharing
  the RDC alias view with the reset tree's (the ~1.5 s of #225).

  **One wide launch process cannot crowd the CDC list (#234).** Same build
  and benchmark; "main" is 2ac0f26 (#238 merged). Only which 50 entries are
  listed changes: every count is unchanged in both modes (1 191 / 312
  occurrences, 253 / 115 groups with no defines; 771 / 212, 193 / 89 with
  `-D SYNTHESIS`), and the SQL fallback is byte-identical to the stored
  payload. "Launchers" and "pair groups" count the distinct `driver_id`s and
  (clock pair, `why`) groups among the listed unsynchronized entries (16
  launchers and 35 / 31 groups exist).

  | | main, no defines | branch, no defines | main, `-D SYNTHESIS` | branch, `-D SYNTHESIS` |
  |---|---|---|---|---|
  | listed of `ext_irq`, `timer_irq`, `soft_rst_q`, `sw_rst_n`, `dft_scan_mode` | 3 (not `timer_irq`, `sw_rst_n`) | **all 5** | all 5 | all 5 |
  | launchers / pair groups with a listed entry | 13 / 35 | **16** / 33 | 16 / 31 | 16 / 31 |
  | `cdc_suspects_omitted` groups / entries | 19 / 65 | 16 / 65 | 13 / 39 | 11 / 39 |
  | clock-domains row, graph vs grep tokens | 19 578 (+11.7%) | 19 496 (+12.0%) | 18 828 (+15.0%) | 18 649 (+15.8%) |

  With no defines, 14 entries make room for `timer_irq` (both reasons, and
  the `stage0_d` entry of the same `timer.always@193` launch), `sw_rst_n`
  (both readers of `cdc_reset_sync.always@52`), and the `u_soc.core_clk ↔
  clk_sys_i` crossings of the Nexys board top (`axil_to_apb`,
  `spi_controller`, `apb_cdc_bridge`; 7 entries), launchers that had no
  entry or one, and two more `stage0_d` entries (the `ext_irq`
  synchronizer's, and `tb_dft_clk_switch`'s).
  The 14 that left are second-to-fifth entries of the three widest
  launchers: 7 of `mbist_ctrl.always@361` (the status `d_i` / `stage0_d`
  into the testbench and SoC synchronizers, `addr1_m` into the testbench
  SRAM model; it keeps 7 listed), 4 of `ecp5_timing_harness.always@37` (the
  harness's shift register: `apb_psel_i`, `apb_pwdata_i`, `rd_bin_d`,
  `stage0_d`; keeps 6) and 3 of `jtag_tap.always@380` (`en_a_q`,
  `hw_wdata_i`, `rd_bin_d`; keeps 6). Two pair groups lose their only entry,
  `soc_top.cpu_core_clk -> ecp5_timing_harness.tck_i` (`logic_before_sync`,
  `logic_in_chain`): the same MBIST status register into the same
  `cdc_sync` processes as the listed `soc_top.core_clk -> soc_top.tck_i`
  entries, on the CPU-side copy; both stay counted in
  `cdc_suspects_omitted`. With `-D SYNTHESIS` 5 entries of the same wide
  launchers give way to five board-top crossings; no group loses its entry.

  **Muxes with a tied select (#236).** Same build and benchmark; "main" is
  2ac0f26 (#235, #237, #238, #239 merged). **scan mode** and **five ties** are
  #222's scratch copies: `set_case_analysis 0 [get_pins
  u_dft_ctrl/scan_mode_o]` alone, and with the four other scan-side TAP
  outputs tied too.

  | no defines | main, no tie | #236, no tie | main, scan mode | #236, scan mode | main, five ties | #236, five ties |
  |---|---|---|---|---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 1 191 / 312 | 1 191 / 312 | 1 175 / 296 | 1 035 / 156 | 1 063 / 184 | 1 011 / 132 |
  | `cdc_group_count` / unsynchronized | 253 / 115 | 253 / 115 | 249 / 111 | 211 / 73 | 218 / 80 | 208 / 70 |
  | `cdc_site_count` | 207 | 207 | 203 | 183 | 190 | 180 |
  | `static_suppressed_count` | – | – | 16 | 156 | 128 | 180 |
  | `clock_capped_count` | 42 | 42 | 33 | 1 | 33 | 1 |
  | `rdc_count` / `rdc_flop_count` | 15 / 141 | 15 / 141 | 15 / 141 | 13 / 133 | 14 / 141 | 13 / 133 |
  | `rdc_static_suppressed_count` | – | – | – | 109 | 98 | 109 |
  | `jtag_tap.always@380` occurrences | 157 | 157 | 141 | 29 | 5 | 5 |
  | clock-domains row, graph tokens (grep 22 160) | 19 578 | 19 578 | 19 659 | 19 001 | 19 368 | 18 875 |

  | `-D SYNTHESIS` | main, no tie | #236, no tie | main, scan mode | #236, scan mode | main, five ties | #236, five ties |
  |---|---|---|---|---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 771 / 212 | 771 / 212 | 755 / 196 | 645 / 86 | 667 / 108 | 637 / 78 |
  | `cdc_group_count` / unsynchronized | 193 / 89 | 193 / 89 | 189 / 85 | 158 / 54 | 166 / 62 | 157 / 53 |
  | `cdc_site_count` | 159 | 159 | 155 | 137 | 145 | 136 |
  | `static_suppressed_count` | – | – | 16 | 126 | 104 | 134 |
  | `clock_capped_count` | 42 | 42 | 33 | 1 | 33 | 1 |
  | `rdc_count` / `rdc_flop_count` | 15 / 143 | 15 / 143 | 15 / 143 | 13 / 135 | 14 / 143 | 13 / 135 |
  | `rdc_static_suppressed_count` | – | – | – | 109 | 98 | 109 |
  | `jtag_tap.always@380` occurrences | 117 | 117 | 101 | 13 | 5 | 5 |
  | clock-domains row, graph tokens (grep 22 160) | 18 828 | 18 828 | 18 806 | 17 602 | 17 984 | 17 493 |

  Without a tie the payload is byte-for-byte main's (580 of the 1 994
  processes carry the new `select_drops` fact; the database grows by 0.6%).
  In every tied run `cdc_suspect_count + static_suppressed_count` is the
  untied count (1 191 / 771), and the RDC view adds up in crossings: 55
  listed plus 109 hidden (reset, launcher, domain pair) crossings are the
  164 of the untied walk, the #238 synchronous resets included (the four
  `sync_reset_no_synchronizer` entries stay; no crossing moves between the
  views here, and none is declared safe). The synchronous-reset walk skips
  the same reads, and `_cdc_launch_domains` mirrors the bridge with them:
  a reset the tie takes out of the CDC report's one-process reach is the
  RDC view's (`tests/fixtures/tied_mux/tied_sync.sv`), so each crossing is
  listed in one view. The scan-mode tie alone now evaluates the DFT
  muxes the issue names: `dft_rst_mux.assign@17` and both
  `cdc_reset_sync` output muxes (`assign@39`, `assign@74`) no longer read
  `dft_scan_rst_n`, and `dft_clk_mux.assign@25` (with the sky130 `mux2`
  model under it) no longer reads `dft_test_clk`. Against main's scan-mode
  run that hides 140 (no defines) / 110 (`-D SYNTHESIS`) more crossings and
  adds none: the CPU AXI FIFOs' pointer logic, `m_alive_fast_s`,
  `cdc_sync.stage0_d` and `cpu_iso_clamp` launched by the TAP register's
  `rst_assert_o` (through `dft_scan_rst_n`) or by the harness's scan-reset
  pin. The `jtag_tap` share falls from 141 to 29 (101 to 13), against 5 with
  five ties: the direct `dft_scan_mode` crossing (4) and `soc_out` (1) as
  before, plus the clock switch's handshake — `dft_clk_switch.en_a_q` into
  its `u_sync_b` synchronizer (16 / 8) and the `` `ifdef `` alternative's
  `cdc_sync.stage0_d` (8 / 0). Those are launched through the switch's
  `sel_a_i`, the TAP's `serial_o`: a separate output of the same register
  process, not selected by `scan_mode_o`, so only a tie on it hides them
  (they are the whole difference between the scan-mode and five-tie
  runs). The five-tie run hides a further 52 / 30 crossings over main's:
  with `sel_a_i` tied 0 the switch's `en_a_d` is an AND made 0, so its
  handshake is hidden whoever launches it (24 / 8), and the harness's
  scan-reset pin no longer reaches through the reset synchronizers' muxes
  (28 / 22).
  `clock_capped_count` is measured with the ties in place, as since #222:
  with `dft_clk_mux` evaluated, the PLL reference clock no longer takes the
  TCK and scan-clock domains, so the 32 `pll_clk_w` crossings into the RNM
  PLL model leave it (they were never listed); the one left is
  `dft_scan_mode` from `clk_i`, which main's tied run also found before
  the #224 refinement dropped it. `ext_irq`, `soft_rst_q` and
  `dft_scan_mode` are in the 50 listed entries in every run, `timer_irq`
  in every run but the untied and main scan-mode ones with no defines, and
  `sw_rst_n` with `-D SYNTHESIS` and in the five-tie runs. The SQL fallback
  is byte-identical on all twelve databases.

  **Clocks declared one domain: `[cdc] same_clock` (#248).** Same build and
  benchmark; "main" is 0e23f8d (#243 merged). **declared** passes
  `--config` a scratch `hdl-kgraph.toml` with the four excludes and
  `same_clock = [["clk_i", "clk_sys", "u_pll_sub/core_clk"]]` (the corpus is
  untouched): bare `clk_i` names the top-level `clk_i` ports (the ECP5
  harness, the cocotb and GLS benches), `clk_sys` the Nexys Video top's
  board clock (which also feeds `nexys_video_dbg.clk_sys_i`), and
  `u_pll_sub/core_clk` the STUB PLL's output in every `soc_top` instance
  path, but not `u_cpu_pll_sub`'s copy of the same port (`cpu_core_clk`).
  The group matched 3 domains with no defines (`clk_i`, `clk_sys_i`,
  `u_soc.core_clk`), 4 with `-D SYNTHESIS` (plus `clk0`, a clock-mux input
  standing for a top's `clk_i` there).

  | no defines · `-D SYNTHESIS` | main | branch, no config | branch, declared |
  |---|---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 1 191 / 312 · 771 / 212 | same | 1 146 / 279 · 742 / 187 |
  | `cdc_group_count` / unsynchronized | 253 / 115 · 193 / 89 | same | 218 / 89 · 166 / 66 |
  | `cdc_site_count` | 207 · 159 | same | 173 · 132 |
  | `conditional_excluded_count` | 244 · 0 | same | 236 · 0 |
  | `same_clock_suppressed_count` | – | – | 45 · 29 |
  | `clock_capped_count` | 42 · 42 | same | 42 · 42 |
  | `rdc_count` / `rdc_flop_count` | 15 / 141 · 15 / 143 | same | 14 / 141 · 14 / 143 |
  | `rdc_same_clock_suppressed_count` | – | – | 11 · 11 |
  | clock-domains row, graph tokens (grep 22 160) | 19 496 · 18 649 | same | 20 002 · 19 058 |

  Without the config the stored payload is byte-for-byte main's. With it,
  `cdc_suspect_count + same_clock_suppressed_count` is main's count in both
  modes, and comparing the per-occurrence suspect lists of one database
  with and without the groups shows that only crossings between the
  declared clocks go, and that every remaining entry is unchanged
  (synchronizer, reason, sites): with no defines `clk_i -> u_soc.core_clk`
  30 (18 counted unsynchronized), `u_soc.core_clk -> clk_sys_i` 8 (8),
  `clk_sys_i -> u_soc.core_clk` 6 (6), `u_soc.core_clk -> clk_i` 1 (1);
  with `-D SYNTHESIS` 14 (10), 8, 6 and 1. Those are the ECP5 harness
  driving the `apb_*` debug inputs and the Nexys Video `axil_to_apb` ↔
  `apb_cdc_bridge` in both directions (#235); the other 12 / 4 are
  synchronized or `` `ifdef `` alternatives not counted
  (`conditional_excluded_count` 244 to 236). The listed 50 entries
  refill from the groups the cut had omitted, which is why the token row
  grows (+2.6% · +2.2%) while the counts shrink; `clk_i -> u_soc.core_clk`
  leaves `cdc_suspects_omitted`. In the RDC view, 8 entries launched in
  `clk_i` / `clk_sys_i` lose their `u_soc.core_clk` flops and regroup into
  7 (11 (reset, launcher, domain pair) crossings hidden): the entries keep
  the `u_soc.pll_ref_clk` / `cpu_core_clk` / `cpu_pll_ref_clk` flops, and
  `rdc_flop_count` does not move. `pll_ref_clk` is `u_pll_sub`'s
  `ref_clk_o`, `clk_i` through a scan mux in every `PLL_IMPL`, so adding
  `u_pll_sub/ref_clk_o` to the group would hide those too; the run above
  keeps to the three clocks #248 names. `ext_irq`, `timer_irq`,
  `soft_rst_q`, `sw_rst_n` and `dft_scan_mode` are among the 50 listed
  entries in all four runs, and `soft_rst_q` stays in the RDC list. The SQL
  fallback is byte-identical on both declared databases. Building with no
  config and then running `update` with it applies the groups without a
  re-parse (7.3 s, the summaries recomputed out of core) and gives the
  full build's payload byte for byte.

  **The PLL's reference clock in the group (#251).** Same build and
  benchmark, at bd3cab3 (#249 merged; the change is docs and a test, so
  the tool is the same). **#248 group** is the declared run above,
  rebuilt (every number reproduced); **with reference** adds
  `u_pll_sub/ref_clk_o` to it, as the worked example in
  [analyses](../usage/analyses.md) does:
  `same_clock = [["clk_i", "clk_sys", "u_pll_sub/core_clk", "u_pll_sub/ref_clk_o"]]`.
  The group matches `u_soc.pll_ref_clk` too (4 domains with no defines, 5
  with `-D SYNTHESIS`).

  | no defines · `-D SYNTHESIS` | #248 group | with reference |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 1 146 / 279 · 742 / 187 | 1 097 / 278 · 709 / 186 |
  | `cdc_group_count` / unsynchronized | 218 / 89 · 166 / 66 | 217 / 88 · 165 / 65 |
  | `cdc_site_count` | 173 · 132 | same |
  | `conditional_excluded_count` | 236 · 0 | 220 · 0 |
  | `same_clock_suppressed_count` | 45 · 29 | 94 · 62 |
  | `rdc_count` / `rdc_flop_count` | 14 / 141 · 14 / 143 | 11 / 141 · 11 / 143 |
  | `rdc_same_clock_suppressed_count` | 11 · 11 | 29 · 29 |
  | clock-domains row, graph tokens (grep 22 160) | 20 002 · 19 058 | 19 521 · 18 564 |

  Comparing the per-occurrence suspect lists of one database under the
  two groups shows that only crossings to and from the reference go, and
  that every remaining entry is unchanged: with no defines
  `u_soc.core_clk -> u_soc.pll_ref_clk` 28, `u_soc.pll_ref_clk ->
  u_soc.core_clk` 20 and `u_soc.pll_ref_clk -> clk_i` 1; with
  `-D SYNTHESIS` 20, 12 and 1. The first two are synchronized (24
  handshake, 8 n-flop entries: the `apb_cdc_bridge` in front of the PLL
  registers, which run on the reference) or `` `ifdef `` alternatives (16,
  hence `conditional_excluded_count`); the one counted unsynchronized is
  the ECP5 harness sampling the stub's lock counter in `clk_i`
  (`soc_out`), which is the same clock in a stub build. In the RDC view, 9
  entries lose their crossings between declared clocks and regroup into 6,
  which keep their `u_soc.cpu_pll_ref_clk` / `u_soc.cpu_core_clk` flops
  (`u_cpu_pll_sub`'s copy is not declared); the 3 entries still naming
  `u_soc.pll_ref_clk` are launched in `tck_i`, which stays apart.
  `rdc_flop_count` does not move. The listed 50 refill from omitted groups,
  and the token row shrinks (−2.4% · −2.6%). `ext_irq`, `timer_irq`,
  `soft_rst_q`, `sw_rst_n` and `dft_scan_mode` are among the 50 listed
  entries in all four runs, and `soft_rst_q` stays in the RDC list. The
  SQL fallback is byte-identical on both new databases. The group is right
  only for the stub build in functional mode (see the caveats in
  analyses.md).

  **SDC generated clocks read as `same_clock` (#250).** Same build and
  benchmark; "main" is bd3cab3 (#248 merged). The constraints in use have
  no `create_generated_clock` (the stale `pnr/constraints/phase5_soc.sdc`
  has one, under the excluded `pnr/**`), so the branch's stored payload is
  byte-for-byte main's with no defines and with `-D SYNTHESIS`, and so is
  the clock-domains row (19 496 · 18 649 graph tokens against grep's
  22 160). Two scratch copies of the corpus show the effect (the clone is
  untouched): **stale** adds that `phase5_soc.sdc` outside the excludes, as
  it is; **demo** adds one line, `create_generated_clock -name core_clk
  -source [get_ports clk_i] -divide_by 1 [get_nets u_pll_sub/core_clk]`.

  | no defines · `-D SYNTHESIS` | main | branch | stale (main = branch) | demo, main | demo, branch |
  |---|---|---|---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 1 191 / 312 · 771 / 212 | same | 1 175 / 296 · 763 / 204 | 1 191 / 312 · 771 / 212 | 1 160 / 293 · 756 / 201 |
  | `cdc_group_count` / unsynchronized | 253 / 115 · 193 / 89 | same | 251 / 113 · 192 / 88 | 253 / 115 · 193 / 89 | 232 / 103 · 180 / 80 |
  | `same_clock_suppressed_count` | – | – | – | – | 31 · 15 |
  | `rdc_count` / `rdc_flop_count` | 15 / 141 · 15 / 143 | same | 4 / 22 · 4 / 22 | 15 / 141 · 15 / 143 | 16 / 141 · 16 / 143 |
  | `rdc_same_clock_suppressed_count` | – | – | – | – | 7 · 7 |
  | clock-domains row, graph tokens (grep 22 160) | 19 496 · 18 649 | same | 18 138 · 17 048 | 19 496 · 18 649 | 19 682 · 18 892 |

  The stale file changes the counts through its other constraints (its
  clocks and exceptions), identically on main and the branch: its
  generated clock's target is a Tcl variable (`[lindex $_pll_buf_pin 0]`
  inside an `if`), which the parser does not evaluate, so it declares no
  group. In the demo the group `clk_i = u_pll_sub/core_clk` matches
  `clk_i` and `u_soc.core_clk` (plus `clk0`, a clock-mux input standing
  for a top's `clk_i`, with `-D SYNTHESIS`), like #248's configured group
  without `clk_sys`, and `cdc_suspect_count + same_clock_suppressed_count`
  is main's count in both modes. The RDC view regroups as under #248 (one
  entry more, the same flops). Written on the PLL macro's pin instead
  (`[get_pins u_pll/out_clk_o]`), the group matches only `clk_i` (and
  `clk0` with `-D SYNTHESIS`) and hides nothing: the CDC view keeps `core_clk`, past the generate
  `assign`, as the domain root, not the PLL output. `ext_irq`,
  `timer_irq`, `soft_rst_q`, `sw_rst_n` and `dft_scan_mode` are among the
  50 listed entries in every branch and demo run, and `soft_rst_q` stays
  in the RDC list. The SQL fallback is byte-identical on the branch and
  demo databases.

  **Names that match no net (#254).** Same build and benchmark; "main" is
  7233837 (#250, #257 merged). The validation build has no `[cdc]` config
  and its constraints in use have no `set_case_analysis` (the Vivado
  script mentions it only in comments), so nothing is unmatched and the
  branch's stored payload is byte-for-byte main's with no defines and with
  `-D SYNTHESIS`. A scratch config passed with `--config` (the clone is
  untouched) adds one mistyped tie, `static = ["dft_scan_mod"]` (the net
  is `dft_scan_mode`):

  | no defines · `-D SYNTHESIS` | main | branch | branch, mistyped tie |
  |---|---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 1 191 / 312 · 771 / 212 | same | same |
  | `cdc_group_count` / unsynchronized | 253 / 115 · 193 / 89 | same | same |
  | `rdc_count` / `rdc_flop_count` | 15 / 141 · 15 / 143 | same | same |
  | `unmatched_name_count` | – | – | 1 · 1 |
  | clock-domains row, graph tokens (grep 22 160) | 19 496 · 18 649 | same | 19 527 · 18 680 |

  With the typo, `build` prints `warning: [cdc] static pattern
  'dft_scan_mod' matches no net; it ties nothing` in both modes, `status
  --errors` repeats it after the skipped files, and `query cdc` / `query
  rdc` start with `note: matches no net, so it ties or merges nothing:
  dft_scan_mod ([cdc] static).`; every other key equals main's, and the
  payload grows by the two new keys (31 graph tokens on the clock-domains
  row). `update` with the tie removed re-parses nothing (3.7 s), prints no
  warning, and gives main's payload byte for byte. `ext_irq`,
  `timer_irq`, `soft_rst_q`, `sw_rst_n` and `dft_scan_mode` are among the
  50 listed entries in every run, and `soft_rst_q` stays in the RDC list.

  **SDC objects per instance path (#262).** Same build and benchmark;
  "main" is c0fc20e (#253, #254 merged). The validation build excludes
  `pnr/**`, so its only constraints are the two Nexys Video XDC files, and
  their objects are top-level ports with one copy each: the branch's
  stored payload is byte-for-byte main's with no defines and with
  `-D SYNTHESIS`. A scratch copy of the corpus adds the sky130 SDC in use
  (`pnr/sky130/soc/constraints/sky130_soc.sdc`, as it is) outside the
  excludes; the clone is untouched:

  | no defines · `-D SYNTHESIS` | main | branch | main, with SDC | branch, with SDC |
  |---|---|---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 1 191 / 312 · 771 / 212 | same | 4 / 2 · 4 / 2 | 219 / 48 · 127 / 28 |
  | `cdc_suppressed_count` | 0 · 0 | same | 1 187 · 767 | 972 · 644 |
  | `cdc_group_count` / unsynchronized | 253 / 115 · 193 / 89 | same | 4 / 2 · 4 / 2 | 48 / 27 · 34 / 21 |
  | `rdc_count` / `rdc_flop_count` | 15 / 141 · 15 / 143 | same | 1 / 1 · 1 / 1 | 8 / 35 · 8 / 34 |
  | clock-domains row, graph tokens (grep 22 160) | 19 496 · 18 649 | same | 18 187 · 17 280 | 29 185 · 24 827 |

  The SDC's `set_clock_groups -asynchronous {*}$_async_groups` takes its
  groups from a Tcl variable. The parser does not expand it, so it reads
  as the bare form: every SDC clock is asynchronous to every other. Pass 2
  resolves `get_ports clk_i` (`core_clk`), `get_ports tck_i` and the XDC's
  `get_ports clk` by name, so on main every port with one of those names
  was a constrained clock net in every copy. That includes the clock ports
  of `cdc_sync` (49 copies), `cdc_reset_sync` (36), `mem_collar`,
  `mbist_ctrl`, the PLL blocks and `rv32i_clock_gate` (25), which are
  per-instance copies on both sides of nearly every crossing. Nearly every
  crossing was then declared safe. `set_false_path -from [get_ports
  rst_n_i]` likewise covered every copy of 10 modules' `rst_n_i`, which is
  why `rdc_count` dropped to 1. On the branch, those 35 port objects name
  several copies in one elaboration without a path, so they declare
  nothing. Top-level ports keep their verdicts. Every suspect the branch
  lists with the SDC is also listed without it (the same signal, driver,
  reader, instances and domains): 219 of 1 191 and 127 of 771. They are
  crossings the SDC does not declare: PLL reference against core clock (96
  with no defines: 48 handshakes and 16 n-flop synchronizers through
  `apb_cdc_bridge` / `cdc_sync`, 32 `` `ifdef `` alternatives), `s_clk` /
  `m_clk` testbench bridges, and the DFT clock switch (`en_a_q`, `tck_i`
  to `scan_clk_i`, `logic_before_sync`, as without the SDC). A sample of
  the 48 unsynchronized ones gave none that the SDC covers. The listed
  50 now hold real entries, so the clock-domains row grows past grep in
  the SDC runs (29 185 · 24 827 tokens). `ext_irq`, `timer_irq`,
  `sw_rst_n` and `dft_scan_mode` are among the 50 listed entries without
  the SDC and in `cdc_suppressed` with it, on main and on the branch
  (`get_ports` false paths on top-level inputs). `soft_rst_q` is listed in
  every run and stays in the RDC list. The SQL fallback is byte-identical
  on both SDC databases (clock and reset summaries).

  **Blocking assignments are not stages (#261).** Same build and
  benchmark; "main" is c0fc20e (#253, #254 merged). Five clocked processes
  in the corpus use blocking assignments (three with `-D SYNTHESIS`), all
  in testbench files, and only one gets different transfer facts:
  `sram_fi_core`'s `always @(negedge clk0)`, where `tw[i] = now;` after
  `now = now + 1;` now reads `logic [now]` instead of `copy [now]`. None of
  them is on a crossing's chain, so the stored payload is byte-for-byte
  main's in both modes:

  | no defines · `-D SYNTHESIS` | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 1 191 / 312 · 771 / 212 | same |
  | `cdc_group_count` / unsynchronized | 253 / 115 · 193 / 89 | same |
  | `rdc_count` / `rdc_flop_count` | 15 / 141 · 15 / 143 | same |
  | clock-domains row, graph tokens (grep 22 160) | 19 496 · 18 649 | same |

  `ext_irq`, `timer_irq`, `soft_rst_q`, `sw_rst_n` and `dft_scan_mode` are
  among the 50 listed entries in both modes, and `soft_rst_q` stays in the
  RDC list.

  **Synchronizers written inside tasks (#272).** Same build and
  benchmark; "main" is c2e5cb2 (#262, #261 merged). Edge-sensitive
  processes now read a call to a task declared in the same file as the
  task's body written in place. The corpus (with `pnr/`, `micro_p/`,
  `sim/` and `slpp_all/` excluded) declares five tasks, all in testbench
  files, and none is inlined: `sram_fi_core`'s `wr` has locals that carry
  values and calls a function, and the GLS checkers' `apb_wr` / `apb_rd`
  wait on clock edges. No process's `assigns`, `cond_reads` or `blocking`
  changes (1 994 processes with no defines, 1 975 with `-D SYNTHESIS`),
  so the stored payload is byte-for-byte main's in both modes:

  | no defines · `-D SYNTHESIS` | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 1 191 / 312 · 771 / 212 | same |
  | `cdc_group_count` / unsynchronized | 253 / 115 · 193 / 89 | same |
  | `rdc_count` / `rdc_flop_count` | 15 / 141 · 15 / 143 | same |
  | clock-domains row, graph tokens (grep 22 160) | 19 496 · 18 649 | same |

  `ext_irq`, `timer_irq`, `soft_rst_q`, `sw_rst_n` and `dft_scan_mode` are
  among the 50 listed entries in both modes, and `soft_rst_q` stays in the
  RDC list.

  **Package tasks of another file (#284).** Same build and benchmark;
  "main" is e475537 (#277 merged), and the SDC runs add
  `pnr/sky130/soc/constraints/sky130_soc.sdc` at the root of a copy, as
  for #275/#277. A clocked process now inlines a package task called as
  `pkg::t()` or through an `import`, wherever the package is declared.
  None of the corpus's six packages declares a task, so no `TASK` node
  keeps an `inline_source` and no process records `task_calls` (no
  clocked process calls a `pkg::` subroutine as a statement): the graph
  (nodes, edges and attrs) and the stored payload are byte-for-byte
  main's in all four runs:

  | no defines · `-D SYNTHESIS` | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 1 191 / 312 · 771 / 212 | same |
  | `cdc_group_count` / unsynchronized | 253 / 115 · 193 / 89 | same |
  | `rdc_count` / `rdc_flop_count` | 15 / 141 · 15 / 143 | same |
  | clock-domains row, graph tokens (grep 22 160) | 19 496 · 18 649 | same |
  | with the SDC: suspects / unsynchronized | 559 / 292 · 339 / 200 | same |
  | with the SDC: groups / unsynchronized | 132 / 109 · 98 / 84 | same |
  | with the SDC: `rdc_count` / `rdc_flop_count` | 12 / 39 · 12 / 38 | same |
  | with the SDC: clock-domains row | 29 622 · 28 560 | same |

  `ext_irq`, `timer_irq`, `soft_rst_q`, `sw_rst_n` and `dft_scan_mode` are
  listed in both modes without the SDC; with it, all but `sw_rst_n` (as
  on main).

  **Warnings that never reached the user (#264).** Same build and
  benchmark; "main" is c0fc20e. The build's constraints are the Nexys
  Video XDCs: `nexys_video.xdc` (one `create_clock` on `[get_ports clk]`,
  which matches) and `nexys_video_cdc.xdc`, whose exceptions sit inside
  `foreach` / `if` over `get_cells -hierarchical -quiet -filter` queries.
  The `foreach` over literal FIFO names and the `if {$nv_wrdom eq "cpu"}`
  are now evaluated; every `set_max_delay` / `set_false_path` in them is
  guarded by `[llength ...]` of a query, which has no value here, so none
  is emitted (none was on main either: the one-line bodies were skipped)
  and the build warns `fpga/nexys_video/nexys_video_cdc.xdc: 3 SDC
  constraint command(s) inside Tcl control flow not evaluated (line 46,
  58, 85); they constrain nothing` in both modes (`status --errors`, and
  the `preprocessor warnings: 1` count). No clock object is unmatched.

  | no defines · `-D SYNTHESIS` | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 1 191 / 312 · 771 / 212 | same |
  | `cdc_group_count` / unsynchronized | 253 / 115 · 193 / 89 | same |
  | `rdc_count` / `rdc_flop_count` | 15 / 141 · 15 / 143 | same |
  | `unmatched_name_count` | – | – |
  | clock-domains row, graph tokens (grep 22 160) | 19 496 · 18 649 | same |

  Every stored summary payload is byte-identical to main's in both modes.
  `ext_irq`, `timer_irq`, `soft_rst_q`, `sw_rst_n` and `dft_scan_mode` are
  listed as on main. Outside the build (`pnr/` is excluded), the ASIC
  SDCs warn the same way: `phase5_soc.sdc`'s four alternative
  `core_clk` definitions sit in an `if` chain on `get_pins` queries, so
  none is read (main read all four, both branches at once, the
  generated ones on no object).

  **`{*}` and `[list ...]` in SDC arguments (#270).** Same build and
  benchmark; "main" is c2e5cb2 (#262, #264 merged). Without the ASIC
  SDCs (`pnr/` is excluded) nothing in the build uses `{*}` or `[list
  ...]` arguments: every stored payload and warning is byte-identical to
  main's in both modes. The second pair of columns adds the in-use
  `pnr/sky130/soc/constraints/sky130_soc.sdc` at the corpus root of a
  scratch copy. It builds its groups like this:

  ```tcl
  foreach _c {core_clk cpu_clk tck} {
      if {[llength [get_clocks -quiet $_c]] > 0} {
          lappend _async_groups -group [get_clocks $_c]
      }
  }
  if {[llength $_async_groups] > 2} {
      set_clock_groups -name async_domains -asynchronous {*}$_async_groups
  }
  ```

  Main (since #264) cannot evaluate the `get_clocks -quiet` condition, so
  it forgets the list and skips the `set_clock_groups`, with a warning.
  Before #264 the same command read as the bare form, which hid nearly
  every crossing. The branch knows `core_clk` and `cpu_clk` exist (the
  file creates them earlier). `tck` is created only inside `if {[llength
  [get_ports -quiet tck_i]] > 0}`, which pass 1 cannot evaluate, so its
  group is optional. The `llength > 2` condition holds whether or not
  `tck` is appended (4 or 6). The command declares `core_clk` and
  `cpu_clk` asynchronous and warns `sky130_soc_inuse.sdc:139:
  set_clock_groups leaves out 1 group(s) that a Tcl condition not
  evaluated may add; their clocks are not declared`.

  | no defines · `-D SYNTHESIS` | main | branch | main + sky130 SDC | branch + sky130 SDC |
  |---|---|---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 1 191 / 312 · 771 / 212 | same | 1 163 / 292 · 755 / 200 | 515 / 248 · 311 / 172 |
  | `cdc_suppressed_count` | 0 · 0 | same | 28 · 16 | 676 · 460 |
  | `cdc_group_count` / unsynchronized | 253 / 115 · 193 / 89 | same | 239 / 109 · 184 / 84 | 117 / 94 · 87 / 73 |
  | `rdc_count` / `rdc_flop_count` | 15 / 141 · 15 / 143 | same | 11 / 39 · 11 / 38 | 10 / 39 · 10 / 38 |
  | `rdc_suppressed_count` | – | – | 34 · 34 | 40 · 40 |
  | clock-domains row, graph tokens (grep 22 160) | 19 496 · 18 649 | same | 21 561 · 19 612 | 28 990 · 27 979 |

  With the SDC, every crossing is found in both builds (900 · 704
  suspects, the same keys). The branch lists none that main hid. The 491
  · 399 crossings it newly declares safe are all between the two clocks,
  in both directions: `u_soc.cpu_core_clk -> u_soc.core_clk` (308 ·
  272), `u_soc.core_clk -> u_soc.cpu_core_clk` (168 · 112), `clk_i ->
  u_soc.cpu_core_clk` (14 · 14) and one `u_soc.cpu_core_clk -> clk_i`.
  The two groups resolve to the testbench and FPGA drivers of
  `soc_top`'s `clk_i` and `cpu_clk_i`, as the SDC means. A sample:
  - the APB debug bridge's handshake (`cmd_pwrite_q`, `cmd_pstrb_q`,
    `ack_q`);
  - the AXI CDC FIFOs' gray pointers (`rd_gray_q`);
  - the cache SRAM controls (`tag_web0_m`, `tag_csb0_m`,
    `ic_axi_rdata`).
  `ext_irq` and `timer_irq` (`core_clk -> cpu_core_clk`,
  `logic_before_sync`) move to `cdc_suppressed`: the SDC declares those
  clocks asynchronous, and the report reads that as declared safe, as for
  a literal `-group`. `sw_rst_n` is suppressed on main too.
  `dft_scan_mode` stays listed, and `soft_rst_q` stays listed and in the
  RDC list. `tck` crossings stay listed. The graph-token row grows
  because the `cdc_suppressed` list fills up to its 50 entries and
  `cdc_suppressed_omitted`; with this SDC it is above the grep baseline.

  **SDC objects on black boxes, sub-module ports and other tops (#271,
  #269).** Same build and benchmark, also with `[build] top =
  ["soc_top"]` (a scratch config passed with `--config`); "main" is
  c2e5cb2. The SoC defines no clock on a black-box pin: the Nexys Video
  XDCs read the MMCM outputs only through `get_clocks -of_objects [get_pins
  u_mmcm/CLKOUT0]` (Vivado's derived clocks), which defines nothing here,
  and its one `create_clock` is on `[get_ports clk]`, a port of
  `nexys_video_top`, which nothing instantiates. With `top = ["soc_top"]`,
  main warned `SDC clock 'sys_clk_pin' object 'clk'
  (fpga/nexys_video/nexys_video.xdc:13) matches no net` (several
  sub-modules declare a `clk`, and `nexys_video_top` is not the configured
  top), so "No clock object is unmatched" above held only without that
  setting; the branch drops that entry and warning, and nothing else
  changes. No `get_ports` clock object matches only sub-module ports.

  | no defines · `-D SYNTHESIS` | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 1 191 / 312 · 771 / 212 | same |
  | `cdc_group_count` / unsynchronized | 253 / 115 · 193 / 89 | same |
  | `rdc_count` / `rdc_flop_count` | 15 / 141 · 15 / 143 | same |
  | `unmatched_name_count`, no config | – · – | – · – |
  | `unmatched_name_count`, `top = ["soc_top"]` | 1 · 1 | – · – |
  | clock-domains row, graph tokens (grep 22 160), no config | 19 496 · 18 649 | same |
  | clock-domains row, `top = ["soc_top"]` | 19 594 · 18 591 | 19 540 · 18 537 |

  Without a config every stored summary payload is byte-identical to
  main's in both modes; with `top = ["soc_top"]` only `clock_domains`
  differs, by the dropped `unmatched_name_count` / `unmatched_names`.
  `ext_irq`, `timer_irq`, `soft_rst_q`, `sw_rst_n` and `dft_scan_mode` are
  listed as on main.

  **Asynchronous clock groups keep unsynchronized crossings listed
  (#276).** Same build and benchmark with the in-use
  `pnr/sky130/soc/constraints/sky130_soc.sdc` added at the root (it
  declares `core_clk` and `cpu_clk` asynchronous, #270); "main" is a3c2797.
  `[cdc] async_groups = "all"` (a scratch config passed with `--config`)
  stores a `clock_domains` payload byte-identical to main's in both modes.

  | no defines · `-D SYNTHESIS`, with the sky130 SDC | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 515 / 248 · 311 / 172 | 559 / 292 · 339 / 200 |
  | `cdc_suppressed_count` | 676 · 460 | 632 · 432 |
  | `cdc_group_count` / unsynchronized | 117 / 94 · 87 / 73 | 132 / 109 · 98 / 84 |
  | entries with `declared_async` (occurrences) | – | 15 (44) · 11 (28) |
  | `rdc_count` / `rdc_flop_count` | 10 / 39 · 10 / 38 | 12 / 39 · 12 / 38 |
  | `rdc_suppressed_count` | 40 · 40 | 34 · 34 |
  | clock-domains row, graph tokens (grep 22 160) | 28 990 · 27 979 | 29 622 · 28 560 |

  Of main's 154 · 116 suppressed entries, 37 · 16 have no recognized
  synchronizer (23 `logic_in_chain` and 14 `logic_before_sync` · 8 and 8).
  With no defines, 16 of the 37 are `` `ifdef `` alternatives whose
  selected branch synchronizes the crossing (not counted as
  unsynchronized), so they stay suppressed. Of the other 21 · 16, the 15 ·
  11 that only the clock groups cover return to `cdc_suspects` with
  `declared_async: true` (11 `logic_in_chain` and 4 `logic_before_sync` ·
  6 and 5): `ext_irq` and `timer_irq` (`soc_top` `core_clk ->
  cpu_core_clk`, `logic_before_sync` via `interrupt_controller` /
  `timer`), `stage0_d` in `rtl/soc/cdc/cdc_sync.sv:76`, `cpu_iso_clamp`
  and the `cdc_gray_fifo` pointer nets (`clk_i -> u_soc.cpu_core_clk`, in
  the ECP5 timing harness) and the harness's `soc_out`. All are listed
  without the SDC too. The other 6 · 5 stay suppressed by an endpoint
  `set_false_path`, a waiver: the Nexys wrapper's `spi_*` / `pwm_o` into
  `clk_sys_i` (`set_false_path -to [get_ports spi_sclk_o]`, ...) and
  `sw_rst_n` (`tck_i -> pin_test_clk`, `set_false_path -from [get_ports
  rst_n_i]`, which reaches it through `dft_clk_switch`'s own `rst_n_i`
  port: a `get_ports` endpoint matching a sub-module port is not yet said,
  as #271 does for clock objects).
  Two RDC entries (6 crossings) return marked `declared_async`, both
  `logic_after_sync` into `u_soc.cpu_core_clk` (the ECP5 harness's reset
  shift register, the Nexys wrapper's `cpu_rst_q` through `dft_rst_mux`),
  as without the SDC. Without the SDC every payload is byte-identical to
  main's. `ext_irq` and `timer_irq` are listed (`declared_async`),
  `soft_rst_q` and `dft_scan_mode` stay listed (`soft_rst_q` in the RDC
  list too), and `sw_rst_n` stays suppressed by its endpoint waiver.

  **A `{*}` that expands to nothing is not the bare form (#278).** Same
  build and benchmark, with and without the in-use
  `pnr/sky130/soc/constraints/sky130_soc.sdc` added at the root of a
  scratch copy; "main" is e475537 (#276, #277 merged). The SDC fills
  `_async_groups` with `foreach` and `lappend`, which pass 1 follows, so
  its `set_clock_groups` still declares `core_clk` and `cpu_clk` (and
  warns about `tck` as before); the parsed SDC (29 nodes, its two
  warnings) is identical to main's.

  | no defines · `-D SYNTHESIS` | main | branch | main + sky130 SDC | branch + sky130 SDC |
  |---|---|---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 1 191 / 312 · 771 / 212 | same | 559 / 292 · 339 / 200 | same |
  | `cdc_suppressed_count` | 0 · 0 | same | 632 · 432 | same |
  | `cdc_group_count` / unsynchronized | 253 / 115 · 193 / 89 | same | 132 / 109 · 98 / 84 | same |
  | `rdc_count` / `rdc_flop_count` | 15 / 141 · 15 / 143 | same | 12 / 39 · 12 / 38 | same |
  | `rdc_suppressed_count` | – | – | 34 · 34 | same |
  | clock-domains row, graph tokens (grep 22 160) | 19 496 · 18 649 | same | 29 622 · 28 560 | same |

  Every `clock_domains` payload is byte-identical to main's in all four
  builds. `ext_irq`, `timer_irq`, `soft_rst_q` (also in the RDC list) and
  `dft_scan_mode` are listed in all four, as on main; `sw_rst_n` is listed
  without the SDC and suppressed by its endpoint waiver with it, as on
  main.

  **Case-analysis and false-path objects on black-box pins (#282).** Same
  build and benchmark, without and with the in-use
  `pnr/sky130/soc/constraints/sky130_soc.sdc` added at the root; "main"
  is e475537. Neither that SDC nor the Nexys Video XDCs name a
  `set_case_analysis` or `set_false_path` object on a black-box pin
  (their `set_case_analysis` and false-path objects are `get_ports`,
  clocks or Tcl-filtered collections), so nothing changes: every stored
  summary payload is byte-identical to main's in all four runs.

  | no defines · `-D SYNTHESIS` | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count`, no SDC | 1 191 / 312 · 771 / 212 | same |
  | `cdc_group_count` / unsynchronized, no SDC | 253 / 115 · 193 / 89 | same |
  | `rdc_count` / `rdc_flop_count`, no SDC | 15 / 141 · 15 / 143 | same |
  | clock-domains row, graph tokens (grep 22 160), no SDC | 19 496 · 18 649 | same |
  | `cdc_suspect_count` / `unsynchronized_count`, sky130 SDC | 559 / 292 · 339 / 200 | same |
  | `cdc_group_count` / unsynchronized, sky130 SDC | 132 / 109 · 98 / 84 | same |
  | `rdc_count` / `rdc_flop_count`, sky130 SDC | 12 / 39 · 12 / 38 | same |
  | `rdc_suppressed_count`, sky130 SDC | 34 · 34 | same |
  | clock-domains row, graph tokens (grep 22 160), sky130 SDC | 29 622 · 28 560 | same |
  | `unmatched_name_count` | – | – |

  `ext_irq`, `timer_irq`, `soft_rst_q` (also in the RDC list) and
  `dft_scan_mode` are listed in all four runs; `sw_rst_n` is listed
  without the SDC and suppressed by its endpoint waiver with it, as on
  main.

  **False-path and case-analysis `get_ports` objects (#281).** Same
  build and benchmark, without and with `sky130_soc.sdc` at the root;
  "main" is ef17e11. Every stored summary payload is byte-identical to
  main's in all four runs, so the table is #282's:

  | no defines · `-D SYNTHESIS` | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count`, no SDC · sky130 SDC | 1 191 / 312 · 771 / 212 ; 559 / 292 · 339 / 200 | same |
  | `cdc_group_count` / unsynchronized, no SDC · sky130 SDC | 253 / 115 · 193 / 89 ; 132 / 109 · 98 / 84 | same |
  | `rdc_count` / `rdc_flop_count`, no SDC · sky130 SDC | 15 / 141 · 15 / 143 ; 12 / 39 · 12 / 38 | same |
  | clock-domains row, graph tokens (grep 22 160), no SDC · sky130 SDC | 19 496 · 18 649 ; 29 622 · 28 560 | same |
  | `unmatched_name_count` | – | – |

  No `get_ports` object of a `set_false_path` or `set_case_analysis` in
  the sky130 SDC or the Nexys Video XDCs matches only sub-module ports:
  with no `[build] top`, `rst_n_i` (`set_false_path -from [get_ports
  rst_n_i]`, the waiver that suppresses `sw_rst_n` through
  `dft_clk_switch`'s `rst_n_i` port) is also a port of the cocotb
  wrappers nothing instantiates, so it is a top-level port and, as with
  #271's clocks, not reported; the same holds with `top = ["soc_top"]`.
  Before the bus bit-select fix the new check listed five Nexys Video
  `set_false_path` objects (`sw[*]`, `gpio_pmod[*]` twice, `led[*]`,
  `status_o[*]`, lines 82-83) as waiving nothing: `get_ports` did not
  drop the bit select, so those waivers named no port. They now name
  their bus ports (9 more CONSTRAINS edges per build) and change no
  crossing.

  **`set_false_path -hold` / `-setup` alone waives nothing (#280).** Same
  build and benchmark, without and with the in-use
  `pnr/sky130/soc/constraints/sky130_soc.sdc` added at the root of a
  scratch copy; "main" is 570b4ea (#278, #281 merged). The SDC's only
  evaluated half false path is line 316, `set_false_path -hold -from
  [get_ports clk_i] -to [all_outputs]` (lines 194 and 244 sit in Tcl
  control flow pass 1 does not evaluate). Its `get_ports clk_i` put 22
  clock-net roots among the false-path roots (each `clk_i` port of a
  top, `core_clk` / `cpu_core_clk` per `u_soc` copy...); they leave
  them now, but no CDC or RDC crossing has a clock as its data net, so
  no crossing returns. The SDC gets one new warning (`1 set_false_path
  command(s) with only one of -setup/-hold or -rise/-fall (line 316)`).

  | no defines · `-D SYNTHESIS` | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count`, no SDC | 1 191 / 312 · 771 / 212 | same |
  | `cdc_group_count` / unsynchronized, no SDC | 253 / 115 · 193 / 89 | same |
  | `rdc_count` / `rdc_flop_count`, no SDC | 15 / 141 · 15 / 143 | same |
  | clock-domains row, graph tokens (grep 22 160), no SDC | 19 496 · 18 649 | same |
  | `cdc_suspect_count` / `unsynchronized_count`, sky130 SDC | 559 / 292 · 339 / 200 | same |
  | `cdc_suppressed_count`, sky130 SDC | 632 · 432 | same |
  | `cdc_group_count` / unsynchronized, sky130 SDC | 132 / 109 · 98 / 84 | same |
  | `rdc_count` / `rdc_flop_count`, sky130 SDC | 12 / 39 · 12 / 38 | same |
  | `rdc_suppressed_count`, sky130 SDC | 34 · 34 | same |
  | false-path net roots, sky130 SDC, no defines | 171 | 149 |
  | clock-domains row, graph tokens (grep 22 160), sky130 SDC | 29 622 · 28 560 | same |

  Every `clock_domains` payload is byte-identical to main's in all four
  builds. `ext_irq`, `timer_irq`, `soft_rst_q`, `sw_rst_n` and
  `dft_scan_mode` appear as on main.

  **A one-edge `set_false_path` object waives nothing alone (#297).**
  Same build and benchmark, without and with `sky130_soc.sdc` at the root
  of a scratch copy; "main" is 2d97b74. Neither the sky130 SDC nor the
  Nexys Video XDCs (`nexys_video.xdc`, `nexys_video_cdc.xdc`) use
  `-rise_from` / `-fall_from` / `-rise_to` / `-fall_to` /
  `-rise_through` / `-fall_through`, so no false path changes reading
  and every `clock_domains` payload is byte-identical to main's in all
  four builds. The only visible change is the wording of the #280
  warning on the SDC's line 316.

  | no defines · `-D SYNTHESIS` | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count`, no SDC | 1 191 / 312 · 771 / 212 | same |
  | `cdc_group_count` / unsynchronized, no SDC | 253 / 115 · 193 / 89 | same |
  | `rdc_count`, no SDC | 15 · 15 | same |
  | clock-domains row, graph tokens (grep 22 160), no SDC | 19 496 · 18 649 | same |
  | `cdc_suspect_count` / `unsynchronized_count`, sky130 SDC | 467 / 292 · 299 / 200 | same |
  | `cdc_suppressed_count`, sky130 SDC | 724 · 472 | same |
  | `cdc_group_count` / unsynchronized, sky130 SDC | 134 / 112 · 98 / 85 | same |
  | `rdc_count` / `rdc_suppressed_count`, sky130 SDC | 15 / 34 · 15 / 34 | same |
  | clock-domains row, graph tokens (grep 22 160), sky130 SDC | 30 346 · 29 301 | same |

  `ext_irq`, `timer_irq`, `soft_rst_q`, `sw_rst_n` and `dft_scan_mode`
  appear as on main.

  **An SDC path naming one instance expands its module (#279).** Same
  build and benchmark, without and with `sky130_soc.sdc` at the root;
  "main" is 570b4ea. The expansion is only considered for a clock or
  `set_false_path` endpoint object with an instance path above its net.
  The sky130 SDC names its clocks and waivers with `get_ports` and
  Tcl-filtered collections (`get_nets -hierarchical -filter`, not
  modelled), and the Nexys Video XDCs name `u_mmcm/CLKOUT0` /
  `CLKOUT1` with no instance above the cell (the net lives in the top
  that instantiates `u_mmcm`), so no object qualifies and no module is
  expanded: every stored summary payload and every edge (confidences
  included) is byte-identical to main's in all four runs, so the table
  is #281's:

  | no defines · `-D SYNTHESIS` | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count`, no SDC · sky130 SDC | 1 191 / 312 · 771 / 212 ; 559 / 292 · 339 / 200 | same |
  | `cdc_group_count` / unsynchronized, no SDC · sky130 SDC | 253 / 115 · 193 / 89 ; 132 / 109 · 98 / 84 | same |
  | `rdc_count` / `rdc_flop_count`, no SDC · sky130 SDC | 15 / 141 · 15 / 143 ; 12 / 39 · 12 / 38 | same |
  | `instance_contexts` modules | 20 · 20 ; 20 · 20 | same |
  | clock-domains row, graph tokens (grep 22 160), no SDC · sky130 SDC | 19 496 · 18 649 ; 29 622 · 28 560 | same |

  Build time with the sky130 SDC (no defines) is within run-to-run noise
  (main 6.9-9.4 s, branch 7.2-9.6 s over seven alternating runs on a
  shared machine); collecting the SDC objects costs about 20 ms per
  clock or RDC view, and the hierarchy is never read when no object has
  an instance path. `ext_irq`, `timer_irq`, `soft_rst_q` (also in the
  RDC list) and `dft_scan_mode` are listed in all four runs; `sw_rst_n`
  is listed without the SDC and suppressed by its endpoint waiver with
  it, as on main.

  **SDC commands under a port-existence guard (#283).** Same build and
  benchmark, without and with the in-use
  `pnr/sky130/soc/constraints/sky130_soc.sdc` added at the root of a
  scratch copy; "main" is 570b4ea (#281 merged; every payload as at
  4ef650c). The SDC creates `tck`
  only under `if {[llength [get_ports -quiet tck_i]] > 0}`, appends its
  group under `[llength [get_clocks -quiet tck]]`, and guards three
  `set_case_analysis` (`scan_mode_i`, `scan_en_i`, `scan_rst_ni`) and a
  `set_false_path -to [get_ports scan_out_o]` the same way. Pass 1 now
  reads all of them with a guard (the parsed SDC's "control flow"
  warning goes from 14 commands to 11, and the "leaves out 1 group(s)"
  warning goes), and every guard holds: `tck_i` and the scan ports are
  ports of top-level units (the cocotb testbench wrappers, the ECP5
  timing harness), so no `sdc_guard` entry is listed. `async_domains`
  is now read with three groups, `core_clk`, `cpu_clk` and `tck`.

  | no defines · `-D SYNTHESIS` | main | branch | main + sky130 SDC | branch + sky130 SDC |
  |---|---|---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count` | 1 191 / 312 · 771 / 212 | same | 559 / 292 · 339 / 200 | 467 / 292 · 299 / 200 |
  | `cdc_suppressed_count` | 0 · 0 | same | 632 · 432 | 724 · 472 |
  | `cdc_group_count` / unsynchronized | 253 / 115 · 193 / 89 | same | 132 / 109 · 98 / 84 | 134 / 112 · 98 / 85 |
  | `rdc_count` / `rdc_flop_count` | 15 / 141 · 15 / 143 | same | 12 / 39 · 12 / 38 | 15 / 39 · 15 / 38 |
  | `rdc_suppressed_count` | – | – | 34 · 34 | 34 · 34 |
  | `static_net_count` | – | – | – | 11 · 11 |
  | clock-domains row, graph tokens (grep 22 160) | 19 496 · 18 649 | same | 29 622 · 28 560 | 30 346 · 29 301 |

  Without the SDC every payload is byte-identical to main's. With it,
  both builds find the same 1 191 · 771 crossings; 263 · 163 change
  their verdict, all between the `tck` domain (`tck_i` of each top) and
  `core_clk` / `cpu_clk` (and the testbench clocks driving them), which
  the SDC now declares asynchronous: 171 · 123 unsynchronized ones stay
  listed, now `declared_async`; 40 · 40 synchronized ones (the MBIST
  `mbist_xing` holding registers, `rd_data_w`, among them) are
  suppressed, and 52 · 0 `` `ifdef `` alternatives whose selected branch
  synchronizes (`cdc_sync` `stage0_d`, `cdc_gray_fifo` gray pointers) go
  to `cdc_suppressed` with them. The 11 tied nets are the testbenches'
  `scan_mode_i` / `scan_en_i` / `scan_rst_ni` (the case analysis hides
  no crossing here). `rdc_count` rises from 12 to 15 with the same 39 ·
  38 flops: two JTAG-launched entries split by `declared_async` (the
  `apb_cdc_bridge` resets, `logic_after_sync`, and the `dft_rst_mux`
  resets, `no_synchronizer`, whose ECP5-harness launcher becomes its own
  entry). `ext_irq` and `timer_irq` are listed (`declared_async`) in the
  SDC builds as on main; `soft_rst_q` (also in the RDC list) is listed in
  all four; `dft_scan_mode` is listed in all four, `declared_async`
  (`tck_i -> u_soc.core_clk`) with the SDC; `sw_rst_n` is listed without
  the SDC and suppressed by its endpoint waiver with it, as on main.

  **SDC expansion gaps (#296).** Same build and benchmark, without and
  with `sky130_soc.sdc` at the root of a scratch copy; "main" is 2d97b74
  (#278-#285 merged). #296 changes only what an SDC object with an
  instance path above its net does: one under a failed guard no longer
  expands its module, a `set_case_analysis` one now does (and ties the
  copies it names), and a clock one promotes a CLOCKED_BY edge only when
  every instance in its elaboration is constrained. The SoC has none:
  every guard of the sky130 SDC holds, its three `set_case_analysis`
  name top-level ports (`get_ports scan_mode_i`, ...), and its clocks and
  the XDCs' `u_mmcm/CLKOUT0` have no instance above the net. So every
  stored summary payload and every edge (confidences included) is
  byte-identical to main's in all four runs:

  | no defines · `-D SYNTHESIS` | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count`, no SDC ; sky130 SDC | 1 191 / 312 · 771 / 212 ; 467 / 292 · 299 / 200 | same |
  | `cdc_group_count` / unsynchronized, no SDC ; sky130 SDC | 253 / 115 · 193 / 89 ; 134 / 112 · 98 / 85 | same |
  | `rdc_count` / `rdc_flop_count`, no SDC ; sky130 SDC | 15 / 141 · 15 / 143 ; 15 / 39 · 15 / 38 | same |
  | `static_net_count`, sky130 SDC | 11 · 11 | same |
  | `instance_contexts` modules | 20 in every run | same |
  | clock-domains row, graph tokens (grep 22 160), no SDC ; sky130 SDC | 19 496 · 18 649 ; 30 346 · 29 301 | same |

  **SDC object names: character classes and undefined clocks (#298).**
  Same build and benchmark, without and with the in-use
  `pnr/sky130/soc/constraints/sky130_soc.sdc` added at the root of a
  scratch copy; "main" is 2d97b74 (#278-#285 merged). No constraint
  file the build reads has a bracket other than a bus bit select (the
  only other one in the SoC's SDC / XDC / Tcl files is in a Tcl
  comment), and none has a `set_false_path` `get_clocks` object, so no
  false path stores `clock_objects`. Every stored summary payload and
  every CONSTRAINS edge is byte-identical to main's in all four runs;
  the Nexys Video bit-select objects (`sw[*]`, `gpio_pmod[*]`, `led[*]`,
  `status_o[*]`, and the `set_output_delay` object `pwm[*]`) still name their bus
  ports:

  | no defines · `-D SYNTHESIS` | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count`, no SDC · sky130 SDC | 1 191 / 312 · 771 / 212 ; 467 / 292 · 299 / 200 | same |
  | `cdc_suppressed_count`, sky130 SDC | 724 · 472 | same |
  | `cdc_group_count` / unsynchronized, no SDC · sky130 SDC | 253 / 115 · 193 / 89 ; 134 / 112 · 98 / 85 | same |
  | `rdc_count` / `rdc_flop_count`, no SDC · sky130 SDC | 15 / 141 · 15 / 143 ; 15 / 39 · 15 / 38 | same |
  | clock-domains row, graph tokens (grep 22 160), no SDC · sky130 SDC | 19 496 · 18 649 ; 30 346 · 29 301 | same |
  | `unmatched_name_count` | – | – |

  `ext_irq`, `timer_irq`, `soft_rst_q` (also in the RDC list) and
  `dft_scan_mode` are listed in all four runs; `sw_rst_n` is listed
  without the SDC and suppressed by its endpoint waiver with it, as on
  main.

  **Wider SDC existence guards (#295).** Same build and benchmark,
  without and with the in-use `pnr/sky130/soc/constraints/sky130_soc.sdc`
  added at the root of a scratch copy; "main" is e21d252 (#296 merged;
  #298's merge changes no SoC payload). #295 reads absence tests, the
  `else` branch of a guarded `if`, `get_nets` / `get_pins` existence,
  `||` of existence tests and `[llength $list]` comparisons only guarded
  chunks decide, and decides the CLOCKED_BY promotion's guards with the
  configured tops. The sky130 SDC has none of these forms: it still has
  11 SDC commands in Tcl control flow that pass 1 does not evaluate
  (lines 74, 75, 100, 115, 116, 125, 126, 129, 194, 244, 308), all on
  lists filled by `foreach _x [get_ports -quiet ...]` / `[all_inputs]`
  loops or object-query procs, not on an existence test. The builds
  configure no top. So every stored summary payload and every CLOCKED_BY
  edge is byte-identical to main's in all four runs:

  | no defines · `-D SYNTHESIS` | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count`, no SDC ; sky130 SDC | 1 191 / 312 · 771 / 212 ; 467 / 292 · 299 / 200 | same |
  | `cdc_suppressed_count`, sky130 SDC | 724 · 472 | same |
  | `cdc_group_count` / unsynchronized, no SDC ; sky130 SDC | 253 / 115 · 193 / 89 ; 134 / 112 · 98 / 85 | same |
  | `rdc_count` / `rdc_flop_count`, no SDC ; sky130 SDC | 15 / 141 · 15 / 143 ; 15 / 39 · 15 / 38 | same |
  | `rdc_suppressed_count`, sky130 SDC | 34 · 34 | same |
  | clock-domains row, graph tokens (grep 22 160), no SDC ; sky130 SDC | 19 496 · 18 649 ; 30 346 · 29 301 | same |
  | `unmatched_name_count` | – | – |

  `ext_irq`, `timer_irq`, `soft_rst_q` (also in the RDC list) and
  `dft_scan_mode` are listed in all four runs; `sw_rst_n` is listed
  without the SDC and suppressed by its endpoint waiver with it, as on
  main.

  **A `get_ports` false path waiving only through a sub-module port
  (#294).** Same build and benchmark, without and with the in-use
  `pnr/sky130/soc/constraints/sky130_soc.sdc` added at the root of a
  scratch copy; "main" is e643ef9 (#296-#298 merged). Suppression does not
  change: every suspect, suppressed and RDC list is identical to main's in
  all four runs. With the SDC, one `unmatched_names` entry is new:
  `set_false_path -from [get_ports rst_n_i]` (line 89) matches
  `soc_top.rst_n_i` and the `rst_n_i` of the testbench wrappers, which
  waive none of its crossings, and also `dft_clk_switch.rst_n_i`, which
  is bound to the software reset `sw_rst_n`: that match alone waives the
  `sw_rst_n` crossings (16 occurrences, 8 with `-D SYNTHESIS`). The
  warning reads `SDC set_false_path object 'rst_n_i'
  (sky130_soc.sdc:89): get_ports matches a top-level port and also a
  port of dft_clk_switch; only the sub-module match waives 16 crossings
  (sw_rst_n), not the top-level port (if intended, name it with get_pins
  <instance>/rst_n_i)`. Before the binding rule (a sub-module port bound
  to a matched port of its parent counts as that port), eight more
  objects were listed (`i2c_scl_i`, `i2c_sda_i`, `pwm_o`, `uart_rx_i`
  and the four `spi_*`): with no configured top, `soc_top` is
  instantiated by `tb_soc_top`, `tb_soc_pll` and the Nexys Video
  wrappers, so its ports counted as sub-module ports although each
  testbench binds its own same-named port to them.

  | no defines · `-D SYNTHESIS` | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count`, no SDC · sky130 SDC | 1 191 / 312 · 771 / 212 ; 467 / 292 · 299 / 200 | same |
  | `cdc_suppressed_count`, sky130 SDC | 724 · 472 | same |
  | `cdc_group_count` / unsynchronized, no SDC · sky130 SDC | 253 / 115 · 193 / 89 ; 134 / 112 · 98 / 85 | same |
  | `rdc_count` / `rdc_suppressed_count`, sky130 SDC | 15 / 34 · 15 / 34 | same |
  | `unmatched_name_count`, no SDC ; sky130 SDC | – ; – | – ; 1 · 1 (`rst_n_i`: `sw_rst_n`, 16 · 8 crossings) |
  | clock-domains row, graph tokens (grep 22 160), no SDC ; sky130 SDC | 19 496 · 18 649 ; 30 346 · 29 301 | same ; 30 431 · 29 386 |

  `ext_irq`, `timer_irq`, `soft_rst_q` and `dft_scan_mode` are listed in
  all four runs; `sw_rst_n` is listed without the SDC and suppressed with
  it, as on main, now with the warning above.

  **A false path split per check or transition (#305).** Same build and
  benchmark, without and with `sky130_soc.sdc` at the root of a scratch
  copy; "main" is fb13233 (#294-#298 and #303 merged). The sky130 SDC
  splits no false path: its `-hold` commands (line 316, and lines 194
  and 244 inside `proc` bodies, which are not read) have no `-setup`
  counterpart on the same objects, and it uses no `-rise` / `-fall`. So every
  `clock_domains` payload is byte-identical to main's in all four builds;
  the only visible change is the wording of the warning on line 316
  (`... the other check, transition or edge is still timed, so they waive
  no crossing (false paths on the same objects that together cover both
  do)`).

  | no defines · `-D SYNTHESIS` | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count`, no SDC · sky130 SDC | 1 191 / 312 · 771 / 212 ; 467 / 292 · 299 / 200 | same |
  | `cdc_suppressed_count`, sky130 SDC | 724 · 472 | same |
  | `cdc_group_count` / unsynchronized, no SDC · sky130 SDC | 253 / 115 · 193 / 89 ; 134 / 112 · 98 / 85 | same |
  | `rdc_count` / `rdc_suppressed_count`, no SDC ; sky130 SDC | 15 · 15 ; 15 / 34 · 15 / 34 | same |
  | `unmatched_name_count`, sky130 SDC | 1 · 1 | same |
  | clock-domains row, graph tokens (grep 22 160), no SDC ; sky130 SDC | 19 496 · 18 649 ; 30 431 · 29 386 | same |

  `ext_irq`, `timer_irq`, `soft_rst_q`, `sw_rst_n` and `dft_scan_mode`
  appear as on main.

  **SDC `foreach` loops over one object (#304).** Same build and
  benchmark, without and with the in-use
  `pnr/sky130/soc/constraints/sky130_soc.sdc` added at the root of a
  scratch copy; "main" is fb13233 (#294-#298 and #303 merged). Of the 11
  SDC commands main skipped as "inside Tcl control flow not evaluated",
  seven are now read: line 100 (`set_false_path -from $_dft_in`, as five
  false paths, one per optional scan port, each under its
  `get_ports -quiet` guard), line 129 (`set_false_path -from` `trst_ni`,
  under the `tck_i` and `trst_ni` guards), line 308 (`set_false_path -to`
  `cpu_pll_locked_o`) and the `tck` delays of lines 115, 116, 125 and
  126 (read per port; the analysis does not use delays). Four stay
  skipped: lines 74 and 75 (a list built by `foreach _p [all_inputs]`
  with an `lsearch` test) and 194 and 244 (inside `proc` bodies). Line
  139's `set_clock_groups {*}$_async_groups` is read as on main.

  Without the SDC nothing changes. With it, one crossing group moves from
  the suspects to the suppressed list in both runs: `dft_scan_mode`
  (driven by `jtag_tap` on `tck_i`, read by `crypto_accel` on `core_clk`,
  4 occurrences, listed on main with `declared_async`). The new
  `-from [get_ports scan_mode_i]` false path waives it, but only through
  the `scan_mode_i` ports of `rv32i_cpu_top` and `soc_mbist`, which
  `dft_scan_mode` drives; the scan port of `soc_top` does not reach it
  (the flop is in `jtag_tap`). The #294 `sdc_port_waiver` entry says so:
  `scan_mode_i (set_false_path, sky130_soc.sdc:100; rv32i_cpu_top,
  soc_mbist: 4 crossing(s), dft_scan_mode)`. The guards all hold (each
  scan port is a top-level port of some unit, a testbench or the FPGA
  wrapper, with no configured top), so no `sdc_guard` entry is added.
  The other new false paths waive nothing that was listed. The RDC list
  is unchanged.

  | no defines · `-D SYNTHESIS` | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count`, no SDC · sky130 SDC | 1 191 / 312 · 771 / 212 ; 467 / 292 · 299 / 200 | same ; 463 / 288 · 295 / 196 |
  | `cdc_suppressed_count`, sky130 SDC | 724 · 472 | 728 · 476 |
  | `cdc_group_count` / unsynchronized, no SDC · sky130 SDC | 253 / 115 · 193 / 89 ; 134 / 112 · 98 / 85 | same ; 133 / 111 · 97 / 84 |
  | `rdc_count` / `rdc_suppressed_count`, sky130 SDC | 15 / 34 · 15 / 34 | same |
  | `unmatched_name_count`, sky130 SDC | 1 · 1 (`rst_n_i`) | 2 · 2 (+ `scan_mode_i`: `dft_scan_mode`, 4 · 4 crossings) |
  | clock-domains row, graph tokens (grep 22 160), no SDC ; sky130 SDC | 19 496 · 18 649 ; 30 431 · 29 386 | same ; 30 532 · 29 469 |

  `ext_irq`, `timer_irq` and `soft_rst_q` (also in the RDC list) are
  listed in all four runs; `sw_rst_n` is listed without the SDC and
  suppressed with it, as on main; `dft_scan_mode` is listed without the
  SDC and, now, suppressed with it.

  **SDC object query flags (#309).** Same build and benchmark, without
  and with the in-use `pnr/sky130/soc/constraints/sky130_soc.sdc` added
  at the root of a scratch copy; "main" is 7ec4c71 (#305 merged; fb13233
  gave the same figures).
  The SoC's `-quiet` queries are all inside existence guards, which
  already dropped `-quiet`, so no payload changes: every count, list and
  `unmatched_names` entry is identical to main's in all four runs, and
  no CONSTRAINS edge changes. The two Nexys Video bounds
  `set_max_delay -datapath_only ... -from $nv_cpu -to $nv_sys` (and the
  reverse; `fpga/nexys_video/nexys_video_cdc.xdc` lines 37-38,
  `$nv_sys` being `[get_clocks -of_objects [get_pins u_mmcm/CLKOUT0]]`) were stored with the objects
  `-of_objects` and `[get_pins u_mmcm/CLKOUT1]`; they are now not read
  (2 TIMING_CONSTRAINT nodes and their DECLARES edges fewer) and the file
  warns `2 SDC command(s) with an object query option not modelled
  (-of_objects; line 37, 38); they constrain nothing`. No analysis reads
  `set_max_delay`.

  **The split false path warning after linking (#307).** Same build and
  benchmark, without and with `sky130_soc.sdc` at the root of a scratch
  copy; "main" is 7ec4c71 (#305 merged). Suppression does not change:
  every suspect, suppressed and RDC list is identical to main's in all
  four runs. The sky130 SDC's lone `-hold -from [get_ports clk_i] -to
  [all_outputs]` (line 316) has no `-setup` counterpart in any file, so
  it is still said, now after linking: a `sdc_half_false_path` entry
  (`name` `clk_i`) and a build warning (`sky130_soc.sdc: 1 set_false_path
  command(s) ... (line 316); ... so they waive no crossing ...`) in place
  of the per-file warning shown only with `-v` (the "preprocessor
  warnings" count drops by one). The entry adds 31 tokens (32 with `-D
  SYNTHESIS`) to the clock-domains row with the SDC.

  | no defines · `-D SYNTHESIS` | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count`, no SDC · sky130 SDC | 1 191 / 312 · 771 / 212 ; 467 / 292 · 299 / 200 | same |
  | `cdc_suppressed_count`, sky130 SDC | 724 · 472 | same |
  | `cdc_group_count` / unsynchronized, no SDC · sky130 SDC | 253 / 115 · 193 / 89 ; 134 / 112 · 98 / 85 | same |
  | `rdc_count` / `rdc_suppressed_count`, sky130 SDC | 15 / – · 15 / – ; 15 / 34 · 15 / 34 | same |
  | `unmatched_name_count`, no SDC ; sky130 SDC | – ; 1 · 1 (`rst_n_i`) | same |
  | nodes / edges, no SDC ; sky130 SDC | 12 052 / 31 433 · 11 902 / 30 313 ; 12 086 / 31 746 · 11 936 / 30 626 | 12 050 / 31 431 · 11 900 / 30 311 ; 12 084 / 31 744 · 11 934 / 30 624 |
  | clock-domains row, graph tokens (grep 22 160), no SDC ; sky130 SDC | 19 496 · 18 649 ; 30 431 · 29 386 | same |

  | `rdc_count`, no SDC ; sky130 SDC | 15 · 15 ; 15 · 15 | same |
  | `unmatched_name_count`, sky130 SDC | 1 · 1 | 2 · 2 (`sdc_half_false_path` `clk_i`, line 316) |
  | clock-domains row, graph tokens (grep 22 160), no SDC ; sky130 SDC | 19 496 · 18 649 ; 30 431 · 29 386 | same ; 30 462 · 29 418 |

  `ext_irq`, `timer_irq`, `soft_rst_q` and `dft_scan_mode` are listed in
  all four runs; `sw_rst_n` is listed without the SDC and suppressed with
  it, as on main.

  **A false path's options matched together (#314).** Same build and
  benchmark, without and with the in-use
  `pnr/sky130/soc/constraints/sky130_soc.sdc` added at the root of a
  scratch copy; "main" is 9cdc9c3 (#310 merged). Every readable full
  `set_false_path` of the sky130 SDC names objects in one option only
  (`-from [get_ports ...]` or `-to [get_ports ...]`, line 100's five
  `-from` scan ports included), so they are read as before; the two
  multi-option ones (lines 194 and 244, inside `proc` bodies, not read)
  and line 316 (`-hold -from [get_ports clk_i] -to [all_outputs]`) are
  `-hold` only and waive nothing since #280. Every `clock_domains`
  payload is byte-identical to main's in all four builds; no
  `sdc_undecided_false_path` entry. `dft_scan_mode` stays suppressed with
  the SDC by line 100's `-from [get_ports scan_mode_i]` through the
  sub-module port matches (the #294 entry), a single-option waiver.

  | no defines · `-D SYNTHESIS` | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count`, no SDC · sky130 SDC | 1 191 / 312 · 771 / 212 ; 463 / 288 · 295 / 196 | same |
  | `cdc_suppressed_count`, sky130 SDC | 728 · 476 | same |
  | `cdc_group_count` / unsynchronized, no SDC · sky130 SDC | 253 / 115 · 193 / 89 ; 133 / 111 · 97 / 84 | same |
  | `rdc_count` / `rdc_suppressed_count`, no SDC ; sky130 SDC | 15 · 15 ; 15 / 34 · 15 / 34 | same |
  | `unmatched_name_count`, sky130 SDC | 2 · 2 (`rst_n_i`, `scan_mode_i`) | same |
  | clock-domains row, graph tokens (grep 22 160), no SDC ; sky130 SDC | 19 496 · 18 649 ; 30 532 · 29 469 | same |

  `ext_irq`, `timer_irq` and `soft_rst_q` (also in the RDC list) are
  listed in all four runs; `sw_rst_n` and `dft_scan_mode` are listed
  without the SDC and suppressed with it, as on main.

  **One-sided clock false paths (#315).** Same build and benchmark,
  without and with `sky130_soc.sdc` at the root of a scratch copy;
  "main" is 9127adc (#314 merged). The sky130 SDC has no `set_false_path`
  naming clocks on one side only, so every `clock_domains` payload is
  byte-identical to main's in all four builds.

  | no defines · `-D SYNTHESIS` | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count`, no SDC · sky130 SDC | 1 191 / 312 · 771 / 212 ; 463 / 288 · 295 / 196 | same |
  | `cdc_suppressed_count`, sky130 SDC | 728 · 476 | same |
  | `cdc_group_count` / unsynchronized, no SDC · sky130 SDC | 253 / 115 · 193 / 89 ; 133 / 111 · 97 / 84 | same |
  | `rdc_count` / `rdc_suppressed_count`, no SDC ; sky130 SDC | 15 · 15 ; 15 / 34 · 15 / 34 | same |
  | `unmatched_name_count`, sky130 SDC | 3 · 3 (`rst_n_i`, `scan_mode_i`, `clk_i`) | same |
  | clock-domains row, graph tokens (grep 22 160), no SDC ; sky130 SDC | 19 496 · 18 649 ; 30 563 · 29 501 | same |

  To exercise the change on the real design, a second scratch copy has
  the SDC's `set_clock_groups -asynchronous` (line 139) commented out
  and one line appended (no defines). On main the one-sided lines change
  nothing; on the branch each gives a payload byte-identical to its
  two-sided `[get_clocks *]` form. `unsynchronized_count` does not move:
  the unsynchronized crossings stay listed, `declared_async`; the group
  and RDC counts grow because an entry is split by `declared_async`, as
  with the two-sided form.

  | line appended | main | branch | branch, `[get_clocks *]` form |
  |---|---|---|---|
  | none | 1 159 / 288, 32 suppressed, groups 238 / 108, `rdc_count` 11, 22 030 tokens | same | – |
  | `-from [get_clocks tck]` | as none | 1 107 / 288, 84 suppressed, groups 238 / 108, `rdc_count` 14, 23 681 tokens | `-to [get_clocks *]`: identical |
  | `-to [get_clocks tck]` | as none | 1 119 / 288, 72 suppressed, groups 240 / 111, `rdc_count` 11, 23 155 tokens | `-from [get_clocks *]`: identical |

  `ext_irq`, `timer_irq` and `soft_rst_q` (also in the RDC list) are
  listed in all four runs; `sw_rst_n` and `dft_scan_mode` are listed
  without the SDC and suppressed with it, as on main.

  **`get_clocks -include_generated_clocks` (#311).** Same build and
  benchmark, without and with the in-use
  `pnr/sky130/soc/constraints/sky130_soc.sdc` added at the root of a
  scratch copy; "main" is 4d4f062 (#304 merged), the branch also carries
  #309 (#313, #314 and #315, merged since, change no SoC payload either). Neither the sky130 SDC nor the Nexys Video XDCs
  (`fpga/nexys_video/`) use `-include_generated_clocks` or
  `create_generated_clock` (the other SDCs mention them only in
  comments, and `pnr/**` is not indexed), so no generated clock is added
  to any group and no `sdc_generated_clock` entry is listed: every
  payload is identical to main's in all four runs. The 2 nodes / 2 edges
  fewer are #309's two Nexys Video `set_max_delay -from/-to [get_clocks
  -of_objects ...]` bounds, no longer read.

  | no defines · `-D SYNTHESIS` | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count`, no SDC ; sky130 SDC | 1 191 / 312 · 771 / 212 ; 463 / 288 · 295 / 196 | same |
  | `cdc_suppressed_count`, sky130 SDC | 728 · 476 | same |
  | `cdc_group_count` / unsynchronized, no SDC ; sky130 SDC | 253 / 115 · 193 / 89 ; 133 / 111 · 97 / 84 | same |
  | `rdc_count` / `rdc_suppressed_count`, no SDC ; sky130 SDC | 15 / – · 15 / – ; 15 / 34 · 15 / 34 | same |
  | `unmatched_name_count`, sky130 SDC | 2 · 2 (`rst_n_i`, `scan_mode_i`) | same |
  | nodes / edges, no SDC ; sky130 SDC | 12 052 / 31 433 · 11 902 / 30 313 ; 12 101 / 31 906 · 11 951 / 30 786 | 12 050 / 31 431 · 11 900 / 30 311 ; 12 099 / 31 904 · 11 949 / 30 784 |
  | clock-domains row, graph tokens (grep 22 160), no SDC ; sky130 SDC | 19 496 · 18 649 ; 30 532 · 29 469 | same |

  `ext_irq`, `timer_irq` and `soft_rst_q` are listed in all four runs;
  `sw_rst_n` and `dft_scan_mode` are listed without the SDC and
  suppressed with it, as on main.

  **False paths naming synthesized registers (#316).** Same build and
  benchmark, without and with the sky130 SDC at the root of a scratch
  copy; "main" is 9127adc (#314 merged), re-checked after merging
  14631a9 (#311, #315). Neither the sky130 SDC nor the
  board XDCs name a flop as `get_cells <signal>_reg` or `get_pins
  <signal>_reg/<pin>` in a false path: the sky130 SDC's register
  waivers go through `all_registers` inside `proc` bodies (not read),
  and `fpga/nexys_video/nexys_video_cdc.xdc` matches `*sync_q_reg*` /
  `*_rst_q_reg*` only through `get_cells -hierarchical -filter` into Tcl
  variables (a `-filter` query is not read, #309), so that file yields no
  timing constraint at all; `nexys_video.xdc`'s two false paths are
  `get_ports`. No CONSTRAINS edge with `query: "registers"` in any build,
  and every `clock_domains` payload is byte-identical to main's in all
  four builds.

  | no defines · `-D SYNTHESIS` | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count`, no SDC · sky130 SDC | 1 191 / 312 · 771 / 212 ; 463 / 288 · 295 / 196 | same |
  | `cdc_suppressed_count`, sky130 SDC | 728 · 476 | same |
  | `cdc_group_count` / unsynchronized, no SDC · sky130 SDC | 253 / 115 · 193 / 89 ; 133 / 111 · 97 / 84 | same |
  | `rdc_count` / `rdc_suppressed_count`, no SDC ; sky130 SDC | 15 · 15 ; 15 / 34 · 15 / 34 | same |
  | `unmatched_name_count`, sky130 SDC | 3 · 3 (`rst_n_i`, `scan_mode_i` waivers, `clk_i` half) | same |
  | nodes / edges, no SDC ; sky130 SDC | 12 050 / 31 431 · 11 900 / 30 311 ; 12 099 / 31 904 · 11 949 / 30 784 | same |
  | clock-domains row, graph tokens (grep 22 160), no SDC ; sky130 SDC | 19 496 · 18 649 ; 30 563 · 29 501 | same |

  `ext_irq`, `timer_irq` and `soft_rst_q` (also in the RDC list) are
  listed in all four runs; `sw_rst_n` and `dft_scan_mode` are listed
  without the SDC and suppressed with it, as on main.

  **`unmatched_names` source order with undecided false paths (#322).**
  Same build and benchmark, with the sky130 SDC at the root of a scratch
  copy, no defines and `-D SYNTHESIS`; "main" is 309b9aa. The change only
  reorders `sdc_undecided_false_path` entries, and the SoC has neither
  those nor `sdc_generated_clock` entries (its 3 are `sdc_port_waiver` ×2
  and `sdc_half_false_path`), so both `clock_domains` payloads are
  byte-identical to main's: 463 / 288 · 295 / 196 suspects /
  unsynchronized, `rdc_count` 15 · 15, clock-domains row 30 563 · 29 501
  graph tokens (grep 22 160). The run without the SDC was not re-measured:
  it has no `unmatched_names` source this change touches.

  **A joint false path's `-to` port is not the flop behind it (#324).**
  Same build and benchmark, without and with the sky130 SDC at the root of
  a scratch copy, no defines and `-D SYNTHESIS`; "main" is 7849f04. The
  sky130 SDC's three false paths with several options are `-hold` only:
  two in `proc` bodies (not read) and `-from [get_ports clk_i] -to
  [all_outputs]` (`all_outputs` is not read, so it has no `-to` port), and
  its `-to [get_ports ...]` waivers are single-option, so no command takes
  the changed branch: all four `clock_domains` payloads are byte-identical
  to main's (`cmp`). 1 191 / 312 · 771 / 212 suspects / unsynchronized
  without the SDC, 463 / 288 · 295 / 196 with it; `rdc_count` 15 · 15
  (34 suppressed with the SDC); `unmatched_name_count` 3 · 3 with the SDC
  (`rst_n_i`, `scan_mode_i` waivers, `clk_i` half); clock-domains row
  19 496 · 18 649 graph tokens without the SDC, 30 563 · 29 501 with it
  (grep 22 160). `ext_irq`, `timer_irq` and `soft_rst_q` (also in the RDC
  list) are listed in all four runs; `sw_rst_n` and `dft_scan_mode` are
  listed without the SDC and suppressed with it, as on main.

  **A flagged clock group under a failed guard (#325).** Same build and
  benchmark, without the SDC and with the sky130 SDC at the root of a
  scratch copy, no defines and `-D SYNTHESIS`; "main" is 7849f04. The
  sky130 SDC has no `-include_generated_clocks` object, so all four
  `clock_domains` payloads are byte-identical to main's: 1 191 / 312 ·
  771 / 212 suspects / unsynchronized without the SDC, 463 / 288 ·
  295 / 196 with it, `rdc_count` 15 in all four, clock-domains row
  19 496 · 18 649 ; 30 563 · 29 501 graph tokens (grep 22 160).

  **Abbreviated query options (#326).** Same build and benchmark,
  without and with the sky130 SDC at the root of a scratch copy, no
  defines and `-D SYNTHESIS`; "main" is 7849f04 (#324, merged since, changes no SoC
  payload either). The SoC's constraint
  files spell every `get_*` option out (`-quiet` ×141, `-hierarchical`
  ×66, `-hier` ×1, `-filter`, `-of_objects`, `-segments`; the ICC2
  `-intersect` queries are under `pnr/**`, not indexed), so no flag reads
  differently: every `clock_domains` payload is byte-identical to main's
  in all four builds, and so are the node and edge counts.

  | no defines · `-D SYNTHESIS` | main | branch |
  |---|---|---|
  | `cdc_suspect_count` / `unsynchronized_count`, no SDC ; sky130 SDC | 1 191 / 312 · 771 / 212 ; 463 / 288 · 295 / 196 | same |
  | `cdc_suppressed_count`, sky130 SDC | 728 · 476 | same |
  | `cdc_group_count` / unsynchronized, no SDC ; sky130 SDC | 253 / 115 · 193 / 89 ; 133 / 111 · 97 / 84 | same |
  | `rdc_count` / `rdc_suppressed_count`, no SDC ; sky130 SDC | 15 · 15 ; 15 / 34 · 15 / 34 | same |
  | `unmatched_name_count`, sky130 SDC | 3 · 3 | same |
  | nodes / edges, no SDC ; sky130 SDC | 12 050 / 31 431 · 11 900 / 30 311 ; 12 099 / 31 904 · 11 949 / 30 784 | same |
  | clock-domains row, graph tokens (grep 22 160), no SDC ; sky130 SDC | 19 496 · 18 649 ; 30 563 · 29 501 | same |

  `ext_irq`, `timer_irq` and `soft_rst_q` are listed in all four runs;
  `sw_rst_n` and `dft_scan_mode` are listed without the SDC and
  suppressed with it, as on main.

  **`merge` links with the configured tops (#331).** The SoC built
  without the SDC, with the sky130 SDC at the root of a scratch copy, and
  with that SDC plus `[build] top = ["soc_top"]` (no defines), then each
  database merged on its own: every merged database equals its build
  (edges, every summary, the CDC meta), before and after the fix. The
  SoC's guarded `create_clock` (`tck` on `tck_i`) already held on the
  hierarchy root `soc_top`, so linking with the tops changes nothing
  there (CLOCKED_BY 220 edges, 5 from `sdc_create_clock` with the SDC);
  the change is pinned by the `tests/fixtures/merge_tops/` cases. No
  payload or bench number changes.

  **A `-through` net on the combinational path into a crossing (#327).**
  Same build and benchmark, without and with the sky130 SDC at the root of
  a scratch copy, no defines and `-D SYNTHESIS`; "main" is b60547c. The
  sky130 SDC names no `-through` net (its one `-through` is in a comment),
  so the paths are never walked: all four `clock_domains` payloads are
  byte-identical to main's (`cmp`). 1 191 / 312 · 771 / 212 suspects /
  unsynchronized without the SDC, 463 / 288 · 295 / 196 with it; groups
  253 / 115 · 193 / 89 and 133 / 111 · 97 / 84; `rdc_count` 15 · 15 (34
  suppressed with the SDC); `unmatched_name_count` 3 · 3 with the SDC;
  clock-domains row 19 496 · 18 649 graph tokens without the SDC, 30 563 ·
  29 501 with it (grep 22 160). `ext_irq`, `timer_irq` and `soft_rst_q`
  are listed in all four runs; `sw_rst_n` and `dft_scan_mode` are listed
  without the SDC and suppressed with it, as on main.

  To exercise the walk, a second scratch copy appends to the sky130 SDC
  `set_false_path -from [get_clocks core_clk] -through [get_nets
  u_irq_ctrl/masked] -to [get_clocks cpu_clk]` and a lone `-through
  [get_nets u_irq_ctrl/masked]` (`masked` is the AND of the synchronized
  sources and the mask register, which `assign irq_o = |masked;` ORs into
  `ext_irq`). Main waives nothing and says nothing (463 / 288 · 295 /
  196). The branch waives the `ext_irq` crossings into `cpu_core_clk` (8
  occurrences, 4 with `-D SYNTHESIS`) and, without defines, the 4
  `stage0_d` crossings of its `cdc_sync` behind them: 451 / 276 · 291 /
  192 suspects / unsynchronized, `cdc_suppressed_count` 740 · 480, groups
  130 / 108 · 96 / 83, no new `unmatched_names` entry, `rdc_count` 15 ·
  15; every path from both launchers (`irq_src_sync_q`, the mask
  register) passes `masked`, so each is a real waiver. Clock-domains row
  30 508 · 29 443 graph tokens. The four other entries the list now
  shows were cut by the 50-entry cap before. Build time is unchanged
  (9-10 s either way): the walk is taken only when some false path names
  a `-through` net, and examines at most 4 096 read edges per crossing.

  **More synthesized register forms (#328).** Same build and benchmark,
  without and with the sky130 SDC at the root of a scratch copy, no
  defines and `-D SYNTHESIS`; "main" is b60547c (#324 merged). The sky130
  SDC names no flop as a Design Compiler bit (`<signal>_reg_3_`), a glob
  stem, an enable / reset pin or a `-through` register pin; the
  register-looking globs in the corpus (`*ex1a_ex1b_reg_q*` in the asap7
  SDCs, `in_sr_reg*` in `tools/fpga/vivado_fmax_constraints.tcl`) sit
  under `pnr/**` or behind `-hierarchical -filter`, which are not read.
  The SoC has no SV instance array either (no INSTANCE `array` attr). No
  CONSTRAINS edge with `query: "registers"` in any build, and all four
  `clock_domains` payloads are byte-identical to main's (`cmp`): 1 191 /
  312 · 771 / 212 suspects / unsynchronized without the SDC, 463 / 288 ·
  295 / 196 with it; `rdc_count` 15 · 15 (34 suppressed with the SDC);
  `unmatched_name_count` 3 · 3 with the SDC; nodes / edges unchanged
  (12 050 / 31 431 · 11 900 / 30 311 without, 12 099 / 31 904 · 11 949 /
  30 784 with); clock-domains row 19 496 · 18 649 graph tokens without
  the SDC, 30 563 · 29 501 with it (grep 22 160). `ext_irq`, `timer_irq`
  and `soft_rst_q` are listed in all four runs; `sw_rst_n` and
  `dft_scan_mode` are listed without the SDC and suppressed with it, as
  on main.

  **Instance objects in false paths (#329).** Same build and benchmark,
  without and with the sky130 SDC at the root of a scratch copy, no
  defines and `-D SYNTHESIS`; "main" is ea22934 (#325-#328 and #331
  merged). The sky130 SDC names cells only through `get_cells
  -of_objects` inside its `proc`s, which are not read, so no false path
  has an INSTANCE object: all four `clock_domains` payloads are
  byte-identical to main's (`cmp`). 1 191 / 312 · 771 / 212 suspects /
  unsynchronized without the SDC, 463 / 288 · 295 / 196 with it; groups
  253 / 115 · 193 / 89 and 133 / 111 · 97 / 84; `rdc_count` 15 · 15 (34
  suppressed with the SDC); `unmatched_name_count` 3 · 3 with the SDC;
  nodes / edges unchanged; clock-domains row 19 496 · 18 649 graph tokens
  without the SDC, 30 563 · 29 501 with it (grep 22 160). `ext_irq`,
  `timer_irq` and `soft_rst_q` are listed in all four runs; `sw_rst_n`
  and `dft_scan_mode` are listed without the SDC and suppressed with it,
  as on main.

  To exercise the reading, a second scratch copy appends to the sky130
  SDC `set_false_path -to [get_cells u_ext_irq_sync]` and `set_false_path
  -from [get_clocks core_clk] -to [get_cells u_timer_irq_sync]` (two of
  the SoC's `cdc_sync` instances). Main waives nothing and says nothing
  (463 / 288 · 295 / 196). The branch waives exactly the crossings whose
  capturing flop is in those two instances, in each of the four tops
  that elaborate `soc_top`: `ext_irq` and `timer_irq` into
  `cpu_core_clk` (16 occurrences, 8 with `-D SYNTHESIS`) and, without
  defines, the 8 `stage0_d` crossings of those synchronizers: 439 / 264 ·
  287 / 188 suspects / unsynchronized, `cdc_suppressed_count` 752 · 484,
  groups 127 / 105 · 95 / 82, no new `unmatched_names` entry, `rdc_count`
  15 · 15. No crossing into another `cdc_sync` instance is waived. Every
  waived crossing is captured in `u_ext_irq_sync` / `u_timer_irq_sync`
  (by `reader_instance`), so each is a real waiver. Clock-domains row
  30 489 · 29 445 graph tokens.

  **A joint false path's `-from` output port names no launch (#342).**
  Same build and benchmark, without and with the sky130 SDC at the root of
  a scratch copy, no defines and `-D SYNTHESIS`; "main" is c4ef32d. Every
  `-from [get_ports ...]` of the sky130 SDC names an input port and every
  `-to [get_ports ...]` an output port, and its false paths with several
  options are not read or name no port (#324's note above), so all four
  `clock_domains` payloads are byte-identical to main's (`cmp`): 1 191 /
  312 · 771 / 212 suspects / unsynchronized without the SDC, 463 / 288 ·
  295 / 196 with it; groups 253 / 115 · 193 / 89 and 133 / 111 · 97 / 84;
  `rdc_count` 15 · 15 (34 suppressed with the SDC); `unmatched_name_count`
  3 · 3 with the SDC; clock-domains row 19 496 · 18 649 graph tokens
  without the SDC, 30 563 · 29 501 with it (grep 22 160). `ext_irq`,
  `timer_irq` and `soft_rst_q` are listed in all four runs; `sw_rst_n` and
  `dft_scan_mode` are listed without the SDC and suppressed with it, as on
  main.

  To exercise the note, a second scratch copy appends `set_false_path
  -from [get_ports apb_paddr_o] -to [get_clocks core_clk]` (an output port
  of the APB bridge) and `set_false_path -from [get_ports soc_out] -to
  [get_clocks core_clk]` (no such port). Main waives nothing and adds a
  `sdc_port` entry (`apb_paddr_o` matches only a sub-module port) and a
  `set_false_path` entry (`soc_out`). The branch gives the same suspects
  (463 / 288, 728 suppressed, `rdc_count` 15) and adds one
  `sdc_port_direction` entry for `apb_paddr_o`, last:
  `unmatched_name_count` 6 against 5. Clock-domains row 30 685 graph
  tokens against 30 647.

  **Cell paths and elements in false paths (#343).** Same build and
  benchmark, "main" c4ef32d. The sky130 SDC names no cell by a path, so
  all four `clock_domains` payloads (no SDC and sky130 SDC; no defines
  and `-D SYNTHESIS`) are byte-identical to main's (`cmp`): 1 191 / 312 ·
  771 / 212 suspects / unsynchronized without the SDC, 463 / 288 · 295 /
  196 with it; groups 253 / 115 · 193 / 89 and 133 / 111 · 97 / 84;
  `rdc_count` 15 · 15; `unmatched_name_count` 3 · 3 with the SDC;
  clock-domains row 19 496 · 18 649 graph tokens without the SDC, 30 563
  · 29 501 with it (grep 22 160). `ext_irq`, `timer_irq` and
  `soft_rst_q` are listed in all four runs; `sw_rst_n` and
  `dft_scan_mode` are listed without the SDC and suppressed with it, as
  on main.

  To exercise the reading, a scratch copy appends five lines to the
  sky130 SDC: `-to [get_cells u_soc/u_ext_irq_sync]`, `-to [get_cells
  -hierarchical u_uart/u_uart_rx_sync]`, `-to [get_cells
  {u_gpio/g_in_sync[*].u_gpio_in_sync}]` (a generate loop),
  `-to [get_cells {u_i2c/g_nope[0].u_scl_sync}]` (no such block) and
  `-to [get_cells {u_gpio/g_in_sync[0].u_gpio_in_sync}]` (one
  iteration). On main all five match no net (`unmatched_name_count` 8 ·
  8) and nothing more is waived (463 / 288 · 295 / 196). On the branch,
  `u_i2c/g_nope[0].u_scl_sync` alone still matches no net
  (`unmatched_name_count` 4 · 4). The one-iteration line is not said:
  the `[*]` line already waives every crossing it could match. Suspects /
  unsynchronized are 447 / 273 · 290 / 191, groups 128 / 106 · 95 / 82,
  `cdc_suppressed_count` 744 · 481, `rdc_count` 15 · 15. Every group that
  leaves the list (from an uncapped payload) is captured in one of the
  named instances: `ext_irq` and its `stage0_d` into `u_ext_irq_sync`
  (each top elaborates `soc_top` as `u_soc`), `d_i` / `stage0_d` into
  `u_gpio_in_sync`, and `stage0_d` into `u_uart_rx_sync` (no defines
  only). No group is added. Clock-domains row 30 428 · 29 454 graph
  tokens (main 30 741 · 29 678, with the five extra entries).

  **`-through` an instance (#340).** Same build and benchmark, "main"
  1031b9d. The sky130 SDC names no cell in `-through`, so all four
  `clock_domains` payloads (no SDC and sky130 SDC; no defines and
  `-D SYNTHESIS`) are byte-identical to main's (`cmp`): 1 191 / 312 ·
  771 / 212 suspects / unsynchronized without the SDC, 463 / 288 · 295 /
  196 with it; groups 253 / 115 · 193 / 89 and 133 / 111 · 97 / 84;
  `rdc_count` 15 · 15; `unmatched_name_count` 3 · 3 with the SDC;
  clock-domains row 19 496 · 18 649 graph tokens without the SDC, 30 563
  · 29 501 with it (grep 22 160). `ext_irq`, `timer_irq` and
  `soft_rst_q` are listed in all four runs; `sw_rst_n` and
  `dft_scan_mode` are listed without the SDC and suppressed with it, as
  on main.

  To exercise the reading, a scratch copy appends four lines to the
  sky130 SDC: `-through [get_cells u_ext_irq_sync]` (a synchroniser:
  crossings captured under it), `-through [get_cells u_timer]` (crossings
  launched under it), `-from [get_clocks core_clk] -through [get_cells
  u_irq_ctrl] -to [get_clocks cpu_clk]` and `-through [get_cells
  u_boot_rom]`. On main all four are `sdc_undecided_false_path` entries
  (`unmatched_name_count` 7 · 7) and nothing more is waived (463 / 288 ·
  295 / 196). On the branch none is said (`unmatched_name_count` 3 · 3)
  and suspects / unsynchronized are 439 / 264 · 287 / 188, groups 127 /
  105 · 95 / 82, `cdc_suppressed_count` 752 · 484, `rdc_count` 15 · 15.
  Every crossing the lines add to the waived ones (24 · 8, from the
  uncapped report) is `ext_irq`, `timer_irq` or their `stage0_d`,
  captured in `u_ext_irq_sync` / `u_timer_irq_sync` and launched in
  `u_irq_ctrl.u_regbank` / `u_timer`, in each of the four tops that
  elaborate `soc_top`; none is lost. `u_boot_rom` passes only crossings
  the sky130 SDC already waives (alone, with just the two clocks, it
  waives the four `bus_rom_wlast` crossings into its flop and is
  undecided on others). Clock-domains row 30 489 · 29 445 graph tokens
  (main 30 703 · 29 640, with the four extra entries).

  **VHDL generate labels in cell paths (#352).** Same build and
  benchmark, "main" 9a30e2b. The SoC has no VHDL file, so the change
  cannot move it: node and edge counts are unchanged and all four
  `clock_domains` payloads (no SDC and sky130 SDC; no defines and
  `-D SYNTHESIS`) are byte-identical to main's (`cmp`): 1 191 / 312 ·
  771 / 212 suspects / unsynchronized without the SDC, 463 / 288 · 295 /
  196 with it; groups 253 / 115 · 193 / 89 and 133 / 111 · 97 / 84;
  `rdc_count` 15 · 15; `unmatched_name_count` 3 · 3 with the SDC;
  clock-domains row 19 496 · 18 649 graph tokens without the SDC, 30 563
  · 29 501 with it (grep 22 160). `ext_irq`, `timer_irq` and
  `soft_rst_q` are listed in all four runs; `sw_rst_n` and
  `dft_scan_mode` are listed without the SDC and suppressed with it, as
  on main. The reading is exercised by the `vhdl_generate_cells`
  fixture instead.

  **Register names under an indexed path (#350).** Same build and
  benchmark, "main" 9a30e2b. The sky130 SDC names no register under an
  indexed or generate-scoped path, so all four `clock_domains` payloads
  (no SDC and sky130 SDC; no defines and `-D SYNTHESIS`) are
  byte-identical to main's (`cmp`): 1 191 / 312 · 771 / 212 suspects /
  unsynchronized without the SDC, 463 / 288 · 295 / 196 with it; groups
  253 / 115 · 193 / 89 and 133 / 111 · 97 / 84; `rdc_count` 15 · 15;
  `unmatched_name_count` 3 · 3 with the SDC; clock-domains row 19 496 ·
  18 649 graph tokens without the SDC, 30 563 · 29 501 with it (grep
  22 160). `ext_irq`, `timer_irq` and `soft_rst_q` are listed in all four
  runs; `sw_rst_n` and `dft_scan_mode` are listed without the SDC and
  suppressed with it, as on main.

  To exercise the reading, a scratch copy appends three lines to the
  sky130 SDC: `-to [get_cells
  {u_gpio/g_in_sync[*].u_gpio_in_sync/sync_q_reg[*]}]` (every iteration
  of a generate loop), the same with `g_in_sync[0]` and `sync_q_reg[0]`
  (one iteration) and `-to [get_cells
  {u_i2c/g_nope[0].u_scl_sync/sync_q_reg[0]}]` (no such block). On main
  all three match no net (`unmatched_name_count` 6 · 6) and nothing more
  is waived (463 / 288 · 295 / 196). On the branch only the `g_nope` line
  still matches no net (`unmatched_name_count` 4 · 4); the one-iteration
  line is not said, since the `[*]` line already waives every crossing it
  could match. Suspects / unsynchronized are 461 / 286 · 294 / 195,
  groups 132 / 110 · 96 / 83, `cdc_suppressed_count` 730 · 477,
  `rdc_count` 15 · 15. From the uncapped report, the only crossings that
  leave the list are captured in `u_gpio.u_gpio_in_sync`: `d_i` (both
  runs) and, without defines, `stage0_d`, whose other instances
  (`u_m_alive_dly_sync` of the three APB CDC bridges) stay listed. No
  crossing is added. Clock-domains row 30 523 · 29 526 graph tokens (main
  30 683 · 29 621, with the two extra entries).

  **A lone `-from` top-level output port waives nothing (#347).** Same
  build and benchmark, "main" 9a30e2b. Every lone `-from [get_ports ...]`
  of the sky130 SDC names an input port, so all four `clock_domains`
  payloads (no SDC and sky130 SDC; no defines and `-D SYNTHESIS`) are
  byte-identical to main's (`cmp`): 1 191 / 312 · 771 / 212 suspects /
  unsynchronized without the SDC, 463 / 288 · 295 / 196 with it; groups
  253 / 115 · 193 / 89 and 133 / 111 · 97 / 84; `rdc_count` 15 · 15
  (34 suppressed with the SDC); `unmatched_name_count` 3 · 3 with the
  SDC; clock-domains row 19 496 · 18 649 graph tokens without the SDC,
  30 563 · 29 501 with it (grep 22 160). `ext_irq`, `timer_irq` and
  `soft_rst_q` are listed in all four runs; `sw_rst_n` and
  `dft_scan_mode` are listed without the SDC and suppressed with it, as
  on main.

  To exercise the reading, a scratch copy of the plain corpus gets an SDC
  of two lines: `set_false_path -from [get_ports apb_paddr_o]` (only a
  sub-module port, of `nexys_video_dbg`) and `set_false_path -from
  [get_ports {spi_sclk_o pwm_o}]` (output ports of the cocotb top
  `tb_soc_top`, bound by name to `soc_top`'s). Main waives the crossings
  on all three nets (1 188 / 309 · 768 / 209, 3 suppressed) and says only
  the `sdc_port` entry for `apb_paddr_o`. The branch still waives
  `apb_paddr_o` (the #271 net reading), and lists the other two again:
  `pwm_o` and `spi_sclk_o` launched on `u_soc.core_clk` and captured on
  `clk_sys_i` in `nexys_video_top`, both `logic_before_sync`, real
  crossings a timing tool would not waive either (1 190 / 311 · 770 /
  211, groups 252 / 114 · 192 / 88, 1 suppressed, `rdc_count` 15 · 15).
  It adds a `sdc_port_direction` entry for each (`unmatched_name_count`
  3 · 3 against 1 · 1). Clock-domains row 19 785 · 18 940 graph tokens
  (main 20 173 · 19 308).

  **Flattened netlist names (#351).** Same build and benchmark, "main"
  231ae7d. The sky130 SDC names no instance by a flattened name, so all
  four `clock_domains` payloads (no SDC and sky130 SDC; no defines and
  `-D SYNTHESIS`) are byte-identical to main's (`cmp`): 1 191 / 312 ·
  771 / 212 suspects / unsynchronized without the SDC, 463 / 288 · 295 /
  196 with it; groups 253 / 115 · 193 / 89 and 133 / 111 · 97 / 84;
  `rdc_count` 15 · 15; `unmatched_name_count` 3 · 3 with the SDC;
  clock-domains row 19 496 · 18 649 graph tokens without the SDC, 30 563
  · 29 501 with it (grep 22 160). `ext_irq`, `timer_irq` and
  `soft_rst_q` are listed in all four runs; `sw_rst_n` and
  `dft_scan_mode` are listed without the SDC and suppressed with it, as
  on main.

  To exercise the reading, a scratch copy appends the #350 lines in
  their flattened forms to the sky130 SDC: `-to [get_cells
  u_gpio/g_in_sync_0__u_gpio_in_sync]` (one iteration, under a path),
  `{u_gpio_g_in_sync_0__u_gpio_in_sync/sync_q_reg[0]}` (one iteration,
  all folded), `{u_gpio_g_in_sync_u_gpio_in_sync/sync_q_reg[*]}` (every
  iteration) and `u_i2c/g_nope_0__u_scl_sync` (no such block). On main
  all four match no net (`unmatched_name_count` 7 · 7) and nothing more
  is waived (463 / 288 · 295 / 196). On the branch only the `g_nope`
  line still matches no net; without defines the one-iteration instance
  is a `sdc_undecided_false_path` entry (`unmatched_name_count` 5 · 4).
  Suspects / unsynchronized are 461 / 286 · 294 / 195, groups 132 / 110
  · 96 / 83, `cdc_suppressed_count` 730 · 477, `rdc_count` 15 · 15: the
  figures #350's path forms give. The crossings that leave the list are
  the same: `d_i` captured in `u_gpio.u_gpio_in_sync` (both runs) and,
  without defines, that instance's copy of `stage0_d`. No crossing is
  added. Clock-domains row 30 559 · 29 522 graph tokens (main 30 716 ·
  29 654, with the extra entries).
  **One element of an instance array or generate loop (#349).** Same
  build and benchmark, "main" 039ff3a. The sky130 SDC names no single
  element, so all four `clock_domains` payloads (no SDC and sky130 SDC;
  no defines and `-D SYNTHESIS`) are byte-identical to main's (`cmp`):
  1 191 / 312 · 771 / 212 suspects / unsynchronized without the SDC,
  463 / 288 · 295 / 196 with it; groups 253 / 115 · 193 / 89 and
  133 / 111 · 97 / 84; `cdc_suppressed_count` 728 · 476 with the SDC;
  `rdc_count` 15 · 15; `unmatched_name_count` 3 · 3 with the SDC;
  clock-domains row 19 496 · 18 649 graph tokens without the SDC,
  30 563 · 29 501 with it (grep 22 160). `ext_irq`, `timer_irq` and
  `soft_rst_q` are listed in all four runs; `sw_rst_n` and
  `dft_scan_mode` are listed without the SDC and suppressed with it, as
  on main.

  To exercise the reading, a scratch copy appends three single-element
  lines to the sky130 SDC: `-to
  {u_gpio/g_in_sync[0].u_gpio_in_sync/sync_q_reg[0]}` (a register of
  one iteration), `{u_gpio/g_in_sync[1].u_gpio_in_sync}` and
  `{g_in_sync[2].u_gpio_in_sync}` (one iteration each). On main all
  three are `sdc_undecided_false_path` entries (`unmatched_name_count`
  6 · 6) and nothing more is waived (463 / 288 · 295 / 196, 728 · 476
  suppressed). On the branch none is undecided (`unmatched_name_count`
  3 · 3) and `cdc_suppressed_count` is 736 · 479. The crossings that
  leave the list are each named iteration's own: `d_i` into
  `cdc_sync`'s capture flop for iterations 0, 1 and 2, their copies of
  `stage0_d` (without defines), and `d_i` into the edge-detect flop
  (`logic_in_chain`) for iterations 1 and 2. Iteration 0's edge-detect
  flop stays listed, since the line names `sync_q`, not `d_prev_q`; it
  now has its own entry beside `g_in_sync[others].u_gpio_in_sync`,
  which is the one extra suspect without defines (464 / 289; 295 / 196
  with `-D SYNTHESIS`). Groups are unchanged (133 / 111 · 97 / 84),
  `rdc_count` 15 · 15, and no crossing is added. Clock-domains row
  30 593 · 29 520 graph tokens (main 30 684 · 29 622, with the three
  undecided entries).

  Build time of the SDC corpus, three runs each, no defines: main 9.75,
  7.79, 9.13 s, branch 9.33, 8.34, 8.62 s; with the three lines, main
  10.53, 8.26, 8.43 s, branch 9.23, 10.35, 8.15 s. The spread between
  runs is wider than any difference between the two.

  **A `-through` output port waives nothing (#348).** Same build and
  benchmark, "main" 0e1ed76. The sky130 SDC names no `-through` port, so
  all four `clock_domains` payloads (no SDC and sky130 SDC; no defines and
  `-D SYNTHESIS`) are byte-identical to main's (`cmp`): 1 191 / 312 ·
  771 / 212 suspects / unsynchronized without the SDC, 463 / 288 · 295 /
  196 with it; groups 253 / 115 · 193 / 89 and 133 / 111 · 97 / 84;
  `rdc_count` 15 · 15 (34 suppressed with the SDC); `unmatched_name_count`
  3 · 3 with the SDC; clock-domains row 19 496 · 18 649 graph tokens
  without the SDC, 30 563 · 29 501 with it (grep 22 160). `ext_irq`,
  `timer_irq` and `soft_rst_q` are listed in all four runs; `sw_rst_n` and
  `dft_scan_mode` are listed without the SDC and suppressed with it, as on
  main.

  To exercise the reading, the #347 scratch copy's two lines are read with
  `-through` in place of `-from` (no defines): `set_false_path -through
  [get_ports apb_paddr_o]` and `set_false_path -through [get_ports
  {spi_sclk_o pwm_o}]`. Main waives the crossings on all three nets
  (1 188 / 309, groups 250 / 112, 3 suppressed) and says only the
  `sdc_port` entry for `apb_paddr_o`. The branch still waives
  `apb_paddr_o` (a sub-module port: the #271 net reading) and lists `pwm_o`
  and `spi_sclk_o` again, launched on `u_soc.core_clk` and captured on
  `clk_sys_i` in `nexys_video_top`, both `logic_before_sync`: real
  crossings, which a timing tool times through the nets, not the output
  ports (1 190 / 311, groups 252 / 114, 1 suppressed, `rdc_count` 15). It
  adds a `sdc_port_direction` entry with `role: "through"` for each
  (`unmatched_name_count` 3 against 1). Clock-domains row 19 786 graph
  tokens (main 20 173).

  **A Quartus-form `get_nets` on one array element (#387).** Same build
  and benchmark, "main" e2c8f05 (v2.6.0). The sky130 SDC names no single
  element by a net, so all four `clock_domains` payloads (no SDC and
  sky130 SDC; no defines and `-D SYNTHESIS`) are byte-identical to main's
  (`cmp`): 1 191 / 312 · 771 / 212 suspects / unsynchronized without the
  SDC, 463 / 288 · 295 / 196 with it; groups 253 / 115 · 193 / 89 and
  133 / 111 · 97 / 84; `cdc_suppressed_count` 728 · 476 with the SDC;
  `rdc_count` 15 · 15 (34 suppressed with the SDC); `unmatched_name_count`
  3 · 3 with the SDC; clock-domains row 19 496 · 18 649 graph tokens
  without the SDC, 30 563 · 29 501 with it (grep 22 160). `ext_irq`,
  `timer_irq` and `soft_rst_q` are listed in all four runs; `sw_rst_n` and
  `dft_scan_mode` are listed without the SDC and suppressed with it, as on
  main.

  To exercise the reading, a scratch copy appends two Quartus-form lines
  to the sky130 SDC (no defines): `-to [get_nets
  {u_gpio:g_in_sync:1:u_gpio_in_sync:stage0_d}]` and `-through [get_nets
  {u_gpio:g_in_sync:2:u_gpio_in_sync:d_i}]`, one iteration each of the
  32-pin `g_in_sync` loop. Main waives the gpio synchronizer's crossings
  in every iteration (460 / 285, groups 131 / 109, 731 suppressed): the
  other 30 pins' asynchronous inputs are hidden though the SDC names
  none of them. The branch
  splits the loop per iteration and waives only `stage0_d` of iterations
  1 and 2 and `d_i` into iteration 2 (732 suppressed, as entries per
  iteration); the other iterations' crossings stay listed, one entry per
  iteration copy (552 / 377, groups 133 / 111 as without the lines). Those
  are the real per-pin crossings of `gpio_in_i`, and the count is the one
  main gives for the `get_cells` form of the same element (`-to
  [get_cells {u_gpio/g_in_sync[1].u_gpio_in_sync}]`: 553 / 378, groups
  133 / 111). `unmatched_name_count` 3 on both; no `sdc_undecided_false_path`
  entry. Clock-domains row 30 591 graph tokens (main 30 448).

  **A Vivado-form `get_nets` through an array element or generate scope
  (#388).** Same build and benchmark, "main" 77b6f06 (#387 merged), run
  again here. The sky130 SDC names no net through an element or a
  generate scope, so all four `clock_domains` payloads (no SDC and sky130
  SDC; no defines and `-D SYNTHESIS`) are byte-identical to main's
  (`cmp`): 1 191 / 312 · 771 / 212 suspects / unsynchronized without the
  SDC, 463 / 288 · 295 / 196 with it; groups 253 / 115 · 193 / 89 and
  133 / 111 · 97 / 84; `cdc_suppressed_count` 728 · 476 with the SDC;
  `rdc_count` 15 · 15 (34 suppressed with the SDC); `unmatched_name_count`
  3 · 3 with the SDC; clock-domains row 19 496 · 18 649 graph tokens
  without the SDC, 30 563 · 29 501 with it (grep 22 160). `ext_irq`,
  `timer_irq` and `soft_rst_q` are listed in all four runs; `sw_rst_n` and
  `dft_scan_mode` are listed without the SDC and suppressed with it, as on
  main.

  To exercise the reading, scratch copies append the #387 lines in the
  Vivado form to the sky130 SDC (no defines): `-to [get_nets
  {u_gpio/g_in_sync[1].u_gpio_in_sync/stage0_d}]` and `-through [get_nets
  {u_gpio/g_in_sync[2].u_gpio_in_sync/d_i}]`. Main matches no net for
  either (463 / 288, 728 suppressed, `unmatched_name_count` 5). The branch
  gives byte for byte the payload of the Quartus lines
  (`{u_gpio:g_in_sync:1:u_gpio_in_sync:stage0_d}`, ...), which is also
  main's for them: 552 / 377, groups 133 / 111, 732 suppressed,
  `unmatched_name_count` 3, clock-domains row 30 591 graph tokens. The
  flattened names (`u_gpio/g_in_sync_1__u_gpio_in_sync/stage0_d`, ...)
  give the same. A second copy appends `-to [get_nets
  {u_gpio/g_in_sync[*].u_gpio_in_sync/stage0_d}]` and `set_case_analysis
  0 [get_nets {u_gpio/g_in_sync[3].u_gpio_in_sync/d_i}]`. Main matches
  no net for either (`unmatched_name_count` 5, 11 static nets). The
  branch gives byte for byte the Quartus lines' payload, main's too: every
  iteration's `stage0_d` waived (524 / 349, 759 suppressed), iteration 3's
  `d_i` tied (15 static nets, 1 crossing static-suppressed),
  `unmatched_name_count` 3, row 30 700 graph tokens. A first cut that
  bound the `[*]` net but kept main's reading of it matched no net here
  (555 / 380): the `cdc_sync` copies under the loop are split by the other
  SDC objects, and the `[*]` path read as one object naming two copies;
  the fix reads a `[*]` step as naming every element, as `:*:` does.

  **Flattened-ambiguity warnings for `get_nets` / `get_pins` objects
  (#392).** Same build and benchmark, "main" fa9c0be (#388 merged), run
  again here. The sky130 SDC names no object by an ambiguous flattened
  name, so all four `clock_domains` payloads (no SDC and sky130 SDC; no
  defines and `-D SYNTHESIS`) are byte-identical to main's (`cmp`): 1 191
  / 312 · 771 / 212 suspects / unsynchronized without the SDC, 463 / 288
  · 295 / 196 with it; groups 253 / 115 · 193 / 89 and 133 / 111 · 97 /
  84; `cdc_suppressed_count` 728 · 476 with the SDC; `rdc_count` 15 · 15
  (34 suppressed with the SDC); `unmatched_name_count` 3 · 3 with the
  SDC; clock-domains row 19 496 · 18 649 graph tokens without the SDC,
  30 563 · 29 501 with it (grep 22 160). `ext_irq`, `timer_irq` and
  `soft_rst_q` are listed in all four runs; `sw_rst_n` and
  `dft_scan_mode` are listed without the SDC and suppressed with it, as
  on main. A scratch copy appending unambiguous flattened `get_nets`
  objects (`-to [get_nets u_gpio/g_in_sync_1__u_gpio_in_sync/stage0_d]`,
  `set_case_analysis 0 [get_nets u_gpio_g_in_sync_3__u_gpio_in_sync/d_i]`,
  no defines) also gives main's payload byte for byte (554 / 379, groups
  133 / 111, 729 suppressed, `unmatched_name_count` 3, row 30 663 graph
  tokens): the change touches only the warning and hint of an ambiguous
  name.

  **Flattened objects count only the readings that hold them (#397).**
  Same build and benchmark, "main" a83a4b3 (#392 merged), run again
  here. The sky130 SDC names no object under a flattened prefix with
  several readings, so all four `clock_domains` payloads (no SDC and
  sky130 SDC; no defines and `-D SYNTHESIS`) are byte-identical to
  main's (`cmp`), and so are the node and edge counts: 1 191 / 312 · 771
  / 212 suspects / unsynchronized without the SDC, 463 / 288 · 295 / 196
  with it; groups 253 / 115 · 193 / 89 and 133 / 111 · 97 / 84;
  `cdc_suppressed_count` 728 · 476 with the SDC; `rdc_count` 15 · 15 (34
  suppressed with the SDC); `unmatched_name_count` 3 · 3 with the SDC;
  clock-domains row 19 496 · 18 649 graph tokens without the SDC, 30 563
  · 29 501 with it (grep 22 160). `ext_irq`, `timer_irq` and
  `soft_rst_q` are listed in all four runs; `sw_rst_n` and
  `dft_scan_mode` are listed without the SDC and suppressed with it, as
  on main.

  **The `query cdc` hint says "flattened paths" for net / pin / register
  objects (#396).** Same build and benchmark, "main" c9a40e0 (#397
  merged), run again here. The sky130 SDC names no object by an
  ambiguous flattened name, so no `unmatched_names` entry carries
  `flattened` and all four `clock_domains` payloads (no SDC and sky130
  SDC; no defines and `-D SYNTHESIS`) are byte-identical to main's
  (`cmp`), as are the node and edge counts: 1 191 / 312 · 771 / 212
  suspects / unsynchronized without the SDC, 463 / 288 · 295 / 196 with
  it; groups 253 / 115 · 193 / 89 and 133 / 111 · 97 / 84;
  `cdc_suppressed_count` 728 · 476 with the SDC; `rdc_count` 15 · 15 (34
  suppressed with the SDC); `unmatched_name_count` 3 · 3 with the SDC;
  clock-domains row 19 496 · 18 649 graph tokens without the SDC, 30 563
  · 29 501 with it (grep 22 160). `ext_irq`, `timer_irq` and
  `soft_rst_q` are listed in all four runs; `sw_rst_n` and
  `dft_scan_mode` are listed without the SDC and suppressed with it, as
  on main.

  **A generate-scope instance next to a same-named array (#394).** Same
  build and benchmark, "main" b2884cc (#396 merged), run again here. The
  sky130 SDC names no object through an instance chain (its `get_nets` /
  `get_pins` / `get_cells` are `-hierarchical -filter` and
  `-of_objects` queries), so no object adds an id chain to the
  expansion, and all four `clock_domains` payloads (no SDC and sky130
  SDC; no defines and `-D SYNTHESIS`) are byte-identical to main's
  (`cmp`), as are the node and edge counts: 1 191 / 312 · 771 / 212
  suspects / unsynchronized without the SDC, 463 / 288 · 295 / 196 with
  it; groups 253 / 115 · 193 / 89 and 133 / 111 · 97 / 84;
  `cdc_suppressed_count` 728 · 476 with the SDC; `rdc_count` 15 · 15 (34
  suppressed with the SDC); `unmatched_name_count` 3 · 3 with the SDC;
  clock-domains row 19 496 · 18 649 graph tokens without the SDC, 30 563
  · 29 501 with it (grep 22 160). `ext_irq`, `timer_irq` and
  `soft_rst_q` are listed in all four runs; `sw_rst_n` and
  `dft_scan_mode` are listed without the SDC and suppressed with it, as
  on main.

  **A plain path does not reach into a generate scope (#401).** Same
  build and benchmark, "main" 183c5d9 (#394 merged), run again here. The
  SoC has 48 instances in generate blocks or loops (32 with `-D
  SYNTHESIS`), but the sky130 SDC names none of them by a plain path or a
  bare `get_cells` name (its `get_nets` / `get_pins` / `get_cells` are
  `-hierarchical -filter` and `-of_objects` queries), so every edge of
  the four graphs (530 CONSTRAINS edges with the SDC, 105 without) and
  all four `clock_domains` payloads (no SDC and sky130 SDC; no defines
  and `-D SYNTHESIS`) are byte-identical to main's (`cmp`), as are the
  node and edge counts: 1 191 / 312 · 771 / 212 suspects /
  unsynchronized without the SDC, 463 / 288 · 295 / 196 with it; groups
  253 / 115 · 193 / 89 and 133 / 111 · 97 / 84; `cdc_suppressed_count`
  728 · 476 with the SDC; `rdc_count` 15 · 15 (34 suppressed with the
  SDC); `unmatched_name_count` 3 · 3 with the SDC; clock-domains row
  19 496 · 18 649 graph tokens without the SDC, 30 563 · 29 501 with it
  (grep 22 160). `ext_irq`, `timer_irq` and `soft_rst_q` are listed in
  all four runs; `sw_rst_n` and `dft_scan_mode` are listed without the
  SDC and suppressed with it, as on main.

  **Quartus's `entity:instance` name at any depth (#478).** Same build and
  benchmark with the sky130 SDC, against the run of its base (b1c83f6, with
  #412, #413, #415, #416, #417, #418, #424, #436 and #437). That SDC writes no
  `:` path, so nothing changes: every table of both databases (no defines
  and `-D SYNTHESIS`) but the build's own times (`meta`) is identical to the
  base's: 463 / 288 · 295 / 196 suspects / unsynchronized in 133 · 97 groups;
  `cdc_suppressed_count` 728 · 476; `rdc_count` 15 · 15; clock-domains row
  30 710 · 29 607 graph tokens (grep 22 160). With one line added to the
  SDC, `set_false_path -to [get_cells {u_soc:u_ext_irq_sync:sync_q_reg}]` (no
  defines), a register no such instance shares its name with, both give the
  same payload (455 / 280, 736 suppressed).

  **Quartus's `entity:instance` in every step (#513).** Same build with the
  sky130 SDC, against the run of its base (with #475). That SDC has no `:`
  path, so nothing changes: every table of both databases (no defines and
  `-D SYNTHESIS`) but `meta` is identical to the base's, with the counts of
  the #479 entry below.

  **A Design Compiler bit beside an instance array (#475).** Same build with
  the sky130 SDC, against the run of its base (with #477). That SDC names no
  such register, so nothing changes: every table of both databases (no
  defines and `-D SYNTHESIS`) but `meta` is identical to the base's, with the
  counts of the #479 entry below.

  **Ambiguous paths with a glob leaf name nothing (#477).** Same build with
  the sky130 SDC, against the run of its base (with #479). That SDC has no
  Quartus or flattened path, so nothing changes: every table of both
  databases (no defines and `-D SYNTHESIS`) but `meta` is identical to the
  base's, with the counts of the next entry.

  **Flattened names by the case rule of their design (#479).** Same build
  with the sky130 SDC, against the run of its base (d337c8b, with #474).
  That SDC names no instance by a flattened name, so nothing changes: every
  table of both databases (no defines and `-D SYNTHESIS`) but `meta` is
  identical to the base's: 463 / 288 · 295 / 196 suspects / unsynchronized in
  133 · 97 groups; `cdc_suppressed_count` 736 · 476; `rdc_count` 15 · 15.

  **An index in a path step is no glob class (#474).** Same build and
  benchmark with the sky130 SDC, against the run of its base (6727a52, with
  #429 and #478). That SDC names no object by an index and no instance of the
  SoC has a name that holds one, so nothing changes: every table of both
  databases (no defines and `-D SYNTHESIS`) but the build's own times
  (`meta`) is identical to the base's: 463 / 288 · 295 / 196 suspects /
  unsynchronized in 133 · 97 groups; `cdc_suppressed_count` 728 · 476;
  `rdc_count` 15 · 15; clock-domains row 30 710 · 29 607 graph tokens (grep
  22 160).

  **A hierarchical pin with logic behind it (#429).** Same build and
  benchmark, against the run of its base (b79e3bb, with #412, #413, #415,
  #416, #417, #418, #424, #436 and #437). The sky130 SDC names no pin of a
  hierarchical module, so nothing changes: every table of the four databases
  but the build's own times (`meta`) is identical to the base's (no SDC and
  sky130 SDC; no defines and `-D SYNTHESIS`): 1 191 / 312 · 771 / 212
  suspects / unsynchronized in 253 · 193 groups without the SDC, 463 / 288 ·
  295 / 196 in 133 · 97 groups with it; `cdc_suppressed_count` 728 · 476
  with the SDC; `rdc_count` 15 in all four; clock-domains row 19 607 ·
  18 741 graph tokens without the SDC, 30 710 · 29 607 with it (grep
  22 160). `ext_irq`, `timer_irq` and `soft_rst_q` are listed in all four
  runs; `sw_rst_n` and `dft_scan_mode` are listed without the SDC and
  suppressed with it, as on the base. With one line added to the SDC,
  `set_false_path -to [get_pins */status_i]` (no defines), the base waives
  nothing more and says nothing; now it waives the 21 crossings of the MBIST
  status synchronizers behind that port, the same ones `-through` waives
  (442 / 267, 749 suppressed). A glob over many such pins costs build time:
  `*/scan_mode_i` adds about 3 s to the 4 s clock summary.

  **A net folded into its instance path's name (#417).** Same build and
  benchmark, against the run of its base (32e36ca, with #412, #413, #415,
  #416, #418, #424, #436 and #437). The sky130 SDC writes no such name, so
  nothing changes: every table of the four databases but the build's own
  times (`meta`) is identical to the base's (no SDC and sky130 SDC; no
  defines and `-D SYNTHESIS`): 1 191 / 312 · 771 / 212 suspects /
  unsynchronized in 253 · 193 groups without the SDC, 463 / 288 · 295 / 196
  in 133 · 97 groups with it; `cdc_suppressed_count` 728 · 476 with the SDC;
  `rdc_count` 15 in all four; clock-domains row 19 607 · 18 741 graph tokens
  without the SDC, 30 710 · 29 607 with it (grep 22 160). `ext_irq`,
  `timer_irq` and `soft_rst_q` are listed in all four runs; `sw_rst_n` and
  `dft_scan_mode` are listed without the SDC and suppressed with it, as on
  the base. With one line added to the SDC, `set_false_path -through
  [get_nets u_ext_irq_sync_d_i]` (no defines), the base warns that it matches
  no net; now it waives the 12 crossings `u_ext_irq_sync/d_i` waives
  (451 / 276, 740 suppressed).

  **Register pins in any case (#437).** Same build and benchmark, against
  the run of its base (de802b5, with #412, #413, #415, #416, #418, #424 and
  #436). The sky130 SDC writes no register pin in lower case, so nothing
  changes: every table of the four databases but the build's own times
  (`meta`) is identical to the base's (no SDC and sky130 SDC; no defines and
  `-D SYNTHESIS`): 1 191 / 312 · 771 / 212 suspects / unsynchronized in
  253 · 193 groups without the SDC, 463 / 288 · 295 / 196 in 133 · 97 groups
  with it; `cdc_suppressed_count` 728 · 476 with the SDC; `rdc_count` 15 in
  all four; clock-domains row 19 607 · 18 741 graph tokens without the SDC,
  30 710 · 29 607 with it (grep 22 160). `ext_irq`, `timer_irq` and
  `soft_rst_q` are listed in all four runs; `sw_rst_n` and `dft_scan_mode`
  are listed without the SDC and suppressed with it, as on the base. With one
  line added to the SDC, `set_false_path -to [get_pins
  {u_ext_irq_sync/sync_q_reg[0]/d}]` (no defines), the base warns that it
  matches no net; now it waives the 8 crossings its `/D` form waives
  (455 / 280, 736 suppressed).

  **A Quartus `:` register path of one instance step (#412).** Same build and
  benchmark, against the run of its base (0214e86, with #413, #415, #416,
  #418, #424 and #436). The sky130 SDC writes no `:` path, so nothing
  changes: every table of the four databases but the build's own times
  (`meta`) is identical to the base's (no SDC and sky130 SDC; no defines and
  `-D SYNTHESIS`): 1 191 / 312 · 771 / 212 suspects / unsynchronized in
  253 · 193 groups without the SDC, 463 / 288 · 295 / 196 in 133 · 97 groups
  with it; `cdc_suppressed_count` 728 · 476 with the SDC; `rdc_count` 15 in
  all four; clock-domains row 19 607 · 18 741 graph tokens without the SDC,
  30 710 · 29 607 with it (grep 22 160). `ext_irq`, `timer_irq` and
  `soft_rst_q` are listed in all four runs; `sw_rst_n` and `dft_scan_mode`
  are listed without the SDC and suppressed with it, as on the base. With one
  line added to the SDC, `set_false_path -to [get_cells
  {u_ext_irq_sync:sync_q_reg}]` (no defines), the base warns that it matches
  no net; now it waives the 8 crossings `u_ext_irq_sync/sync_q_reg` waives
  (455 / 280, 736 suppressed).

  **An instance in a generate block does not hide a register name (#415).**
  Same build and benchmark, against the run of its base (58b84e5, with #413,
  #416, #418, #424 and #436). The SoC has 18 instances with `_reg` in their
  name (`u_regbank`, `u_regfile`, `u_pll_regs`, `u_regs_rm`), none of them a
  register cell's name, and the sky130 SDC names no register by a plain
  path, so nothing changes: every table of the four databases but the
  build's own times (`meta`) is identical to the base's (no SDC and sky130
  SDC; no defines and `-D SYNTHESIS`): 1 191 / 312 · 771 / 212 suspects /
  unsynchronized in 253 · 193 groups without the SDC, 463 / 288 · 295 / 196
  in 133 · 97 groups with it; `cdc_suppressed_count` 728 · 476 with the SDC;
  `rdc_count` 15 in all four; clock-domains row 19 607 · 18 741 graph tokens
  without the SDC, 30 710 · 29 607 with it (grep 22 160). `ext_irq`,
  `timer_irq` and `soft_rst_q` are listed in all four runs; `sw_rst_n` and
  `dft_scan_mode` are listed without the SDC and suppressed with it, as on
  the base.

  **A glob that matches a real instance is still read as a flattened name
  (#418).** Same build and benchmark, against the run of its base (9a04ae3,
  with #413, #416, #424 and #436). The sky130 SDC writes no hierarchical
  object path, so nothing changes: every table of the four databases but the
  build's own times (`meta`) is identical to the base's (no SDC and sky130
  SDC; no defines and `-D SYNTHESIS`): 1 191 / 312 · 771 / 212 suspects /
  unsynchronized in 253 · 193 groups without the SDC, 463 / 288 · 295 / 196
  in 133 · 97 groups with it; `cdc_suppressed_count` 728 · 476 with the SDC;
  `rdc_count` 15 in all four; clock-domains row 19 607 · 18 741 graph tokens
  without the SDC, 30 710 · 29 607 with it (grep 22 160). `ext_irq`,
  `timer_irq` and `soft_rst_q` are listed in all four runs; `sw_rst_n` and
  `dft_scan_mode` are listed without the SDC and suppressed with it, as on
  the base.

  **An SDC path with a step that names no instance binds nothing (#424).**
  Same build and benchmark, against the run of its base (6ec80ef, with #413,
  #416, #432 and #436). The sky130 SDC writes no hierarchical object path
  (its `get_cells` / `get_nets` / `get_pins` are `-filter` and `-of_objects`
  queries), so nothing changes: every table of the four databases but the
  build's own times (`meta`) is identical to the base's (no SDC and sky130
  SDC; no defines and `-D SYNTHESIS`): 1 191 / 312 · 771 / 212 suspects /
  unsynchronized without the SDC, 463 / 288 · 295 / 196 with it; groups
  253 / 115 · 193 / 89 and 133 / 111 · 97 / 84; `cdc_suppressed_count` 728
  · 476 with the SDC; `rdc_count` 15 in all four; clock-domains row 19 607
  · 18 741 graph tokens without the SDC, 30 710 · 29 607 with it (grep
  22 160). With one line added to the SDC, `set_false_path -to [get_cells
  nosuch/u_x/state_q_reg]`, the base holds 12 edges to the design's
  `state_q` nets and this version none; every stored summary is the same.

  **VHDL extended identifiers are case-sensitive (#436).** Same build and
  benchmark, against the run of its base (58929fe, with #413, #416, #427
  and #446). The SoC has no VHDL file, so nothing changes: every node and
  edge of the four graphs (compared by hash) and all four `clock_domains`
  payloads (no SDC and sky130 SDC; no defines and `-D SYNTHESIS`) are
  identical to the base's: 1 191 / 312 · 771 / 212 suspects /
  unsynchronized without the SDC, 463 / 288 · 295 / 196 with it; groups
  253 / 115 · 193 / 89 and 133 / 111 · 97 / 84; `cdc_suppressed_count` 728
  · 476 with the SDC; `rdc_count` 15 in all four; clock-domains row 19 607
  · 18 741 graph tokens without the SDC, 30 710 · 29 607 with it (grep
  22 160). `ext_irq`, `timer_irq` and `soft_rst_q` are listed in all four
  runs; `sw_rst_n` and `dft_scan_mode` are listed without the SDC and
  suppressed with it, as on the base.

  **`create_generated_clock` `-source` objects read like a clock's own
  objects (#413).** Same build and benchmark, against main 40707e8's run.
  Neither the sky130 SDC nor the constraint files of the build hold a
  `create_generated_clock`, so nothing changes: every edge of the four
  graphs and all four `clock_domains` payloads (no SDC and sky130 SDC; no
  defines and `-D SYNTHESIS`) are byte-identical to main's (`cmp`): 1 191 /
  312 · 771 / 212 suspects / unsynchronized without the SDC, 463 / 288 ·
  295 / 196 with it; `cdc_suppressed_count` 728 · 476 with the SDC;
  clock-domains row 19 607 · 18 741 graph tokens without the SDC, 30 710 ·
  29 607 with it (grep 22 160). The only node difference is #416's
  `loop_nets` attr. `ext_irq`, `timer_irq` and `soft_rst_q` are listed in
  all four runs; `sw_rst_n` and `dft_scan_mode` are listed without the SDC
  and suppressed with it, as on main. The CPU's asap7 SDC, added alone to
  a fifth run without defines, does hold one: `create_generated_clock -name
  gclk_sram -source [get_ports clk_i] -divide_by 1 [get_pins -hierarchical
  {*u_icg/GCLK}]`. Its payload is byte-identical with and without #413 (495
  / 232 suspects / unsynchronized, 679 hidden by the group), and the graph
  gains 21 `master_source` edges, one per `clk_i` port.

  **Black-box pins follow the generate-scope and case rules (#416).** Same
  build and benchmark, against main 40707e8's run. The SoC binds 57 pins of
  unparsed cells to plain nets, none of those cells in a generate scope, and
  the sky130 SDC names pins by `-hierarchical -filter` and `-of_objects`
  queries only, so no object reads a black-box path another way. All four
  `clock_domains` payloads (no SDC and sky130 SDC; no defines and `-D
  SYNTHESIS`) are byte-identical to main's (`cmp`): 1 191 / 312 · 771 / 212
  suspects / unsynchronized without the SDC, 463 / 288 · 295 / 196 with it;
  `cdc_suppressed_count` 728 · 476 with the SDC; clock-domains row 19 607 ·
  18 741 graph tokens without the SDC, 30 710 · 29 607 with it (grep
  22 160), as on main. `ext_irq`, `timer_irq` and `soft_rst_q` are listed
  in all four runs; `sw_rst_n` and `dft_scan_mode` are listed without the
  SDC and suppressed with it, as on main.

  **An unindexed step into an instance array or generate loop names no
  element (#427).** Same build and benchmark, "main" 40707e8 (#448
  merged), run again here. The SoC has no instance array (no `INSTANCE`
  with an `array` attr) and 35 instances inside generate loops (21 with
  `-D SYNTHESIS`, of 48 / 32 in generate scopes), but the sky130 SDC's
  `get_nets` / `get_pins` / `get_cells` are `-hierarchical -filter` (globs
  such as `*${inst_token}*sync_q*`) and `-of_objects` queries, which the
  rule leaves alone, so no object names an array or loop with no index. Every edge of the four
  graphs (530 CONSTRAINS edges with the SDC, 105 without) and all four
  `clock_domains` payloads (no SDC and sky130 SDC; no defines and `-D
  SYNTHESIS`) are byte-identical to main's own run (`cmp`): 1 191 / 312 ·
  771 / 212 suspects / unsynchronized without the SDC, 463 / 288 · 295 /
  196 with it; groups 253 / 115 · 193 / 89 and 133 / 111 · 97 / 84;
  `cdc_suppressed_count` 728 · 476 with the SDC; `rdc_count` 15 · 15 (34
  suppressed with the SDC); `unmatched_name_count` 3 · 3 with the SDC,
  none with `indexed`; clock-domains row 19 607 · 18 741 graph tokens
  without the SDC, 30 710 · 29 607 with it (grep 22 160), as on main.
  `ext_irq`, `timer_irq` and `soft_rst_q` are listed in all four runs;
  `sw_rst_n` and `dft_scan_mode` are listed without the SDC and
  suppressed with it, as on main.

  **The create_clock promotion reads a bound clock object by its chain
  (#402).** Same build and benchmark, "main" a0c089d (#401 merged), run
  again here. None of the SoC's clock objects is bound through an
  instance chain (76 CONSTRAINS edges from clocks without the sky130 SDC,
  118 with it, none with a `via`; the sky130 `create_clock`s are on
  `get_ports clk_i` / `cpu_clk_i` / `tck_i`), so every object is read by
  name as before: the CLOCKED_BY edges are identical to main's (220 · 217,
  4 · 0 promoted to `sdc_create_clock` without the SDC, 5 · 0 with it),
  and all four `clock_domains` payloads (no SDC and sky130 SDC; no
  defines and `-D SYNTHESIS`) are byte-identical to main's (`cmp`):
  1 191 / 312 · 771 / 212 suspects / unsynchronized without the SDC,
  463 / 288 · 295 / 196 with it; groups 253 / 115 · 193 / 89 and
  133 / 111 · 97 / 84; `cdc_suppressed_count` 728 · 476 with the SDC;
  `rdc_count` 15 · 15 (34 suppressed with the SDC);
  `unmatched_name_count` 3 · 3 with the SDC; clock-domains row 19 496 ·
  18 649 graph tokens without the SDC, 30 563 · 29 501 with it (grep
  22 160). `ext_irq`, `timer_irq` and `soft_rst_q` are listed in all
  four runs; `sw_rst_n` and `dft_scan_mode` are listed without the SDC
  and suppressed with it, as on main.

  **`set_case_analysis` / `create_clock` read a register's output pin
  (#403).** Same build and benchmark, "main" 9105321 (#402 merged), run
  again here. The sky130 SDC's `set_case_analysis` objects are
  `get_ports` (the DFT ports) and its `create_clock` objects
  `get_ports clk_i` / `cpu_clk_i` / `tck_i`; none names a register pin, so
  no edge reads a register name for them (no CONSTRAINS edge has
  `query: "registers"`: 105 CONSTRAINS edges without the SDC, 530 with it,
  76 · 118 of them from clocks). Every edge of the four graphs and all four
  `clock_domains` payloads (no SDC and sky130 SDC; no defines and `-D
  SYNTHESIS`) are byte-identical to main's (`cmp`): 1 191 / 312 · 771 /
  212 suspects / unsynchronized without the SDC, 463 / 288 · 295 / 196
  with it; groups 253 / 115 · 193 / 89 and 133 / 111 · 97 / 84;
  `cdc_suppressed_count` 728 · 476 with the SDC; `rdc_count` 15 · 15 (34
  suppressed with the SDC); `unmatched_name_count` 3 · 3 with the SDC;
  clock-domains row 19 496 · 18 649 graph tokens without the SDC, 30 563
  · 29 501 with it (grep 22 160). `ext_irq`, `timer_irq` and
  `soft_rst_q` are listed in all four runs; `sw_rst_n` and
  `dft_scan_mode` are listed without the SDC and suppressed with it, as
  on main.

  **Instance paths name each copy's generate scope (#393).** Same build
  and benchmark, "main" 5ea412e (#403 merged), run again here. The SoC
  has 48 instances in generate blocks (32 with `-D SYNTHESIS`), all in
  named blocks (no unnamed `genblk<n>`); 43 (27) lie on a path of the
  per-instance analysis. With the labels (`instances`,
  `launcher_instances`, `instance_contexts` paths, `instances_truncated`)
  left out, all four `clock_domains` payloads are identical to main's:
  1 191 / 312 · 771 / 212 suspects / unsynchronized without the SDC,
  463 / 288 · 295 / 196 with it; groups 253 / 115 · 193 / 89 and
  133 / 111 · 97 / 84; `cdc_suppressed_count` 728 · 476 with the SDC;
  `rdc_count` 15 · 15 (34 suppressed with the SDC); `unmatched_name_count`
  3 · 3 with the SDC. Label lists that change: 25 · 19 of 83 without the
  SDC, 35 · 25 of 133 with it, e.g. `tb_mbist_tap.u_mem` (two entries
  that read the same) is now `tb_mbist_tap.g_cpu[*].u_mem` and
  `tb_mbist_tap.g_core[*].u_mem`, `soc_top.u_mbist.u_stsync_core.u_sync`
  is `soc_top.u_mbist.u_stsync_core.g_bit[*].u_sync`, and
  `….u_npu.u_wmem` is `….u_npu.g_on.u_wmem`. Of the 1 649 paths of the
  per-instance analysis (1 095 with `-D SYNTHESIS`), 320 shared 120 labels
  on main (6 in 3): the generate copies, the `` `ifdef `` alternatives of
  the cache and NPU SRAMs (`rv32i_dcache`'s four `u_data_sram` in
  `gen_data_sram`, now `gen_data_sram[*].u_data_sram`, `…@296`, `…@305`,
  `…@314`; `u_tag_sram`, `…@172`, …), and two definitions of the SRAM
  model `sky130_sram_4kbyte_1rw1r_32x1024_8` in two files (`u_core`,
  `u_core@sky130_sram_fi_tess.sv:24`; the one pair left with `-D
  SYNTHESIS`); now no two share one (14 steps take a line suffix, 1 a
  file and line). Clock-domains row: 19 664 · 18 741 graph tokens
  without the SDC (main 19 496 · 18 649: +168 · +92), 30 767 · 29 607 with
  it (main 30 563 · 29 501: +204 · +106); grep 22 160. `ext_irq`,
  `timer_irq` and `soft_rst_q` are listed in all four runs; `sw_rst_n` and
  `dft_scan_mode` are listed without the SDC and suppressed with it, as on
  main.

  **A `-from` / `-to` pin of a hierarchical instance is read as its net
  (#391).** Same build and benchmark, "main" 841a8dc (#393, #407 merged),
  run again here. The sky130 SDC names its false-path and clock objects
  with `get_ports` and reaches pins only through `-of_objects` / `-filter`
  queries, which are not read, so no CONSTRAINS edge has `query: "pins"`
  (530 CONSTRAINS edges with the SDC, 0 of them pins) and no object is a
  hierarchical pin. All four `clock_domains` payloads (no SDC and sky130
  SDC; no defines and `-D SYNTHESIS`) are byte-identical to main's
  (`cmp`): 1 191 / 312 · 771 / 212 suspects / unsynchronized without the
  SDC, 463 / 288 · 295 / 196 with it; groups 253 / 115 · 193 / 89 and
  133 / 111 · 97 / 84; `cdc_suppressed_count` 728 · 476 with the SDC;
  `rdc_count` 15 · 15 (34 suppressed with the SDC); `unmatched_name_count`
  3 · 3 with the SDC, no `sdc_pin_direction` entry. Clock-domains row
  19 664 · 18 741 graph tokens without the SDC, 30 767 · 29 607 with it
  (grep 22 160). `ext_irq`, `timer_irq` and `soft_rst_q` are listed in all
  four runs; `sw_rst_n` and `dft_scan_mode` are listed without the SDC and
  suppressed with it, as on main.

  **VHDL names in an SDC object match in any case (#423).** Same build and
  benchmark, "main" bbe90b6 (#421 merged), run again here. The SoC has no
  VHDL source, so every SDC step stays case-sensitive: all four
  `clock_domains` payloads (no SDC and sky130 SDC; no defines and `-D
  SYNTHESIS`) are byte-identical to main's (`cmp`): 1 191 / 312 · 771 / 212
  suspects / unsynchronized without the SDC, 463 / 288 · 295 / 196 with
  it; groups 253 / 115 · 193 / 89 and 133 / 111 · 97 / 84;
  `cdc_suppressed_count` 728 · 476 with the SDC; `rdc_count` 15 · 15 (34
  suppressed with the SDC); `unmatched_name_count` 3 · 3 with the SDC.
  Clock-domains row 19 664 · 18 741 graph tokens without the SDC, 30 767 ·
  29 607 with it (grep 22 160). `ext_irq`, `timer_irq` and `soft_rst_q`
  are listed in all four runs; `sw_rst_n` and `dft_scan_mode` are listed
  without the SDC and suppressed with it, as on main.

  **A conditional that shares a line with code is read (#422).** Same
  build and benchmark, "main" bbe90b6, run again here. The SoC writes
  every `` `ifdef `` / `` `else `` / `` `endif `` (its `SYNTHESIS`
  alternatives included) alone at the start of its line: none of its 204
  HDL files has a line that takes the new segment reading, so the
  preprocessor output is unchanged. All four `clock_domains` payloads (no
  SDC and sky130 SDC; no defines and `-D SYNTHESIS`) are byte-identical to
  main's (`cmp`), as are the node / edge counts (12 050 / 31 431 · 11 900 /
  30 311 without the SDC, 12 099 / 31 904 · 11 949 / 30 784 with it):
  1 191 / 312 · 771 / 212 suspects / unsynchronized without the SDC,
  463 / 288 · 295 / 196 with it; groups 253 / 115 · 193 / 89 and
  133 / 111 · 97 / 84; `rdc_count` 15 · 15. Clock-domains row 19 664 ·
  18 741 graph tokens without the SDC, 30 767 · 29 607 with it (grep
  22 160). `ext_irq`, `timer_irq` and `soft_rst_q` are listed in all four
  runs; `sw_rst_n` and `dft_scan_mode` are listed without the SDC and
  suppressed with it, as on main.

  **An unnamed generate block is matched by its §27.6 name only (#419).**
  Same build and benchmark, "main" 3dbb31a (#407, #422, #423 merged), run
  again here. The SoC has no unnamed generate block (no INSTANCE carries
  `implicit_blocks`), so no SDC step reaches one: all four
  `clock_domains` payloads (no SDC and sky130 SDC; no defines and `-D
  SYNTHESIS`) are byte-identical to main's (`cmp`), as are the node / edge
  counts (12 050 / 31 431 without the SDC, 12 099 / 31 904 · 11 949 /
  30 784 with it): 1 191 / 312 · 771 / 212 suspects / unsynchronized
  without the SDC, 463 / 288 · 295 / 196 with it; groups 253 / 115 ·
  193 / 89 and 133 / 111 · 97 / 84; `cdc_suppressed_count` 728 · 476 with
  the SDC; `rdc_count` 15 · 15 (34 suppressed with the SDC);
  `unmatched_name_count` 3 · 3 with the SDC. Clock-domains row 19 664 ·
  18 741 graph tokens without the SDC, 30 767 · 29 607 with it (grep
  22 160). `ext_irq`, `timer_irq` and `soft_rst_q` are listed in all four
  runs; `sw_rst_n` and `dft_scan_mode` are listed without the SDC and
  suppressed with it, as on main.

  **Both-branches text that does not parse falls back to select mode
  (#408).** Same build and benchmark, "main" b72ed29, run again here. With
  `-D SYNTHESIS` nothing changes: both `clock_domains` payloads are
  byte-identical to main's (`cmp`), 11 900 / 30 311 nodes / edges without
  the SDC and 11 949 / 30 784 with it, clock-domains row 18 741 and 29 607
  graph tokens. Without defines, two files whose both-branches text did not
  parse now fall back (no file has a structural branch, so no other
  warning): `rtl/periph/trng.sv` (`` `ifdef TRNG_RO_SKY130
  trng_ro_sky130 u_entropy ( `else trng_lfsr_entropy u_entropy ( `endif ``)
  and `rtl/soc/boot_rom.sv` (a parameter in both branches of a parameter
  list, no comma between). Parse errors go from 7 in 3 files to 4 in 1 (a C
  file); nodes / edges from 12 050 / 31 431 to 12 040 / 31 421 without the
  SDC (12 099 / 31 904 to 12 089 / 31 894 with it), unresolved 346 to 337:
  `trng`'s `u_entropy` was only the 0.6 `trng_ro_sky130` alternative (the
  `trng_lfsr_entropy u_entropy (` line was misread: nine unresolved stubs);
  it is now the `trng_lfsr_entropy` instance a compile without defines
  builds, and, as the fallback keeps none of a file's alternatives, the
  `trng_ro_sky130` one and the 0.6 copy of the `INSECURE` parameter go.
  So `trng_lfsr_entropy` is no longer an orphan top with
  its own domain: 65 to 64 domains, its 2 processes and 7 signals join
  `tb_trng.clk` and the SoC clock, and without the SDC its 2 flops join the
  RDC flop counts (`rdc_flop_count` 141 to 143, as with `-D SYNTHESIS`).
  CDC is unchanged: 1 191 / 312 suspects / unsynchronized without the SDC,
  463 / 288 with it; groups 253 / 115 and 133 / 111; `rdc_count` 15 · 15.
  Clock-domains row 19 664 to 19 607 graph tokens without the SDC, 30 767
  to 30 710 with it (grep 22 160). `ext_irq`, `timer_irq`, `soft_rst_q`,
  `sw_rst_n` and `dft_scan_mode` are listed as on main in all four runs.

  **A non-ANSI port redeclared as a net or variable is one typed PORT
  (#450).** Same build and benchmark, "main" 40707e8, run again here. The
  SoC's only non-ANSI ports are six scalars declared once
  (`tools/formal/fixtures/icg_stub.v`, `tb_cpu_macro_check.v`), so nothing
  merges: every node, edge, stored parse result and summary is identical to
  main's in all four runs (no SDC and sky130 SDC; no defines and
  `-D SYNTHESIS`): 12 040 / 31 421 · 11 900 / 30 311 nodes / edges without
  the SDC, 12 089 / 31 894 · 11 949 / 30 784 with it; 1 191 / 312 ·
  771 / 212 suspects / unsynchronized without it, 463 / 288 · 295 / 196
  with it; groups 253 / 115 · 193 / 89 and 133 / 111 · 97 / 84; `rdc_count`
  15. Clock-domains row 19 607 · 18 741 graph tokens without the SDC,
  30 710 · 29 607 with it (grep 22 160). `ext_irq`, `timer_irq` and
  `soft_rst_q` are listed in all four runs; `sw_rst_n` and `dft_scan_mode`
  are listed without the SDC and suppressed with it, as on main.

  **A directive inside a `/* */` comment is not read (#434).** Same build
  and benchmark, "main" 7870707 with #446 (2bb3fb5), run again here. 88 of
  the SoC's 204 HDL files hold a `/*`, none with a directive or a macro name
  inside the comment, so the preprocessor result of every file is identical
  to main's, as is every table of the database but the build times in `meta`,
  in all four runs (no SDC and sky130 SDC; no defines and `-D SYNTHESIS`):
  12 040 / 31 421 · 11 900 / 30 311 nodes / edges without the SDC, 12 089 /
  31 894 · 11 949 / 30 784 with it; 1 191 / 312 · 771 / 212 suspects /
  unsynchronized without it, 463 / 288 · 295 / 196 with it; groups 253 /
  115 · 193 / 89 and 133 / 111 · 97 / 84; `rdc_count` 15. Clock-domains row
  19 607 · 18 741 graph tokens without the SDC, 30 710 · 29 607 with it
  (grep 22 160). `ext_irq`, `timer_irq` and `soft_rst_q` are listed in all
  four runs; `sw_rst_n` and `dft_scan_mode` are listed without the SDC and
  suppressed with it, as on main. Preprocessing all 204 files takes 0.14 s
  of CPU (0.13 s on main); build times are the same within noise (8.5–12.8 s
  against 7.9–14.5 s).

  **A directive behind code on its line is read (#432).** Same build and
  benchmark, "main" 7870707 with #446 and #434 (6dbba7b), run again here.
  None of the SoC's 204 HDL files has a directive behind code or a comment,
  or code behind a directive, so the preprocessor result of every file is
  identical to the base's, as is every table of the database but the build
  times in `meta`, in all four runs (no SDC and sky130 SDC; no defines and
  `-D SYNTHESIS`): 12 040 / 31 421 · 11 900 / 30 311 nodes / edges without
  the SDC, 12 089 / 31 894 · 11 949 / 30 784 with it; 1 191 / 312 ·
  771 / 212 suspects / unsynchronized without it, 463 / 288 · 295 / 196
  with it; groups 253 / 115 · 193 / 89 and 133 / 111 · 97 / 84; `rdc_count`
  15. Clock-domains row 19 607 · 18 741 graph tokens without the SDC,
  30 710 · 29 607 with it (grep 22 160). `ext_irq`, `timer_irq` and
  `soft_rst_q` are listed in all four runs; `sw_rst_n` and `dft_scan_mode`
  are listed without the SDC and suppressed with it, as on the base. Build
  times are the same within noise (10.9–14.4 s against 10.6–15.8 s).

  **Directives in the text of a macro are read where it is used (#433).**
  Same build and benchmark, "main" 7870707 with #446, #434 and #432
  (1836a7a), run again here. None of the SoC's 204 HDL files defines a macro
  whose text holds a directive, or names one with a text of several lines
  behind `//`, so the preprocessor result of every file is identical to the
  base's, as is every table of the database but the build date and times in
  `meta`, in all four runs (no SDC and sky130 SDC; no defines and
  `-D SYNTHESIS`): the node, edge, suspect, group and `rdc_count` numbers,
  the clock-domains row (19 607 · 18 741 graph tokens without the SDC,
  30 710 · 29 607 with it; grep 22 160) and the five signals are those given
  for #432 above. Build times are the same within noise (10.9–13.0 s against
  11.6–15.5 s); preprocessing the SoC's and the test fixtures' 576 files in
  both modes takes 0.6 s of CPU against 0.7 s. A stress file, one macro text
  with 8 000 uses of a macro that holds an `` `ifdef `` / `` `else ``, takes
  0.4 s.

  **A conditional on an expression is evaluated (#453).** Same build and
  benchmark, "main" 7870707 with #446, #434, #432 and #433 (6066917), run
  again here. None of the SoC's HDL files has a parenthesised condition, so
  the preprocessor result of every file is identical to the base's, in both
  modes, as is every table of the database but the build date and times in
  `meta`, in all four runs (no SDC and sky130 SDC; no defines and
  `-D SYNTHESIS`): the node, edge, suspect, group and `rdc_count` numbers,
  the clock-domains row and the five signals are those given for #432 and
  #433 above. Build times are the same within noise (9.3–13.8 s against
  9.6–13.9 s); preprocessing the SoC and the test fixtures in both modes
  takes 0.6 s of CPU on either.

  **The select-mode fallback in a file with a real syntax error (#441).**
  Same build and benchmark, "main" 4c1e5ec with #453 (af02b4f), run again
  here. The two files that fall back without defines (`trng.sv`,
  `boot_rom.sv`) have no other error, and no fallback is rejected (the four
  errors left are in a C file), so every table of the database but the build
  date and times in `meta` is identical to the base's in all four runs (no
  SDC and sky130 SDC; no defines and `-D SYNTHESIS`): the node, edge,
  suspect, group and `rdc_count` numbers and the clock-domains row are those
  given for #432 above. With one bad module (`assign = ;`) appended to
  `trng.sv`, no defines, the base keeps three errors and only the 0.6
  `trng_ro_sky130` alternative of `u_entropy`; now the one real error is
  left and `u_entropy` is the 0.8 `trng_lfsr_entropy` instance.

  **Only the conditionals that break a file fall back (#440).** Same build and
  benchmark, "main" 9c04852, run again here. With
  `-D SYNTHESIS` every table of the database but the build date and times in
  `meta` is identical to the base's, without and with the sky130 SDC. Without
  defines, the two files that fall back do so with one conditional each
  instead of two: `trng.sv` with the `` `ifdef TRNG_RO_SKY130 `` around
  `u_entropy`'s header (line 209) and `boot_rom.sv` with the
  `` `ifndef __pnr__ `` in its parameter list (line 36). So the `` `ifdef
  TRNG_RO_SKY130 `` at line 78 of `trng.sv` keeps both branches: the 0.6
  `INSECURE` parameter (`1'b0`, line 79) is back and the selected one has the
  id `trng.INSECURE@81`, as before #408. The other conditional of
  `boot_rom.sv` (line 101) holds no graph node. Nodes / edges go from 12 040 /
  31 421 to 12 041 / 31 422 without the SDC and from 12 089 / 31 894 to
  12 090 / 31 895 with it: that parameter and its DECLARES edge, the only
  differences besides the two warnings, which now also name what is dropped
  (the `trng_ro_sky130` header at line 210). The `clock_domains` payload is
  byte-identical in all four runs, so suspects, unsynchronized, groups,
  `rdc_count`, the clock-domains row and the five signals are those given for
  #432 above. Each of the two files is parsed three times instead of twice;
  the parse time is the same within noise (twelve runs each: 1.8–3.3 s
  against 1.8–3.4 s).

  **The design-unit scan reads macro expansions (#442).** Same build and
  benchmark, base 6dafc80 (main and #440), run again here. No skipped branch
  of the SoC opens or closes a design unit, in its source or through a macro,
  so no warning comes or goes: every table of the database but the build date
  and times in `meta` is identical to the base's in all four runs (no SDC and
  sky130 SDC; no defines and `-D SYNTHESIS`), warnings and the
  `clock_domains` payload included; the counts are those given for #440
  above. Preprocessing the SoC's 204 Verilog files in both-branches mode takes
  as long as before (122 ms against 124 ms, best of seven), and so does a
  skipped branch of 24 000 lines with a macro use each (761 ms against
  757 ms). A line is expanded a second time only if its output holds
  a design-unit keyword: 24 000 lines that each use a macro standing for a
  whole module take 0.68 s instead of 0.35 s.

  **A non-ANSI port follows the selected branch (#444).** Same build and
  benchmark, base ddf4acf (main 9c04852, #440 and #442), run again here. The
  SoC's six non-ANSI ports are in no conditional, so every table of the
  database but the build date and times in `meta` is identical to the base's
  in all four runs (no SDC and sky130 SDC; no defines and `-D SYNTHESIS`):
  12 041 / 31 422 · 11 900 / 30 311 nodes / edges without the SDC, 12 090 /
  31 895 · 11 949 / 30 784 with it; 1 191 / 312 · 771 / 212 suspects /
  unsynchronized without it, 463 / 288 · 295 / 196 with it; groups 253 /
  115 · 193 / 89 and 133 / 111 · 97 / 84; `rdc_count` 15. Clock-domains row
  19 607 · 18 741 graph tokens without the SDC, 30 710 · 29 607 with it (grep
  22 160). `ext_irq`, `timer_irq` and `soft_rst_q` are listed in all four
  runs; `sw_rst_n` and `dft_scan_mode` are listed without the SDC and
  suppressed with it, as on the base.

  **Positional connections bind per `` `ifdef `` branch (#487).** Same build and
  benchmark, base 7bc6579 (main with #435 and #444), run again here. The SoC
  connects no port and overrides no parameter by position, so this only shows
  that nothing else moves: nodes, edges and every stored summary are identical
  to the base's in all four runs (no SDC and sky130 SDC; no defines and
  `-D SYNTHESIS`), and so is the clock-domains row. Nodes / edges, suspects,
  groups and `rdc_count` are those given for #435 below.

  **Ids of the third same-named declaration on a line (#435).** Same build
  and benchmark, base d03b5c2 (main 9c04852, #440, #442 and #444), run again
  here. The SoC has 37 such ids, all of unnamed `assign`s that share a line:
  the 35 in `tb_axi4_crossbar.sv`, for example, go from `assign@150@150.150` to
  `assign@150@150:73`. Five more `assign` processes, each a fourth or later
  one of its line, had the id of the third and were missing: two in
  `tb_axi4_crossbar.sv` (lines 181 and 189), one in `tools/dft/toy.v` (line
  16) and two in `dft_clk_switch_xrun_glitch.sv` (line 3). They are nodes of
  their own now, each with its DECLARES edge, and the third keeps only its own
  drives and reads. So nodes / edges go from 12 041 / 31 422 to 12 046 /
  31 427 (no defines) and from 11 900 / 30 311 to 11 905 / 30 316
  (`-D SYNTHESIS`), and with the sky130 SDC from 12 090 / 31 895 to 12 095 /
  31 900 and from 11 949 / 30 784 to 11 954 / 30 789. Every other id, node and
  edge, every warning and every stored summary (`clock_domains` included) is
  identical in all four runs; the counts are those given for #444 above.
  Preprocessing the SoC's Verilog files takes about 15 ms longer (115 ms
  against 100 ms, best of seven).

  **An ANSI port that continues the one before it has its type (#482).** Same
  build and benchmark, base 7bc6579 (with #435), run again here. Every ANSI
  port of the SoC gives its own direction: of its 3 389 SystemVerilog/Verilog
  ports only six have no type, all of them non-ANSI scalars (in `icg_stub.v`
  and `tb_cpu_macro_check.v`). So no type changes, and every table of the
  database but the build date, times and `port_declarations` in `meta` is
  identical to the base's in all four runs (no SDC and sky130 SDC; no defines
  and `-D SYNTHESIS`): 12 046 / 31 427 · 11 905 / 30 316 nodes / edges
  without the SDC, 12 095 / 31 900 · 11 954 / 30 789 with it; 1 191 / 312 ·
  771 / 212 suspects / unsynchronized without it, 463 / 288 · 295 / 196 with
  it; groups 253 / 115 · 193 / 89 and 133 / 111 · 97 / 84; `rdc_count` 15.
  Clock-domains row 19 607 · 18 741 graph tokens without the SDC, 30 710 ·
  29 607 with it (grep 22 160). `ext_irq`, `timer_irq` and `soft_rst_q` are
  listed in all four runs; `sw_rst_n` and `dft_scan_mode` are listed without
  the SDC and suppressed with it, as on the base. The six ports cost a
  database built at the base one rebuild on its first `update`.

  **An ANSI port continues no port of another `` `ifdef `` branch (#488).**
  Same build and benchmark, base 30f99c9 (#482), run again here. No port of
  the SoC is in a conditional and every ANSI port gives its own direction, so
  every table of the database but the build date, times and
  `port_declarations` in `meta` is identical to the base's in all four runs;
  the counts are those given for #482 above. Preprocessing the SoC's 169
  Verilog files in both-branches mode takes about 7 ms longer (131 ms against
  124 ms, best of three times nine). A module of 4 000 ports that each
  continue one behind a skipped port of its own takes as long to parse as
  before (0.46 s against 0.42 s).

  **A macro that only a skipped `` `ifdef `` branch defines is open for a test
  (#493).** Same build and benchmark, base d5157be (with #487 and #454), run
  again here. One file of the SoC has the pattern, `rtl/soc/sram_controller.sv`:
  `` `ifdef SRAM_SKY130 `` / `` `elsif FPGA `` define `SRAM_CTRL_2P`, which
  seven later conditionals test. Without defines, the base read only their
  two-port side, at full confidence, and dropped the one-port controller such a
  compile has. Now that is read at full confidence, node for node what a build
  with an unrelated `-D` reads, and the two-port side is kept at 0.6. Every
  changed node, edge and reference is of that file: 12 046 / 31 427 to 12 100 /
  31 574 nodes / edges without the SDC, 12 095 / 31 900 to 12 149 / 32 047 with
  it. Eight crossings are new, `bus_mem_wdata` and `bus_mem_wstrb` from
  `cdc_gray_fifo` into `sram_controller.always@273` under each of four tops,
  all synchronized (`async_fifo`): 1 191 to 1 199 suspects in 253 to 255 groups
  without the SDC, still 312 unsynchronized in 115; with it they are declared
  safe (728 to 736 suppressed), so 463 / 288 in 133 / 111 stay. `rdc_count` 15.
  The two `-D SYNTHESIS` runs are identical to the base's but for `meta`, and
  so is the clock-domains row in all four: 19 607 · 18 741 graph tokens without
  the SDC, 30 710 · 29 607 with it (grep 22 160). `ext_irq`, `timer_irq` and
  `soft_rst_q` are listed in all four runs; `sw_rst_n` and `dft_scan_mode` are
  listed without the SDC and suppressed with it, as on the base. Preprocessing
  the SoC's 171 Verilog files in both-branches mode takes as long as before
  (120 ms against 118 ms CPU time, best of three times 25).

  **A non-ANSI `output reg` / `output logic` port gets its direction
  (#447).** Same build and benchmark, "main" ce9552a, run again here. The
  SoC declares its ports ANSI-style (its only `output reg` lines sit in
  header port lists), so no PORT changes direction: of 3 434 PORT nodes,
  the same 45 carry none (all `unresolved:port:` stubs of unresolved
  standard cells), and every stored summary (`clock_domains` included) is
  byte-identical to main's in all four runs (no SDC and sky130 SDC; no
  defines and `-D SYNTHESIS`), as are the node / edge counts (12 040 /
  31 421 · 11 900 / 30 311 without the SDC, 12 089 / 31 894 · 11 949 /
  30 784 with it): 1 191 / 312 · 771 / 212 suspects / unsynchronized
  without the SDC, 463 / 288 · 295 / 196 with it; groups 253 / 115 ·
  193 / 89 and 133 / 111 · 97 / 84; `rdc_count` 15 · 15. Clock-domains row
  19 607 · 18 741 graph tokens without the SDC, 30 710 · 29 607 with it
  (grep 22 160). `ext_irq`, `timer_irq` and `soft_rst_q` are listed in all
  four runs; `sw_rst_n` and `dft_scan_mode` are listed without the SDC and
  suppressed with it, as on main.

  **In discovery order, a header is parsed in its includer (#443).** Same
  build and benchmark, "main" 7849283, run again here, no SDC. None of the
  SoC's discovered files is the target of a literal `` `include ``: its
  only two (`tools/verif/gls/*/tb_*_cpu_check.sv`) are
  `` `include `PROBE_FILE ``, which the scan does not read. So nothing
  moves (`include_order` is `[]`), and every stored summary of both runs
  (no defines and `-D SYNTHESIS`) is byte-identical to main's, as are the
  node / edge counts (12 040 / 31 421 · 11 900 / 30 311), the file
  table (nothing skipped as `included`), 4 parse errors (the C file), 1 191 / 312 · 771 / 212 suspects /
  unsynchronized, groups 253 / 115 · 193 / 89, `rdc_count` 15 · 15, and
  the clock-domains row (19 607 · 18 741 graph tokens, grep 22 160).
  `ext_irq`, `timer_irq`, `soft_rst_q`, `sw_rst_n` and `dft_scan_mode`
  are listed as on main.

  **`update` keeps the macros a package task's caller read (#483).**
  Base d337c8b (with #454 and #493), run again here, `pnr/`, `micro_p/`,
  `sim/` and `slpp_all/` excluded, no SDC. No SoC file calls a package task
  of another file, so all rows of `nodes`, `edges`, `files`, `file_irs`,
  `ref_index` and `summaries` are byte-identical to the base's, with no
  defines (12 100 / 31 574 nodes / edges, 1 199 / 312 suspects /
  unsynchronized) and with `-D SYNTHESIS` (11 905 / 30 316, 771 / 212). A
  comment and a logic edit of `rtl/soc/axi4_crossbar.sv` re-parse that one
  file, as before, and give the build's rows; an `update` without a change
  is still up to date.

  **`update` follows headers only a fallback text includes (#484).**
  Base 36e2f70 (with #483), same exclusions, no SDC. All rows of `nodes`,
  `edges`, `files`, `ref_index` and `summaries` are byte-identical to the
  base's, with no defines and with `-D SYNTHESIS`. `file_irs` differs with
  no defines only: the two files that fell back (`rtl/periph/trng.sv`,
  `rtl/soc/boot_rom.sv`) now record that no other header was read. A
  database written by the base re-parses those two once, with no file
  changed, and is then up to date. A comment and a logic edit of
  `rtl/soc/axi4_crossbar.sv` re-parse one file, as before, and give the
  build's rows.

  **A blank positional connection keeps its place (#508).** Base 89167c5
  (with #484), same exclusions. The SoC connects nothing by position, so all
  rows of `nodes`, `edges`, `files` and `summaries` are byte-identical to the
  base's in all four runs (no SDC and sky130 SDC; no defines and
  `-D SYNTHESIS`): 12 100 / 31 574 · 11 905 / 30 316 nodes / edges without the
  SDC, 12 149 / 32 047 · 11 954 / 30 789 with it, and 1 199 / 312 · 771 / 212
  suspects / unsynchronized without it, 463 / 288 · 295 / 196 with it. The
  clock-domains row is unchanged, too (19 607 · 18 741 graph tokens without the
  SDC, 30 710 · 29 607 with it).

  **An unpacked array counts as multi-bit (#509).** Base a1aff91 (with #508),
  same exclusions. `nodes`, `edges` and `files` are byte-identical in all four
  runs; of the summaries only `clock_domains` changes, by one signal:
  `soc_top.pmu_cpu_iso_en` into `u_cpu_iso_en_sync`, under four tops, goes from
  `n_flop` to `multi_bit_n_flop`. It is a false alarm, which one bit of a packed
  register gives as well: one constant element of `logic iso_en_q [N_DOM]`
  crosses. All 434 / 350 `async_fifo`, 84 `handshake` and 82 `gray` rows stay.

  | Run | suspects | unsynchronized | groups | clock-domains tokens |
  |---|---|---|---|---|
  | no SDC, no defines | 1 199 | 312 → 324 | 255 / 115 → 118 | 19 607 → 19 573 |
  | no SDC, `-D SYNTHESIS` | 771 | 212 → 216 | 193 / 89 → 90 | 18 741 → 18 712 |
  | sky130 SDC, no defines | 463 → 475 | 288 → 300 | 133 / 111 → 136 / 114 | 30 710 → 30 646 |
  | sky130 SDC, `-D SYNTHESIS` | 295 → 299 | 196 → 200 | 97 / 84 → 98 / 85 | 29 607 → 29 630 |

  Without defines the count grows by 12, not 4: the eight crossings into the
  skipped `` `ifdef `` branches of the same synchronizer were left out because
  the selected branch was a synchronized alternative (#193). With the SDC, its
  clock groups suppress synchronized crossings only (#276), so the rows are
  listed again. `rdc_count` stays 15, and the five signals are listed or
  suppressed as before.

  **An SDC path starts at the top level (#647).** Base and fix give the same four
  clock payloads, byte for byte (no SDC and the sky130 SDC, no defines and `-D
  SYNTHESIS`): the SoC's SDC holds no path that is read. Build time is the same
  within the noise (CPU, 14.5 · 13.9 · 17.1 · 14.8 s before, 14.8 · 12.2 · 14.5 ·
  13.9 s after). To exercise the rule, four made-up waivers of paths into
  `u_dft_ctrl` and `u_mbist`, which `soc_top` and three testbenches have: 58
  crossings were waived, now the 14 of the testbenches, whose instances are at the
  top level, and the 44 of `soc_top`, which other testbenches instantiate, are
  listed, with a warning for each of the four waivers. With `[build].top` set to
  `soc_top`, 58 as before, and no warning. That build takes 21 to
  25 s of CPU instead of 18 to 19: the graph is read through a filtered view.

  **An SDC path through an instance with a `/` in its name (#529).** Base and fix
  give the same four clock payloads, byte for byte: the SoC has no such instance.
  Build time is the same within the noise (CPU, 10.8 · 11.5 · 9.4 · 10.1 s after).

  **A flattened SDC name with the brackets of an index (#530).** Base and fix
  give the same four clock payloads, byte for byte: the SoC's SDC names no
  instance. Build time is the same within the noise (CPU, 11.3 · 11.8 · 10.0 ·
  10.7 s after).

  **`-source` on the clock pin of a register (#533).** Base and fix give the same
  four clock payloads, byte for byte: the SoC's SDC has no generated clock.
  Build time is the same within the noise (CPU, 11.6 · 12.2 · 10.2 · 10.9 s after).

  **A clock object that defines the clock on no net (#532).** Base and fix give
  the same four clock payloads, byte for byte: every clock of the SoC's SDC is on
  a `get_ports` object that names a port of its top.

  **Clock names in braces and quotes (#531).** Base and fix give the same four
  clock payloads, byte for byte: the SoC's SDC writes its clock names bare, and
  every `set_clock_groups` object of it names a clock. Build time is the same
  within the noise (CPU, 10.6 · 11.4 · 9.6 · 11.0 s after).

  **So is a register, pin or net name without a path (#582).** Base and fix
  give the same four clock payloads, byte for byte (no SDC and the sky130 SDC, no
  defines and `-D SYNTHESIS`): the objects of the SoC's SDC are `get_ports` ones,
  or come from `get_nets -filter` and `-of_objects` queries in a procedure, which
  are not read. Build time is the same within the noise (CPU, 10.7 · 11.4 · 9.5 ·
  10.1 s after).

  **A `get_cells` name without a path is one of the top level (#521).** Base and
  fix give the same four clock payloads, byte for byte: the SoC's SDC names no
  instance. Build time is the same within the noise.

  **A half false path through a net (#523).** Base and fix give the same four
  clock payloads, byte for byte: the SoC's SDC has no such half. Build time is
  the same within the noise (CPU, 10.7 · 11.2 · 9.6 · 10.3 s after).

  **A false path to an inout pin (#522).** Base and fix give the same four
  clock payloads, byte for byte: the SoC's SDC names no pin. Build time is the
  same within the noise (CPU, 10.8 · 11.3 · 9.6 · 10.2 s after).

  **A pin that a path only passes is said (#518).** Base and fix give the same
  four clock payloads, byte for byte: the SoC's SDC names no pin. Build time is
  the same within the noise (CPU, 10.8 · 11.4 · 9.7 · 10.2 s before, 10.9 ·
  11.3 · 9.8 · 10.2 s after).

  **An SDC path that fits two modules names nothing (#521).** Base and fix give
  the same four clock payloads, byte for byte: the SoC's SDC names ports and
  clocks only. Build time is the same within the noise; the nets of the SDC
  objects are read once, and only if some object has an instance path.

  **The note on a sub-module's port asks every launching register (#585).** Base:
  #584, same four runs. All four clock payloads are byte-identical; the sky130 SDC
  gives two such notes (`rst_n_i`, `scan_mode_i`), as before. The time is the same
  within the noise: only waived crossings are judged again, and only if a
  `get_ports` false path also matches a port of a sub-module.

  **A false path keeps to the top it names (#584).** Base: #583, same four runs. All
  four clock payloads are byte-identical, although the SoC has several tops (the
  board, the timing harness and the testbenches): its SDC names ports and clocks
  only, and the modules its ports split are the same. The clock summary takes the
  same time within the noise (CPU, 4.8 s and 5.5 s without and with the SDC).

  **A false path keeps to the port it names (#583).** Base 6a6662a (with #520,
  #540 and #512), four runs without `pnr/`: no crossing is added, gone, waived or
  listed again; suspects / unsynchronized / waived stay 1 246 / 351 / 0 · 792 /
  225 / 0 without the sky130 SDC and 502 / 327 / 744 · 308 / 209 / 484 with it, and
  `rdc_count` is 15 (34 suppressed). The `get_ports` false paths of the SDC and of the
  FPGA board's XDC split three modules more (`IBUF`, `OBUF`, `IOBUF`), with the
  sky130 SDC `dft_rst_mux` as well: 49 → 52 / 53 and 40 → 43 / 44 modules.
  With each pad's `OBUF` on its own, two crossings into the pad registers of the
  board (`pwm_o`, `spi_sclk_o`) name the logic before those registers
  (`logic_before_sync`, `via` the assign) instead of `logic_in_chain`. The
  clock summary takes 0.5 to 0.9 s more CPU time (4.4 → 5.2 s and 5.0 → 5.7 s
  without defines); the machine was busy, so read this as about 15 %. Without any
  constraint file the work is the same (29.6 million calls before and after).

  **A false path keeps to the instance it names (#516).** Base and fix give the
  same four clock payloads, byte for byte: the SoC's SDC names ports and clocks
  only, which split nothing. Build time is the same within the noise (CPU,
  before → after: 11.9 → 11.5 s and 10.4 → 11.0 s without the SDC, 12.1 → 12.7 s
  and 11.3 → 11.2 s with it). With the three wildcard lines of #517 it is 14.2 →
  14.6 s.

  **A crossing is waived only when every launching register is (#517).** Base
  and fix give the same four clock payloads, byte for byte (no SDC and the
  sky130 SDC, no defines and `-D SYNTHESIS`): 475 / 300 suspects and 724 / 472
  waived with the SDC. About a quarter of the crossings have several launchers
  (316 of 1 319, 250 of 847), but no line of the SDC names a register or a net
  inside one. With three wildcard lines added that do (`-through [get_nets
  *req_q*]` and the like) the build takes about 1.3 s more CPU time (13.2 →
  14.5 s): each launcher of each crossing is matched. A design without such
  lines pays nothing.

  **A false path on a pin waives only the paths that pass the pin (#515).** Base
  ce22bf2 (with #509), same exclusions. The SoC's SDC has no `-through` and no
  pin object, so all four `clock_domains` payloads (no SDC and sky130 SDC; no
  defines and `-D SYNTHESIS`) are byte-identical to the base's: 1 199 / 324 ·
  771 / 216 suspects / unsynchronized without the SDC, 475 / 300 · 299 / 200
  with it, `cdc_suppressed_count` 724 · 472, and `rdc_count` 15 (34 suppressed)
  in both.

  **A signal declared by a type name keeps its type (#514).** Base: the #509
  commit, same exclusions. 65 signals (64 with `-D SYNTHESIS`), such as
  `state_t current_state`, change `is_net: true` to their `type_text`. No
  crossing starts or ends at one, so `edges`, `files` and `summaries` are
  byte-identical in all four runs, and so is the clock-domains row.

  **One constant element crosses as one bit (#548).** Base: 7490c44 (#516), same
  exclusions. 335 processes (330 with `-D SYNTHESIS`) record which element of a
  net they read, and 83 units the hierarchical references, block labels and
  reads without an edge in their text (22, 63 and 8 of them); no edge changes.
  The references are testbenches looking into the design (`u_wr_ptr_to_rd.d_i`)
  and struct members, and leave no crossing wide. One signal's crossings change,
  the false alarm of #509: `soc_top.pmu_cpu_iso_en`, under four tops, goes back
  from `multi_bit_n_flop` to `n_flop`. Its register `iso_en_q [N_DOM]` has another
  element that leaves the block, but none that reaches the capture clock. Every
  crossing of all four runs is the one from before #509, and so are the counts
  and the clock-domains row (19 607 · 18 741 graph tokens without the SDC,
  30 710 · 29 607 with it).

  **Task and function arguments bind per branch (#510).** Base: the #548 commit,
  same exclusions. No subroutine of the SoC has an argument in an `` `ifdef ``
  branch, so all rows of all four runs are byte-identical to the base's, and so is
  the clock-domains row.

  **A use of a macro has the text of a compile without defines (#511).** Base: the
  #510 commit, same exclusions. All rows of all four runs are byte-identical to
  the base's, and so is the clock-domains row.

  **`update` resolves a shared header as `build` does (#497).** Base ce22bf2
  (with #509), the whole repository, no defines and `-D SYNTHESIS`. No like-named
  modules of the SoC share a header, so every row of every table is
  byte-identical to the base's (17 904 / 82 859 · 17 705 / 81 247 nodes /
  edges), and the first `update` of a base database parses nothing again. A
  comment and a logic edit of `rtl/soc/axi4_crossbar.sv` re-parse one file and
  give the build's rows, as before.

  **`update` rates references to undeclared nets as `build` does (#496).** Base
  56381e3 (with #514), measured the same way: every row of every table is
  byte-identical to the base's, no stored reference is rated too high, so the
  first `update` of a base database parses nothing again, and the comment and the
  logic edit give the build's rows.

  **`update` settles undeclared nets (#495).** Base 7490c44 (with #516),
  measured as for #497: every row of every table is byte-identical to the
  base's, the first `update` of a base database parses nothing again, and the
  comment and the logic edit give the build's rows.

  **The bits that a reader takes (#632).** Base: with #661. No defines and `-D SYNTHESIS`, each
  with and without the SoC's SDC file: every crossing and summary is the same (1472 and
  974 crossings, 500 and 314 with the SDC file, 15 reset crossings). The database grows by
  0.7 % (34.77 to 35.02 MB) for the parts, and the clock summary takes about 1 s more CPU (9 to
  10 s). In 710 random designs with vectors, whose crossings are known (2 647 in the CDC view,
  488 in the RDC view), the false rows go from 1 658 to 146 and from 351 to 33, and no row of a
  real crossing is lost, also with half of the register bits written as `v[k]++` in 250 of them.
  330 designs with clock vectors and data vectors in loops list what the same designs with one
  scalar per bit list. The false rows left come from assignments of several bits at once,
  concatenations on a port (#664) and run-time indexes.

  **The bits of a clock vector (#661).** Base f862b52, no defines and `-D SYNTHESIS`, each
  with and without the SoC's SDC file: no clock pin of the SoC is on a bit of a vector, and
  every node, edge, crossing and summary is the same (1472 and 974 crossings, 500 and 314
  with the SDC file). The database grows by 0.2 % (34.69 to 34.77 MB) for the new facts, and
  the build takes the same time (CPU, 23 s). 160 random designs with clock vectors in loops,
  instance arrays, concatenations and gates list the same 526 crossings as the same designs
  with one scalar per bit; of the 239 in the first 60 of them the base lists none.

  **Macro names in strings (#485).** Base b9a748d (with #639), the four runs of #520: no
  source there names a macro in a string literal, and every node, edge, crossing and
  summary is the same.

  **A signal that depends on an `` `ifdef `` (#640).** Base d74ce84 (with #639), the
  four runs of #520: no instance of the SoC has such a connection either, so every
  node, edge, crossing and summary is the same (1256 and 802 crossings), no other
  compile is analysed, and the clock summary takes the same time (6.7 s before, 6.9 s
  now, CPU). With branches put around inputs of `soc_top`'s instances that no clock or
  reset comes through, it takes 9.7 s with one such port, 46 s with three (all 7 other
  choices) and 57 s with nine (9 more analyses); the base, which does not tell signals
  apart, needs 6 s. With nine ports of which eight are on the way of a reset, it takes
  106 s (17 more analyses), and 56 s before. In random small designs with such branches,
  117 of 1176 were listed with a crossing that no compile has; now none of 3743 is, and
  none is missing. Designs past the limit can have some, marked as `a choice of`.

  **Tasks and functions that several branches declare (#575).** Base cfd406f, the four runs of
  #520: the SoC declares none in more than one `` `ifdef `` branch, and every node, edge,
  crossing and summary is the same (1256 and 802 crossings). In random small modules with such
  tasks and functions, 491 of 973 lacked an edge that a compile with some of the defines has;
  now none of 3285 does.

  **Calls of a package's tasks and functions in another file (#576).** Base: the branch of
  #575, the same four runs: every edge and crossing is the same (1256 and 802), and 20 nodes
  have a new attr (`arguments` of the package's functions, `task_calls` of the processes that
  call them). The seven files that call one are not parsed a second time, as its functions
  have inputs only. With the second parse they take 0.13 s of 7 s CPU for `rtl/`.

  **Declarations of one line in the other languages (#489).** Base b9a748d (with #639),
  the four runs of #520: no VHDL, C/C++ or SLN file there has three same-named
  declarations on one line, and every node, edge, crossing and summary is the same.

  **`++`, `--` and streaming targets as writes (#660).** Base b9a748d. The SoC steps only loop
  variables and has no streaming target: every node, edge, row and summary is the same, with no
  defines and with `-D SYNTHESIS`.

  **A clock or reset that depends on an `` `ifdef `` (#639).** Base 9848e98 (with
  #629), the four runs of #520: no instance of the SoC has such a connection, and
  every node, edge, crossing and summary is the same, also on top of #641 (1a30b65). The
  clock summary takes 3.9 s as before. Each other compile costs about one more summary.
  With branches put around the clock connection of instances in `soc_top`, runs without
  defines:

  | Instances with a branch of their own | Other compiles | Clock summary | `build` |
  | --- | --- | --- | --- |
  | 0 | 0 | 3.9 s | 10 s |
  | 1 | 1 | 8 s | |
  | 3 | 7 | 34 s | |
  | 9 | 8, the limit; the build warns | 40 s | 53 s |

  **Reset registers read as data (#641).** Every row, count, domain and RDC entry is the same
  in the four runs. So the rows that #213 saves here all come from the limit on what a reset
  net takes in, which stays.

  **A module on a reset and on data (#651).** Every row, count, domain and RDC entry is the same
  in the four runs. Of the 15 or 16 ports that are a reset in one instance and data in another,
  nearly all are in modules analysed per instance already, for their clocks. The clock-domains
  summary takes the same CPU time within the noise (the new code itself about 0.1 s of 4 to 6 s).

  **False paths on some bits of a vector (#692).** The clock summary is the same in the four runs:
  the false paths of the SDC name whole nets, or all bits of a port (`sw[*]`). In 600 small random
  designs (vectors of one to four bits with any range, copies, slices, loops, conditions,
  buffers; one to four commands on bits, ranges, register cells and Design Compiler names, with
  one or several options, for setup and hold apart) none of 775 crossings with a bit that no
  command waives is hidden; 59 of 830 that are waived bit by bit stay listed. In 200 more with
  arrays of vectors and ports on parts of them, two levels deep, none of 402 is hidden and 64 of
  487 stay listed; before, 44 of 211 were hidden in the first 100 designs. The reference follows
  each bit in the generator's own table.

  **Ties on some bits of a vector (#693).** The clock summary is the same in the four runs: the SDC
  ties ports of one bit only. In 800 small random designs (vectors of one to four bits with any
  range, ties on random bits as nets, ranges, register pins and Design Compiler names, conditions
  on the vector, reads of bits, gates, instances and generate loops) no crossing is hidden that can
  toggle, by an evaluation of each flop's input over all free bits; before, 141 of 495 such
  crossings in the first 200 designs were. In 300 more with ports on parts of vectors, two levels
  deep and used several times, none of 534 is.

  **Ties behind copies and inversions (#428).** No crossing changes in the four runs. The two with
  the SDC gain `static_derived` with 16 nets, among them the four outputs of `dft_ctrl_ports`
  (`assign test_en_o = scan_mode_i;`); the nets that `dft_ctrl` makes of them with the TAP's
  controls (`pin_scan_mode | tap_scan`) are not among them. In 900 small random designs (3554
  multiplexers, one-bit and vector selects from chains of `assign`, `always_comb`, gates, other
  logic, second drivers and generate blocks, up to three levels of instances) the crossings that
  are hidden are those whose select has a tied value by copies and inversions only, 234 of them behind such a
  chain; without the change 12 of the first 60 designs differ, all with a crossing too many. In 750
  more with cells that are used on many nets, no crossing is hidden whose own select has
  no such value; 70 of 226 that have one stay listed, behind an input port that instances of a
  module connect to different nets.

  **Unnamed blocks around one block (#690).** The clock summary is byte-identical in the four
  runs. In 300 small random modules with nested `if`, `case` and `for` blocks, named and not,
  with and without `begin` / `end`, up to five deep (1110 nets), a false path with the name
  that IEEE 1800 §27.5 and §27.6 give waives that net's crossing, and one with a level left
  out or added waives nothing. Without the change 42 of the 203 nets of the first 60 modules
  differ, and 6 of the 203 wrong names waive.

  **Design Compiler's bits of arrays, named types and nets (#589).** The clock summary is
  byte-identical in the four runs, as the SDC has no such name. In 600 small random designs (4317
  crossings, eleven kinds of declaration, up to three levels of instances, some registers in
  generate blocks) with a false path on one register, cell, pin or net each, the command waives
  that copy's crossing when the register has more than one bit, and no other; without the change
  53 of the first 100 designs differ, all with a crossing that stays listed.

  **`get_pins` globs that match pins and nets (#431).** The clock summary is byte-identical in the
  four runs, as the SDC has no such glob. In 1466 small random designs with 4690 crossings and a
  random false path each (733 with a glob that matches a pin of an instance and a net in it), the
  command waives the crossings that the documented reading of each single match gives, and no
  other; without the change 7 of the first 291 designs differ, 2 of them with a crossing waived
  that no match names.

  **SDC names through VHDL configurations (#480).** The clock summary is byte-identical in the
  four runs, as the design has no configuration; the builds take the same CPU time (16 to 21 s). In
  1482 small random VHDL designs (3281 instances bound by a configuration, half of the designs with
  another entity of the component's name) with 2951 names in `/`, `:`, flattened and register
  form, each false path waives the copies that the design's own instance tree gives, and no other;
  without the change 119 of the first 198 designs differ, all with crossings that stay listed.

  **`set_case_analysis` names in braces and quotes (#481).** The clock summary is byte-identical
  in the four runs, as the SDC names each port with `get_ports`; the builds take no more CPU
  time than before (14 to 18 s). In 1454 small random designs (up to four levels of instances, selects in and
  outside generate blocks) with 3682 names in random spellings, each name ties the nets that the
  design's own instance tree gives for it, and each crossing it does not reach stays listed;
  without the change 166 of the first 197 designs differ.

  **Variables of packages and of `$unit` (#573).** Base dd35e19: the clock summary and the RDC
  entries are byte-identical in the four runs, and there is no new warning, as the packages of the
  design hold constants, types and functions only. The build takes 32 to 33 s of CPU time (30.6 to 33.8 s
  before), the clock summary 18.3 to 20.8 s (18.5 to 21.4 s before; medians of 3 alternating runs differ by
  less than the noise of a busy machine). Small random designs, some with modules used several times and
  nested, list the same crossings as the same design with ports or nets of one module in
  place of the variables, and call the same ones synchronized.

  **Lists with a struct member in parentheses (#757).** Base 73a2d7d (the changes joined with #664, and #763),
  on the whole repository of the design: every node, edge and summary is the same with and without
  `SYNTHESIS`, as no file of the design has such a list. A text without a syntax error is parsed once, as
  before. A build takes 51.5 to 61.3 and 47.4 to 48.6 s of CPU time (54.4 to 61.7 and 47.0 to 51.1 s before, on
  a busy machine), with the same memory. 800 small random designs, 629 of them with a list that the grammar
  rejects, have the graph of the same text with the parentheses written by hand, and list each of the
  5,156 pairs of a register and another clock that they were made with. Of the 2,574 of the first 400, 929
  were missing before.

  **Branches in front of the ports of an instance (#763).** Base d7b7c2d (the changes joined with #664, #737
  and #760), on the whole repository of the design: the clock summary is the same with and without
  `SYNTHESIS`. The design has one such instance, whose skipped module is an empty stub; its file no longer
  falls back. A build takes 50.7 to 52.3 and 45.9 to 50.3 s of CPU time (55.3 to 57.2 and 44.6 to 49.7 s
  before, on a busy machine), with the same memory. 720 small random designs with such instances list every
  register that a crossing of one of their compiles ends at. Of 80 designs that were tried before the
  change, each fell back, and 67 such registers were missing.

  **RDC data-path qualifier (#823).** Base b2c01a61 (#838), on the three public FPGA designs of #822
  below, each built again with the base and with the change: every clock summary is byte-identical
  (cdbus 5 reset-domain data paths, xfcp 1, ossc 0), and none of them has a `qualifier`. The
  fixture `tests/fixtures/rdc_reset_data_qualifier` covers the qualified forms. The repository of
  the design above was not re-measured for this change.

  **Positional connections to a module with no body after `update` (#836).** Base 33f3b0ae (#840):
  the change touches only the incremental re-link (`update`), never a full `build`, so no analysis
  result of a built design changes and nothing was re-measured. An `update` now also re-links the
  instances, in unchanged files, of each module with no body that a changed file instantiates.

  **`[rdc] implies` (#823).** Base abca59ee (the qualifier of #823), on the three public FPGA designs of
  #822 below, each built again with the base and with the change and no `[rdc]` table: every clock
  summary is byte-identical (cdbus 5 reset-domain data paths, xfcp 1, ossc 0). On cdbus, whose 5 paths
  run from `spi_reset_n` to `reset_n` in `qspi_slave` and in `spi_slave` (as `cdctl_regs_m/reset_n`
  under the top `cdctl_spi`), `implies = [["spi_reset_n", "reset_n"]]` hides the 3 of the top-level
  `qspi_slave` (a bare name matches on a top-level unit only), adding
  `["spi_slave_m/spi_reset_n", "cdctl_regs_m/reset_n"]` hides the other 2 (`rdc_data_implied_count` 5),
  and the reverse pair `["reset_n", "spi_reset_n"]` hides none. The repository of the design above was
  not re-measured for this change.

  **`[cdc] clock_cells` (#819).** Base 1042e9b6 (#832), on the three public FPGA designs of #822 below,
  each built again with the base and with the change and no `clock_cells` list: every clock summary is
  byte-identical (cdbus 27 CDC entries / 22 unsynchronized / 6 domains, xfcp 32 / 21 / 9, ossc 13 / 8 / 4).
  None of them instantiates a clock cell without a body, so the list has nothing to declare there; the
  fixture `tests/fixtures/cdc_clock_cells` covers it. The repository of the design above was not
  re-measured for this change.

  **CDC source and destination registers (#824).** Base 1042e9b6 (#832), on the three public FPGA
  designs of #822 below, each built again with the base and with the change: with the four new keys
  removed, every clock summary is byte-identical (cdbus 27 CDC entries / 22 unsynchronized / 6 domains,
  xfcp 32 / 21 / 9, ossc 13 / 8 / 4), and every listed entry names both its source and its destination
  registers (cdbus 27 of 27, xfcp 32 of 32, ossc 13 of 13). At most 5 are listed per side; 11 cdbus
  entries, 4 xfcp and 2 ossc have more on one side, mostly destinations: a crossing that is an enable or a
  condition in its reader (cdbus's `cen` into `cd_sdpram`) names every register that process loads. The
  repository of the design above was not re-measured for this change.

  **Reset-domain data paths (#823).** On the graphs of #821's measurement below (base a6d3b2ad), every key
  the clock summary had is unchanged; the new list has cdbus 5 entries, xfcp 1, ossc 0. cdbus's are its SPI
  slaves: `spi_reset_n = reset_n && !nss` resets the `sck` flops of a transfer, which flops under `reset_n`
  read (`bit_cnt`, `crc_on`, `crc_pass`, `byte_end`); the design keeps them on purpose (no `sck` edge comes
  while `nss` is high), so they are to review, not bugs. The other way, `reset_n -> spi_reset_n`, is implied
  and not listed. xfcp's is `eth_mac_1g_rgmii_fifo`'s `tx_sync_reg_1` under the MAC's `rst` read by the
  `logic_clk` side under the board's, one clock in this example. The repository of the design above was not
  re-measured for this change.

  **`[cdc] quasi_static` (#827).** Base 921af97 (#829), on the three public FPGA designs of #822 below, each
  built again with the base and with the change and no `quasi_static` list: every clock summary is
  byte-identical (cdbus 27 CDC entries / 22 unsynchronized / 6 domains, xfcp 32 / 21 / 9, ossc 13 / 8 / 4).
  The list changes only what it names; the fixture `tests/fixtures/cdc_quasi_static` covers it. The
  repository of the design above was not re-measured for this change.

  **Generate scopes in `tree` and `--enrich` (#826).** Base a6d3b2ad (#830), the three public FPGA designs of
  #822 below, each built with `--enrich` (slang) on the base and with the change. cdbus and ossc are unchanged
  (`tree` 25 and 49 lines, discrepancies 0 and 1, no elaborated copies). xfcp (DE2-115, `TARGET = "ALTERA"`)
  now stamps 11 instances `elaborated_count: 0`: the Xilinx primitives (`IDDR`, `ODDR`, `BUFG`, `BUFIO`,
  `BUFR`) in `lib/eth/rtl/{iddr,oddr,ssio_ddr_in}.v` inside `if (TARGET == "XILINX")` blocks that slang did
  not instantiate, so `tree` lists 71 lines instead of 88. Its discrepancies stay 0. The repository of the
  design above was not re-measured for this change.

  **Mux and gate qualifiers (#821).** Base a6d3b2ad (#830), on the three public FPGA designs of #822 below.
  Every clock summary is byte-identical: cdbus 27 CDC entries / 22 unsynchronized, xfcp 32 / 21, ossc 13 / 8;
  none of them qualifies crossing data with a synchronized select through a hold mux or a gate. The
  repository of the design above was not re-measured for this change.

  **Tied clock muxes (#819).** Base 921af97 (#829), on the three public FPGA designs of #822 below, each
  built again with the base and with the change: every clock summary is byte-identical (cdbus 27 CDC
  entries / 22 unsynchronized / 6 domains, xfcp 32 / 21 / 9, ossc 13 / 8 / 4). Pass 1 finds 4 muxes of two
  nets in cdbus, 1 in ossc and none in xfcp; none of these designs has a `set_case_analysis`, so no mux is
  read as a gate. The fixture `tests/fixtures/cdc_tied_clock_mux` covers the tied case. The repository of
  the design above was not re-measured for this change.

  **`[cdc] reset_reads` (#820).** Base 14165caa (#828), on the three public FPGA designs of #822 below. With
  the default (`"cdc"`) every clock summary is unchanged: cdbus 27 CDC entries / 22 unsynchronized, xfcp 32 /
  21, ossc 13 / 8. With `reset_reads = "rdc"`, xfcp lists 31 / 20: the one gone is `rst` read by the
  `sync_reset` reset synchronizer of `lib/axis`, whose `always @(posedge clk or posedge rst)` reads it only in
  `if (rst)`. cdbus and ossc are unchanged, and the RDC counts (1, 2, 0) are the same in both modes. The
  repository of the design above was not re-measured for this change.

  **`query cdc --all` (#825).** Base 494ec90 (#818). On two public FPGA designs, `alexforencich/xfcp`
  (`lib/eth/example/DE2-115`, 32 CDC entries) and `dukelec/cdbus` (`example/top_spi`, 27), both under the
  cap, `query cdc --json --all` prints exactly what `query cdc --json` prints. It recomputes the clock
  summary from SQLite: xfcp 6.1 s and 84 MB peak against 2.8 s and 51 MB from the stored summary, cdbus
  1.6 s either way (one run each, wall clock, including the interpreter start). The repository of the
  design above was not re-measured for this change.

  **Input ports launched by `set_input_delay -clock` (#822).** Base 494ec90 (#818), on three public FPGA
  designs with multi-clock SDC, each built from its project's source list: `dukelec/cdbus`
  (`example/top_spi`), `alexforencich/xfcp` (`lib/eth/example/DE2-115`) and `marqs85/ossc`. Every clock
  summary is unchanged (cdbus 27 suspects / 22 unsynchronized, xfcp 32 / 21, ossc 13 / 8): the constrained
  inputs are read only by flops of the constraint's own clock (cdbus `sdi` on `spi_clk`), are `inout` (the
  MDIO, SD and I2C pins of xfcp and ossc), or name a virtual clock (cdbus `vclk`). The ossc video inputs are
  constrained inside `foreach_in_collection`, which is not read. No public design at hand reads a
  constrained input in another clock; the fixture `tests/fixtures/sdc_input_delay` covers that case. The
  repository of the design above was not re-measured for this change.

  **Macros whose text a branch overrides (#771).** Base b05c432 (#755), on the whole repository of the design:
  every summary, node and edge is the same with and without `SYNTHESIS`, as the design has no such macro. A
  build takes 60.6 to 62.1 and 52.3 to 54.2 s of CPU time (59.3 to 61.9 and 52.4 to 53.7 s before; 2 runs side by
  side on a busy machine). Of the 1,202 crossings that the real compiles of 650 random designs have, with macros
  of several texts in indexes, ranges, widths and overrides, all are listed; before, 31 were not. 72 rows stand
  for no compile (157 before).

  **Macros that not every compile has (#755).** Base 7f3b2ec (#737, #664 and the changes joined with them), on
  the whole repository of the design: every summary, node and edge is the same with and without `SYNTHESIS`,
  as the design has no such macro. A build takes 55.1 to 65.1 and 53.9 to 57.7 s of CPU time (55.8 to 64.6 and
  54.6 s before; 2 runs side by side on a busy machine).
  Of the 1,276 crossings that the real compiles of 600 random designs with such macros have, all are
  listed; before, 145 were not. 457 rows stand for no compile (327 before): 363 for two conditions that the
  `` `define `` directives keep apart, 83 for the branches of one macro in two modules, 11 for those of one in
  one module. 30,000 random texts keep all code that a compile reads; before, 202 of 6,000 did not.

  **Copies of vectors bit by bit (#664).** Base 5b593a4 (#723, #586 and the changes joined with them), on the
  whole repository of the design: the clock summary is the same with and without `SYNTHESIS`, with its
  uncapped rows and all counts. A build with the summary takes 53.1 and 43.5 s of CPU time (52.3 and 43.3 s
  before; 1 run beside each other on a busy machine), with the same memory. 1,000 small random designs with
  copies, concatenations and copies through ports have 3,810 real crossings, as a netlist of the same designs
  shows them: none is missing, and the false ones are 859 (1,477 before; 122 with one `assign` per bit in
  place of the copies).

  **Registers of another instance as drivers (#723).** Base 694e0ac (#735 and the changes joined with it),
  on the whole repository of the design: the clock summary is the same with and without `SYNTHESIS`. A build
  takes 52.3 to 60.0 and 45.7 s of CPU time (52.8 to 55.9 and 46.6 s before, on a busy machine), 1.5 s of
  it for looking at the ways into each crossing, with the same memory. 5,797 small random designs have no crossing that they
  do not have (35 before), and every crossing listed before that they do have is still listed.

  **Branches inside a statement (#737).** Base e1ef76e, on the whole repository of the design: every
  summary is the same with and without `SYNTHESIS`, as no statement of the design has a branch inside. A
  build takes 56.6 and 52.1 s of CPU time (56.8 and 49.8 s before, side by side on a busy machine). Of the
  1587 crossings that the real compiles of 700 random designs have, 10 are not listed; before, 307 were not.
  The 10 need a macro that a source defines only without another one. Of the 1160 crossings of 980 designs
  whose branches test the same macro again, all are listed; before, 417 were not.

  **Branches of a list without a comma between them (#735).** Base 7b3a41d, on the whole repository of the
  design: the clock summary is the same with and without `SYNTHESIS`. Without it, one file less is read
  with the branches of a compile without defines only. A build takes 68.6 and 56.9 s of CPU time on a busy
  machine (80.8 and 55.4 s before), with the same memory. 600 small random designs with such lists show the
  crossings of each compile that they were made from; before, 167 of 300 missed some.

  **`.*` beside connections by name (#720).** Base 2e1c2ba, on the whole repository of the design: the clock
  summary is the same with and without `SYNTHESIS`. The design has no `.*`, so it shows only that other
  designs are as before. A build takes 52.6 and 49.0 s of CPU time (54.3 and 51.0 s before). 700 small random
  designs list the crossings of the connections that they were made from; before, 237 of 300 did not.

  **Package variables in subroutines (#704).** Base d39d0b0 (#573): the clock summary and the RDC
  entries are the same in the four runs, and there is no new warning, as the packages of the design have no
  variables. The build takes 40.7 to 46.5 s of CPU time (35.0 to 46.2 s before), the clock summary 22.8 to
  24.4 s from the graph (22.3 to 27.7 s before) and 21.7 to 23.6 s from the database (18.8 to 24.4 s before; 3
  alternating runs on a busy machine).

  **Type parameters among the parameters (#586).** Base 694e0ac. On the SoC with its own SDC the clock
  summary is the same, with and without `SYNTHESIS`. It has no type parameter, and as many parameters as
  before.

  **Constants of packages as indices (#587).** Base: the change for a bus through one synchronizer per
  bit and the others joined with it. On the SoC with its own SDC the clock summary is the same, with and without
  `SYNTHESIS`.

  **Comments between the tokens (#588).** Base: the change for a bus through one synchronizer per bit
  and the others joined with it. On the SoC with its own SDC the clock summary is the same, with and
  without `SYNTHESIS`. 6 of its processes have better facts (an assignment in a `case` behind a
  comment is a copy, not logic), and 28 parameter defaults have lost the comments in them.

  **A bus through one synchronizer per bit (#570).** Base: the changes for interface ports (#572) and for
  register globs (#705). Five crossings go from `n_flop` to `multi_bit_n_flop`: `uart_rx_i`, `spi_miso_i`,
  `i2c_scl_i`, `i2c_sda_i` and `tdi_i`, all from the shift register of an FPGA timing harness, which stands in
  for 99 unrelated input pins. They are independent bits, so false alarms that the rule accepts. Unsynchronized,
  before and now: 337 and 350 without the SDC (8 of the 13 are the simulation branches of the first four), 219 and
  224 with `SYNTHESIS`, 313 and 318 with the SDC, 203 and 204 with both. With the SDC the
  list has one crossing more, `tdi_i`, which counted as synchronized between asynchronous clocks. No row goes, and the
  RDC counts are the same. The build with `SYNTHESIS` takes 25.0 to 30.0 s of CPU time (26.9 to 34.9 s before; 3 alternating runs on a busy
  machine). 1500 loops of eight one-bit synchronizers take 12.0 s (18.2 s before).

  **Constant indices of hierarchical names (#727).** Base: the changes of #721 and those joined with it. The
  clock summary is the same with and without `SYNTHESIS`, warnings included; the SoC names no
  element of an array or a loop. Small random designs name interfaces, instances and nets of arrays and
  loops by constants, parameters and genvars, inside a unit, from above and from below: 958 of them list
  the 1,967 crossings that an elaboration of their own expects, none missing and none too many.

  **Calls into an interface or a module (#721).** Base: the change for bound instances. The rows of the
  clock summary are the same with and without `SYNTHESIS`, and there is no new warning; the SoC has
  no interface. 1,081 small random designs whose modules use an interface by its tasks, functions and
  clocking block, half of them with the interface in a file of its own, list the 1,749 crossings
  that an elaboration of their own expects, none missing. One row is too many: the data nets of two
  instances of a module are one net there, as in the base.

  **Bound instances (#578).** Base: the change for like-named declarations. The SoC has no `bind`; the
  clock summary and the RDC entries are the same in the four runs, and there is no new warning. 2,744
  small random designs with 9,253 instances moved out of their modules into `bind` directives (by
  module, by path, by list, from other files) list the 4,467 crossings that an elaboration of their
  own expects, none missing and none too many.

  **Like-named declarations (follow-up to #571 and #572).** Base: the change for interface ports. The
  clock summary and the RDC entries are the same in the four runs, and there is no new warning.
  Small random designs that use the names of instances and interface ports again (as members,
  arguments, locals, genvars, parameters) list the same crossings as without that.

  **Waived registers of other bits (#722).** Base 5ccec14, on the whole repository of the design: the clock
  summary is the same with and without `SYNTHESIS`. A build takes 50.4 and 47.0 s of CPU time (50.2 and
  44.7 s before). Of 450 small random designs, whose false paths waive some of the flops behind a vector,
  102 list fewer crossings, all of them false; none loses one that its own bits give, and without
  the false paths all are as before.

  **Interface ports (#572).** Base: the change for the external names of VHDL (#571). The clock summary and
  the RDC entries are the same in the four runs, and there is no new warning. The design has no
  interface, so it shows only that other designs are as before. The build takes 29.9 to 40.6 s of
  CPU time (31.0 to 34.5 s before), the clock summary 19.3 to 22.1 s from the graph (19.0 to 21.2 s
  before) and 17.7 to 18.9 s from the database (16.5 to 21.8 s before; 3 alternating runs on a busy
  machine). Small random designs of interfaces list the crossings that their own elaboration gives.

  **External names of VHDL, and `force` (#571).** Base 0f5400a: the clock summary and the RDC entries
  are the same in the four runs, and there is no new warning. The design has no VHDL file, so it
  tells nothing about external names. Small random VHDL designs list the crossings that their own
  elaboration gives, and no other.

  **SystemVerilog hierarchical names (#571).** Base d39d0b0 (#573): the clock summary and the RDC
  entries are the same in the four runs, and there is no new warning. The design has 19 such nets, in
  the clock switch, the FIFO and testbenches. The build takes 36.4 to 43.0 s of CPU time (35.0 to 46.2 s
  before), the clock summary 24.3 to 25.4 s from the graph (22.3 to 27.7 s before) and 20.0 to 22.4 s from the
  database (18.8 to 24.4 s before; 3 alternating runs on a busy machine). Small random designs list the
  same crossings as the same design with ports.

  **SDC clocks on cells (#411).** Base 4c6a45b (#476): the clock summary is
  byte-identical in the four runs, as the SDC puts no clock on a cell, and the builds take the same
  CPU time (18 to 28 s before, 19 to 24 s now).

  **A synchronizer cell judged per use (#656).** One row changes in each run, in a small test
  file for the tool (`snitch_latch_repro.v`): its `sync2` was one `n_flop`, and is now four
  crossings, two right ones in one entry and two `logic_before_sync` (a latch and an AND gate in
  front). Every other row and the RDC entries are the same. The clock-domains summary takes
  10.3 s of CPU time instead of 6.6 s, and 11.2 s instead of 7.1 s with the SDC (base 1570797, with
  #476; medians of 5 alternating runs, busy machine): once a cell has to be split, the nets and crossings
  of the whole design are analysed a second time, so this depends on the size of the design and not
  on the number of cells. Of the 4 s, about 0.8 s are the net view with the cells split, 1 s
  the domains and crossings in it, 0.5 s the bits that are read, and 1.1 s the look at what the
  verdicts rest on, once in each pass. Without that file nothing is split, and it takes 7.1 s
  instead of 6.7 s. One cell used 2000 times takes 1.4 s instead of 0.4 s, 4000 times 3 to 4 s
  instead of 0.6 s.

  **Clock nets that `` `ifdef `` branches drive (#687, #689).** Base 2e1c2ba (with #705), the
  whole clone with its SDC files and library stubs: all summaries are byte-identical without and
  with `SYNTHESIS` (417 and 303 crossings, 10 and 11 reset crossings), and in a copy without any
  SDC file (1 469 and 963, 15 each). The clock gate and the clock mux of the SoC are written once
  per library, and give the same clock in each branch, so no further compile is analysed. The
  build takes 58.7 and 50.6 s of processor time, before 58.5 and 52.4 s, and 38.8 and 28.4 s
  without SDC, before 36.1 and 29.8 s. The library cells have an empty stub in one file and a
  model in another. If each stub counted as a clock of its own, there would be five further
  compiles, 74 rows more, which are false, and 217 s.

  **The clock bits of a register (#688).** Base 5cdb34c (with #685): the clock summary and all
  rows are byte-identical in the four runs. No clock pin of the design is on a bit of a vector.
  There is no further pass: the bits that are clocks are known since #661.

  **Synchronizers on the bits of a vector (#685).** Base 19ef35b (with #657): the clock summary
  and all rows are byte-identical in the four runs. Twelve summaries each, in turns on a busy
  machine: 11.7 s instead of 11.1 s on average, 9.8 s at best for both. There is no further pass.

  **Ties per instance (#657).** Base a5f97ed (with #658): the clock summary is byte-identical in
  the four runs. With the SDC, 11 nets are tied. The five modules with a tied port on some instances
  only are analysed per instance already. Finding them takes 0.01 s of a summary of about 12 s, and
  there is no further pass.

  **A module on a clock and on data (#658).** Base 4b37429 (with #656 and #476): the clock
  summary is byte-identical in the four runs, and takes the same CPU time within the noise.

  **Generate blocks, bits, `` `ifdef `` declarations and package tasks together (#476).** Base
  d80e832 (with #575, #576 and #632): the same 14 false crossings of `tb_mbist_tap.sv` are gone in
  each of the four runs as in the entry for references below (1256 to 1242, 802 to 788, 500 to 486
  and 314 to 300 suspects); domains, waived rows and `cdc_analysis` do not change. The builds take
  17 to 22 s of CPU time instead of 18 to 21.5 s. In 687 small random SV designs (nets, vectors and
  clock vectors of the same names in nested blocks, `` `ifdef `` declarations, functions, module and
  package tasks, instances; 407 have macros) none of the 5035 crossings is missing without a word:
  115 are at a process whose clock depends on the define, which `ambiguous_process_count` tells.
  Without macros, a design has as many false rows as the same one with a name of its own for each net.

  **`[cdc]` names and SDC conditions with the generate block (#476).** Base cb9c86f (the entry
  below): the clock summary is byte-identical in the four runs, as the SoC names no net in a block,
  and the builds take the same CPU time (16 to 18 s).

  **SDC names with the generate block (#476).** Base be3e873 (the entry below): the clock summary
  is byte-identical in the four runs, as the SDC names no net in a block, and the builds take the
  same CPU time (14 to 18 s). In small random designs (504 SV and 498 VHDL objects on the final
  code: nets of the same names in nested, unnamed and loop blocks, below instances in blocks), an
  object waives the crossings of the nets that its path names in the design, and no others.

  **References and generate blocks (#476).** Base 99b321c (the entry below): 14 false crossings
  are gone in each of the four runs (1256 to 1242, 802 to 788, 500 to 486 and 314 to 300 suspects),
  and no other row changes. All are in one testbench, `tb_mbist_tap.sv`, whose loops `g_core` and
  `g_cpu` declare seven nets of the same names each, on two clocks; the `min_confidence` of these
  clocks rises from 0.6 to 0.8. The builds take the same CPU time (14 to 18 s). In 982 small random
  designs (SV and VHDL, 277 of them with `` `ifdef `` declarations) no crossing is missing and none is false but for
  those `` `ifdef `` makes possible, and each row is that of the same design with a name of its own
  for every net; before, 246 of 310 were wrong and 131 of them missed a crossing.

  **SDC names and generate blocks (#476).** Base f49de5a (with #662): the clock summary is
  byte-identical in the four runs, as the SDC names no net in a block, and the builds take the
  same CPU time (14 to 18 s). 164 signals are in generate blocks. In 800 small random designs
  with registers of the same names in and outside blocks, 240 had a crossing waived that the SDC
  does not name; now none has.

  **The copies below an instance (#662).** Base 6a6f9bc (with #647): the clock summary is
  byte-identical in the four runs, also with four made-up false paths into the hierarchy, and the
  builds take the same CPU time (12 to 15 s). In small random designs in which one instance of a
  module ties two clocks together, 39 of 492 runs with a deep false path, tie or clock, or with no
  SDC path, missed a crossing; now none does.

  **Classic VHDL clock edges (#646).** The SoC has no VHDL: every row, count, domain and RDC
  entry is the same.

  **A gate of another clock (#625).** Four rows change in each run, one place under four tops:
  `.d_i(~pmu_cpu_clk_en)`, `multi_bit_n_flop` since #606, is an `n_flop`. The other bit of its
  register enables a gate of the launching `core_clk`. No row is added or gone. The count of
  unsynchronized rows falls by 12, or 4 with `-D SYNTHESIS`: two more rows per top are the
  simulation branch of the same synchronizer. With the SDC these are waived by the clock groups.
  The clock-domains summary takes 4.3 s instead of 3.9 s of CPU time (median of 5).

  **The clock among several edges (#631).** All SoC flops with an asynchronous reset name or
  test it plainly: the reports are byte for byte the same, and no process has an unclear clock.

  **VHDL library words, edge functions and targets (#624).** The SoC has no VHDL: every
  row, count, domain and RDC entry is the same.

  **A hold is no stage (#621).** Base #623, the four runs of #520: every row, stage
  count, domain and RDC entry is the same.

  **The index of an `assign` target is read (#623).** Base #622, the four runs of #520:
  every row, count, domain and RDC entry is the same.

  **A bit of a register as a reset (#622).** Base 1d951cf (with #606), the four runs of
  #520: 10 rows are new in each run, no row is gone and no other one changes. All 10 are
  launched by the input shift register of `ecp5_timing_harness`, whose bits are wired to the
  reset pins of the SoC (`.rst_n_i(in_sr[0])`). The domains and RDC entries are the same.

  **Members in parentheses are read (#620).** Base 1d951cf (with #606), the four runs of
  #520: every row, count, domain and RDC entry is the same, and so is every READS edge: no
  process there reads a net only in such a form.

  **User-defined primitives (#629).** Base 1d951cf (with #579), the four runs of
  #520: no source of the SoC declares a primitive, and every edge, crossing and
  summary is the same (nodes: see #579).

  **Positional connections that replace each other (#579).** Base 1d951cf, the four
  runs of #520: the SoC connects its instances by name and has no clock port with two
  nets of an `` `ifdef ``. Every edge, crossing and summary is the same. One node of
  the runs without defines has the new attr `branches`: `boot_rom.MEM_INIT_FILE`, a
  parameter in an `` `ifdef ``.

  **Attributes in positional connection lists (#577).** Base 30282f3 (with #569),
  the four runs of #520: the SoC has no such list, and every node, edge, crossing
  and summary is the same.

  **A bit select as the first positional connection (#569).** Base af9b93a (with
  #538), the four runs of #520: no instance of the SoC is written so, and every
  node, edge, crossing and summary is the same.

  **`undefineall (#538).** Base 1d951cf (with #606), the four runs of #520: no
  source of the SoC has the directive, and every node, edge, crossing and
  summary is the same.

  **An inverter is no glitch logic (#606).** Base e79d38a (with #520 and #574),
  the four runs of #520: no row is added or gone, and every count, the domains
  and the RDC entries are the same. 13 rows change in each run. Four, behind
  `.d_i(~pmu_cpu_clk_en)`, go from `logic_before_sync` to `multi_bit_n_flop`,
  which they also are without the `~`: a second bit of that register drives a
  clock gate, and the width rule (#548) counts it. Nine behind `.d_i(~en_b_q)`
  stay `logic_before_sync` and now name the latch and the logic in front of the
  inverter. The clock-domains payload grows by 11 to 12 tokens; the CDC report
  takes 2.8 s instead of 2.7 s of CPU time (median of 5).

  **Expressions on ports are followed (#520).** Base 8c954bf (with #519), four
  runs, without and with the sky130 SDC:

  | Run | suspects | unsynchronized | groups | clock-domains tokens |
  |---|---|---|---|---|
  | no SDC | 1199 -> 1246 | 312 -> 351 | 255 -> 263 | 19,607 -> 19,741 |
  | no SDC, `-D SYNTHESIS` | 771 -> 792 | 212 -> 225 | 193 -> 197 | 18,741 -> 18,776 |
  | SDC | 463 -> 502 | 288 -> 327 | 133 -> 139 | 30,710 -> 30,750 |
  | SDC, `-D SYNTHESIS` | 295 -> 308 | 196 -> 209 | 97 -> 99 | 29,607 -> 29,676 |

  No crossing is gone; the domains and the RDC entries are the same. The 47 new
  rows (21 with `-D SYNTHESIS`) come from three places: the data of an async FIFO
  behind a select with a package constant (`async_fifo`, 8 rows), and two
  synchronizers fed by `~x` (`logic_before_sync`). All of them are also found by
  the base when these connections are written as assigns. Two rows change their
  reason from `logic_before_sync` to `logic_in_chain`. The first `update` of a base
  database gives the build's rows. Four builds and reports take 44.1 s -> 46.0 s
  (median of 3; the runs of each spread over 3 s and 7 s).

  **VHDL selects in port maps are copies (#574).** The SoC has no VHDL file, so
  nothing changes.

  **`update` follows parameter overrides into instance arrays (#540).** Same base
  and exclusions as for #512. None of the 306 instances of the SoC is an array, so
  this costs an `update` one query; every row, the 3 572 references resolved again
  for an edit of one file and the times are as before.

  **`update` follows a reordered filelist (#581).** The 98 files of `rtl/` in one
  filelist, 7 545 nodes / 20 709 edges. After a comment in the filelist an `update`
  takes 0.2 s as before, and a second one now finds nothing to do. After two files
  swapped places it takes 2.8 s (all files linked again, none parsed) against 4.1 s
  for a `build`, and every row is the build's. Without a filelist nothing changes.

  **A header in like-named modules (#512).** Base 69430d8, without `pnr/`,
  `micro_p/`, `sim/` and `slpp_all/`, no defines and `-D SYNTHESIS`. Seven module
  names of the SoC are defined twice, but no two of those modules share a header,
  so every row of every table is byte-identical to the base's (1 199 / 312 and
  771 / 212 crossings / unsynchronized). The link takes 0.9 s as before, and an
  `update` 0.8 s for a comment and 5.5 s for a logic edit of one file, as before.

  **Concurrent VHDL registers are clocked (#519).** The SoC has no VHDL file, so
  nothing changes.

  **`update` follows headers that are no source files (#543).** Base 7490c44
  with #495, measured as for #497: every row of every table is byte-identical to
  the base's, as the SoC has no `` `include `` at all. The cost shows in a
  synthetic design of 1 000 files that each splice 20 headers of 20 directories
  and name one that is missing: an `update` without a change takes about 0.9 to
  1.0 s instead of 0.7 to 0.8 s, and the build is as fast within the noise.

**An earlier 3-task run reported 67.9%.** That set contained none of the
questions grep wins. Adding one `port-map` task moved the headline from 67.9%
to 51.6% — a 16-point swing from a single task. Treat any figure from this tier
as a property of the task list first and the tool second.

### Re-measured 2026-12-19: clock-domains after #180 and #190

Claude Code 2.1.353, `claude-opus-5`, `--max-turns 12`,
`claude_verilog_test@4f243795`. **Not comparable row by row with the table
above:** the design has grown from 84 to 171 indexed HDL files, and
`cdc_2ff_sync` is now `cdc_sync`, so that name was swapped in a copy of the task
list. Regime A also needs `--exclude '.claude/**'` when the checkout holds agent
worktrees, which are full copies of the RTL.

**The clock-domains task**, hdl-kgraph at 5880313 (includes PRs #191 and #192),
no defines, median (range) of 4 runs per arm:

| | graph | no-graph | saved |
|---|---|---|---|
| wall clock | 51.7 s (37.7–59.4) | 49.3 s (33.7–56.1) | **-4.9%** |
| billable tokens (in+out) | 3 851 | 3 589 | **-7.3%** |
| cost (list price) | $0.72 | $0.40 | **-81%** |

**The answers are now right, and the graph does not win.** All 4 graph runs kept
`core_clk` and `cpu_core_clk` apart and reported crossings between them. Time
and tokens are within the run-to-run spread; cost was higher for the graph in
every pair. The 4 pairs come from two sessions on the same database: a usage
limit stopped the first after one valid pair, so three more were run later.

**A faster result was discarded because it was wrong.** The same task at 5e32142,
before #192, measured +63.3% wall clock and +64.3% tokens. All 4 of those graph
answers merged the two clocks, because a testbench tying both clock ports of
`soc_mbist` to one net leaked into `soc_top`. This tier measures cost only, so
read the answers before quoting a saving.

What the fix changed on this design, `tb/` included:

| | 5e32142 | 5880313 | 5880313, `-D SYNTHESIS` |
|---|---|---|---|
| `core_clk` / `cpu_core_clk` | **merged** | separate | separate |
| suspects on `cpu_iso_clamp_q` | 0 | 8 | 4 |
| suspects / distinct sites | 154 / 51 | 610 / 57 | 270 / 33 |
| `unsynchronized_count` | n/a | 407 | 67 |
| tier-1 graph tokens (grep: 22 160) | 13 024 | 25 987 | 22 402 |
| tier-1 saved | 41.2% | **-17.3%** | -1.1% |

The output grew because four tops instantiate `soc_top` and every crossing is
listed once per top; #193 tracks grouping them. `-D SYNTHESIS` drops the
simulation-only `cdc_sync` branch, but it also turns off both-branches mode, so
code behind other undefined names (here `SRAM_SKY130`) is no longer indexed. The
live A/B was not run with it.

**The other three tasks**, measured once at 5e32142, median of 4 runs per arm:

| task | graph wall | grep wall | time | tokens | cost |
|---|---|---|---|---|---|
| who instantiates `cdc_sync` | 11.8 s | 27.2 s | **+56.4%** | +54.3% | +34.1% |
| impact of changing `apb4_register_bank` | 12.7 s | 33.6 s | **+62.1%** | +63.4% | +50.4% |
| ports/params of `apb4_register_bank` | 16.5 s | 14.8 s | **-11.4%** | -17.0% | -21.3% |

No four-task headline is given, because the rows come from two versions.

### Live re-run after #193

Same task, model, turn limit and design commit as above, hdl-kgraph at 90f1135,
built with `-D SYNTHESIS`. Median (range) of 4 runs per arm, all 8 valid, $4.43
in total:

| | graph | no-graph | saved |
|---|---|---|---|
| wall clock | 48.8 s (34.9–62.7) | 64.1 s (47.8–78.9) | +23.8% |
| billable tokens (in+out) | 3 620 | 4 739 | +23.6% |
| turns | 5.5 | 12.5 | +56% |
| cost (list price) | $0.65 | $0.45 | **-45%** |

- **No speedup is claimed.** The graph was faster in 2 of 4 pairs, and the
  ranges overlap.
- **The graph costs more.** It did in all 4 pairs. Graph runs wrote about twice
  as many prompt-cache tokens (44–60 k vs 22–31 k), which fits the size of the
  `clock_domains` answer.
- **Not a clean before/after for #193.** The previous run had no defines, so the
  move from -81% to -45% mixes the grouping with the smaller `SYNTHESIS` graph.
- **Accuracy.** All 4 graph answers kept `core_clk` and `cpu_core_clk` apart and
  named the clocks on both sides of `u_cpu_axi_cdc`. One said that block holds 4
  `cdc_gray_fifo`s; it holds 5, and the tool lists 4 paths per entry (#197).

**The unsynchronized list, checked against the RTL.** The agents questioned two
kinds of entry, and only one is a tool error:

- `pll_m_*` / `pll2_m_*` (8 of 20 entries) are **false positives**. The clock is
  copied by a plain `assign ref_clk_o = ref_clk_w;`, which the analysis does not
  follow (#198).
- `timer_irq` is **reported correctly**, although three graph answers suspected
  or called it a false positive. `timer` drives it with
  `assign irq_o = irq_en & irq_pending_q;`, so unregistered logic sits in front
  of the synchronizer and can glitch. The similar `pmu_cpu_iso_en` comes straight
  from a register and is recognized.

### Reliability: 2 of 16 graph runs lost their MCP server

Two `who-instantiates` repetitions started with no connected `hdl-kgraph`
server and answered by grepping. They are **excluded**, not counted: a graph
run that never reached the graph is a control run wearing the wrong label, and
counting it would have dragged the graph arm's cost toward the control's while
looking like a legitimate sample.

That is a ~12% transient failure rate on MCP server startup under repeated
back-to-back spawns, worth knowing before wiring the server into a workflow.
The `who-instantiates` medians above therefore rest on n=2, not n=4.

**Live re-runs after #181: 0 of 27.** Every graph run on 2026-12-19 reported the
server `connected` (16 in the four-task run, 11 in the clock-domains re-runs,
three of which then stopped on an account usage limit). At the old ~12% rate, 27
clean runs would still happen by chance about 1 time in 32, so this is strong
evidence rather than proof.

**Follow-up (#181): startup measured in isolation.** This measures the server
itself: a script spawns `hdl-kgraph serve --mcp`
over stdio, sends raw JSON-RPC `initialize` + `tools/list`, and records the time
from process start to the tool list and any failure. Linux container, 4 cores,
the fixture-corpus database, `main` before the fix vs. the #181 branch:

| Scenario | before p50 / p95 | after p50 / p95 | failures before → after |
|---|---|---|---|
| 100 sequential spawns | 950 / 1131 ms | 839 / 1127 ms | 0/100 → 0/100 |
| 64 spawns, 8 at a time | 2146 / 2530 ms | 1830 / 2289 ms | 0/64 → 0/64 |
| PyPI unreachable, 10 sequential | 3023 / 3099 ms | 848 / 960 ms | 0/10 → 0/10 |
| PyPI unreachable, 16 spawns, 8 at a time | 4116 / 4846 ms | 2186 / 3409 ms | 0/16 → 0/16 |
| database locked by a writer at startup | stalls 5 s, then exits (traceback) | 805 ms handshake; tool call reports "busy … retry shortly" | 1/1 → 0/1 |
| `--db` not built yet | exits before the handshake | handshake; tool call reports "not found" | 1/1 → 0/1 |

("PyPI unreachable": a local proxy that accepts and never answers, with a cold
fastmcp cache.) No handshake failure reproduced in the normal case, so the
original ~12% is **not reproduced locally**. What the measurements do show:

- **fastmcp's banner ran a blocking PyPI update check before the stdio
  transport started** — +2.2 s per spawn when PyPI is unreachable (a failed
  check caches nothing, so *every* spawn pays it), otherwise once per 12 h.
  `serve` now turns the banner and the check off.
- **Startup touched the database.** A schema check before the handshake
  turned a locked database into a 5 s stall and a crash, and a missing one
  into an exit. Both are now tool errors on a running server.
- **The CLI imported networkx and the build pipeline before serving** (~0.15 s
  of the ~0.95 s). Subcommands now load lazily and the server defers the graph
  stack to the first call. What remains (~0.6 s) is importing fastmcp/mcp.

Remaining hypotheses for the live 2/16: Claude Code starts MCP servers alongside
the session, and a server still connecting when the session's `init` event is
emitted shows as not `connected` — a ~1 s handshake made slower by CPU
contention or a cold update check would race that. Tier 3 now records the
status Claude Code reported (`pending` vs `failed`) in the rejected run's note,
so the next live run can tell a slow start from a crash.

### Tier 1 overstates what a live agent actually saves

This is the most important number in this document. Tier 1 puts the saving at
**97.7%**; the live A/B measures **47–52%**. Tier 1 is not wrong, but it answers
a different question, and the gap is structural:

- Tier 1's baseline reads **whole files** for every grep hit, because that is
  what the `Read` tool does. A real agent is cleverer — it greps with context
  lines, reads selectively, and stops as soon as it can answer.
- Tier 1 has no turn budget. The live runs are capped at 12 turns, which bounds
  how much the control arm can flail.
- Tier 1 counts the evidence text; the live runs put tool results in the
  **prompt cache**, so the cost shows up in `cache_creation`/`cache_read`, not
  in billable input tokens.

**Treat tier 1 as an upper bound on the saving, not a prediction of it.** It
measures the cost of the evidence a question needs under a stated policy. Only
tier 3 measures what an agent spends.

### Where the graph lost, live

On "what are the clock domains, and which signals cross between them", the
graph arm was **8% slower** (46.1 s vs 42.7 s). It made 5 graph tool calls and
ran 10 turns — having the graph invited it to explore rather than settle.
It was still ~20% cheaper, but wall-clock went the wrong way. One task out of
three, measured twice.

### Answer quality was equivalent

On the `cdc_2ff_sync` question both arms returned the *same* answer — 3 parent
modules, 9 instances, correct files. The graph arm added the confidence score
(0.8, name-matched rather than elaborated); the grep arm independently noticed
that the sky130 sv2v netlist is stale and missing an instance. Neither arm was
wrong, and the no-graph answer was arguably richer. **The graph bought speed
and cost here, not correctness** — on questions grep can answer at all, which
is exactly what `bench fidelity` exists to bound.

**n = 2 per arm per task.** That is a spread, not a measurement. Run more
repetitions before quoting any of this as a property of the tool.
