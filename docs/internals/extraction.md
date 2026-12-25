# What gets extracted, and how much to trust it

## Extracted constructs

- **Design units:** SystemVerilog/Verilog modules, interfaces, packages,
  programs; VHDL entities, architectures, packages, package bodies,
  configurations
- **Structure:** instances with port connections and parameter overrides,
  ports, parameters/generics, typedefs/structs/enums, functions and tasks,
  `` `include ``/`` `define `` relationships, filelists
- **Verification:** SV classes with inheritance chains (UVM hierarchies and
  roles), constraints, covergroups/coverpoints, assertions, properties,
  sequences, clocking blocks
- **Dataflow:** processes (always blocks, continuous assigns, VHDL
  processes), signals with drivers/readers (process-, assign-, and
  instance-level), clock and reset relationships, CDC-suspect crossings
- **DPI-C boundary (M8):** SystemVerilog `import "DPI-C"`/`export "DPI-C"`
  declarations linked to their C/C++ function definitions via `FOREIGN_BINDS`
  edges (see below)
- **cocotb boundary (M8):** Python cocotb testbenches linked to the DUT they
  drive — `TEST_COVERS` to the DUT module, `READS`/`DRIVES` for `dut.<signal>`
  access (see below)
- **SDC/XDC timing constraints (M10):** `create_clock` → `CLOCK` nodes and
  authoritative clock evidence; `set_*_path`/`set_*_delay`/`set_clock_groups` →
  `TIMING_CONSTRAINT` nodes; object queries → `CONSTRAINS` edges (see below)
- **UPF power intent (M10):** `create_power_domain` → `POWER_DOMAIN` nodes; its
  `-elements` → `CONSTRAINS` edges; isolation/retention strategies in `attrs`
  (see below)
- **Tcl flow scripts (M10):** `read_verilog`/`read_vhdl`/`read_sdc`/`analyze`/
  `add_files`/`source` → `REFERENCES_FILE` edges to the files they name
  (see below)
- **Perl codegen scripts (M10):** `open()` of an HDL path → `REFERENCES_FILE`
  (read/write); a Verilog-emitting generator → `GENERATED_FROM` from the file it
  writes (see below)
