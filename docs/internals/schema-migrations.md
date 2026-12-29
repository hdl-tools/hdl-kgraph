# SQLite schema migrations

The on-disk SQLite database (`.hdl-kgraph/graph.db`) is a **derived cache** of
the knowledge graph: everything in it can be regenerated from the HDL sources by
`hdl-kgraph build`. Its layout is versioned by `SCHEMA_VERSION`
(`storage/sqlite_store.py`), bumped whenever the tables, columns, or indices
change.

For a small design, regenerating the cache on a version bump is cheap. For a
large design the cache *is* the expensive artifact (a full re-parse + re-link can
take minutes), so a tool upgrade that bumped the schema used to be a multi-minute
wall. The **migration ladder** removes that wall for the common case where the
schema change is purely additive.

## How it works

`SqliteStore.migrate()` runs at the start of `update`/`watch`, before the
database is read:

1. It reads the stored `schema_version`.
2. If it already matches `SCHEMA_VERSION`, it is a no-op (`"current"`).
3. Otherwise it looks for a **contiguous chain** of registered steps
   (`_MIGRATIONS`, keyed `from_version -> (to_version, fn)`) from the stored
   version up to `SCHEMA_VERSION`.
4. If a full chain exists *and* the persisted IR encoding is compatible (see
   below), it runs the steps in one transaction, stamps the new version, and
   reports `"migrated"`. The subsequent `update` then proceeds incrementally —
   re-parsing only the edited files.
5. If there is **no** registered path (a gap in the ladder), or the IR encoding
   changed, it leaves the database untouched and reports `"rebuild"`; `update`
   falls back to a full `build`, exactly as before.

Read-only commands (`query`, `status`, `tree`, …) are **not** migrated in place —
they stay read-only and still refuse a mismatched database with a clear message
until the next `update`/`watch` migrates it.

Since #526 the first `update` by another version of the tool is a full rebuild,
whatever the schema (see [below](#the-tool-that-wrote-the-database-needs-no-bump-526)).
A step that is registered therefore no longer saves `update` that rebuild. No
step leads to the present version, so nothing changes for a database that exists.

## What may be registered as a migration

A step may be registered **only if an older database can be brought forward
without re-deriving data**. Concretely, additive DDL whose new state the reader
already treats as optional:

- ✅ `v7 → v8`: create the `summaries` table. It is created empty; until the next
  build/update repopulates it, readers fall back to computing each summary from
  the graph — the same path a genuinely pre-v8 database already takes — so the
  result stays correct.
- ❌ A table the linker depends on for **correctness** (e.g. `ref_index`, which
  the incremental linker reads to find affected references) cannot be created
  empty — an empty index would silently produce a wrong graph. Such a transition
  is deliberately left unregistered, so it routes to a full rebuild.
- ❌ `v9 → v10` (#170): SV `modport`s and the recognised `PROTOCOL` nodes /
  `SPEAKS_PROTOCOL` edges are emitted in **pass 1**, so they live in the stored
  per-file IR blobs. An older blob lacks them and a reused (clean) unit would
  re-link without them, so only a re-parse is correct: the step is left
  unregistered and every pre-v10 database routes to a full rebuild.
- ❌ `v10 → v11` (#446): `nodes` and `edges` gain a `unit` column (the
  compilation unit whose IR produced the row, apart from its `file`: a node a
  header splices into its includer has the header as `file` and the includer
  as `unit`), and `file_irs` gains `macro_deps` (the macros each unit tested
  with `` `ifdef `` / `` `ifndef `` / `` `elsif `` and expanded without
  defining them). `update` reads both for correctness: it selects a re-parsed
  unit's nodes by `unit`, and re-parses a stored unit whose `macro_deps` no
  longer hold. Neither can be filled in without re-parsing (an older row does
  not say which unit produced it), so the step is left unregistered and a v10
  database does one full rebuild on its first `update`. `IR_CODEC_VERSION`
  stays put: the IR blobs are unchanged.

### Additive pass-1 facts that need no bump (#190)

Not every change to what pass 1 records needs a version step. #190 added
register-transfer facts to SV `PROCESS` attrs (`assigns`, `cond_reads`) and
declaration attributes to `SIGNAL` attrs, read only by the CDC synchronizer
classifier. An older IR blob simply lacks them, and the classifier treats a
SystemVerilog process without facts as *unknown* — no structural verdict and
no name/attribute hint — so a stale blob can only make a crossing read as
unsynchronized, never as synchronized. That is the same "conservatively
stale" argument as #180's summary-only change, and unlike v9→v10, where a
missing pass-1 fact made a reused unit silently wrong. So `SCHEMA_VERSION`
and `IR_CODEC_VERSION` stay put and no full rebuild is forced: `update`
re-parses what changed, and a one-off `build` refreshes the rest.

### Summary payload shape changes that need no bump (#193)

#193 regrouped the stored `clock_domains` summary (one entry per CDC site and
per clock-net declaration, new counts, a `conditional` mark). No table, column
or IR encoding changed, and the `conditional` stamp it reads was already
recorded by pass 1. Summaries are recomputed by every `build` and by every
`update` that finds a change, and every reader tolerates the older shape (`query cdc` falls back to
`reader_instance`; `mental_model`, `review` and `analyze` default the new
counts), so a summary from an older build is only less compact and counts the
`` `ifdef `` alternatives as unsynchronized — conservative. `SCHEMA_VERSION`
stays put; rebuild once for the grouped report.

### Whole-net copy facts that need no bump (#198)

#198 added `net_aliases` (and `cond_generate`) to SV continuous-assign
`PROCESS` attrs in pass 1, and `cond_generate` to `INSTANCE` nodes inside an
`if`/`case` generate, read only by the clock aliasing. An older IR blob
lacks them, and the aliasing then simply does not follow that assign — which
is the pre-#198 behaviour: a clock copied through it stays split into two
domains and the crossing stays reported. A stale blob can only over-report,
never hide a crossing, so `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.
`update` re-parses what changed; run one full `build` to pick up the copies in
the files it does not touch.

### Clock pairs and chosen instance paths need no bump (#196/#197)

#196/#197 added optional keys to the stored `clock_domains` entries
(`clock_pairs`, `clock_pairs_truncated`, `instances_truncated`) and changed
which paths `instances` lists. No table, column or IR encoding changed. The
configured tops (`[build].top`) the selection prefers are written to a new
`meta` key, `top`, after every build and update; a database without it (an
older one, or a merged one) reads as having no configured top, exactly what
such a build used. Readers treat every new key as optional (`query cdc`
prints the clock pairs and the truncation mark only when present), so a
summary from an older build only lacks the pairs and lists its first paths.
`SCHEMA_VERSION` stays put; rebuild once for the new fields.

### Reset grouping and subsystem net classes need no bump (#201)

#201 runs reset grouping through the clocks' per-instance alias resolution and
whole-net copy following, and classifies the `subsystems` shared nets by the
resolved clock / reset views. The reset tree is not persisted: `query
reset-tree` and the `mental_model` resets section recompute it from SQLite on
every read, so an existing database reports the resolved groups at once (the
`instance_count` / `instances` keys it adds are read as optional). The stored
`subsystems` summary keeps its shape; only which relations are `connected`,
`shared_clock` or `shared_reset` changes, and it is recomputed by every build
and every `update` that finds a change. No table, column or IR encoding
changed, and the facts both read (`net_aliases`, `cond_generate`) date from
#198. `SCHEMA_VERSION` stays put; rebuild once to refresh `subsystems`.

### Unsynchronized reasons need no bump (#203)

#203 added optional keys to the stored `clock_domains` entries whose
`synchronizer` is `null` (`why`, and `via` naming a process).
They are derived from the pass-1 facts #190 already records; no table, column
or IR encoding changed. A summary from an older build only lacks the keys:
`query cdc` then prints a bare `UNSYNCHRONIZED`, as before. An older IR blob
without transfer facts yields the `unknown` reason, never a synchronizer.
`SCHEMA_VERSION` stays put; rebuild once for the reasons.

### Omitted default keys and the listing order need no bump (#207)

#207 stores the `clock_domains` entries without the keys that hold their
default (`scope`, `conditional`, `declared_safe` on CDC entries; `collapsed`,
`instance_count`, `instances` and an `aliases` equal to `[clock]` on domains),
reorders the capped CDC list (counted unsynchronized entries, then
synchronized, then the not-counted `` `ifdef `` alternatives), and adds
`cdc_suspects_truncated` / `cdc_suppressed_truncated`, present only when a
list is cut. No table, column or IR encoding changed and every count is the
same. Every reader reads the keys with their default (`query cdc`,
`query clock-domains`, `mental_model`, `review`), so it reads an older
summary, with the keys spelled out, exactly as it reads a new one: only the
listing order and the truncation mark differ. `SCHEMA_VERSION` stays put;
rebuild once for the smaller payload.

### Asynchronous clock groups need no bump (#276)

#276 lists the unsynchronized crossings an SDC `set_clock_groups` or
clock-to-clock `set_false_path` covers, with an optional `declared_async`
key appended to their `cdc_suspects` / `rdc_crossings` entries, and records
the `[cdc] async_groups` mode in a new `cdc_async_groups` meta key (absent:
the default, `"synchronized"`). No table, column or IR encoding changed.
A summary from an older build reads as before (no key, the crossings in
`cdc_suppressed`); `update` recomputes the summaries only on a file or
`[cdc]` change, so rebuild once for the new split. `SCHEMA_VERSION` stays
put.

### The `[cdc] reset_reads` mode needs no bump (#820)

#820 records the `[cdc] reset_reads` mode in a new `cdc_reset_reads` meta
key (absent or unknown: the default, `"cdc"`, which lists as before). No
table, column, payload key or IR encoding changed, and a build with the
default stores the same summaries as before: the mode joins the summary
inputs only when it is not the default, so `update` keeps an older
database's summaries. `SCHEMA_VERSION` stays put.

### Half false paths need no bump (#280)

#280 stores a `set_false_path` with only one of `-setup` / `-hold` (or
`-rise` / `-fall`) with an optional `check` (`"setup"` / `"hold"`) or
`transition` (`"rise"` / `"fall"`) key on its TIMING_CONSTRAINT attrs,
present only then, so every other node is encoded as before. The CDC and
RDC analyses skip such a false path. An older graph has no key and reads
as before (the false path counts in full); an SDC file is re-parsed on
change, so touch it or rebuild once for the new reading. No table,
column or payload key changed. `SCHEMA_VERSION` stays put.

### One-edge false-path objects need no bump (#297)

#297 lists the objects a TIMING_CONSTRAINT names through `-rise_from` /
`-fall_from` / `-rise_to` / `-fall_to` / `-rise_through` /
`-fall_through` under optional `rise_<role>` / `fall_<role>` keys of its
attrs, besides the `from` / `to` / `through` lists they are in as before;
the keys are present only then. `-rise_through` / `-fall_through` objects
were not read at all and now are, as `through` objects with their CONSTRAINS
edges. An older graph has no key and reads every object as covering both
edges, as before; an SDC file is re-parsed on change, so touch it or
rebuild once for the new reading. No table, column or payload key
changed. `SCHEMA_VERSION` stays put.

### Register-name false path objects need no bump (#316)

#316 resolves a `set_false_path` `-from` / `-to` `get_cells` / `get_pins`
object naming a synthesized register (`a_q_reg`, `u0/a_q_reg/D`) to the
net `a_q`, with a CONSTRAINS edge whose `query` attr is the new value
`registers` (its `pattern` is the object as written). Such an object had
no edge before, so every existing edge is stored as before. An older graph
has none and reads the object as matching no net; an SDC file's refs are
re-resolved on every `update`, so the next `update` or a rebuild reads it.
No table, column, payload key or IR encoding changed. `SCHEMA_VERSION`
stays put.

### Repeated `-through` options need no bump (#314)

#314 keeps a `set_false_path`'s `-through` options apart in an optional
`through_groups` key of its TIMING_CONSTRAINT attrs (one list of patterns
per `-through` / `-rise_through` / `-fall_through` option, in order),
present only when there are several, so every other node is encoded as
before. An older graph has no key and reads all `-through` objects as one
option; an SDC file is re-parsed on change, so touch it or rebuild once
for the new reading. The clock payload's `unmatched_names` gains a
`sdc_undecided_false_path` source, present only when such an entry
exists. No table, column or IR encoding changed. `SCHEMA_VERSION` stays
put.

### SDC port-existence guards need no bump (#283)

#283 reads the SDC commands under `if {[llength [get_ports -quiet NAME]] >
0}` with two optional node attrs, `guard` on a CLOCK / TIMING_CONSTRAINT and
`group_guards` on a `set_clock_groups` (absent: unguarded, as every node of
an older build), and adds a `sdc_guard` source to the clock payload's
`unmatched_names` entries. The guard is decided by the analysis, from the
stored nodes, so nothing is resolved in pass 2. No table, column or IR
encoding changed: an older build reads as before (the guarded commands are
simply absent, as they were skipped). `SCHEMA_VERSION` stays put; rebuild
once to read the guarded commands.

### Wider SDC existence guards need no bump (#295)

#295 widens the #283 `guard` / `group_guards` node attrs: an object may
carry `negate: true`, its `query` may be `nets` / `pins`, and an item may be
`{any: [guard, ...]}`. A `sdc_guard` entry of the clock payload's
`unmatched_names` may carry `negate: true`, appended last. An older build
has none of these (the commands they guard were skipped), so it reads as
before. The CLOCKED_BY `sdc_create_clock` promotion now reads the configured
tops, which are already part of the incremental-reuse fingerprint. No
table, column or IR encoding changed: `SCHEMA_VERSION` stays put; rebuild
once to read the newly guarded commands.

### SDC expansion gaps need no bump (#296)

#296 changes which SDC objects expand a module per instance (an object
under a failed guard no longer does; a net-tying `set_case_analysis` with
an instance path now does), which copies such a case analysis ties, and
which CLOCKED_BY edges the `sdc_create_clock` evidence promotes. All of it
is decided at analysis / link time from the stored nodes and edges. No
table, column, IR encoding or payload key changed (`static_nets` may name
a per-instance copy, `top.u0.sel`). `SCHEMA_VERSION` stays put; rebuild
once for the new reading.

### Folded domain entries need no bump (#210)

#210 folds the per-top copies of one clock into one `domains` entry, whose
`declarations` list replaces its `qualified_name` / `file` / `line` (and the
per-copy `instance_count` / `instances`). It is a shape of the stored JSON
summary only: no table, column or IR encoding changed, and every count is the
same (`domain_instance_count` sums the declarations). The readers accept both
shapes — `query clock-domains` prints the declarations of a folded entry and
an older entry as before; `review` and `mental_model` read a folded entry
through `summary.unfold_domains`, so an older summary reads exactly as a new
one. `SCHEMA_VERSION` stays put; rebuild once for the folded payload.

### Reset classification by structure and skipped processes need no bump (#212)

#212 changes which `RESETS` / `CLOCKED_BY` refs pass 1 emits for a
multi-edge SV `always` (the outermost `if` chain marks the async resets, and
the reset name rule allows `rst_<word>_n`), and adds two optional keys to the
stored `clock_domains` summary (`ambiguous_process_count`,
`ambiguous_processes`) with a new `cdc_analysis` value, `"partial"`. No
table, column or IR encoding changed. An older IR blob keeps its old refs:
a reset it misread stays a second clock candidate, so the process is
ambiguous — which the analysis now *reports* (`"partial"`, with the process
named) instead of hiding. A stale blob can therefore only under-report in
a way the payload says, never claim `"complete"` for a process it skipped.
Readers default the new keys to `0` / absent and treat any `cdc_analysis`
other than `"complete"` as incomplete. `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put; `update` re-parses what changed, and one full
`build` reclassifies the rest.

### Gated-clock facts need no bump (#216)

#216 adds `gate_terms` (``[[lhs, [terms]], ...]``) to SV continuous-assign
`PROCESS` attrs in pass 1 and an optional `gated` list to the stored
`clock_domains` entries. No table, column or IR encoding changed. An older IR
blob lacks the facts, and the clock analysis then joins no gated clock to its
source — the pre-#216 behaviour: the gated clock stays its own domain and its
crossings with the source stay reported. A stale blob can only over-report,
never hide a crossing. Readers treat `gated` as optional (`query
clock-domains` prints it only when present). `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put; `update` re-parses what changed, and one full
`build` picks up the gates in the files it does not touch.

### The `[cdc] quasi_static` list needs no bump (#827)

#827 records the `[cdc] quasi_static` patterns in a new `cdc_quasi_static`
meta key (absent: none) and appends optional keys, present only when the list
marks a crossing: `quasi_static: true` on a `cdc_suspects` entry and
`quasi_static_count` last in the `clock_domains` summary, plus `unmatched_names`
entries of a new `source: "quasi_static"`. No table, column or IR encoding
changed, and a build without the list stores the same summaries as before: the
list joins the summary inputs only when it is not empty, so `update` keeps an
older database's summaries. `SCHEMA_VERSION` stays put.

### Tied clock-mux facts need no bump (#819)

#819 adds `mux_terms` (``[[lhs, select, value, picked, other], ...]``) to SV
continuous-assign and `wire`-initialiser PROCESS attrs, present only for a
`?:` of two bare names, so every other node is encoded as before. The CDC
analysis reads them only where a `set_case_analysis` ties the select; the
stored `clock_domains` summary gains no key (the mux is one more `gated` row).
An older IR blob has no facts: the mux output stays its own domain, the
pre-#819 behaviour, which can only over-report a crossing, never hide one.
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put; `update` re-parses what
changed, and one full `build` picks up the muxes in the files it does not touch.

### The `[cdc] clock_cells` list needs no bump (#819)

The second part of #819 records the `[cdc] clock_cells` entries in a new
`cdc_clock_cells` meta key (JSON `[[cell, clock_in, clock_out], ...]`; absent:
none). A declared cell's output is one more `gated` row, and an entry that
passes no clock adds an `unmatched_names` entry of a new `source:
"clock_cells"`. No table, column, payload key or IR encoding changed, and a build
without the list stores the same summaries as before: the list joins the summary
inputs only when it is not empty, so `update` keeps an older database's
summaries. `SCHEMA_VERSION` stays put.

### Reset-domain data paths need no bump (#823)

#823 appends `rdc_data_count`, `rdc_data_crossings` and, on a cut list,
`rdc_data_crossings_truncated` after the other `rdc_*` keys of the
`clock_domains` summary, present only when some pair of registers is found,
so a design with none stores the same summary as before. They are computed
from the RDC index both builders already have; no table, column, meta key or
IR encoding changed, and `SCHEMA_VERSION` stays put. A database built before
lists none until its summaries are recomputed (`update` of any file, or
`build`).

### Generate scopes in the hierarchy tree need no bump (#826)

#826 appends `scope` and `conditional` to `get_hierarchy` / `tree --json` nodes,
present only when not `null` / `false`, so a tree without generate blocks is
byte-identical. With `--enrich`, the slang overlay may now stamp
`elaborated_count: 0` on an instance in a generate branch not taken, and it
matches instances by generate scope, so a design whose same-named instances
used to share copies gets fewer `elab:` nodes and discrepancies. No table,
column or IR encoding changed; `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put,
and a new `build --enrich` re-runs the overlay.

### CDC source and destination registers need no bump (#824)

#824 appends `source_registers` and `destination_registers` (with
`source_register_count` / `destination_register_count` past 5) to `cdc_suspects`
and `cdc_suppressed` entries, last and present only when not empty. They are
computed from the facts the classifier already reads (the `assigns` of each
process), so no table, column or IR encoding changed, and every other key of a
stored summary is byte-identical. `SCHEMA_VERSION` stays put; an older
database's stored summary has no such keys until `update` or `build` recomputes
it.

