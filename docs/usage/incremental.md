# Incremental updates, watch mode, and change analysis

The database is a derived cache that stays fresh as you edit.

## `update`

`update` re-parses only changed/added/removed files plus their dependents —
files that `` `include `` an edited header or expand a macro it defines —
and re-links everything else from stored parse results. One file edited in
the synthetic 2000-file benchmark corpus updates in about 1.5 s (budget
< 1.8 s). That corpus has no clocks. On a real SoC the time goes to the
clock, CDC and RDC summaries, which cover the whole design: with 435 files,
about 7 to 8 s for an edit that changes logic, and about 1 s for one that
changes only comments. SDC names with wildcards that may be flattened
netlist names (`get_cells *a_b_reg*`) add to that, with the size of the
hierarchy. See
[where the update time goes](../scale/benchmarks.md#where-the-update-time-goes).

The database write is scoped to the change too: when the pass-2 link is
incremental, `save_incremental` reads and rewrites only the dirty closure's
rows (the touched files' nodes/edges, fileless stubs, and the re-resolved
clean references) rather than diffing the whole `nodes`/`edges` tables — so a
one-file edit touches ~0.04 % of the rows on the 2000-file corpus. The result
is byte-identical to a full rebuild. As of v2.0 the incremental link is itself
memory-bounded by default: it re-resolves the dirty closure straight from SQLite
(selective IR decode, out-of-core `TEST_COVERS`) instead of loading the prior
graph, so neither the read nor the write scales with the design — see
[scalability.md](../scale/scalability.md).

### Headers spliced into several files (#446)

A node declared in a header that a file `` `include``s belongs to that file
(its compilation unit), though its `file` is the header. Each node and
pass-1 edge records that unit (`unit` in `nodes` / `edges`), and `update`
re-links a re-parsed file by it: a header's nodes go with a file that stops
including it, or come back as another includer's, exactly as a full build
keeps them (the first includer in compile order owns them). An includer in an
`` `ifdef `` branch that a compile without defines skips comes after all others
(#537): the header's code is in that compile, so it keeps the confidence 1.0. A
module that one file gets twice that way, in two branches or in a branch and outside
of it, is there once.

Several files can define a module of the same name and include the same header
in it. Each of these modules has its own copy of what the header declares (#512),
told apart by the module's file: `cap.svh::process:top.always@1@in:rtl/a.sv`.
Only such headers have ids like this. So when an edit gives a header a second
module of the name, or takes it away, the ids change in the other, unchanged file
too: `update` parses that file again and says why (`another module top includes
cap.svh too`, `no other module top includes cap.svh any more`).

Before #512 the header's processes and instances were stored once, and their
names were resolved in one of the modules: the last in compile order, by `build`
and by `update` (#497). An older database may hold another choice,
which can hide a crossing, so the next `update` parses the files that share
such a header again, once, and reports `shared header's module not recorded`.
Likewise, an `update` could rate a reference to an undeclared net at 0.8 instead
of 0.6 (#496); the next one parses the files with such a reference again, once:
`confidence of an undeclared net too high`. An `update` that added the port an
undeclared net is connected to could leave out the edge from the module to the
net (#495); that is mended the same way: `module of an undeclared net not
recorded`.

`update` also records the macros each file tests (`` `ifdef ``, `` `ifndef ``,
`` `elsif ``; every name of an [expression](build-inputs.md#conditions-a-name-or-an-expression))
and expands without defining them. When an earlier file starts
or stops defining one, such as the include guard of a header both include,
every later file that read it is re-parsed too, and `update` reports it with
the reason (`` `ZBODY_SVH now defined ``, `` no longer defined ``,
`` changed ``). An edit that changes no such macro re-parses only the edited
file. A file whose record of these macros is missing is re-parsed once, even
when no file changed, and reported as `macro state not recorded`. Databases
written before #483 have such files: those with a clocked process that calls a
package task of another file.

A file whose both-branches text does not parse is read again with some
conditionals [resolved](build-inputs.md). `update` follows the headers that any
of those texts includes, whether it was used or rejected (#484). In a database
written before that, such files are re-parsed once, reported as `fallback
includes not recorded`. When a header that a file splices starts or stops being
a unit of its own (another file's `` `include `` of it came or went), the file
is re-parsed too (`includes body.svh`), and so is every file that splices a
header whose own `` `include `` now resolves.

A header need not be a source file of the build: its suffix may be another
(`body.inc`), or it is in a `+incdir+` directory and no filelist names it, or an
`exclude` pattern matches it. `update` follows it all the same (#543). Each file
records what every `` `include `` in it and in its headers resolved to, and the
content hash of each header it read. `update` looks each include up again and
compares the hashes, so it also sees a header that was missing and now exists,
one that is gone, and one that now stands before another in the search order
(`` include 'body.svh' now reads first/body.svh ``). That holds as well for a
header a filelist names before it exists (#534), and for an `` `include `` that
names its file by a macro (`` `include `HDR ``, #535). In a database written
before that, the files with an `` `include `` are re-parsed once, reported as
`included files not recorded`.

`update` writes the new file hashes in the same transaction as the graph, and
marks the database (meta `update_pending`) until the summaries refreshed
after it are written too: if a step after the write fails, the next `update`
rebuilds instead of reporting the database up to date.

Until then the graph is the new one and the summaries (clocks, CDC, RDC, ...) are
the old ones, so `query cdc` can miss a crossing that the last edit made. Every
command that reads such a database says so on stderr (#524); its exit code and
its output stay as they are:

```text
warning: an update of this database did not finish or is still running, so this answer may be out of date; if no update is running, run `hdl-kgraph update`
```

Where the answer is a JSON object (`--json`, `tools`, the MCP server) the text is
also its last key, `database_warning`. A `--json` answer that is a list, as of
`query cdc`, has no place for it: read stderr. An `update` that stops before it
writes, on a parse for example, leaves the last good database without a warning.

### When the summaries are kept (#454)

The clock / CDC / RDC, subsystem, power, protocol and UVM summaries, the
derived `TEST_COVERS` edges and the SDC `create_clock` upgrade are computed
from the whole design. `update` recomputes them unless nothing they read has
changed. It keeps them only when all of these hold:

- **No row changed.** Every node and edge the update would write is the one
  stored: ids, names, files, line numbers, confidences and attributes. SDC and
  XDC commands, guards and objects are nodes and edges too. Comments and white
  space change no row; an edit that moves a line does.
  This is so whether the link was incremental or not (#817).
- **The settings are the same:** `[build].top`, and `[cdc]` `static`,
  `same_clock` and `async_groups`, in the same order.
- **The tool is the same**: after an upgrade `update` rebuilds everything
  ([below](#after-the-tool-changed-526)).
- **The stored summaries are complete and current.** The transaction that
  changes a row also withdraws the mark that says so (meta `summary_inputs`);
  the end of the recompute puts it back. A schema migration withdraws it too.
  After an interrupted or failed update, or two updates that overlapped, the
  next `update` rebuilds.

`update --full` always recomputes everything.

### After the tool changed (#526)

Another version of the tool can read the same sources differently: a fix can
list a crossing the old version missed. So the database records which tool wrote
it, by version and by a digest of the installed sources, and the first `update`
by another one is a full rebuild, also when no file changed. It says why:

```text
full rebuild: the tool changed (2.6.0 -> 2.7.0)
```

The next `update` is incremental again. A database that does not record the
tool, which is every one from before this change, is rebuilt once too.

- In a **checkout of hdl-kgraph** the sources change with every pull and every
  edit of a `.py` file. The next `update` then rebuilds (`the installed sources
  of the tool changed (2.6.0)`), which takes as long as a `build`: about 30 s on
  a 435-file SoC. To work with a changing checkout and a large design, install
  the tool apart from it.
- **`watch`** does this when it starts. A running `watch` keeps the code it
  started with, so restart it after an upgrade: otherwise it and the new version
  rebuild the database in turns.
- **`detect-changes`** lists files, so its list and its exit code do not change.
  It adds a note on stderr (``note: the tool changed (2.6.0 -> 2.7.0); the next
  `update` rebuilds the database``), and with `--json` the key `tool_changed`.
- **Queries** do not look at it: they show an older version's result until the
  next `update`.

This covers every case on this page where a database "from before" a fix is
re-parsed, recomputed or rebuilt once: such a database is now rebuilt because the
tool changed, and gives that reason instead of the one named there.

### Where SQLite cannot enable WAL (#494)

The default link hands the write only the part of the graph it linked again,
which can be applied only in place, in SQLite's WAL mode. SQLite refuses WAL
where the file system has no shared memory, as on some network file systems.
There every `update` that finds a change is a full rebuild, and says so:

```text
full rebuild: the database is not in WAL mode and cannot be updated in place
```

The result is what `build` stores. `--no-bounded-link`, designs with VHDL and
`--enrich` have the whole graph in memory: they reuse the stored parse results
and rewrite the database. To get the fast path back, put the database on a
local disk (`--db`); the first update there may rebuild once more.
`update` also rebuilds when the database is removed or replaced while it runs.

A database that was built where WAL works, and then copied to or mounted from such
a file system, cannot be read there at all (#525). `update` rebuilds it, whether a
file changed or not:

```text
full rebuild: the database cannot be read here: unable to open database file (it is in SQLite's WAL mode, which needs shared memory and a writable directory)
```

Every command that only reads (`query`, `lint`, `status`, ...) and the MCP tools end
with the same text as an error, and name the two ways out: `hdl-kgraph build` there,
or a copy in a local directory. A database that is only locked by another program, or
that is damaged, is not rebuilt.

Versions up to 2.6.0 stored that part as the whole database, without a
warning. The next `update` that finds a change repairs such a database, and
the files it lost count as added. Only if every lost file has been deleted
since can it call a database of an unreleased version up to date: run
`hdl-kgraph build` once then.

### When the link is not incremental

The parse is always incremental; the pass-2 *link* re-resolves only the dirty
closure except in these cases, which still re-link the whole design (the
reason is reported as `incremental_link_skipped` in the build report):

- the design contains **VHDL** (library/architecture scoping is not modeled);
- it contains a SystemVerilog **`bind`** or a VHDL **configuration**;
- the build is **enriched** (`--enrich`);
- the edited file declares **variables of a package** (#573), or now other **constants** of one
  than before (#587);
- a **hierarchical name** leads through a unit of the edited file (#571);
- the edited file has a port that can be of an **interface** behind another port (#542);
- a filelist compiles the files **in another order** (#581).

That is planned to stay so (#90): on a real design the analysis after the link takes nearly all
of the time, and a dependency that `update` missed would leave an old edge. An edit that changes
no row skips that analysis [here, too](#when-the-summaries-are-kept-454).

Flow scripts and test benches do **not** force a full re-link (#90). SDC/XDC,
UPF, Tcl flow scripts, Perl generators, SLN scenarios and cocotb tests resolve
their references across files (to ports, instances, files, the DUT), so their
refs are simply re-resolved on every incremental update — they are few next to
the HDL references. The SDC `create_clock` upgrade of CLOCKED_BY confidence is
re-applied design-wide after the link, so it stays exactly what a full build
computes.

An edited filelist is followed as well (#581). A file it adds or drops is parsed
or removed like any other. When it compiles the same files in another order, all
files are linked again, because the first or the last of several files can decide
who owns a header or which macro is read; only the files that then read another
macro are parsed again. A comment in a filelist links nothing.

A net on an instance array (`leaf #(.W(K)) u [3:0] (.d(a_q));`) is split over the
elements or goes whole to each, by widths that can depend on a parameter of the
module around it. When an edit changes what the instances of that module set the
parameter to, in any file and over any number of levels, `update` resolves the
connections of the array again (#540); it does not parse its file again.

A change to the effective build inputs (defines, incdirs, the set of filelists,
library map) falls back to a full rebuild automatically, as does a database
written by an older schema version or by [another version of the
tool](#after-the-tool-changed-526) — there is no in-place migration,
because rebuild *is* the migration.
So does, once, a database from before every port kept its type, if it has a
SystemVerilog/Verilog port without one: non-ANSI ports (#450), and ANSI ports
that continue the one before them, as `q` in `output reg [7:0] y, q` (#482).
The same goes for one from before such a port continued no port of another
`` `ifdef `` branch (#488), if it has a port that gives no direction in its
header.
So does one from before VHDL extended identifiers kept their case (#436), if
it holds one.
So does one from before a blank positional connection (`cap u(, clk, d);`) kept
its place (#508), if a SystemVerilog/Verilog instance is connected by position,
or has no connection in a file with a parse error.
So does one from before a signal declared by a type name alone (`byte_t q;`)
kept its type (#514), if it holds one.
So does one from before a use of a macro had the text a compile without defines
gives it (#511), if it was built without defines and a skipped `` `ifdef `` branch
defines or undefines a macro.
So does one from before the arguments of a skipped `` `ifdef `` branch took no
place in a task or function call (#510), if it was built without defines, holds a
SystemVerilog/Verilog task or function and tests any macro.
So does one from before a process said which one element of a net it reads (`q[1]`,
#548), if a SystemVerilog/Verilog process reads a net of more than one bit; so
one from before unpacked dimensions counted for a net's width (#509) is rebuilt
too.
A database from before a false path on a pin kept to that pin (#515) is not
rebuilt: if some `set_false_path` names a port with `get_pins`, the next `update`
computes the summaries again from the stored graph, once.
So it does for one from before a crossing needed every launching register waived
(#517) or a false path kept to the instance it names (#516), if some
`set_false_path` names anything but clocks.
So it does for one from before a path that fits instances of two modules named
nothing (#521), under the same condition or if a clock is defined on a path.
So it does for one from before a pin that a path only passes was said (#518), or
before a `-to` inout pin read as an input one (#522), if some `set_false_path`
names a port with `get_pins`.
So it does for one from before a half false path through a net was judged past
logic (#523), or before a `get_cells` name without a path was one of the top
level (#521), if some `set_false_path` names anything but clocks. So it does for
one from before a register, pin or net name without a path was (#582), if an SDC
object other than a `get_ports` one names a net without an instance path. For
these two it also parses the SDC files with `-hierarchical` again.
So it does for one from before a `set_clock_groups` object that names no clock was
said (#531), if there is a `set_clock_groups`. It parses the SDC and UPF files with
a clock or power domain name in braces, quotes or backslashes again.
So it does for one from before a clock object that defines the clock on no net was
said (#532), if some SDC clock has an object that no net is bound to or that has an
instance path. It parses the SDC files with a clock
without one again, as that may have a name without a query.
So it does for one from before the clock pin of a register named a clock as a
`-source` (#533), if some `-source` object names no net or has an instance path. It
parses the SDC files with such a pin again.
For one from before a flattened name could keep the brackets of an index
(`{m_u1[0]}`, #530) it parses the SDC files again that may have such a name.
For one from before a path could go through an instance with a `/` in its own name
(`\m/u1`, #529) it parses the SDC files with a path again, if the design has such
an instance.
For one from before a path started at the top level (#647) it computes the summaries
again, if some object of an SDC clock, `set_false_path` or `set_case_analysis` has an
instance path, and parses the SDC files that ask for one with `-hierarchical` again.

```bash
hdl-kgraph update                  # re-parse only what changed, re-link, save
hdl-kgraph update --full           # force a full rebuild
hdl-kgraph watch ./rtl             # debounced update on every save burst
```

`watch` needs the `watchdog` extra (`pip install 'hdl-kgraph[watch]'`) and
survives failing updates (a file deleted mid-update is reported, watching
continues). It prints the `warning:` lines `update` prints (#264: config
warnings, names that match no net), each once: an update whose warning is
unchanged does not repeat it, and a warning that goes away and comes back
is printed again. A change to an included file counts whatever its suffix, if
the file is below the watched directory; the next save sees one elsewhere.

### What an update re-evaluates for SDC/XDC

The invariant is **`update` == `build`**: after any edit, an incremental
`update` stores exactly the graph, the summaries and the `unmatched_names`
a fresh `build` of the same tree stores. `tests/test_incremental_equivalence.py`
enforces it, with a case per SDC behaviour below that includes an edit
flipping the result. An SDC/XDC result can depend on HDL files the
constraint file never names, so an `update` does not stop at the files
you edited:

- **Every SDC/XDC reference is re-resolved.** Constraint files are
  always-live scripts (see above): their `get_ports` / `get_pins` /
  `get_nets` / `get_cells` / `get_clocks` objects are linked again on every
  `update`, even when only an HDL file changed.
- **The CDC/RDC summary is recomputed whole.** The `clock_domains`
  payload is rebuilt once per `update` that changes any row or setting (see
  [above](#when-the-summaries-are-kept-454)) from the updated graph (from the
  database through the SQL twins on the default bounded path), never
  patched. All the SDC decisions below are made there, at analysis time,
  not in pass 1.
- **Attributes derived design-wide are rebuilt with it.** The SDC
  `create_clock` upgrade of CLOCKED_BY edges (confidence 1.0, `evidence:
  "sdc_create_clock"`) is applied again after the link, to the whole
  design, and every edge it upgraded before is re-resolved first. A clock
  that no longer backs an edge (its guard now fails, its net was renamed,
  or it now names only one instance of a module, #296) loses the upgrade.
- **SDC `if` / `foreach` guards flip on HDL edits (#283, #295, #304).**
  Pass 1 keeps a guard such as `if {[llength [get_ports -quiet tck_i]] >
  0}`, its absence tests and `else` branches, and a `foreach` over one
  `get_* -quiet NAME` object as a `guard` attr. The analysis decides it
  against the current design. Adding, removing or renaming the port, cell,
  net or pin it tests in an HDL file turns the guarded commands on or off,
  and adds or clears the `sdc_guard` entry, with no edit to the SDC file.
- **Configured tops decide what is top-level (#295).** A guard's `ports`
  object, a `get_ports` check (`sdc_port`, `sdc_port_waiver`) and the
  CLOCKED_BY upgrade count a port as top-level when it belongs to a
  configured `[build].top` or to a unit nothing instantiates. The
  configured tops are part of the build options, so changing `[build].top`
  makes `update` fall back to a full rebuild. An HDL edit that instantiates
  a unit nothing instantiated before (a testbench wrapping the design), or
  removes the last instance of one, changes which units are top-level, and
  the next `update` decides the guards and port checks with that.
- **Per-instance expansion of SDC objects (#279, #296).** Whether an SDC
  clock, `set_false_path` or net-tying `set_case_analysis` object with an
  instance path (`[get_pins u0/u_mmcm/CLKOUT0]`) expands its module per
  instance is decided from the current hierarchy. Adding a third instance,
  or instantiating the module elsewhere, changes which copies are
  constrained and which stay listed. An object under a failed guard expands
  nothing.
- **Package tasks and functions (#284, #576).** What a call in another file
  drives, and a synchronizer written as a package task, is found in pass 1 of
  the caller. When `update` sees that the arguments of a package's task or
  function (`arguments`), its body (`inline_source`), or the `` `ifdef `` branch
  it is in (`branches`, #575) changed, it re-parses the
  clean files whose processes call it too (reported as `calls
  package task <pkg.task>`). If that adds nothing to re-parse, it falls
  back to a full rebuild.
- **Generated-clock chains across SDC files (#311).** The clocks
  `get_clocks -include_generated_clocks` adds are found by following
  `create_generated_clock` chains through every SDC file of the build.
  Editing one file (a `-source` or `-master_clock` in `clocks.sdc`), or the
  HDL net a `-source` names, changes what a `-group` in another file covers,
  and can add or clear `sdc_generated_clock` entries.
- **Indexed steps re-resolve on HDL edits (#474).** `{u1[0]}` names an
  element of the instance array `u1` or an escaped name `\u1[0] `, never
  `u10`: adding or removing either in an HDL file flips the waiver and the
  object's `unmatched_names` entry on the next `update`.
- **Flattened names re-resolve on HDL edits (#479).** `m_u/a_q` names the SV
  instances `m/u` in that case only: renaming `U` to `u` in an HDL file flips
  the waiver on the next `update`. A database built before #479 drops a
  waiver of the wrong case on its first `update` that finds a change.
- **An ambiguous path loses its waiver on HDL edits (#477).** `{u:a_*}`
  names the one `u` of the design; adding a second one under another parent,
  or in another module, drops the waiver and warns on the next `update`. A
  database built before #477 drops a waiver of both on its first `update`
  that finds a change.
- **Register-name objects re-resolve on HDL edits (#316).** A
  `set_false_path` `-from` / `-to` `get_cells a_q_reg` or `get_pins
  a_q_reg/D` names the net `a_q` only when no instance is called `a_q_reg`
  (checked when the reference is re-resolved) and a clocked process drives
  `a_q` (checked by the analysis). Turning `a_q` into a flop, renaming it or
  adding an instance `a_q_reg` in an HDL file flips the waiver, and the
  object's `set_false_path` entry, on the next `update`; so does moving that
  instance into a generate block, where it no longer has the plain name
  (#415), or out of it. A Quartus path `m:leaf:s_reg` is read again when an
  instance `s_reg` of the unit `leaf` comes or goes under `m` (#478), and
  `{leaf:p:q_reg}` when an instance `p` of the unit `leaf` does (#513); a
  database built before #513 drops the wrong waiver on its first `update`
  that finds a change.
  Since #328 the same holds for a Design Compiler bit (`a_q_reg_3_`: turning
  `a_q` into a vector or a scalar), a glob stem, and `w_reg[0]` beside an
  instance `w_reg` (making `w_reg` an instance array, or no longer one), and
  since #475 for `w_reg_0_`; a database built before that gives the waiver to
  the element on its first `update` that finds a change. Since
  #437 it holds for a glob path with a lower-case pin (`{u*/s_reg/d}`:
  renaming the port `d` of the instance it names leaves the registers it
  matches).
  A net folded into its instance's name (`m_u_a_q`, #417) is read again
  too: a real net or instance of that name takes it over, and a second
  reading that holds the net makes it ambiguous.
- **Port directions of joint false paths (#342).** Whether a
  `get_ports` object of a false path with several options is a `-from`
  output port or a `-to` input port is read from the port's current
  declaration. Turning an `input` into an `output` in an HDL file flips the
  waiver and the object's `sdc_port_direction` entry on the next `update`.
- **Pins of hierarchical instances (#391).** Whether a `set_false_path`
  `get_pins u/q` object is a pin of an instance, its direction and the flop
  its `sdc_pin_direction` entry names are read from the current HDL. Turning
  `q_reg` into an assign, renaming the flop or the port, or adding and
  removing the SDC line updates the entry and the warning on the next
  `update`, as a build would.
- **Pins a path only passes (#518).** Whether the path past a `-to` / `-from`
  pin ends in a flop of the instance is read from the current HDL: adding a
  flop inside `u` removes the `sdc_pin_feed_through` entry and the warning on
  the next `update`, and removing it brings them back. So do the pin's
  direction (`input` to `inout`) and whether the path ends in a reset (#522).
- **The half false path warning is said after linking (#307).** A
  `set_false_path` with only `-setup` / `-hold`, `-rise` / `-fall` or a
  one-edge object is checked against the false paths of every SDC file of
  the build, by any name of the same net. Removing the matching half in
  `b.sdc`, or naming it by another name, adds or clears the
  `sdc_half_false_path` entry and the build warning for a command in
  `a.sdc`, which was not edited. An HDL edit that adds or removes a crossing
  past logic does so for a `-through` half (#523).
- **Undecided joint false paths (#314).** Whether `-from` / `-through` /
  `-to` options can be matched together depends on the RTL: a crossing
  stays listed with a `sdc_undecided_false_path` entry while the `-to` (or
  `-from`) net is one of several nets its register process drives. An HDL
  edit that gives the process a single net makes the command decided (the
  crossing is waived and the entry goes away), and the reverse edit brings
  the entry back.
- **False paths on some bits (#692).** Whether `-through [get_nets {w[0]}]` waives a crossing
  depends on the range of `w` and on the bits that the registers read and write. An HDL edit
  that makes a flop read `w[1]` too lists its crossing again, with a `sdc_partial_false_path`
  entry, though the SDC file did not change. A glob (`{w_reg[1?]}`, `ab_reg*`, #705) is read
  again as well: a new width or a new register `ab_reg2` changes what it names.
- **Instance objects in false paths (#329).** Which flops a `get_cells
  u_sync` object stands for depends on the RTL: renaming the instance
  makes the object match nothing (its crossings listed again, the object
  said), and an edit that adds or removes the module's other instances
  adds or removes the per-instance expansion it needs (#279). `update`
  re-resolves the SDC objects and re-reads the hierarchy, as `build`
  does.
- **`-through` nets on the combinational path (#327).** Whether a
  `-through` net is on every combinational path from the launching flop
  to the crossing net depends on the RTL: an HDL edit that routes the
  crossing net's logic through the net waives the crossing, one that
  bypasses it lists the crossing again, and one that adds a second path
  around it makes the command a `sdc_undecided_false_path` entry.

A `[cdc] static`, `same_clock` or `async_groups` change with no file edit
re-runs only the summaries, from the database (see
[analyses](analyses.md)).

## `detect-changes`

```bash
hdl-kgraph detect-changes          # M/A/D lines vs the last build
hdl-kgraph detect-changes --git    # ...or vs git HEAD (any ref works)
hdl-kgraph detect-changes --svn    # ...or vs the svn base (any revision works)
hdl-kgraph detect-changes --p4     # ...or the Perforce workspace's local changes
hdl-kgraph detect-changes --vcs    # ...or auto-detect which VCS the tree uses
hdl-kgraph detect-changes --closure  # ...and the unchanged files `update` parses again
```

`--git`, `--svn`, and `--p4` each take an optional ref/revision
(`--git main`, `--svn r42`); `--vcs` picks git/svn/p4 automatically from the
tree (`.git`/`.svn`, or a configured Perforce connection) and diffs against
that VCS's default ref. Perforce support reports the *local* workspace changes
(opened files plus reconciled on-disk edits) and needs a configured p4 client.

Exit codes follow the `git diff --exit-code` convention so scripts can tell
the cases apart: **0** nothing changed, **1** changes detected, **2** error
(missing database, bad config, VCS unavailable, ...). `--json` emits the change
set as structured data. After an upgrade of the tool a
[note](#after-the-tool-changed-526) says that the next `update` rebuilds.

Without a VCS option the list has every included file, too, whatever its suffix
and also if no filelist names it (#543). The VCS options list files with an HDL,
script or filelist suffix only.

### `--closure` (#536)

`--closure` adds a `~` line for each unchanged file that the next `update` parses
again, with the reason `update` prints:

```text
M a.sv
A new.svh
~ b.sv (`G no longer defined)
~ d.sv (include 'new.svh' now resolvable)
```

It runs the steps of the `update` up to the link and writes nothing, so it finds
also what only the changed text tells: a macro that is no longer defined, a
package task with another body, a second module of one name that includes the
same header. It therefore preprocesses the design and parses the changed files.
A header in between that is no source file is listed as well.

If the next `update` would rebuild the database, a note on stderr gives the reason
(`build options changed (...)`, `the previous update did not finish`), and `--json`
has it as `rebuild`. The `~` lines are then the stored dependents of the changed
files, though a rebuild parses every file. The exit code still says only whether a
file changed: 0 with that note alone. A failure inside these steps is an error (2).

With a VCS option the changes are not those since the last build, so the list has
the stored dependents only: who includes a changed file, uses a macro it defines,
or includes a file that was added. A file that only tests a macro (`` `ifdef G ``)
may be missing from it, and a note on stderr says so.

## `impact`

```bash
hdl-kgraph impact rtl/uart_tx.sv   # what does my change affect?
hdl-kgraph impact fifo --files     # affected files instead of design units
```

`impact` walks reverse `INSTANTIATES`/`IMPORTS`/`INCLUDES`/`EXTENDS` (plus
VHDL `USES_PACKAGE`/`IMPLEMENTS`/`BINDS` and macro-use) edges transitively:
the instantiating parents, importers, includers, and subclasses a change
can break. `--max-depth` limits the radius; `--json` emits records for
scripting.