- **Package and `$unit` variables (#573):** a `SIGNAL` each, a child of the `PACKAGE` or
  the `FILE` (`attrs["shared"]`: `package` or `unit`). `pk::v` in a unit is a `SIGNAL` of
  that name without a file, a child of the unit, with a `REFERS_TO` edge to the
  variable; a bare `v` that an import brings is the variable itself
- **Hierarchical names (#571):** `u.q` in a unit is a `SIGNAL` of that name without a file, too
  (`attrs["hier"]`), with a `REFERS_TO` edge to `q` of the instance's unit, or to the
  like net of the next unit on the way. The edge says which instance (`inst`) and
  whether it leads into it (`down`) or out of it. `b.q` of an interface port `b` is one, tied
  to `bus.q` for each instance with `.b(bus)` (#572). An external name of VHDL is one, too: before the
  file is parsed, `<<signal .tb.u.q : t>>` becomes the extended identifier `\<<.tb.u.q>>\`
- **An index in a name (#727):** the edge for `g[1].u.q` has `elem: "[1]"` (`[1][*]` if an index
  is not known), beside `inst`, and the net has `inst_elements`, the elements of `u`. Where the
  elements cannot differ, neither is written. `g[1].r` of a net that the loop declares gets an edge with
  `apart`: the analysis takes it for a net of its own
- **Calls through a path (#721):** in `b.put(x)` and `u.f()` the caller gets edges to `b.d`, the net of the
  body behind the path, as if it had named it. What a `TASK` or `FUNCTION` of a module or an
  interface uses of its unit is on its node (`of_unit`, `shared_use`) for callers in other files. A
  `CLOCKING_BLOCK` has `ports`, as a `MODPORT` has
- **`bind` (#578):** the instance of the directive is an `INSTANCE` like others, `DECLARE`d by the unit
  it is bound to. Pass 1 stores it without a parent, with a `BINDS` ref (`role: bind`) that has the
  target; `graph/bound_instances.py` finds the unit before the link
- **Interfaces / protocols (#170):** SV `modport`s → `MODPORT` nodes
  (`attrs["ports"]`: name + direction, and `nets` of an expression); per-unit port groups matching the
  `axi`/`axi-lite`/`apb`/`ahb`/`valid-ready` name families → `PROTOCOL` nodes
  with a `SPEAKS_PROTOCOL` edge from the unit, recognised in pass 1 from the
  unit's own ports (an interface's signals and modports). Confidence is a
  classification tier: 0.4 partial, 0.6 complete required-signal set, 0.8
  confirmed by a declared modport (see `graph/protocols.py` and
  [analyses](../usage/analyses.md))
- **SLN scenarios (M10):** Cadence Perspec `action`s and their `>`-invocations →
  `ACTION` nodes, `INVOKES` (same-file) and `TEST_COVERS` (design module/instance)
  edges (see below)

### C/C++ DPI-C linking

`.c`/`.h` files are parsed with `tree-sitter-c` and
`.cpp`/`.cc`/`.cxx`/`.hpp`/`.hh`/`.hxx` with `tree-sitter-cpp`; each top-level
function **definition** (and prototype **declaration**) becomes a `FUNCTION`
node tagged with its language. An SV `import "DPI-C"` prototype becomes a
`FUNCTION`/`TASK` node and a `FOREIGN_BINDS` edge to the C function it binds —
matched by the **linkage name** (the `c_name = function …` alias if present,
else the SV name). An `export "DPI-C"` binds back to the SV subprogram it
names. Confidence follows the usual contract: a unique cross-file match is
`0.8`, an unresolved foreign name degrades to a `FUNCTION` stub.

Scope (the honest contract): DPI uses C linkage, so a **bare-name** match is the
right tier — C++ name mangling is not modeled (functions in `extern "C"` and
`namespace` blocks are recorded under their bare names), and the C preprocessor
(`#include`/`#define`) and full C type/width modeling are out of scope.

### Python cocotb testbenches

A `.py` file is parsed (with `tree-sitter-python`) **only if it mentions
`cocotb`** — discovery content-sniffs for it, so ordinary Python scripts never
enter the graph. Each `@cocotb.test`-decorated function becomes a `FUNCTION`
node (`language=python`, `attrs["is_cocotb_test"]`) with:

- a `TEST_COVERS` edge to the DUT module (confidence `0.4`);
- `READS`/`DRIVES` edges (confidence `0.6`) for each `dut.<signal>` access —
  `dut.sig.value = …` / `dut.sig.setimmediatevalue(…)` are `DRIVES`, everything
  else (`x = dut.sig.value`, `RisingEdge(dut.clk)`) is `READS` — resolved
  against the DUT module's ports/signals.

The toplevel is chosen by the *runner*, not named in the test, so the **DUT is
resolved heuristically**: the configured top module(s) (`[build].top` in
`hdl-kgraph.toml`) when present, else a filename heuristic (`test_fifo.py` →
`fifo`, `fifo_tb.py` → `fifo`). Scope (the honest contract): `dut.<signal>` is
resolved one level deep (hierarchical `dut.sub.sig` is best-effort), an unknown
signal is skipped rather than stubbed, and the DUT is a name guess — never
elaboration. Because the DUT link is cross-file, `update` re-links a cocotb
design fully (still re-parsing only changed files), like VHDL.

### SDC/XDC timing constraints

`.sdc`/`.xdc` files are scanned by a hand-written Tcl-subset parser (no Tcl
evaluation — only literal `set NAME value` substitution is applied; see
ROADMAP "Risks"). `create_clock`/`create_generated_clock` become `CLOCK` nodes
(`language=tcl`; `attrs` carry `period`/`generated`/`divide_by`/`virtual`);
`set_false_path`/`set_multicycle_path`/`set_input_delay`/`set_output_delay`/
`set_clock_groups` become `TIMING_CONSTRAINT` nodes (`attrs["set_type"]` plus
the from/to/group lists). Each `get_ports`/`get_pins`/`get_cells`/`get_clocks`
object query resolves to the design node it names via a `CONSTRAINS` edge —
exact unique match at 1.0, a glob (`value*`) at 0.8 (unique) / 0.6 (ambiguous);
a constraint naming an object the design lacks is **skipped, not stubbed**.
A `create_generated_clock`'s `-source` objects resolve the same way, on edges
with `role` `master_source` (its own objects have `clock_source`): the clock is
not defined on those nets (#413).

Two analyses consume this (the M5 synergy):

- **Clock evidence.** A `create_clock` on a net is authoritative, so every
  `CLOCKED_BY` edge it backs is upgraded from the 0.4 name heuristic to 1.0
  (`attrs["evidence"]="sdc_create_clock"`). "Backs" is judged in the same
  aliasing as the clock domains, per instance path (#223): a formal shared by
  several instances (a pad buffer stub on a clock pin and a data pin, a
  synchronizer's `d_i`) does not carry the constraint from one instance's net
  to another's. A module-level edge is upgraded when its clock is the
  constrained net in at least one instance path and in every path under a
  top the constrained net lives in (a block testbench's own clock does not
  count against it); a root whose collapse stays unresolved (`degraded`)
  backs nothing.
- **CDC suppression.** A crossing covered by a net/endpoint `set_false_path`,
  or by `set_clock_groups -asynchronous` (cross-group clock pair) or a
  clock-to-clock `set_false_path` when it has a recognized synchronizer
  (#276, `clocks.sdc_verdict`; `[cdc] async_groups = "all"` drops that
  condition), is flagged `declared_safe`; the `clock_domains`/`cdc` report
  partitions these out of the active suspect list and reports a
  `cdc_suppressed_count`. An unsynchronized crossing the domain-level
  declaration covers stays listed with `declared_async: true`.

Because both are cross-file/design-wide, `update` re-links an SDC-bearing
design fully (still re-parsing only changed files), like cocotb/VHDL.

### UPF power intent

`.upf` files are scanned by the same Tcl-subset parser as SDC (they share one
base; UPF is also never evaluated, only literal `set` substitution).
`create_power_domain` becomes a `POWER_DOMAIN` node (`language=tcl`); its
`-elements` resolve to the design's instances via `CONSTRAINS` edges — reusing
the SDC `cells` query, so an exact unique match is 1.0 and a glob is 0.8/0.6,
and an element the design lacks is **skipped, not stubbed**. The `.` element
(the design root) is recorded in `attrs` but draws no edge. The `-supply` and
the `set_isolation`/`set_retention`/`set_level_shifter` strategies that name the
domain via `-domain` are folded into the domain's `attrs` (each strategy keeps
its `applies_to`/`isolation_signal`/`clamp_value`/… options).

The **power-domain report** (`power_domains` query / MCP tool, a persisted
summary with an out-of-core SQL fallback, and an `analyze` digest line) lists
each domain with its resolved element instances, its strategies, and whether it
is isolated — the power-intent analogue of the clock-domain report. Like SDC,
`update` re-links a UPF-bearing design fully.

### Tcl flow scripts

`.tcl` flow scripts are scanned by the same Tcl-subset parser (no evaluation;
only literal `set` substitution). The file-reading commands — `read_verilog`,
`read_systemverilog`, `read_vhdl`, `read_sdc`/`read_xdc`/`read_upf`, `analyze`,
`add_files`, and `source` — become `REFERENCES_FILE` edges from the script to
the file each names, with `attrs["mode"]` recording the kind (`read`/`analyze`/
`add`/`source`). A path argument is told from a flag value heuristically (it has
a directory separator or a recognized HDL/script suffix), so `-format verilog`
is not mistaken for a file. Paths are resolved relative to the script and
normalized to the build-root relpath keyspace.

Resolution happens in pass 2, where the full file set is known: a referenced
file that is part of the build binds to its real `FILE` node; one outside the
analyzed set (a generated or out-of-tree source, or a missing `source`d helper)
binds to an `unresolved:file:` stub — a distinct id, so it never shadows a real
`FILE` node and never raises a dangling-endpoint warning. Like the other Tcl
wedges, `update` re-links a flow-script-bearing design fully.

### Perl codegen scripts

`.pl`/`.pm` scripts are scanned by a line/regex pass (not a Perl parser; scope
is legacy codegen, not Perl semantics). A parenthesized `open(...)` whose path
literal ends in an HDL suffix becomes a `REFERENCES_FILE` edge to that file,
`attrs["mode"]` = `read`/`write` from the open mode (`<` vs `>`/`>>`); both the
3-arg `open($fh, '>', 'x.v')` and 2-arg `open(FH, '>x.v')` forms are handled,
and a trailing `or die "..."` is ignored. An interpolated path (`"$dir/x.v"`)
is skipped — there is no evaluation.

A script containing a Verilog body (`module`…`endmodule`, typically a heredoc)
is flagged a generator (`attrs["generator"]`), and every HDL file it *writes*
gets a `GENERATED_FROM` edge **from the generated file back to the script** (the
same edge M9 reserves for Chisel/Amaranth output). Resolution reuses the
flow-script file binding: the generated/referenced path binds to its real
`FILE` node when in the build, else to a non-shadowing `unresolved:file:` stub.

### SLN scenarios

`.sln` is **Cadence Perspec System Level Notation**, written in the `e`/Specman
dialect (`<' … '>` wrappers, `extend <unit>`, `action <name>` declarations,
`>sub_action` "do" invocations, `in sequence`/`in schedule` scheduling,
`.path.field == value` constraints). Since the format is proprietary with no
public grammar, this is a best-effort line/regex scan, not an `e` parser.

Each `action <name>` becomes an `ACTION` node (the root action *is* the
scenario, so the `SCENARIO` kind is unused for this dialect). Every `>`-invoked
name is recorded on the enclosing action's `attrs["invokes"]` (and constraints
in `attrs["constraints"]`, the `extend` unit on the FILE node), then resolved
two ways in pass 2, both skip-don't-stub:

- an **`INVOKES`** edge to a **same-file `action`** of that name (composition);
- a **`TEST_COVERS`** edge to a design **module/instance** of that name — the
  coverage signal (a Perspec scenario exercising the DUT). Most `>tb_*`
  sequences match neither and produce no edge, only the `invokes` attr.

`.sln` collides with Visual Studio solutions; discovery content-sniffs the
`Microsoft Visual Studio Solution File` header and skips those
(`skipped_reason="visual_studio_solution"`), so only Perspec SLN is parsed.
SLN was the final M10 wedge — the EDA-flow-language track (SDC/XDC, UPF, Tcl
flow, Perl, SLN) is now complete.

### Not extracted yet

Interface **modports**, **checkers**, and **generate
blocks** are defined in the graph schema but have no extraction support yet
— code inside generate blocks is still walked (what a generate block
declares is attributed to the enclosing module), but the blocks themselves do
not appear as nodes. A SIGNAL, INSTANCE, PROCESS, ASSERTION or COVERPOINT in one
says so in its attributes (#476), outermost block first: `generate`, the labels
(`""` without one, `[]` appended for a loop), `implicit_blocks`, the `genblk<n>`
names of unnamed SV blocks, and `blocks`, a number per block that tells the
blocks of the unit apart, as both arms of an `if` may have one label. VHDL
`block` statements count as well. Node ids and qualified names do not contain the
block.

A reference in a block means the innermost SIGNAL or PORT of its name around it. The
next one out counts too, all at 0.6, where a compile exists that has the reference
without the inner one: the inner one is in an `` `ifdef `` branch of its block (attribute
`branch_only`, the branches), or only follows the reference. The branches that the
referring node is in (attribute `in_branches`) can say that the inner one is there, or
that it is not; two conditions are the same if they are written the same. What a function or task
says is looked up from the block that declares it. All nets of the name count where no
declaration is around the reference, and in a unit with a syntax error (attribute
`blocks_unsure`), as code behind the error may be in another block than it seems.

A PROCESS or INSTANCE has `in_branches` outside a generate block, too (#689). There it says
in which compiles the net has that driver, not what a name means. A crossing between two
processes that exclude each other is left out (#737).

The grammar takes a branch where it holds whole statements, items or connections. Where the
text of all branches does not parse, `parser/branch_statements.py` writes each statement with
branches inside it once per choice of them, and says of each line in which branch it now is.
Code whose branch contradicts one around it takes no part in that.
Lines and columns stay those of the source file, so a second process of one statement has an id
like any second declaration on a line.

Some statements stay as they are: those of which the text of all branches parses
(`` {a, `ifdef X b, `endif c} ``), and those that `branch_statements.py` does not write, where
`parser/fallback.py` leaves the text of one branch. What they say of bits, widths and values is
that of one reading. `parser/cut_statements.py` sets the attribute `cut` of each process,
instance and declaration in such a statement (#664): of all that lost a branch, and else only
where the branch changes a concatenation, an index or a range, the header of a loop, the
connection of a port or the value of a parameter. The analyses then take all bits. For a macro
with another text in some compile (`parser/macro_texts.py`, #771) the value is `"macro"`: the graph
holds what a compile without defines reads, and the kind of a synchronizer goes by that.

The grammar also rejects some valid lists with a struct member in the parentheses of an
expression, such as `({v[1], s.b} == 2'b11)` and `({y, s.a, s.b})` (#757). If a text has syntax errors,
`parser/member_lists.py` writes parentheses around these members, which means the same, and
the new tree is taken if it has fewer errors and none at another place. What the graph says of
the text (`expr_text`, columns, errors) is that of the source.

An SDC object names a SIGNAL in a block by its blocks (`gg.a_q`, `u/gg/a_q`), which
`graph/block_paths.py` reads before the other readers look for nets outside any block. A glob
in the bits or the `_reg` of a register (`v_reg[?]`, `ab_reg*`, #705) is read by
`graph/name_globs.py`: pass 2 binds the nets of which a bit may fit, and the analyses, which know
the dimensions, read which bits do.

If one of these matters to you, an issue with the
smallest HDL file that needs it is the most useful contribution.

### User-defined primitives

A `primitive` is a PRIMITIVE node with its ports and what its table does
(`parser/primitives.py`, #629). `mux2 u (y, a, b);` can be an instance of a
primitive or of a module, and either may be declared in another file, so pass 1
stores an INSTANCE for both. The link then adds a PROCESS for each instance of a
primitive (`graph/primitives.py`), which drives and reads what the same code by
hand would. The stored parse results do not have it: `update` parses the callers
of a primitive again when its table changes, or when its name becomes a module.

## Node ids

A declaration's id is `<file>::<kind>:<dotted scope path>`, for example
`rtl/top.v::instance:top.u_counter`. Where several declarations of a file
share kind and path (the branches of an `` `ifdef `` in both-branches mode),
the first one keeps that id and the others append where they stand:

| Declaration | Id ends in | Example |
|---|---|---|
| first | the path | `top.u` |
| second, or the next on a line of its own | `@<line>` | `top.u@4` |
| that id is taken too (a third one on a line, or a third copy of a spliced header) | `@<line>:<column>` | `top.u@4:86` |
| ... and that one too (several from one macro use) | `@<line>:<column>#<n>` | `top.m@8:3#2` |

When modules of one name in several files include the same header, each has its
own copy of what the header declares (#512). The ids of all these copies end in
`@in:` and the file of the module: `cap.svh::process:top.always@1@in:rtl/a.sv`.

Line and column are those of the source file, counted from 1, the column in
characters (#435; for VHDL, C/C++ and SLN since #489). Tcl, SDC and UPF, where a
loop runs one command several times, have no column: `c@4#2`. Text that a macro stands for is at the line and column of
the macro's use; `#2`, `#3`, ... count what one use declares, in order. So no
edit of another file moves an id, a header's macros included, unless it
changes which of these declarations there are. Treat ids as opaque keys: the
line and kind of a node are in its own fields.

## Confidence: the honest contract

Every cross-file edge carries a confidence score, so the graph is explicit
about what was proven syntactically vs inferred by name matching:

| Score | Meaning |
|---|---|
| `1.0` | resolved (same-file definition, or unique match with imports honored) |
| `0.8` | unique cross-file name match (or cross-language match) |
| `0.6` | ambiguous (multiple candidates; one edge per candidate) |
| `0.4` | heuristic (e.g. `CLOCKED_BY` inferred from `clk`/`clock` naming) |

Unresolved targets (vendor IP, encrypted models, missing includes) become
stub nodes marked `unresolved`, rendered as `[?]` by `tree` and listed by
`query unresolved` — the graph is always connected and queries never
dead-end silently. Ambiguous matches render as `[~0.6]`.

## Mixed Verilog/VHDL designs link into one hierarchy

VHDL names are case-insensitive (normalized to lowercase, original casing
kept in attrs); `tree` and `query` cross the language boundary in both
directions, and a VHDL configuration or configuration specification overriding a
component's default binding is honored
([how](../usage/analyses.md#vhdl-component-bindings)). An object alias is read as the
object ([how](../usage/analyses.md#vhdl-object-aliases)). Cross-language matches are by name at confidence ≤0.8 —
never 1.0 — because vendor tools may bind differently (case folding,
library prefixes, extended/escaped identifiers, generic-dependent
wrappers); the score is the honest contract.

The full node/edge schema and the per-milestone extraction details are in
[ROADMAP.md](../../ROADMAP.md).