### The RDC data-path qualifier needs no bump (#823)

A follow-up of #823 appends `qualifier` to `rdc_data_crossings` entries, last
and present only when one is found, so an entry without one is byte-identical.
It reads the condition facts the classifier already has; no table, column,
meta key or IR encoding changed. `SCHEMA_VERSION` stays put.

### The `[rdc] implies` list needs no bump (#823)

The last part of #823 records the `[rdc] implies` pairs in a new `rdc_implies`
meta key (JSON `[[reset, implied reset], ...]`; absent: none). A declaration
hides `rdc_data_crossings` entries, counted in `rdc_data_implied_count`, appended
after the other `rdc_data_*` keys and present only when above 0, and a pattern
that matches no net adds an `unmatched_names` entry of a new `source:
"rdc_implies"`. No table, column or IR encoding changed, and a build without the
list stores the same summaries as before: the list joins the summary inputs only
when it is not empty, so `update` keeps an older database's summaries.
`SCHEMA_VERSION` stays put.

### Bus-protocol reset names need no bump (#226)

#226 widens the reset name rule (`presetn`, `hresetn`, `prst_n`, ...), which
changes which `RESETS` refs pass 1 emits and which names it records in a
process's `cond_reads`. No table, column, payload key or IR encoding changed.
An older IR blob keeps its old refs: such a reset stays unrecognised there —
the pre-#226 behaviour, which can only over-report a crossing, never hide
one. `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put; `update` re-parses
what changed, and one full `build` reclassifies the rest.

### Clock-gate enables at depth need no bump (#227)

#227 narrows the clock network the CDC bridge caps to the nets that carry a
clock (a gate's enables and AND-OR selects no longer count) and adds one
optional key to the stored `clock_domains` summary, `clock_capped_count`,
present only when above 0. No table, column or IR encoding changed: the
analysis reads the #216 `gate_terms` facts already stored. An older IR blob
without them leaves every gate term on the clock network — the pre-#227
behaviour, whose cut crossings the new count now reports. Readers default
the key to absent (`query cdc` prints its note only when present).
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put; rebuild for the new
crossings.

### Case-analysis ties need no bump (#222)

#222 makes the SDC pass 1 record `set_case_analysis` as a
`TIMING_CONSTRAINT` (`set_type: "case_analysis"`, `value`) with CONSTRAINS
refs, resolves `get_nets` queries (by the leaf name, like `get_pins`), and
adds optional keys to the stored `clock_domains` summary (`static_net_count`,
`static_nets`, `static_suppressed_count`, `static_suppressed`), present only
when non-empty. No table, column or IR encoding changed: the new node and
edges use existing kinds and attrs. An older IR blob of an `.sdc` file
simply lacks the tie, and the CDC analysis then ties nothing — the pre-#222
behaviour, which can only over-report a crossing, never hide one. Readers
treat every new key as optional (`query cdc` prints its note only when
`static_nets` is present). `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put;
`update` re-parses an edited constraint file, and one full `build` picks up
the ties in the ones it does not touch.

### The `[cdc] static` config list needs no bump (#237)

#237 stores the config's `[cdc] static` list in a new `cdc_static` row of
the existing `meta` table (a JSON list, sorted), next to `top`. No table,
column or IR encoding changed, and the payload keys are #222's. A database
without the row reads as an empty list, which is what it was built with;
`update` compares the row with the config and recomputes the summaries when
they differ (it is not part of `options_hash`, so no full rebuild).
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### The `[cdc] same_clock` config groups need no bump (#248)

#248 stores the config's `[cdc] same_clock` groups in a new `cdc_same_clock`
row of the existing `meta` table (a JSON list of string lists, canonical:
each group sorted and deduplicated, the groups sorted), next to
`cdc_static`. No table, column or IR encoding changed; the payload keys
(`same_clock_suppressed_count`, `rdc_same_clock_suppressed_count`,
`same_clock_group_count`, `same_clock`) are appended last and present only
when non-empty. A database without the row reads as no groups, which is
what it was built with; `update` compares the row with the config and
recomputes the summaries when they differ (not part of `options_hash`).
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### SDC generated-clock options need no bump (#250)

#250 makes the SDC pass 1 keep more of a `create_generated_clock` on its
CLOCK node: `sources` (the `-source` object patterns) and, only when given,
`invert`, `edges`, `edge_shift`, `duty_cycle` and `combinational`. A
clock's own object is no longer taken from an option's braced or bracketed
value. No table, column, node or edge kind, or IR encoding changed: the new
keys are optional attrs. An older IR blob of an `.sdc` file lacks
`sources`, and its generated clocks then declare no group — the pre-#250
behaviour, which can only list a crossing, never hide one. The groups are
read from the graph when the summaries are computed, not stored, so they
follow every `.sdc` edit `update` re-parses. `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put; one full `build` picks the facts up for the
constraint files `update` does not touch.

### SDC clock objects and Tcl control flow need no bump (#264)

#264 makes the SDC pass 1 keep a clock's own net objects on its CLOCK node
(`objects`, present only when it has some), evaluate simple `foreach` /
`if`, and count the constraint commands inside other control flow. No
table, column, node or edge kind, or IR encoding changed: `objects` is an
optional attr, and the control-flow warning is a `FileIR.warnings` entry
(not encoded) stored in the `files` row's `warnings`, like a preprocessor
warning, so a reused unit carries it forward. An older IR blob lacks
`objects`, and its clocks are then not checked — the pre-#264 behaviour,
which names nothing. Constraint node ids can change for an `.sdc` file
with a multi-line braced command or a `;` in a comment (the command index
in the id counts commands as Tcl does now); `update` re-parses what
changed and a one-off `build` refreshes the rest. `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put.

### Reset-domain crossings need no bump (#225)

#225 adds optional keys to the stored `clock_domains` summary, appended
after every existing one: `rdc_count`, `rdc_flop_count`, `rdc_crossings`,
and on a cut list `rdc_crossings_truncated` / `rdc_crossings_omitted`, plus
`rdc_static_suppressed_count` when a case-analysis tie hides a crossing;
each present only when non-empty, so a design with no reset-domain crossing
stores exactly the pre-#225 payload. No table, column or IR encoding
changed: the analysis reads the RESETS `is_async` attr and the #190
register-transfer facts already stored. Readers treat every key as
optional (`query rdc` reports none found when they are absent), so a
summary written before #225 reads as "no RDC entries"; one `build` (or an
`update` touching any file, which rewrites the summary) adds them.
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

## IR-codec compatibility

The per-file pass-1 IR blobs (`file_irs.ir`) cannot be `ALTER`ed — if their
encoding changes, an in-place migration would leave undecodable rows behind.
`ir_codec.IR_CODEC_VERSION` makes this explicit and is stamped into `meta`. When
`migrate()` finds a stored `ir_codec_version` that differs from the current one,
it routes to a full rebuild regardless of the schema-DDL chain. (Databases
written before this feature carry no `ir_codec_version`; the registered chain is
trusted for them, since only IR-compatible steps are ever registered.)

## Adding a new migration

When you bump `SCHEMA_VERSION`:

1. If the change is purely additive **and** safe to leave empty/defaulted, add an
   `_migrate_<n>_to_<n+1>` function (use single `execute()` statements, not
   `executescript`, which would implicitly commit the migration transaction) and
   register it in `_MIGRATIONS`.
2. If the change alters the persisted IR encoding, bump `IR_CODEC_VERSION` and do
   **not** register an in-place step — let it rebuild.
3. Add a round-trip test mirroring `tests/test_store.py::test_migrate_*`.

### Bit-select port links need no bump (#224)

#224 adds `genvars` (the loop variables of the enclosing generate `for`
loops that the actual names) to SV CONNECTS refs in pass 1, and the linker
stamps `select: "static"` on the derived READS / DRIVES edge onto the base
net of a constant or genvar select actual. Only the clock view reads them, as
directed links. An older IR blob lacks `genvars`, so a genvar select is not
stamped and not followed — the pre-#224 behaviour (constant selects such as
`x[3]` need no parser fact and are stamped on the next link). That can only
hide what #224 adds, never change what was reported before, so
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put; run one full `build` to
pick up the genvar selects in files `update` does not re-parse.

### Gate primitives and subroutine calls need no bump (#239)

#239 adds pass-1 facts only: a `PROCESS` per gate or switch primitive
(`attrs["style"] = "gate"`, with DRIVES/READS refs and the #190/#198/#216
attrs of the equivalent `assign`), and DRIVES/READS refs (`role: "call"`)
plus assignment facts for the calls a process makes to the subroutines its
unit declares. No table, column or IR encoding changed. An older IR blob
lacks them, and the graph then has the pre-#239 edges — the missing drivers
and readers the issue describes — so a stale blob can only under-report a
crossing that also went unreported before. `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put; `update` re-parses the files that changed, and
one full `build` picks up the rest. Every new fact is computed from one
file's parse (a subroutine is followed only when the calling unit, or a
package in the same file, declares it), so `update` and `build` agree.

### A handshake's `via` needs no bump (#235)

#235 adds `via` to the stored `synchronizer` of a `handshake` CDC entry (the
request's synchronizer process, by declaration), appended last and present
only on that kind, and lets a registered edge detect of the request qualify
a capture. Both are derived from the pass-1 transfer facts #190 already
records; no table, column or IR encoding changed. A summary from an older
build only lacks the key: `query cdc` prints the verdict without `(via ...)`.
`SCHEMA_VERSION` stays put; rebuild once for the key.

### Tied-select facts need no bump (#236)

#236 adds `select_drops` to SV `PROCESS` attrs in pass 1 (present only when
non-empty): per select net and value, the names the process reads only in
the operands, branches or case items that value does not pick. The CDC
bridge and the RDC walk read it only when SDC case analysis or `[cdc]
static` ties the select. No table, column or IR encoding changed. An older
IR blob lacks it, and every operand is then followed as before #236, so a
stale blob can only report a crossing the tie would hide (counted as a
listed suspect rather than in `static_suppressed_count`), never hide one.
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put; `update` re-parses the
files that changed, and one full `build` picks up the rest. The fact is
computed from one process's parse, so `update` and `build` agree.

### Blocking-assignment order needs no bump (#261)

#261 resolves the reads of an edge-sensitive SV process in statement order
when it builds the pass-1 `assigns` facts: a read after a blocking
assignment to the same net uses that assignment's roots (`m1 = a; m2 <=
m1;` gives `m2 copy [a]`), and adds `blocking` to the `PROCESS` attrs (the
names its blocking assignments set, present only when non-empty). Only the
CDC/RDC synchronizer classifier reads either. No table, column or IR
encoding changed. An older IR blob keeps the per-assignment facts and has
no `blocking`, so a process it describes is classified as before #261:
such a blob can still count a blocking copy as a stage, the behaviour this
change fixes, until the file is re-parsed. `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put (a codec bump alone would not force the
re-parse: `migrate()` only consults it on a schema step); `update`
re-parses the files that changed, and one full `build` refreshes the rest.
The facts come from one process's parse, so `update` and `build` agree.

### Task calls inlined in clocked processes need no bump (#272)

#272 changes only the values of the pass-1 `assigns`, `cond_reads` and
`blocking` attrs of an edge-sensitive SV `PROCESS` that calls a task
declared in the same file: the task body's facts, renamed to the caller's
nets, replace the call's conservative `logic` facts. No key, table, column
or IR encoding is added. An older IR blob keeps the call's `logic` facts,
so a synchronizer written in a task stays `logic_in_chain` (the pre-#272
verdict, an over-report) until the file is re-parsed. `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put; `update` re-parses the files that changed, and
one full `build` refreshes the rest. The task and its call are parsed
together (one file, or one file and the headers it includes, which an edit
to re-parses), so `update` and `build` agree.

### Package tasks of another file need no bump (#284)

#284 adds two optional node attrs in pass 1: `inline_source` on a package
`TASK` whose body could be inlined (its declaration text, at most 4 KiB)
and `task_calls` on a clocked `PROCESS` that looked up another file's
package task (the `pkg.task` names). Both are ordinary node attrs, present
only when non-empty; no table, column or IR encoding changes. A caller is
parsed a second time with the tasks it names once every file is parsed, so
its `assigns`, `cond_reads` and `blocking` (and the DRIVES refs of the
task's `output` / `inout` / `ref` actuals) are those of the task written
in place. An older IR blob lacks both attrs: its package tasks are not
offered and its callers are not re-parsed when a package changes, so a
synchronizer behind such a call stays `logic_in_chain` (the pre-#284
verdict, an over-report) until the files are re-parsed. `SCHEMA_VERSION`
and `IR_CODEC_VERSION` stay put; run one full `build` to pick the facts up
for every file. `update` keeps `build`'s result: it reads the stored
`inline_source` and `task_calls` attrs, and when a re-parsed file changes
the text (or the ambiguity) of a package task that a clean file's process
looked up, it re-parses that file too, with its include dependents.

A task with an argument of a skipped `` `ifdef `` branch has one line in front
of that text since #510: `// hdl-kgraph arguments: ` and a JSON list with the
name, direction, `conditional` flag and branches of each argument, which the text
alone does not tell. An older reader takes the line for a comment.

### SDC object names need no bump (#298)

#298 adds one optional attr in pass 1: `clock_objects` on a
`set_false_path` `TIMING_CONSTRAINT`, the patterns of its `get_clocks`
objects, present only when some are given. No table, column or IR
encoding changes. It only words a false-path object that names nothing:
an older IR blob lacks it, so a `get_clocks` miss stays a
`set_false_path` entry without `query` and keeps the "matches no net"
warning until the SDC file is re-parsed. The bit-select rule (#298) is
pass 2's, applied on every link, so `update` picks it up for every
CONSTRAINS ref it re-links; run one `build` to re-link the rest.
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### Generated clocks of a `get_clocks` query need no bump (#311)

#311 adds two optional attrs in pass 1. One is `include_generated_clocks`
on a TIMING_CONSTRAINT: per group of a `set_clock_groups`, and `[role,
pattern]` pairs of a `set_false_path`, holding the `get_clocks` patterns
named with `-include_generated_clocks`. The other is `master_clock` on a
generated CLOCK. Each is present only when given. The clock payload's
`unmatched_names` gets one more source, `sdc_generated_clock` (`file`,
`line`, `reason`), last in the source order. The generated-clock chains
are resolved by the analysis from the stored nodes, so nothing is
resolved in pass 2. No table, column or IR encoding changes. An older IR
blob lacks the attrs, so it reads only the named clocks (#309) until the
SDC file is re-parsed: touch it or rebuild once. `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put.

### Instance-array dimensions and more register forms need no bump (#328)

#328 adds one optional attr in pass 1: `array` on an SV `INSTANCE`, the
text of an instance array's dimensions (`sub u[3:0] (...)` -> `"[3:0]"`),
present only for an array. Pass 2 reads it when a `set_false_path`
`get_cells w_reg[0]` sits beside an instance `w_reg`: only an array's
element shadows the register `w`. The other #328 forms (Design Compiler
bits, glob stems, enable / reset pins, `-through` output pins) are pass 2
and analysis rules, applied on every link and summary. No table, column
or IR encoding changes. An older IR blob lacks `array`, so an instance
array there reads as a lone instance and its element `w_reg[0]` as the
register `w` (only when a flop `w` exists beside an instance array named
`w_reg`, and an SDC names that element) until its file is re-parsed:
`update` re-parses what changed; run one `build` to refresh the rest.
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### Instance false-path objects need no bump (#329)

#329 reads the CONSTRAINS edge pass 2 already stored from a
`set_false_path` `get_cells` object to an INSTANCE node: the analysis
takes the flops under that instance (from the stored DECLARES /
INSTANTIATES / IMPLEMENTS edges) as the object, and adds those instances'
modules to the per-instance expansion (#279). No node, edge, attr, table,
column or IR encoding changes, so an older graph reads the same way on its
next summary. The payload gains one value, `query: "cells"`, on a
`set_false_path` entry of `unmatched_names` (an instance with no flop);
the key exists since #298. `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay
put.

### Instance paths in false-path objects need no bump (#343)

#343 adds one optional attr in pass 1: `generate` on an SV `INSTANCE`.
It lists the labels of the generate blocks around the instance in its
module, outermost first, with `[]` appended for a loop body and `""`
for an unnamed block (`["gen_blk[]", "g_in"]`). It is present only
inside a generate block. Pass 2 adds two optional attrs on a
`CONSTRAINS` edge it binds through a `get_cells` path to an INSTANCE.
`via` lists the parent instance ids the path names, outermost first,
present only for a path. `element` is `true` when an index names only
some elements of an array or iterations of a loop. No table, column or
IR encoding changes. Pass 2 runs on every link, and SDC refs are always
re-linked on `update`. An older IR blob lacks `generate`, so a path
through a generate block matches no instance until the HDL file is
re-parsed: `update` re-parses what changed, and one `build` refreshes
the rest. `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### VHDL generate labels on instances need no bump (#352)

#352 records the same optional `generate` attr on a VHDL `INSTANCE`, in
the #343 shape: the labels of the `for ... generate` (with `[]`
appended), `if ... generate`, `case ... generate` and `block` statements
around the instance in its architecture, outermost first and lowercased
(`["outer[]", "inner"]`). An `if` / `case` generate is its statement
label; alternative labels are not recorded. It is present only inside
such a statement. No table, column, edge attr or IR encoding changes.
An older IR blob lacks the attr on VHDL instances, so a VHDL path
through a generate label matches no instance until the file is
re-parsed (`update` re-parses what changed; one `build` refreshes the
rest). `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### Per-element false-path objects need no bump (#349)

#349 adds one optional attr in pass 1: `loop_ranges` on an SV or VHDL
`INSTANCE` inside a generate loop, one `[low, high]` per loop scope of
its `generate` attr (outermost first), `null` for a loop whose bounds
are not integer literals; present only when some loop's bounds are
known. Pass 2 adds one optional attr on a `CONSTRAINS` edge whose path
names only some elements of an instance (`element: true`): `selects`,
one entry per instance of the chain (`via`, then the target for an
instance object; `via` for a register name), `[key, label, [[low, high],
...]]` for an instance whose elements the path names some of, `null`
otherwise. No table, column or IR encoding changes. Pass 2 runs on every
link and SDC refs are always re-linked on `update`. An older IR blob
lacks `loop_ranges`, so its loops read as of unknown bounds (one copy per
iteration named plus one for the others) until the HDL file is
re-parsed: `update` re-parses what changed, and one `build` refreshes the
rest. `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### `-through` instance objects need no bump (#340)

#340 reads a `set_false_path -through [get_cells U]` as the paths through
the instance's pins: the analysis matches the processes under the
instance (#329) against each crossing's ends and the combinational steps
the #327 walk already follows. No node, edge, attr, table, column or IR
encoding changes. The payload gains one key on a `set_false_path` entry of
`unmatched_names`: `role: "through"`, last, on an entry with
`query: "cells"` for a `-through` instance no crossing passes through.
It is present only then, so other payloads stay byte-identical.
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### Parameter-resolved loop and array bounds need no bump (#370)

#370 adds two optional pass-1 attrs on `INSTANCE` nodes (SV and VHDL):
`loop_exprs` (one `[start_expr, op, end_expr, dir]` per enclosing
generate `for` loop whose bounds are not integer literals, `null` for
literal loops, present only when at least one non-literal loop bound is
captured) and `param_overrides` (`[[formal_or_null, expr_text], ...]`
from SV `#(...)` or VHDL `generic map (...)`, present only when an
instantiation has parameter/generic overrides). Pass 2 evaluates
parameter, localparam, generic and override expressions to populate the
existing `selects` ranges and reject out-of-range indexes; unknown
bounds are no longer expanded into a synthetic `[others]` copy and stay
undecided. No table, column, edge attr or IR encoding changes. An older
IR blob simply lacks `loop_exprs` and `param_overrides`, so non-literal
loops read as unknown bounds (undecided, conservative) until the HDL
file is re-parsed (`update` re-parses what changed; one `build`
refreshes the rest). `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### Per-element array port slicing needs no bump (#369)

#369 adds one optional pass-1 attr on SV `PORT` and `SIGNAL` nodes:
`unpacked_dims` (the concatenated unpacked array dimensions, e.g.
`"[1:0]"`, present only when a port or signal has unpacked dimensions).
In pass 2, `_derive_port_dataflow` stamps the existing `select: "static"`
attr on a derived `READS`/`DRIVES` edge of an SV instance array when the
actual's resolved width equals `element_count * formal_width`, and
`alias_bindings` / `_alias_bindings` skip edges stamped `select: "static"`.
No table, column, edge attr kind or IR encoding changes. An older IR blob
lacks `unpacked_dims`, so unpacked array actuals stay shared aliases
(undecided, conservative) until re-parsed, while packed vector actuals
work immediately after re-link. `SCHEMA_VERSION` and `IR_CODEC_VERSION`
stay put.

### Nested `if`/`case`-generate conditions inside `for`-generate need no bump (#371)

#371 adds two optional pass-1 attrs on SV and VHDL `INSTANCE` nodes
enclosed in both a `for`-generate loop and an `if`/`case`-generate:
`loop_vars` (loop variable names outermost first) and `loop_conds`
(constant boolean condition expressions outermost first); neither is
present outside that combination. Pass 2 evaluates `loop_conds` per
iteration, skipping absent iterations (`matches no net`) and recording
an optional 4th item `valid` (`[[i, ...], ...]`) on a `CONSTRAINS`
edge's `selects` entry only when conditions filter at least one
iteration; `select_elements` / `_every_step` read the 4th item when
present. No table, column or IR encoding changes. An older IR blob
simply lacks `loop_vars` / `loop_conds` until re-parsed (`update`
re-parses what changed; one `build` refreshes the rest).
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### Ambiguous flattened-name hints need no bump (#372)

#372 adds one optional pass-2 attr on `TIMING_CONSTRAINT` nodes:
`flat_ambiguous` (`{pattern: [reading, ...]}`, present only when a flattened
`get_cells` pattern splits into more than one matching instance path), and
reconciles changed clean `TIMING_CONSTRAINT` rows in `_apply_delta_scoped` so
incremental `update` adds, updates, or clears `flat_ambiguous` identically to
a full `build`. On matching `set_false_path` entries of `unmatched_names`,
the clock payload appends optional `flattened` (at most three readings) and
`flattened_count` (when more than three), present only when ambiguous so all
other payloads stay byte-identical. No table, column, or IR encoding changes.
Older databases simply lack `flat_ambiguous` until re-linked (`update` or
`build`). `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### SDC `set_hierarchy_separator` and `[sdc] hierarchy_separator` need no bump (#373)

#373 adds one optional pass-1 attr (`hierarchy_separator`) on SDC `CLOCK` /
`TIMING_CONSTRAINT` nodes and their `CONSTRAINS` refs, present only when an
SDC file calls `set_hierarchy_separator` before that command (all other SDC
files stay byte-identical), and allows `via` on resolved `pins`/`nets`
`CONSTRAINS` edges using a non-`/` separator or Quartus `:`. `[sdc]
hierarchy_separator` is included in `options_hash` only when non-default
(`!= "/"`), so toggling it triggers a clean rebuild on `update`. No table,
column, or IR encoding changes. `SCHEMA_VERSION` and `IR_CODEC_VERSION`
stay put.




### Flattened-reading kinds need no bump (#396)

#396 widens the value of the optional pass-2 `flat_ambiguous` attr on
`TIMING_CONSTRAINT` / SDC `CLOCK` nodes (#372, #392): a `get_cells`
instance object keeps its list of instance paths, byte for byte, and a
`get_nets` / `get_pins` / register object stores `{"paths": [...],
"instance": false}`. `clocks.flat_ambiguous_readings` reads both, so a
database built before reads as instance paths, as it printed then, until
re-linked (`update` or `build`). `update` copies the attr whole, as
before, so it equals `build`. The matching `unmatched_names` entries
append optional `flattened_instance: false`, present only for such an
object, so every other payload stays byte-identical. No table, column
or IR encoding changes. `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay
put.

### Per-element `get_nets` / `get_pins` objects need no bump (#387)

#387 changes no node, edge or attr. The analyses now read the `via`,
`element` and `selects` attrs that pass 2 already writes on `pins` / `nets`
`CONSTRAINS` edges (#373) for every `set_false_path`, net-tying
`set_case_analysis` and clock object, as they did for register names
(#349, #350). No payload key is added; payloads change only for designs
whose SDC names one element of an array or loop by such an object. No
table, column, or IR encoding changes. `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put.

### Generate-scope instance labels need no bump (#393)

#393 records one more optional pass-1 attr on an SV `INSTANCE` inside an
unnamed generate block: `implicit_blocks`, aligned with its `generate`
attr (#343), holding the IEEE 1800 §27.6 name of each unnamed block
(`genblk<n>`) and `""` for a named one (`["", "genblk1"]`); absent when
every block is named. It is read only to label instance path steps in the
`clock_domains` / reset-tree payloads (and the element label an SDC
object gives such a block); SDC matching did not read it (it does since #419, below). The labels
themselves (`top.g1.u`, `top.genblk1[*].u`) are computed when a summary
is, not stored. No table, column, edge attr or IR encoding changes. An
older IR blob lacks the attr, so an unnamed block reads as plain
`genblk` (two copies that would then read alike are told apart by line)
until the file is re-parsed (`update` re-parses what changed; one
`build` refreshes the rest). `SCHEMA_VERSION` and `IR_CODEC_VERSION`
stay put.

### Discovery include order needs no bump (#443)

#443 moves, in discovery order (no filelist), every file another
discovered file `` `include``s after the files nobody includes, and records
the moved files, in their new order, in a new `include_order` meta key (a
JSON list; `[]` when nothing moved or with a filelist). No table, column or
IR encoding changes. A database built before #443 has no key: its stored
units were preprocessed in plain sorted order, so `update` with a file
change does a full rebuild once when the current tree moves any file, and
updates incrementally as before when it moves none. `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put.

### Unnamed blocks matched by their §27.6 names need no bump (#419)

#419 makes pass 2 read `implicit_blocks` for SDC matching too: a
`genblk<n>` cell path step matches the unnamed block of that name only
(it matched any unnamed block before). Nothing new is stored. An older IR
blob without the attr matches no unnamed block with such a step, and pass
2 warns once per file and step to rebuild, which re-parses it. No table,
column, edge attr or IR encoding changes; `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put.

### Black-box pins in generate scopes need no bump (#416)

#416 adds one optional attr in pass 1: `loop_nets` on an SV or VHDL
`INSTANCE` inside a generate `for` loop, the names in its connections that
a block in a loop declares, each with the number of scopes of the
instance's `generate` attr down to the declaring one (`{}` when there are
none). The analyses read it for an SDC object on a black-box cell's pin
that names some iterations only. A database from before the attr lacks it,
so such a false path stays undecided (its crossings are listed) and such a
case analysis or clock matches no net, until the file is parsed again; it
hides nothing. The black-box lookup itself reads stored nodes and edges.
No table, column, edge attr or IR encoding changes; `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put.

### Globs in the last name of an SDC path need no bump (#477)

#477 makes pass 2 add one optional attr on a `CONSTRAINS` edge with a `via`:
`leaf_glob: true`, present only when the object has a glob in its net,
register or pin and none (nor a `[*]`) in its instance path. The analyses
then read the object as naming one instance. Pass 2 re-links SDC refs on
every `update` that finds a change, so an older database gains it then; until
that, it keeps the summary it has. No table, column or IR encoding changes;
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### Unindexed instance-array steps need no bump (#427)

#427 makes pass 2 and the analyses read the existing `INSTANCE` `array`
attr (#328) for SDC matching too: a plain path step (no index, no glob)
names no element of an instance array, and (pass 2, from the existing
`generate` attr) no iteration of a generate loop. The `clock_domains` payload's
`unmatched_names` entries gain an optional `indexed` key, last and present
only when non-empty; it is computed with the summary, not stored
elsewhere. No table, column, edge attr or IR encoding changes;
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### `-source` objects of generated clocks need no bump (#413)

#413 makes the SDC pass 1 emit a CONSTRAINS ref for each `-source` object of
a `create_generated_clock`, with a new `role`, `master_source`, next to the
`clock_source` refs of the clock's own objects; pass 2 resolves both the
same way. The readers of the nets a clock is defined on skip the new role
(`clocks.is_own_object`). The graph so gains CONSTRAINS edges from generated
clocks to their sources. In the `clock_domains` payload, `sdc_same_clock`
entries of `unmatched_names` gain optional `flattened` / `indexed` keys and
`sdc_generated_clock` entries optional `object`, `flattened` and `indexed`
keys, last and present only when non-empty. No table, column, node or edge
kind, or IR encoding changes. An older v11 IR blob of an `.sdc` file lacks
the refs: its `-source` objects then name no net, so the clock merges and
inherits nothing and is warned about, which can only list a crossing, never
hide one. `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put; one full `build`
picks the refs up for the constraint files `update` does not touch (a
database of a released version is rebuilt anyway, #446).

### Typed non-ANSI ports need no bump, but one rebuild (#450)

#450 makes pass 1 fold a non-ANSI port's redeclaration (`output [7:0] q;
reg [7:0] q;`) into the PORT, which gains the optional `type_text`,
`net_type`, `unpacked_dims`, `is_net` and `attributes` attrs a SIGNAL has,
and no longer emit a SIGNAL for it. No table, column or IR encoding changes,
and an older IR blob still links as before: the linker keeps sending a
PORT/SIGNAL tie to the PORT (#54). But a stale blob is not conservative
here: its port has no width, so a multi-bit crossing through a 2-flop reads
as synchronized. So `update` must not reuse one. Every build and update
writes a new meta key, `port_declarations` (`"merged"`). An `update`, with
or without a file change, of a database without it does a full rebuild once
when the graph holds a SystemVerilog/Verilog PORT without `type_text` or a
SIGNAL with a PORT's qualified name; the stored graph cannot tell a scalar
`output q;`, or `b` of an ANSI `input a, b`, from a port whose width was
dropped. A database with neither shape (every port typed in an ANSI header)
updates incrementally as before. `SCHEMA_VERSION` and `IR_CODEC_VERSION`
stay put, so read-only commands still open an older database.

### Case-sensitive extended identifiers need no bump, but one rebuild (#436)

#436 makes the VHDL pass 1 keep an extended identifier as written (`\N\`)
in names, qualified names, node ids, attrs and refs, where it lowercased
it; basic identifiers are still stored in lowercase. No table, column or
IR encoding changes. A stale IR blob has lost the case (`\N\` and `\n\`
are one name in it) and would merge two signals, so `update` must not
reuse one: every build and update writes the meta key
`vhdl_extended_names` (`"as written"`), and an `update` of a database
without it does a full rebuild once when the graph holds an extended
identifier (`SqliteStore.has_extended_vhdl_names`: a backslash in a VHDL
node's name or attrs, or in a map, configuration or use clause). A design
without one, and an SV design with escaped names, updates incrementally as
before. `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### Directives in comments need no bump (#434)

#434 makes the preprocessor ignore directives and macro names inside
`/* */` comments, which changes what a file with commented-out directives
parses to, and its stored `macro_deps`, not how anything is stored. A unit
stored before would keep its old reading in `update` until it changes, but
every released database is v10 or older and rebuilds once for v11 (#446,
same release), which re-parses it. `SCHEMA_VERSION` and `IR_CODEC_VERSION`
stay put.

### Directives behind code need no bump (#432)

#432 makes the preprocessor read a `` `define ``, `` `undef `` or
`` `include `` that follows code on its line. As for #434, that changes what
such a file parses to and its stored `macro_deps`, not how anything is
stored, and every released database rebuilds once for v11 (same release).
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### Directives in the text of a macro need no bump (#433)

#433 makes the preprocessor read the directives in the text of a macro where
the macro is used. As for #434 and #432, that changes what such a file parses
to and its stored `macro_deps` (which now hold the names those directives
test), not how anything is stored, and every released database rebuilds once
for v11 (same release). `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### Expressions in conditionals need no bump (#453)

#453 makes the preprocessor evaluate the parenthesised expression of an
`` `ifdef ``, `` `ifndef `` or `` `elsif ``. As for #432 to #434, that changes
what such a file parses to and its stored `macro_deps` (`tested` now holds
every name of the expression; before, none), not how anything is stored, and
every released database rebuilds once for v11 (same release).
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### Ports of the selected branch need no bump (#444)

#444 makes pass 1 take a non-ANSI port's node, index, direction and type from
the branch a compile without defines selects. As for #432 to #434, that
changes what such a file parses to, not how anything is stored, and every
released database rebuilds once for v11 (same release). `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put.

### The current-summaries mark needs no bump (#454)

#454 adds one `meta` key, `summary_inputs`: a JSON object with a digest of the
tool, `[build].top` and the `[cdc]` settings the stored summaries, the derived
TEST_COVERS edges and the SDC clock evidence were computed with, or
`refreshing:<id>` from the write that changes a row until they are recomputed
(an `update` that finds it rebuilds, as for `update_pending`).
`update` keeps them only when the key equals its own and no row changed. A
database without the key (older, or merged) reads as not current: its first
`update` recomputes them, as before, and stores the key. A migration deletes
it. A new input of a summary that is not a `nodes` / `edges` row must go into
`pipeline.summary_inputs`. `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### Column suffixes of node ids need no bump (#435)

#435 changes the ids of the third and later same-named SystemVerilog/Verilog
declarations on one source line, from `@<line>.<output row>` to
`@<line>:<column>[#<n>]` (see [extraction.md](extraction.md#node-ids)). No
table, column or IR encoding changes, but ids are stored, in the graph and in
the IR blobs: a unit stored before would keep the old form in `update` until
it is parsed again. As for #432 to #434, no released database can: each is v10
or older and rebuilds once for v11 (same release). A v11 database built from
an unreleased commit before #435 needs one `build`. `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put.

### Macro names in strings need no bump (#485)

#485 makes the preprocessor copy string literals as they are, which changes what a
file with a macro name in one parses to, its `USES_MACRO` edges and its stored
`macro_deps`, not how anything is stored. `SCHEMA_VERSION` and `IR_CODEC_VERSION`
stay put: the first `update` of a database that another version of the tool wrote
reads every file again ([#526](#the-tool-that-wrote-the-database-needs-no-bump-526)).

### Column suffixes in the other languages need no bump (#489)

#489 gives the third and later same-named VHDL, C/C++ and SLN declarations on one
line ids of their own, `@<line>:<column>[#<n>]`. They had the id of the second one,
so one node was stored for all of them. No other id, and no table, column or IR
encoding changes; `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put. The first `update`
of a database that another version of the tool wrote reads every file again
([#526](#the-tool-that-wrote-the-database-needs-no-bump-526)).

### Positional bindings per branch need no bump, but one rebuild (#487)

#487 makes pass 2 bind positional connections and parameter overrides with
those of skipped `` `ifdef `` branches apart. The stored `index` and `position`
values are unchanged. Pass 1 marks a positional override of a skipped branch
with a third element in the INSTANCE attr `param_overrides`
(`[null, "16", true]`; the others keep two), and gives its ref confidence 0.6.
No table, column or IR encoding changes. But an `update` does not link a clean
instance again, so it would keep its edges to the wrong ports, and an older IR
blob lacks the mark. Every build and update writes a new meta key,
`positional_bindings` (`"per-branch"`). An `update`, with or without a file
change, of a database without it does a full rebuild once when the build has no
defines and the graph holds a `conditional` PORT or PARAMETER, a positional
`CONNECTS` edge at 0.6 or less, or a positional `PARAMETERIZES` edge (which did
not say whether it was conditional). Other databases update incrementally as
before. `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### Types of continued ANSI ports need no bump, but one rebuild (#482)

#482 makes pass 1 give an ANSI port without direction and type (`q` in
`output reg [7:0] y, q`) the `type_text` of the port before it. The attr is an
existing one, and no table, column or IR encoding changes. As for #450, a
stale IR blob is not conservative: its port has no width, so a multi-bit
crossing reads as synchronized. The guard is #450's meta key,
`port_declarations`, with a new value: it now names the reading of port
declarations that every stored unit has.

| Value | Written by builds | A stored port may be wrong when |
|---|---|---|
| absent | before #450 | it has no `type_text`, or one without a direction, or a SIGNAL has its name |
| `merged` | from #450 to #482 | it has no `type_text`, or one without a direction |
| `inherited` | from #482 to #488 | it is any port |
| `per-branch` | from #488 to #514 | a SIGNAL has neither `type_text` nor `net_type` |
| `named-types` | since #514 | |

An `update` that finds another value than its own does a full rebuild once if
the graph holds a port the older reading may have wrong, with or without a file
change, and otherwise goes on and writes its own value. One query serves the
first two values, so a scalar non-ANSI `output q;`, or a SIGNAL with a port's
name, costs a `merged` database one rebuild it did not need. A later change to
how ports read adds a value, not a key. `SCHEMA_VERSION` and `IR_CODEC_VERSION`
stay put, so read-only commands still open an older database, with its old
types.

### Ports continued per branch need no bump, but share that rebuild (#488)

#488 makes pass 1 give an ANSI port without a direction that of the port
before it in the compile that reads it, not of one in a skipped `` `ifdef ``
branch. No attr, table, column or IR encoding changes. A stale IR blob has the
wrong direction, which can hide a crossing, so `port_declarations` gets the
value `per-branch` (see the table above). Before #482 such a port has no
`type_text`, or, with a type of its own (`logic q`), one that names no
direction, which a non-ANSI port's never does either: again a false alarm that
costs one rebuild. Between #482 and #488, which no release has, a continued
port looks like one that is spelled out, so a database with any
SystemVerilog/Verilog port is rebuilt. `SCHEMA_VERSION` and `IR_CODEC_VERSION`
stay put.

### Modport names continued per branch need no bump (#541)

The same rule holds for the names of a `MODPORT`. Its `ports` have each name once, and an entry
that only a skipped branch has gets `conditional: true`. The key is added, so `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put, and the first `update` after an upgrade is a full build anyway (#526).

### Ports of an interface need no bump (#542)

A PORT with an interface header (`bus_if.m b`) has no `direction`. One whose type is a single name
(`t b`) and that takes the direction of the port before it gets `inherited_direction` as well, and the link
drops the `direction` if `t` is an interface. The key is added, so `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put, and the first `update` after an upgrade is a full build anyway (#526). An
`update` that touches such a port or makes `t` an interface links the design as a whole.

### Macros of a skipped branch need no bump, but one rebuild (#493)

#493 makes a macro that only a skipped `` `ifdef `` branch defines open for a
later test. Two stored columns gain an optional value, and no table changes:

- a `macro_events` entry of a skipped branch has `"skipped": true` (absent
  otherwise), so a replay gives the table a build has;
- a name in the `tested` part of `macro_deps` can be `null`: a compile without
  defines defines it, and a skipped branch undefines it. `false` covers a macro
  that only a skipped branch defines, as a test of it reads the same.

An older database lacks both, and a unit it holds may lack the code behind such
a test, which can hide a crossing. The events do not show which branch they are
from, so `update` must not go by them. Every build and update writes a new meta
key, `macro_reading` (`"per-branch"`). An `update`, with or without a file
change, of a database without it does a full rebuild once if it was built
without defines and any unit defines or undefines a macro. A build with defines
reads one branch, so its database is right as it is and gets the key with its
next update. `SCHEMA_VERSION` and `IR_CODEC_VERSION` (which covers the `ir`
blobs) stay put, so read-only commands still open an older database.

### The text of a macro use needs no bump, but one rebuild (#511)

#511 makes a use of a macro stand for the text a compile without defines has,
where a skipped `` `ifdef `` branch had replaced it for all later code. No table,
column or IR encoding changes: the stored `macro_events` already say which are of
a skipped branch (#493), and a replay gives both texts. The `expanded` part of
`macro_deps` now holds the signature of the text a use has. A name that only the
unit's own skipped branches set is recorded too: in `tested`, and in `expanded`
if an earlier unit gave it a text.

A stored unit of an older database may hold code read with the other text, for
one a flop on the wrong clock, and nothing in it tells. The guard is #493's meta
key, `macro_reading`, with a new value:

| Value | Written by builds | A stored unit may be read wrong when, without defines |
|---|---|---|
| absent | before #493 | any unit defines or undefines a macro |
| `per-branch` | from #493 to #511 | a `macro_events` entry has `"skipped": true` |
| `plain-text` | since #511 | |

An `update` of such a database does a full rebuild once, with or without a file
change. Other databases go on and get the new value with their next change.
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### Lost macro state needs no bump (#483)

#483 keeps `file_irs.macro_deps` of a file that calls another file's package
task. Such a file is parsed twice, and the second parse stored the column's
default, `{}`, so `update` compared nothing and left the file as it was. No
table, column or IR encoding changes. `{}` is still what a unit without a
preprocessor (VHDL, SDC, C, ...) has, but a preprocessed unit that read no
macro has `{"expanded": {}, "tested": {}}`, so the rows written before are
known by it: every `update` looks for `{}` on a SystemVerilog/Verilog unit and
parses those units again, with or without a file change, as the update before
may already have left them stale. That happens once, and not to a database
without such a row. No meta key is needed, and no full rebuild.
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### Fallback includes need no bump (#484)

`file_irs.macro_deps` of a file whose both-branches text did not parse gains a
key: `"fallback": {"included": [...], "unresolved": [...]}`, the headers that
the other texts tried include and the both-branches one does not (relpaths, and
the text of includes that name no file). `load_dependency_graph` reads it as
`INCLUDES` edges, for `update` and `detect-changes --closure`; the stored graph
has an edge only for the text in use. `included` is unchanged: it says which
headers are not units of their own. The key is there, with empty lists, for
every file that fell back or tried to, so a row without it is one written
before. Such files are known by their stored warning (`both-branches text does
not parse`), and `update` parses them again once. No other database does any
work. No table, column, meta key or IR encoding changes; `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put.

### The module of a shared header needs no bump (#497)

A node of a header that like-named modules of several files include has one row
and a DECLARES edge from each module. Its names are resolved in the module
whose unit compiles last. `build` always did so; an `update` before #497 could
resolve them in another one, and the row does not tell. So every build and
update writes a new meta key, `header_scope` (`"last"`), and an `update`, with
or without a file change, of a database without it parses the units again that
declare a node some other scope declares too. No other database does any work.
No table, column or IR encoding changes; `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put.

The compile order itself is not stored. Readers of a linked database that need
the module of such a node (the SDC pins of black-box cells) go by the units'
paths, which is the compile order unless a filelist gives another.

### Subroutine arguments per branch need no bump, but one rebuild (#510)

#510 makes pass 1 bind the arguments of a task or function call, and give an
argument without a direction one, as a compile without defines does. The edges
and the `assigns`, `cond_reads` and `blocking` attrs of the calling process
change; no attr, table, column or IR encoding does, apart from the line in
`inline_source` ([#284](#package-tasks-of-another-file-need-no-bump-284)). A
stale IR blob can lack the driver of a register, which hides its crossings. So
every build and update writes a new meta key, `subroutine_arguments`
(`"per-branch"`). An `update`, with or without a file change, of a database
without it does a full rebuild once if it was built without defines, holds a
SystemVerilog/Verilog `TASK` or `FUNCTION`, and some unit tests a macro or sets
one. No stored attr tells whether the test is in an argument list, so a
subroutine beside any test is a false alarm that costs one rebuild.
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### The confidence of undeclared nets needs no bump (#496)

A reference to a net that no declaration names goes to a stub, at 0.6 at most.
An `update` before #496 could find the stored stub as if it were declared and
store 0.8 or 1.0. Builds and updates write a new meta key, `undeclared_nets`
(`"ambiguous"`). An `update`, with or without a file change, of a database with
another value or none parses the units again that hold a dataflow, clock or
reset edge above 0.6 to an unresolved SIGNAL, but for a clock edge raised by an
SDC `create_clock`. `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

An `update` before #495 could also store such a net without the DECLARES edge
from its module. The value is now `"ambiguous, declared"`, and an `update` that
finds another one parses the units that refer to a net without that edge too. An
edge to a node that is not stored needs no guard: that update failed, so
`update_pending` makes the next one rebuild.

### The record of included files needs no bump (#543)

`file_irs.macro_deps` of a unit with an `` `include `` gains two keys:

- `includes`: file (the unit or one of its headers) -> name as written ->
  relpath it resolved to, or `null`;
- `headers`: relpath -> SHA-256 of the content that was read (`""`: unreadable).

A unit without an include has neither, so its row is as before. An `update`,
with or without a file change, parses the units again that have an include and
no `includes` key. No table, column, meta key or IR encoding changes;
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### Blank positional connections need no bump, but one rebuild (#508)

#508 makes pass 1 record a blank in a positional connection list as a `CONNECTS`
ref with an empty `expr_text`, which `.port()` has too, and count its
`position`. No attr, table, column or IR encoding changes. An older IR blob has
too low a position for what stands behind a blank, and nothing in it tells, so
the crossing into the instance can be hidden. The guard is #487's meta key,
`positional_bindings`, with a new value:

| Value | Written by builds | A stored binding may be wrong when |
|---|---|---|
| absent | before #487 | as below, or as given for #487 |
| `per-branch` | from #487 to #508 | a SystemVerilog/Verilog instance is connected by position, or has no connection in a file with a parse error (a list such as `(, x)` was lost as one) |
| `with-blanks` | since #508 | |

An `update` that finds another value, with or without a file change, and with or
without defines, does a full rebuild once if the graph holds such an instance. A
list without a blank is a false alarm that costs one rebuild. Other databases go
on and get the new value with their next change. `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put.

### Signals declared by a type name need no bump, but one rebuild (#514)

#514 makes pass 1 give the SIGNAL of `byte_t q;` the `type_text` `byte_t`, and
leave out `is_net`, which was `true`. The grammar reads such a declaration as
one of a net, with the type's name in front. Both attrs are existing ones, and
no table, column or IR encoding changes. As for ports (#450), a stale IR blob is
not conservative: its signal counts as one bit, so a multi-bit crossing reads as
synchronized. `port_declarations` gets the value `named-types` (see the table
under #482), and an `update` that finds another one rebuilds once if some
SystemVerilog/Verilog SIGNAL has neither `type_text` nor `net_type`. No other
declaration gives such a SIGNAL, so there is no needless rebuild. The rows above
in that table apply as well. `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### The width of unpacked arrays needs no bump, but new summaries (#509)

#509 makes the synchronizer check count a net's `unpacked_dims`, an attr that
every v11 database has (#369). No attr, table, column or IR encoding changes,
and the stored graph is right. The stored `clock_domains` summary may not be: it
can call an array's crossing `n_flop`, synchronized. An `update` that finds a
change computes it again, as the tool is not the one that wrote it (#454), but
one without a change left it alone. So every build and update writes a new meta
key, `cdc_reading` (`"unpacked-dims"`). An `update` of a database without it
computes the summaries again from the stored rows, once, if some PORT or SIGNAL
has more than one unpacked element and a `type_text` of one bit; nothing is
parsed or linked. A later change to how a crossing is judged adds a value.
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put, and read-only commands show an
older database's summary as stored.

### A false path on a pin needs no bump, but new summaries (#515)

#515 reads a pin of a hierarchical instance (`get_pins u/d`) in a
`set_false_path` as the paths that pass it, not as its net. No attr, table,
column or IR encoding changes, and the stored graph is right, but the stored
`clock_domains` summary may waive crossings that the pin does not name. The
guard is #509's meta key, `cdc_reading`, with a new value:

| Value | Written by builds | The stored summary may be wrong when |
|---|---|---|
| absent | before #509 | as given for #509, or as below |
| `unpacked-dims` | from #509 to #515 | some `set_false_path` object names a port by `get_pins` |
| `through-pins` | from #515 to #517 | as given for #517 |
| `every-launcher` | from #517 to #516 | as given for #516 |
| `merged-instances` | from #516 to #548 | as given for #548 |
| `elements` | since #548 | |

An `update` that finds an older value computes the summaries again from the
stored rows, once, if the graph holds what the later readings judge otherwise;
nothing is parsed or linked, unless #548 asks for a rebuild.

### A crossing with several launchers needs no bump, but new summaries (#517)

#517 waives a crossing only when a `set_false_path` waives every register that
launches it, and adds `waived_launchers` (and `waived_launcher_count`) to the
entries of `cdc_suspects` in the `clock_domains` payload, last and only when
there is one. No attr, table, column or IR encoding changes. `cdc_reading` gets
the value `every-launcher`; an `update` of a database with an older one computes
the summaries again, once, if some `set_false_path` names an object other than a
clock. A design in which no such path starts at a register is a false alarm that
costs one recomputation. `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### False paths on merged nets need no bump, but new summaries (#516)

#516 analyses the modules that merge a net named by a `set_false_path` object
per instance path. The `clock_domains` payload keeps its keys; rows may split
into one per instance, with their `instances` and `instance_contexts`.
`cdc_reading` gets the value `merged-instances`; an `update` of a database with
an older one computes the summaries again under the condition of #517.
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### SDC paths that fit two modules need no bump, but new summaries (#521)

#521 compares the nets one SDC object is bound to when the summaries are
computed; the CONSTRAINS edges are as before. `cdc_reading` gets the value
`module-paths`; an `update` of a database with an older one computes the
summaries again, once, under the condition of #517 or if a clock object or
`-source` has a path. `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### One element of a net needs no bump, but one rebuild (#548)

#548 judges a crossing by one bit when only one constant element of the net
crosses. For that pass 1 records new optional attrs:

- PROCESS `elements`: `{"q": ["1"]}`, the index texts of the one element the
  process reads of a net, if that is all it reads of it.
- TYPEDEF `type_text` and `unpacked_dims`: what the name stands for.
- PORT `other_type`: a skipped `` `ifdef `` branch declares the port with another
  type.
- design units: `defparam` and `type_parameters`, which make a parameter's value
  or a type's name uncertain; `member_names`, the ends of the hierarchical
  references in the unit's text (`["u.q"]` for `top.u[0].q[2]`); `unseen_reads`,
  `{by: [nets]}`, the unit's nets read in a construct without edges, where `by`
  is `""` or the function, named block or modport port that a reference has to
  name; `block_names`, the labels of its blocks. What a file holds outside its
  units puts its `member_names` on the file's first declaration, as does a VHDL
  file with external names.

It also records the unpacked dimensions `[]`, `[$]` and `[string]` of ports and
signals, which had been left out, so a queue counted as one element.

Without these attrs a crossing counts as wide, the safe side, but `update` would
then not give what `build` gives, and a queue would keep passing as one bit. The
guard is `cdc_reading` once more, with the new value `elements` (see the table
above). An `update` that finds an older value, or none, does a full rebuild once
if a SystemVerilog/Verilog process reads a port or signal of more than one bit,
with or without a file change. `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put,
and read-only commands show an older database's summary as stored.

### The note for a pin that a path only passes needs no bump (#518)

#518 adds the `unmatched_names` source `sdc_pin_feed_through` to the clock
payload, present only when some crossing calls for it; nodes and edges are as
before. `cdc_reading` gets the value `fed-through-pins`; an `update` of a
database with an older one computes the summaries again, once, if some
`set_false_path` names a port with `get_pins`. `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put.

### False paths on inout pins need no bump, but new summaries (#522)

#522 reads a `-to` inout pin past logic when the summaries are computed, and
adds the optional `reason` (`reset`, `inout`) to a `sdc_pin_feed_through`
entry; nodes and edges are as before. `cdc_reading` gets the value
`inout-pins`; an `update` of a database with an older one computes the
summaries again, once, under the condition of #518. `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put.

### The note for a half false path through a net needs no bump (#523)

#523 changes which `sdc_half_false_path` entries the clock payload has; nodes,
edges and verdicts are as before. `cdc_reading` gets the value `half-notes`;
an `update` of a database with an older one computes the summaries again, once,
if some `set_false_path` names anything but clocks. `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put.

### `get_cells -hierarchical` on an edge needs no bump (#521)

#521 reads a false path's `get_cells` name without a path as one of the top
level, when the summaries are computed. With `-hierarchical` the reference of
pass 1 and its CONSTRAINS edge carry `hierarchical: true`, present only then. An
older database lacks it, so `cdc_reading` gets the value `top-level-cells`: an
`update` of a database with an older one parses the SDC files again, once, that
have a `set_false_path` and an option starting with `-h` other than `-hold`, and
otherwise computes the summaries again under the condition of #517.
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

#582 reads a register, pin or net name without a path the same way, for false
paths, clocks and `set_case_analysis`. The references of all three carry
`hierarchical: true` for `-hierarchical` (still present only then), so
`cdc_reading` gets the value `top-level-names`: an `update` of a database with an
older one parses the SDC files again, once, that have a clock, a
`set_false_path` or a `set_case_analysis` and an option starting with `-h` other
than `-hold`. Otherwise it computes the summaries again if some object of these,
other than a `get_ports` one, names a net without an instance chain.
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

#531 stores a clock's and a power domain's name without the braces, quotes and
backslashes of its Tcl word, and so the clock patterns of a constraint.
`cdc_reading` gets the value `clock-names`: an `update` of a database with an older
one parses the SDC and UPF files again, once, that write such a name so. Otherwise
it computes the summaries again if the design has a `set_clock_groups`, whose
objects that name no clock are entries of `unmatched_names` now. The nodes keep
their shape; `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

#532 stores the name without a query that a `create_clock` or
`create_generated_clock` gives for its object, which is not read, as `bare` on the
CLOCK (present only then). `cdc_reading` gets the value `clock-objects`: an
`update` of a database with an older one parses the SDC files with a virtual clock
again, once, and otherwise computes the summaries again if some clock has an
object that no net is bound to or that has an instance path. `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

#533 binds a `-source` object on the clock pin of a register to the net that the
register drives (a CONSTRAINS edge with the role `master_source`, as for its
output pin). `cdc_reading` gets the value `source-pins`: an `update` of a database
with an older one parses the SDC files with such an object again, once, so that
they are linked, and otherwise computes the summaries again if some `-source`
object is bound to no net or has an instance path. `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put.

#530 reads a flattened name that keeps the brackets of an element
(`{m_u1[0]_q_reg}`), which bound no edge before, or one to the register `s` for
`{m_s_reg[0]}` where `m` has an element `s_reg[0]`. `cdc_reading` gets the value
`flat-indexes`: an `update` of a database with an older one parses the SDC files
with such a name again, once, so that they are linked. A bit of a net or register
with a `_` in its name looks the same, so such a file is parsed again too.
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

#529 reads several `/` parts of an SDC path as the one name of an instance that
holds the `/` (`\m/u1`). Such a path bound no edge before, and `{\m/u1}` was
undecided. `cdc_reading` gets the value `slash-names`: an `update` of a database
with an older one, if an instance has such a name, parses the SDC files that have
a `/` again, once, so that they are linked. `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put.

#647 names nothing for a path that starts further down than the top level, when the
summaries are computed, and only what is at the top level for one that starts at
both. A pin of a black-box cell has no CONSTRAINS edge to carry
`hierarchical: true`, so the CLOCK or TIMING_CONSTRAINT node lists the paths asked
with `-hierarchical` as `hierarchical_objects` (`[role, pattern]` pairs, present
only then). `cdc_reading` gets the value `paths-from-top`: an `update` of a database
with an older one parses the SDC files with such a query again, once, and otherwise
computes the summaries again if some object of a clock, a `set_false_path` or a
`set_case_analysis` has an instance path. `SCHEMA_VERSION` and `IR_CODEC_VERSION`
stay put.

### The tool that wrote the database needs no bump (#526)

#526 adds one `meta` key, `tool_fingerprint`: the SHA-256 over the version and
every installed `.py` file of the tool (`pipeline._tool_fingerprint`). It is
written after the graph, and read as the run started, so a cut-off build or an
upgrade during one leaves no key or the older tool's. An `update` that finds
another value, or none, rebuilds. A database from before it has none, so its
first `update` rebuilds, whatever other key it lacks. No table, column or IR
encoding changes; `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put, and
read-only commands show an older database as stored.

A change to what pass 1, the link or a summary computes needs no marker of its
own any more for `update` to pick it up.

### Concurrent VHDL registers need no bump, but one re-parse (#519)

#519 gives the PROCESS of a concurrent VHDL assignment that waits for a clock
edge the CLOCKED_BY and RESETS edges and the attrs `assigns` and `cond_reads`
that a clocked process has, all of existing kinds, and leaves out the READS edge
to its clock. Builds and updates write a new meta key, `vhdl_registers`. An
`update`, with or without a file change, of a database without it parses the
VHDL units again that hold a concurrent assignment that reads a net: no stored
row tells which of them test an edge. `SCHEMA_VERSION` and `IR_CODEC_VERSION`
stay put.

### The bits that a process reads and writes need no bump (#632)

New keys of the attr `parts` of a PROCESS node (#661), each absent where there is nothing to
say: `r` and `w` (`{net: [select, ...]}`), the parts it reads and writes of each net that it
never names whole; `e`, those of its edge terms; `a` (`[[net, [select, ...], {net: [select,
...]}], ...]`), one entry per assignment and written net of a process without a clock that has
several. A connection's `expr_facts` have `parts` (`{"r": ...}`), and a STRUCT node of a
`typedef struct` has `fields: "struct"`, which one of a union has not. Without them a net
counts as read and written whole, so an old database keeps its rows until `update`, which
rebuilds a database another version of the tool wrote (#526). No table, column, metadata key,
payload key or IR encoding changes.

### The bits of a clock vector need no bump (#661)

New attrs, each absent where there is nothing to say. On a PROCESS or assertion node
whose clock is a part of a net or a net of a generate loop: `parts` (`{"c": {net:
[select, ...]}}`, `""` for the whole net). On an `assign` process that copies or gates
parts of nets, and on every VHDL concurrent assignment that copies or gates nets:
`part_copies` (`[[lhs, rhs], ...]`, VHDL written as `ck[0]`, `a&~b`). On both, where the
variable or a net of a generate loop is in it: `loops` (`vars`, `ranges`, `exprs`,
`conds`, `others`, `nets`). `loop_vars` (#371) is now on every INSTANCE in a loop, not
only where a condition is; `loop_conds` stays as it was. The clock summary has
`undecided_clock_bits`, absent where every clock pin is known. An old database has none
of them and keeps its results until `update`, which rebuilds a database another
version of the tool wrote (#526). No table, column, metadata key or IR encoding changes.

### The branches of a process and an instance need no bump (#689)

A PROCESS or INSTANCE that is in an `` `ifdef `` branch of its unit has the attr
`in_branches` also outside a generate block. A database without it lists what the
compile without defines has, as before; `update` rebuilds a database another version of
the tool wrote (#526). The `instances` of `ifdef_compiles_left_out` can be nets.

### The branches of a connection need no bump (#639)

The derived READS and DRIVES edges of a connection in an `` `ifdef `` branch have a
new attr `branches`: `[tests, ...]`, any of which makes the connection, each a list
of `[condition, holds, default]` as in #579. It has several entries if branches
connect the same net to the same port by position. Named connections have the attr
too, and those of the branch that a compile without defines reads. The clock summary
has the keys `ifdef_compiles`, `ifdef_compiles_left_out` and, in an entry,
`only_with`, absent where there is no such connection. `update` rebuilds a database
another version of the tool wrote (#526).

### Reset registers read as data need no bump (#641)

#641 changes what the CDC view computes from the RESETS edges: no node, edge, attr, table or
metadata key changes. `update` rebuilds a database another version of the tool wrote (#526),
and its stored summaries with it.

### Subroutines per branch need no bump (#575)

#575 adds DRIVES and READS edges, and rows of the `assigns` and `blocking` attrs, for what
each `` `ifdef `` branch's declaration of a called task or function does. A package `TASK`
with an `inline_source` ([#284](#package-tasks-of-another-file-need-no-bump-284)) has the
attr `branches`, the tests of the branches it is in as `[condition, holds, default]`, only
if there are some. `update` compares it with the text to find the callers to parse again. It
rebuilds a database another version of the tool wrote (#526).

### Arguments of package subroutines need no bump (#576)

#576 adds node attrs in pass 1, and no table, column or IR encoding. Every `TASK` and
`FUNCTION` of a package has `arguments`, a list of `[name, direction]`, with the
`conditional` flag and the branches after them for an argument of an `` `ifdef `` branch,
and `branches` (#575). A `TASK` whose `inline_source` lacks code of skipped branches has
`skipped_code`, the names that each such statement writes and reads. `task_calls`
([#284](#package-tasks-of-another-file-need-no-bump-284)) is on each `PROCESS` that looks up
a task or function of another file's package, no longer on clocked ones only. Callers get
the DRIVES and READS edges of the arguments. `update` rebuilds a database that another
version of the tool wrote (#526).

### Increments and streaming targets need no bump (#660)

#660 adds DRIVES and READS edges, and rows of the `assigns` and `blocking` attrs, for `s++`,
`s--` and streaming targets, in the shape of those of any other assignment. `update` rebuilds a
database another version of the tool wrote (#526); until then such a register has no driver.

### A module on a reset and on data needs no bump (#651)

#651 changes which modules the clock and reset-domain views analyse per instance: no node, edge,
attr, table or metadata key changes. `clock_domains` can list more modules in
`instance_contexts`. `update` rebuilds a database another version of the tool wrote (#526).

### Type parameters are nodes, no bump (#586)

`parameter type T = logic` is a PARAMETER node with the new optional attr `is_type: true`, the type as
`default` and an `index` like the others, so the `index` of those behind it is one more than before
and PARAMETERIZES edges of overrides by position lead to other nodes. A parameter without the keyword
(`#(int K = 0)`) is a node, too. No table, column or IR encoding changes; `update` rebuilds a
database another version of the tool wrote (#526).

### Constants of packages as indices need no bump (#587)

A name that a unit does not declare, but a package that it imports or `$unit` has as a parameter or
an enum member, gets no stub SIGNAL and no READS edge any more. ENUM_MEMBER nodes have a new
optional attr `default`, the text of the value (`"3'd4"`, `"(3'd4) + 1"`, `"2"`; none behind a
range `K[3]`). PROCESS `elements` can hold `pk::K`. No table, column or IR encoding changes;
`update` rebuilds a database another version of the tool wrote (#526). An `update` links the design
as a whole when a changed file takes a constant out of a package, or adds one that a name in
another file may mean; a new value needs no link.

### SystemVerilog comments are gone before the parse, no bump (#588)

Texts of the code that the graph keeps (a parameter's `default`, a connection's `expr_text`) no
longer hold the comments within them, and the facts of a process are those of the same code without
comments. No attr, table, column or IR encoding changes; `update` rebuilds a database another
version of the tool wrote (#526).

### A bus through one synchronizer per bit needs no bump (#570)

#570 changes the verdict on crossings, `n_flop` to `multi_bit_n_flop` or `gray`, from facts that
the graph has. No attr, table, column or IR encoding changes; `update` rebuilds a database another
version of the tool wrote (#526).

### Globs in the bits and the `_reg` of a register name need no bump (#705)

`ab_reg*`, `v_reg[?]`, `v_reg_*_`, `u/a*` and `v[?]` get CONSTRAINS edges to nets that they did
not name, with the pattern as it is written and `query: "registers"` for a register. The analyses
read from the pattern which bits it fits. No attr, table, column or IR encoding changes; `update`
rebuilds a database another version of the tool wrote (#526).

### Design Compiler's bits of arrays, named types and nets need no bump (#589)

`a_q_reg_3_` and `a_q_3_` get CONSTRAINS edges to nets that they did not name. No attr, table,
column or IR encoding changes; `update` rebuilds a database another version of the tool wrote
(#526).

### A reading for each match of a `get_pins` glob needs no bump (#431)

#431 changes how the crossings read a mixed glob, not its CONSTRAINS edges. In `clock_domains`
an `sdc_pin_direction` entry can have `pins` and `pin_count`, last. No attr, table, column or IR
encoding changes; `update` rebuilds a database another version of the tool wrote (#526).

### Paths through configured VHDL instances need no bump (#480)

SDC names get CONSTRAINS edges, with `via`, through the instances that a configuration binds,
as through other instances. No attr, table, column or IR encoding changes; `update` rebuilds a
database another version of the tool wrote (#526).

### VHDL component generics need no bump (#697)

#697 adds `"generics": [[name, default], ...]` to the entries of `components` (#696) that have
generics, and `generic_map`, `[[formal, expression], ...]`, to the BINDS edge of a binding. A
component configuration without an entity is a BINDS ref with `aspect: "incremental"` and gives
no edge. The `param_overrides` of a stored VHDL INSTANCE are now those of the unit it is bound
to: named after its generics or parameters, in terms of the architecture around the instance. A
value that is not known is `component.generic`, which nothing evaluates. The IR keeps what the
file says. No table, column or IR encoding changes; `update` rebuilds a database another version
of the tool wrote (#526).

### VHDL component ports need no bump (#696)

#696 records the ports of each component declaration, in order, in the optional attr
`components` of the ARCHITECTURE, ENTITY or VHDL_PACKAGE that holds it: per name a list of
`{"blocks": [...], "ports": [...]}`. An INSTANCE of `work.pk.c` has `component_package`. The
CONNECTS edge of a connection by position has the name of the port instead of a position where
the component is known. No table, column or IR encoding changes; `update` rebuilds a database
another version of the tool wrote (#526).

### VHDL object aliases need no bump (#691)

#691 replaces an object alias by what it names before the facts of a file are taken. New
optional attrs, only where a file has such an alias: `aliases` of an ENTITY or VHDL_PACKAGE,
which another file may use, and `alias_ranges` of an ENTITY, VHDL_PACKAGE or ARCHITECTURE, for
the check of a range that another file declares. The facts of a PROCESS in the graph name the
nets; in the IR, an alias of another file stays. No table, column or IR encoding changes;
`update` rebuilds a database another version of the tool wrote (#526).

### VHDL component bindings need no bump (#686)

#686 records more BINDS refs of `role: "binding"`. Their source is an ARCHITECTURE for a
configuration specification. New optional attrs of a ref and its edge: `aspect`
(`"configuration"`, `"open"`), `scopes` (the blocks of a block configuration), `of_library` and
`port_map`; `blocks` and `outer` are in the IR only. A CONFIGURATION has `of_architecture`, an
INSTANCE in a labelled arm of a generate statement `arms`, and the INSTANTIATES edge of a bound
instance the `architecture` it is bound to. No table, column or IR encoding changes; `update`
rebuilds a database another version of the tool wrote (#526).

### Spellings of `set_case_analysis` names need no bump (#481)

A name in braces, quotes or a list gets CONSTRAINS edges with `query: "pins"`, like the bare
name (it was `"ports"`), and `value` has no braces or quotes. No attr, table, column or IR
encoding changes; `update` rebuilds a database another version of the tool wrote (#526).

### Clocks on cells need no bump (#411)

A CLOCK whose object or `-source` is a `get_cells` or `get_clocks` one lists it as
`[query, pattern]` in the optional attrs `other_objects` and `other_sources`, last. It has no
CONSTRAINS edge to the instance any more. No table, column or IR encoding changes; `update`
rebuilds a database another version of the tool wrote (#526).

### A synchronizer cell judged per use needs no bump (#656)

#656 changes which modules the CDC report analyses per instance and adds `sources` and
`source_count` to the entries of `cdc_suspects` in the `clock_domains` payload, only where one
entry stands for several uses of such a module. No node, edge, attr, table or metadata key
changes. `update` rebuilds a database another version of the tool wrote (#526).

### The clock bits of a register need no bump (#688)

#688 lists crossings of the other bits of a vector of which one bit is a clock, and names
the clock by its bit. A VHDL process clocked by a bit records the parts of that net that it
names in the attr `parts`, key `r`, as a SystemVerilog process does. A database without it
gives rows for each such process that reads the net; `update` rebuilds a database another
version of the tool wrote (#526).

### Synchronizers on the bits of a vector need no bump (#685)

#685 changes the verdict (`synchronizer`, `why`) of crossings whose synchronizer drives one
bit of a vector, or whose first stage feeds logic beside a flop. The bits come from facts
that are stored since #632. No node, edge, attr, table or metadata key changes.

### Ties per instance need no bump (#657)

#657 changes which crossings a `set_case_analysis` or `[cdc] static` tie hides, and which
modules are analysed per instance for it. `static_nets` leaves out a net whose tie does not
hold, and an `unmatched_names` entry of `clock_domains` can have `not_apart: true`. No node,
edge, attr, table or metadata key changes. `update` rebuilds a database another version of
the tool wrote (#526).

### A module on a clock and on data needs no bump (#658)

#658 changes which modules the clock and reset-domain views analyse per instance, as #651 does.
`clock_domains` can list more modules in `instance_contexts` and `alias_collapses`. No node,
edge, attr, table or metadata key changes. `update` rebuilds a database another version of the
tool wrote (#526).

### SDC names with a generate block need no bump (#476)

An SDC object that names a net or register with its generate block now has a CONSTRAINS
edge to it. Below an instance the edge has the attributes it has without the block
(`via`, ...). For a net of a top-level unit `query` is `block_nets` or `block_registers`,
values no edge had before: the steps of `pattern` are blocks, not instances. No table,
column or IR encoding changes; `update` rebuilds a database another version of the tool
wrote (#526).

### References by generate block need no bump (#476)

A reference to a name that a unit declares more than once now has edges to the nets it
can mean only, so READS, DRIVES, CLOCKED_BY and RESETS edges go away or have another
confidence. Pass 1 adds three optional attributes: `branch_only` on a SIGNAL that an
`` `ifdef `` branch of its generate block declares (the branches, as in `branches`),
`in_branches` on any other node of a block that is in one, and `blocks_unsure` on a
design unit with generate blocks and a syntax error. A reference that a called subroutine makes may
have `blocks`, and a CONNECTS reference `call_blocks` (name -> blocks): from where the
link looks the name up. No edge has these. The edges of a connection whose name means
another net in each compile have `branches`, as those that branches connect (#639). `holds` (#621) no longer mixes nets of one
name. No table, column or IR encoding changes; `update` rebuilds a database another
version of the tool wrote (#526).

### The generate block of a net needs no bump (#476)

#476 adds attributes to nodes in a generate block: `generate` and
`implicit_blocks`, which an INSTANCE has already, to SIGNAL, PROCESS, ASSERTION and
COVERPOINT, and `blocks` to all five. They are absent outside any block, and free-form
JSON in the `nodes` table and in the IR blobs, so `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put. No id changes. The `unmatched_names` entries of the
`clock_domains` payload get `in_block` / `in_block_count` and `in_block_names` /
`in_block_name_count`, last. An older database
says nothing about the block of a net, so an SDC or `[cdc]` name without the block still
reaches it; the first `update` rebuilds the database since the tool changed
([#526](#the-tool-that-wrote-the-database-needs-no-bump-526)). `merge` does not: it
keeps that reading and warns, by the new `meta` key `net_scopes`.

### The copies below an instance need no bump (#662)

#662 keeps the shared copy of more modules where others are analysed per instance path: no node,
edge, attr, table or metadata key changes. `update` rebuilds a database another version of the
tool wrote (#526), and its stored summaries with it.

### Classic VHDL clock edges need no bump (#646)

#646 adds CLOCKED_BY edges for `clk'event` and `wait until` in VHDL processes, in the shape of
those for `rising_edge` (`edge` is `null` where no level is tested), and the PROCESS attr
`unclear_clock` of #631. `update` rebuilds a database another version of the tool wrote (#526).

### Gates of another clock need no bump (#625)

#625 changes how the CDC view judges one element of a register that also enables a clock gate:
no node, edge, attr, table or metadata key changes. `update` rebuilds a database another version
of the tool wrote (#526), and its stored summaries with it.

### The clock of a flop with an asynchronous control needs no bump (#631)

#631 tells the clock among several edges by what the body reads: such a process gets one
CLOCKED_BY edge at 1.0 and RESETS edges with `evidence: "body_read"`, where it had a CLOCKED_BY
edge at 0.4 for each. A PROCESS whose clock is still not clear has the new attr `unclear_clock`,
the list of its edge terms, from which the build makes its warning. No table, column or metadata
key changes; `update` rebuilds a database another version of the tool wrote (#526).

### VHDL library words need no bump (#624)

#624 records a reference to a word of a standard library (`error`, `read(...)`) in the file IR,
with the attr `library_name`; the link makes an edge of it, without that attr, only where the
unit, its entity or a package they use declares a net of the name. A selected assignment, one to
an aggregate and a conditional one in a process get their DRIVES edges, and an edge function
written with its library no longer makes a net called `ieee`. No table, column or metadata key
changes; `update` rebuilds a database another version of the tool wrote (#526).

### Registers that hold need no bump (#621)

#621 gives a clocked PROCESS the attr `holds`, only where there are any: `[register, source]`
pairs, where the source (the register itself, or a net of the unit it feeds) only brings the
register's own bits back to their places. No table, column or metadata key changes; `update`
rebuilds a database another version of the tool wrote (#526).

### Indexes of a target need no bump (#623)

#623 adds READS edges, and index names in the `assigns` and `expr_facts` attrs, for the
run-time index of an `assign` target or gate output (`w[i]`) and in front of a member
(`sa[i].a`). No new attr, table, column or metadata key; `update` rebuilds a database another
version of the tool wrote (#526).

### Reset bits need no bump (#622)

A process with `negedge r_q[0]` gets a RESETS edge at 1.0 to `r_q`, where it had a CLOCKED_BY
edge at 0.4, and its clock is certain. The edge has one more attr, `part` (`true`, only on a
reset that is a part of its net). A `select: "static"` connection to a reset port is judged in
the summaries; its edge is unchanged. No new table, column or metadata key; `update` rebuilds a
database another version of the tool wrote (#526).

### Members read as method calls need no bump (#620)

#620 adds READS edges, and names in the `assigns`, `cond_reads` and `expr_facts` attrs, for
nets a process reads as `(s.a)` or through a method (`v.or()`). No new attr, table, column or
metadata key; `update` rebuilds a database another version of the tool wrote (#526).

### User-defined primitives need no bump (#629)

The node kind `PRIMITIVE` was in the schema, but nothing wrote it. #629 does, with
two attrs: `ports`, `[{"name", "direction"}, ...]`, the output first, and
`behaviour`: `kind` (`combinational`, `flop`, `latch` or `unknown`), `op` (`copy`,
`invert` or `logic`), and the places of the inputs, from 1, in `data`, `clock`
(`[place, edge]`) and `resets` (`[[place, edge], ...]`). The ports are an attr and
not PORT nodes, because a PORT is one net for all instances, and an instance of a
primitive has a clock and data of its own.

The INSTANCE of a primitive has an INSTANTIATES edge to it and no CONNECTS edges.
Beside it stands a PROCESS of the same path with `style: "primitive"`, `primitive`
and `instance`, and the attrs and edges of the same code by hand. It is on the graph
only, not in the stored parse results. No table, column or metadata key changes;
`update` rebuilds a database another version of the tool wrote (#526).

### Variables of a package need no bump (#573)

#573 stores a `SIGNAL` for each variable of an SV package and of `$unit`, with
`attrs["shared"]` (`"package"` or `"unit"`), a child of the `PACKAGE` or `FILE` node. A
`PACKAGE` that exports gets `exports` (`[[package, name or "*"], ...]`). For `pk::v` in a unit the link adds a `SIGNAL` without a file: its id is
`~net:<unit id>.pk::v`, its name `pk::v`, and `attrs["refers_to"]` the qualified name of the
variable. The new edge kind `refers_to` goes from it to the variable. The stub of an undeclared net
that no reference makes an implicit net (LRM 6.10) has `attrs["undeclared"]`. All of this
is added, so `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put, and the first `update` after
an upgrade is a full build anyway (#526).

An `update` that changes a file with such a package, or with one that exports, links the
design as a whole (the parse stays incremental): the units that use it may mean another
net now, and `ref_index` does not tell which they are.

### Variables of a package in its subroutines need no bump (#704)

A `FUNCTION` or `TASK` of a package gets `shared_use`, absent when it uses nothing: `reads` and
`writes` (names as `pk::v`), `sure_reads` and `sure_writes` (those of a compile without
defines), and `calls` (`[[pkg.name, always], ...]`, the subroutines of other files that it calls). A
design unit may have `task_calls`, as a `PROCESS` has: what its `assign`s,
declarations and port expressions looked up in other files. `called` in the `expr_facts` of a connection
names what only a function in it says. All of this is added, so `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put, and the first `update` after an upgrade is a full build anyway
(#526). An `update` parses the callers of a subroutine again when what it uses changes, itself
or in one that it calls.

### Bound instances need no bump (#578)

The stored IR of a file with a `bind` has the instance without a `DECLARES` edge, and a `BINDS` ref
with `role: "bind"`, `target`, `instances` (the list behind `:`), `scope` and `scope_path` (where the
directive stands). The link rewrites it in memory: the `DECLARES` edge starts at the target, and
`qualified_name` is that of an instance of the target. Its id is still the one of the directive. If
the target has several declarations, each has the instance, the second and later ones with
`@<unit id>` behind the id, all at 0.6. No `BINDS` edge is written for it. `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put: the first `update` after an upgrade is a full build (#526). Later ones
link a design with a `bind` as a whole.

### A `.*` beside connections by name needs no bump (#720)

An instance no longer has the CONNECTS, READS and DRIVES edges of its `.*` for a port that
it also connects by name. Where only some compiles connect it by name, the READS and DRIVES
edges of the `.*` have the attr `branches` (#639) of the others. Beside a `.*` the parser
gives every connection of an `` `ifdef `` branch its `branches`, also if no other branch has one.
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put, and the first `update` after an upgrade is
a full build anyway (#526).

### Branches of a list without a comma between them need no bump (#735)

An instance whose `` `ifdef `` branches connect by name in one and by position in another has
CONNECTS edges of both kinds: those by name have a `port_name`, the others a `position`, which
counts the connections by position only. Each has its `branches`. The nodes and edges of files that
fell back to the branches of a compile without defines are now those of all branches.
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put, and the first `update` after an upgrade is
a full build anyway (#526).

### Calls into an interface or a module need no bump (#721)

A `TASK` or `FUNCTION` of a design unit that uses nets of the unit gets `of_unit: true` and the attrs
that one of a package has: `arguments`, `inline_source` and `shared_use`, in which a net of the unit is
`.d`. In `task_calls` such a subroutine is `@bif.put`; in the `calls` of a `shared_use` the
path to it stands in front (`u|@leaf.f`). A design unit gets `outer_calls`, the calls through a path
and the clocking blocks waited for, whose unit its file does not have: the text of each, with the names of the units it may be in, an empty list if
it is not followed. A `CLOCKING_BLOCK` gets `ports`, as a `MODPORT` has, and `event` with `of_unit`: the
edges (`[["posedge", "ck"]]`) that `@(b.cb)` in another file waits for. That process has
`@bif.cb` in its `task_calls`. All of this is added,
so `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put, and the first `update` after an
upgrade is a full build anyway (#526). An `update` parses the callers again when
the subroutine or the block's event changes.

### Elements of hierarchical names need no bump (#727)

The `REFERS_TO` edge of a hierarchical name can have two more attrs: `elem`, the element of `inst` that
the name means (`[1]`, `[*][0]`), and `apart`, for a net in a generate loop whose elements are
nets of their own. The net of such a name can have `inst_elements`: for each instance the
`ranges` of its indices, those of the loops first, and the index tuples that exist (`valid`). A
design unit gets `index_locals`, the names in an index that something inside the unit hides. All
of this is added, so `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put, and the first `update` after an
upgrade is a full build anyway (#526). In `through` there are now also the units that may give a
parameter in an index its value.

### Hierarchical names need no bump (#571)

For `u.q` in a unit the link adds a `SIGNAL` without a file, as for `pk::v` (#573): its id is
`~net:<unit id>.u.q`, its name `u.q`. Its attrs:

- `hier`: `true`, and `refers_to`, the qualified name.
- `through`: the names of the units on the way, by which an `update` knows whether an edit
  concerns the name.
- `peek`: `true` where the name leaves the unit for another module, and `outside`: the name of the
  unit, if nothing instantiates it. A clock and a synchronizer are judged with these two.

The `refers_to` edge goes to the net of the instance's unit, or to the like net of the next
unit on the way, with `inst` (the instance) and `down` (`true` into the instance; absent
out of it) in its attrs; a net of a generate block or an interface of the unit has no `peek`.
Entries of `clock_domains` may have `read_by_name` and `read_by_name_count`, last. All of this is
added, so `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put, and the first `update` after an
upgrade is a full build anyway (#526).

`b.q` of an interface port (#572) is such a net as well. Its edges go to `bus.q` of the parent, with
the `inst` that connects `bus` to `b`, and it has no `peek`. A net that leads into an interface with
several instances has `buses`, the ids of these interfaces: the analysis tells their instances
apart. A port of a `MODPORT` node has `nets` for `.x(q)`, and `part` if that is not a whole net. In
the graph, an instance in an interface is new.

An external name of VHDL is a net of the same kind. The parser stores it as an extended
identifier, `\<<.tb.u.q>>\`, `\<<^.u.q>>\` or `\<<u.q>>\` (`\<<~u.q>>\` for the path of an alias,
which starts at the architecture), and that is the name in all facts and of the net.

An `update` links the design as a whole when a changed file has a hierarchical name, or
declares or instantiates a unit that one leads through.

### The branches of ports and connections need no bump (#579)

#579 binds a positional connection of a skipped `` `ifdef `` branch to its port in
the compile that reads the branch. New attrs, absent where there is no
conditional:

- PARAMETER `branches`: `[[tests, place], ...]`, one entry per declaration, `tests`
  a list of `[condition, holds, default]`. `place` is the `index`, or `[index, n]`
  for a copy that has no node, the n-th in front of that index.
- `port_branches` of a design unit: `[[index, branches], ...]`, the same for its
  ports. The PORT nodes stay those of a build of the selected branch.
- The third element of a positional entry in INSTANCE `param_overrides` is `tests`,
  no longer `true`. An override that a compile without defines reads may have it too.
- CONNECTS refs of a skipped branch have `branches` (`tests`) and, on the first of
  each branch, `compile`: the list as that compile has it, by `position`, `null` for a
  blank. They are not on the edges.

`update` rebuilds a database another version of the tool wrote (#526), so there is no
new value of `positional_bindings`.

### Attributes in connection lists need no bump (#577)

#577 leaves attributes out of `expr_text` and `expr_facts` of the CONNECTS refs.
The keys and their meaning are the same, and `update` rebuilds a database another
version of the tool wrote (#526).

### Instances that read as primitives need no bump (#569)

#569 gives an instance whose first positional connection is a bit select its
INSTANCE node and refs, of the existing kinds, and takes its names out of
`unseen_reads`. No attr, table, column or metadata key changes; `update` rebuilds
a database another version of the tool wrote (#526).

### `undefineall needs no bump (#538)

#538 adds the op `undefineall` to `macro_events`, with an empty `name` and no
`macro`. It is one event and not an `undef` per name, as the names depend on the
files before: `update` replays it on the table those files give now. Behind it a
unit depends on no earlier macro (`macro_deps`), except that a macro of the
command line is recorded as tested. No table, column or metadata key changes;
`update` rebuilds a database another version of the tool wrote (#526).

### Genvars in the assignment facts need no bump (#749)

#749 leaves the variable of a generate loop out of the index names in the `assigns`
facts of a PROCESS where each iteration reads a part of its own. No table, column or
metadata key changes; `update` rebuilds a database another version of the tool wrote
(#526), and until then the old facts read as logic, the strict side.

### Inverters in the assignment facts need no bump (#606)

#606 gives the `assigns` facts of a PROCESS and the `expr_facts` of a CONNECTS
two more ops beside `copy`, `gray` and `logic`: `invert` (`~x`, also inside a
concatenation) and `not` (`!x`, which is an inverter only for one bit, and the
parser does not know the width). Both were `logic` before. A PROCESS also gets
`shifts`, the names a part of which it loads from another part (`s[1] <= s[0]`),
only where there are any. Every reader but the CDC verdict takes the two ops as
`logic`. No table, column or metadata key changes; `update` rebuilds a database
another version of the tool wrote (#526), and until then the old facts read as
logic, the strict side.

### VHDL selects in port maps need no bump (#574)

#574 gives the CONNECTS edge of a VHDL connection to a static part of a net
(`d => q(1)`) the attr `expr_facts` of #520, from the linker, and the ref and the
edge of a connection in a `for ... generate` the attr `genvars`, the loop
parameters its text names. A database of an older version has neither; the first
`update` by this version is a full rebuild (#526), so there is no key for it.
`SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### Expressions on ports need no bump, but one re-parse (#520)

#520 gives the CONNECTS ref and edge of a SystemVerilog connection that is an
expression the attr `expr_facts` (`op`, `data`, `index`, and `elements` and
`select_drops` when there are any), what a continuous assign of it would
record. The derived READS and DRIVES edges get one for a net the text does not
show (an escaped name, a net a called function reads). Builds and updates write
a new meta key, `port_expressions`. An `update`, with or without a file change,
of a database without it parses the units again that hold a connection of more
than one name; a VHDL one has no such facts, but its summary has to be computed
again. `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put.

### Ids of a header in like-named modules need no bump (#512)

When modules of one name in several files include one header, pass 2 now appends
the module's file to the ids of what the header declares in them:
`cap.svh::process:top.always@1@in:rtl/a.sv`. Each module has its own rows then,
where one row with a DECLARES edge from each module stood before. All other ids
are unchanged. The stored parse results (`file_irs`) keep the plain ids, because
whether an id is shared depends on the other files; `update` tells the copies
apart again when it links. A database from before is rebuilt by the first `update`
since the tool changed
([#526](#the-tool-that-wrote-the-database-needs-no-bump-526)). `SCHEMA_VERSION`
and `IR_CODEC_VERSION` stay put. The meta key `header_scope` ([#497](#the-module-of-a-shared-header-needs-no-bump-497))
is still written; it matters for the headers that like-named packages share, whose
nodes stay stored once.

### Unnamed blocks around one block need no bump (#690)

#690 changes the values of the attrs `generate`, `implicit_blocks` and `blocks` for what is in
an unnamed `begin` / `end` that holds only an `if` or `case`, or in an `if` or `case` that is a
`case` item without `begin` / `end`. The first `update` since the tool changed parses the files
again ([#526](#the-tool-that-wrote-the-database-needs-no-bump-526)). `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put.

### The texts of a macro need no bump (#771)

#771 keeps for each macro that a conditional sets the texts that it may have, with the tests of
the branches that set them (`parser/macro_texts.py`). The stored `macro_events` have two new optional
keys: `where`, the tests around a directive (`[["S", false]]`; `["?", true]` for one whose macro has
changed since, `["", true]` for code that no compile reads), and `again` behind another change of the
macro in the same branch. In `macro_deps`, `varied` now has these texts: a list of
`[tests, signature]` per macro. An include guard's macros are recorded there as well, as it is one
only if no source has defined them before. A database of another version of the tool is rebuilt by
`update` ([#526](#the-tool-that-wrote-the-database-needs-no-bump-526)). `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put.

### The bits of a copied vector need no bump (#664)

#664 reads the attrs `net_aliases`, `part_copies`, `moves` and `assigns` that a PROCESS node has
already, and the `typedef struct` of a port. The PROCESS of an `always_comb` or `always @*` that
copies parts of nets has the new attr `copies`, `[[lhs, rhs], ...]`: `always_comb v = {b, a};`.
A process in a generate loop whose clock does not name the variable of the loop has the new attr
`index_loops`, with the keys of `loops` (#661), when its body does. The `expr_text` of a
connection says what a concatenation on a port copies. Fewer rows in the `clock_domains`
payload, and other `waived_launchers`. A PROCESS, INSTANCE, PORT, SIGNAL, PARAMETER, TYPEDEF,
STRUCT, ENUM or ENUM_MEMBER node has the new attr `cut: true` when a compile may read another
part of its statement than the graph holds (an `` `ifdef `` in it that is not read once per
branch), or `cut: "macro"` when a macro in it has another text in some compile. The `macro_deps`
of a unit have the new key `varied` for that: what the unit found of the macros that it sets or
that have several texts, and uses. No table, column, metadata key, payload key or IR encoding
changes. The first `update` since the tool changed parses the files again
([#526](#the-tool-that-wrote-the-database-needs-no-bump-526)).

### The bits of a struct need no bump (#765)

The STRUCT node of a `typedef struct` has the new attr `members`, `[[name, type, unpacked
dimensions], ...]` in the order of the text. The verdicts of some rows of the `clock_domains`
payload change, and there are fewer rows. No table, column, metadata key, payload key or IR
encoding changes. The first `update` since the tool changed parses the files again
([#526](#the-tool-that-wrote-the-database-needs-no-bump-526)).

### A false path on some bits of a vector needs no bump (#692)

#692 reads which bits a `set_false_path` names from the pattern on its CONSTRAINS edge, and
the bits of a crossing from the attrs of #632. `unmatched_names` of `clock_domains` has a new
`source`, `sdc_partial_false_path`, with the keys of `sdc_undecided_false_path`. No node, edge,
table, column or metadata key changes, and an `update` of a database another version of the
tool wrote rebuilds it (#526).

### A tie on some bits of a vector needs no bump (#693)

#693 reads which bits a `set_case_analysis` names from the pattern on its CONSTRAINS edge.
The `select_drops` attr of a PROCESS or a connection can have a third value besides `"0"`
and `"1"`: `"some"`, for what is not read when some bit of the select is 1, where that
differs from `"1"`. An `unmatched_names` entry of `clock_domains` can have
`bits_unknown: true`. No node, edge, table, column or metadata key changes, and an `update`
of a database another version of the tool wrote rebuilds it (#526).

### Ties behind copies and inversions need no bump (#428)

#428 adds the attr `moves` to a PROCESS that inverts a whole net, or copies one in a
combinational `always`, and the keys `static_derived_count` and `static_derived`,
last in the `clock_domains` payload and only when there is such a net. A database from
before has no such attrs; the first `update` since the tool changed rebuilds it
([#526](#the-tool-that-wrote-the-database-needs-no-bump-526)). `SCHEMA_VERSION` and
`IR_CODEC_VERSION` stay put.

### The order of a filelist needs no bump (#581)

#581 adds one `meta` key, `filelist_order`: the source files of a build with
filelists, in compile order, or `null`. An `update` compares it with the present
order. The row of a filelist in `files`, its FILELIST node and its edges are now
written by an `update` too; before, they stayed as first built. `SCHEMA_VERSION`
and `IR_CODEC_VERSION` stay put.

### The note on a sub-module port needs no bump (#585)

#585 adds a missing `sdc_port_waiver` row to `unmatched_names` of the
`clock_domains` payload. Its keys stay as they are; nothing else changes.

### False paths of one top need no bump (#584)

#584 analyses a module per instance path where a `set_false_path` names an instance
or net of one top-level unit and another uses the module, too. Nothing stored
changes but the `clock_domains` payload, whose rows may split into one per
instance, as for #583 below.

### False paths on ports need no bump (#583)

#583 analyses modules per instance path for a `get_ports` object of a
`set_false_path`, as #516 does for the other objects. The `clock_domains` payload
keeps its keys; rows may split into one per instance. No attr, table, column,
metadata key or IR encoding changes. `update` rebuilds a database another version
of the tool wrote (#526); until then its summary may waive too much.

### Branches inside a statement need no bump (#737)

#737 stores the processes, statements and connections of a skipped branch that were left out
before, with the attrs that a branch around them gives. A FILE node gains the attr `undefines`:
the macros that the unit undefines, sorted, `"*"` for an `` `undefineall ``; it is there only if the
unit has one. The `clock_domains` payload loses the crossings between two processes that no compile
has together. No table, column, metadata key or IR encoding changes. `update` rebuilds a database
another version of the tool wrote (#526).

The same goes for an instance with branches in front of its ports (#763): it is stored as the
instances of all branches, as where each branch holds the whole instance.

### Macros that not every compile has need no bump (#755)

#755 keeps both sides of a test of a macro that another compile may not have. Two stored columns
gain optional values:

- a `macro_events` entry of a `` `define ``, `` `undef `` or `` `undefineall `` that a compile
  without defines reads, but another may not, has `under`: what the branches around it test
  (`[["X", false]]`). Three new ops have `names`. Behind a conditional, `settle` stands if every
  compile has these macros there, and `open` if one may have them undefined; `loosen` stands at an
  `` `else `` of what looked like an include guard. A replay gives the table a build has;
- a name in the `tested` part of `macro_deps` can be a string, the conditions under which the
  macro is defined, as a unit that tests it under the same ones reads one side only.

A FILE node gains the attr `retested`: the macros that the unit sets behind a test of them, sorted,
`"*"` for any; it is there only if there is one. No table, column, metadata key or IR encoding
changes, so `SCHEMA_VERSION` and `IR_CODEC_VERSION` stay put. A stored unit of an older database may
lack a side; `update` rebuilds a database another version of the tool wrote (#526).

### Named overrides in branches need no bump (#539)

#539 gives a named parameter override in an `` `ifdef `` branch the third element that
one by position has in the INSTANCE attr `param_overrides`: its branches
(`[["W", "4", [...]], ["V", "2"]]`). Its ref in a skipped branch has the confidence 0.6. No
table, column, metadata key or IR encoding changes. `update` rebuilds a database another
version of the tool wrote (#526); until then both overrides stay at 1.0.

### Variables of a process need no bump (#767)

#767 changes only the values of the pass-1 `assigns`, `cond_reads`, `moves` and `parts` attrs of a
combinational process with variables of its own, and adds the READS and DRIVES edges of a net that
one of them hides in another block. No attr, table, column, metadata key or IR encoding changes.
`update` rebuilds a database another version of the tool wrote (#526); until then these crossings
are missing.

A clocked process gets the optional PROCESS attr `local_reads`, what its own variables are made of,
and the `op` of an entry in `assigns` is `logic` where such a variable is a run-time index. A
database without them keeps the verdicts of before.

### Overrides that differ per branch need no bump (#760)

#760 lists crossings again that #539 dropped, so the stored `clock_domains` payload may have more
rows, and a hierarchical name with an index that differs per branch may have more READS edges. No
attr, table, column, metadata key or IR encoding changes. `update` rebuilds a database another version
of the tool wrote (#526); until then these rows are missing.

### Bits that a parameter selects need no bump (#753)

#753 reads `w[K]` as the bits that the instances of the module select, so the stored
`clock_domains` payload has fewer rows. No attr, table, column, metadata key or IR encoding changes.
`update` rebuilds a database another version of the tool wrote (#526).

### Shared loop variables need no bump (#750)

#750 gives the READS edge from a process to a variable that its own loop always sets first the
`role` `"loop"` instead of `"rhs"` or `"call"`. The clock and reset analyses leave such an edge out.
Such a variable is gone from the attrs of the process that name what it reads (`assigns`,
`cond_reads`, `elements`), and `i++` in the head of a loop over it makes a DRIVES edge, as `i = i + 1`
does. No table, column, metadata key or IR encoding changes. `update` rebuilds a database another
version of the tool wrote (#526).

### Indexes of a generate loop need no bump (#773)

#773 gives a PROCESS the attr `loop_parts`, only where the variable of a generate loop is in an
index of its `assigns` and not in a form that #749 knows: `nets`, the selects of each net that the
assignments read or write, and the `loops` around them (as in the attr of that name). No table,
column, metadata key or IR encoding changes. `update` rebuilds a database another version of the
tool wrote (#526), and until then the old facts read as logic, the strict side.
#813 gives it to a PROCESS of a VHDL file, too.


### Lists with a struct member need no bump (#757)

A statement with `({v[1], s.b} == 2'b11)` was a syntax error. It now has the nodes and edges that
it has with `(s.b)` in its place, with the `expr_text` and the columns of the source. No attr,
table, column, metadata key or IR encoding changes. `update` rebuilds a database another version of
the tool wrote (#526); until then these statements are missing.

### The bits of VHDL nets need no bump (#664)

A VHDL PROCESS has the attr `parts` with the keys `r` and `w` of a SystemVerilog one, `r.a(1)`
written as `.a[1]`, and `loops` where the variable of a generate loop is in a part. The `expr_facts`
of a CONNECTS edge to a static part of a net (#574) also hold its `parts` and, as `text`, the
part as SystemVerilog writes it (`v[2:1]`); those of a record field have no `op`. A process has no
READS edge to a variable of its own or to the parameter of a loop any more, and no undeclared net
stands for one. No table, column, metadata key or IR encoding changes. `update` rebuilds a
database another version of the tool wrote (#526).

### VHDL port maps by element need no bump (#789)

The IR has one CONNECTS ref for all elements of a port (`d(0) => a, d(1) => b`), with their selects
and actuals in the attr `pieces`. In the graph it is one CONNECTS edge to the port with the
`expr_text` `b & a`, in place of one edge per element to the entity, and READS / DRIVES edges come
with it. The `expr_facts` of a connection to nets side by side hold `data`, `parts` and `text`
(`{b,a[1]}`), without an `op`. An instance of an entity with generics by position has their names in
`param_overrides`. No table, column, metadata key or IR encoding changes. `update` rebuilds a
database another version of the tool wrote (#526); until then these crossings are missing.

### Constants of VHDL units and structs in place need no bump (#664)

An ENTITY, ARCHITECTURE or VHDL_PACKAGE has the attr `constants`, the value of each constant as it
is written, `null` where that is not known. A SIGNAL has `architecture_of`, the entity, if its file
has several architectures of one name. The `parts` of a PROCESS hold an index that is a variable or
loop parameter with its values in place (`[0]`, `[1]`), and `copies` has a pair for each field of a
record aggregate, with `?` for a value that is not read. A net with a `struct` declared in place has
its `members`, as a TYPEDEF has; a member that is such a `struct` has its own members as a fourth
entry. A process has no READS edge to a net of which it only takes an attribute of the type
(`v'length`). No table, column, metadata key or IR encoding changes. `update` rebuilds a database
another version of the tool wrote (#526); until then the false rows stay.

### The clocks that a macro picks need no bump

A PROCESS or an INSTANCE that takes another net in a compile with another text of a macro has the
attr `macro_clocks`, a list of `[what, macro, line, here, other, compiles]`: *what* is empty for the
event of a process, the net that an assignment drives, or `[port name, position]` of a connection.
`query` keeps those that lead to a clock pin. No table, column, metadata key or IR encoding changes,
and no summary: `clock_domains` adds the keys `macro_clocks` and `macro_clock_count` when it is read.
`update` rebuilds a database another version of the tool wrote (#526).

### Loops in a process need no bump (#797)

A SystemVerilog PROCESS has the attr `inner_loops`: for each variable of a `for` or `foreach` loop
in it that its `parts` name, `[first, op, last, direction, step]`, all texts, or `["in", net,
dimension]`. The variable has a name of its own there and in `parts` (`i__for0`), as two loops may
use one name. `parts.a` is also there for a process that names all of a net and a part of it. The
`loops` of a PROCESS have `strides`, and an INSTANCE has `loop_strides`, in the same form, for a
generate loop with a step other than 1; its entry in `ranges` and `exprs` is `null`, as before. The
variable of a `foreach` has no READS edge. No table, column, metadata key or IR encoding changes.
`update` rebuilds a database another version of the tool wrote (#526); until then the false rows
stay.

### The transfer facts of VHDL processes need no bump (#796)

A VHDL PROCESS that is understood has the attrs that one of SystemVerilog has: `assigns`,
`cond_reads`, `elements`, and, without a clock, `copies` and `inner_loops`. `parts` has a list `a` of
what a net is given. All are optional, and a reader takes a process without them as before. No table,
column, metadata key or IR encoding changes. `update` rebuilds a database another version of the tool
wrote (#526); until then a crossing into a VHDL process stays `unknown`.
