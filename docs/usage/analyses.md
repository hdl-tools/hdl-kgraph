# Analyses

The M5 analyses turn structure into insight. Dataflow (`DRIVES`/`READS`) is
extracted from always/process blocks, continuous assigns, and instance port
directions; clocks and resets carry evidence scores (sensitivity-list proof
= 1.0, name-pattern heuristics = 0.4).

```bash
hdl-kgraph query clock-domains     # clock nets, alias-merged across hierarchy
hdl-kgraph query cdc               # signals driven in domain A, read in domain B
hdl-kgraph query reset-tree        # async vs (heuristic) sync resets
hdl-kgraph query rdc               # resets launched in domain A, resetting flops in B
hdl-kgraph query drivers ready     # what drives signal 'ready' (--readers flips it)
hdl-kgraph query uvm               # UVM components by role + TEST_COVERS links
hdl-kgraph query power-domains     # UPF power domains, elements + strategies
hdl-kgraph query protocols         # AXI/APB/AHB/valid-ready port groups + roles
hdl-kgraph query subsystems        # top-level subsystems + how they relate
hdl-kgraph lint                    # unconnected ports, undriven/unread signals,
                                   #   dead modules, redundant parameter overrides
hdl-kgraph metrics --communities   # fan-in/out, hubs/bridges, Louvain subsystems
hdl-kgraph visualize -o graph.html # self-contained interactive HTML
hdl-kgraph export --format graphml # GraphML/GEXF/JSON for Gephi, Cytoscape
```

The `query`, `lint`, and `metrics` reporting commands take `--json` for
scripting. `visualize` and `export` write files instead (`export --format
graphml|gexf|json`). If the last `update` did not finish, every one of them
[warns on stderr](incremental.md#update).

## SDC/XDC support at a glance

The CDC report and the RDC view read the build's `.sdc` / `.xdc` files. A
constraint has one of four effects on a crossing:

- **suppress**: the crossing is `declared_safe`, moves to `cdc_suppressed`
  and is counted in `cdc_suppressed_count` (an RDC entry in
  `rdc_suppressed_count`);
- **declared_async**: a synchronized crossing is suppressed, and an
  unsynchronized one stays listed and counted, with `declared_async: true`.
  An RDC entry is never suppressed this way, only marked;
- **tie**: the net hands no domain on (`static_suppressed_count`,
  `rdc_static_suppressed_count`);
- **same clock**: the two clocks are one domain (`same_clock_suppressed_count`,
  `rdc_same_clock_suppressed_count`).

| SDC command or form | Effect on CDC / RDC | Details |
|---|---|---|
| `create_clock` on `get_ports` / `get_pins` / `get_nets`, a black-box pin, an instance path, or a register's output pin (`get_pins div_reg/Q`, `/QN`, in any case: the net the flop drives, #403, #437) | Names an SDC clock for the commands below and upgrades CLOCKED_BY evidence; suppresses nothing itself. A clock on a cell (`get_cells`) or a clock defines nothing, and the build warns (#411) | [objects](#sdc-objects), [instance paths](#sdc-instance-paths), [expansion](#sdc-instance-expansion) |
| `create_generated_clock` with `-divide_by 1` / `-multiply_by 1` or `-combinational` | same clock as its `-source` | [same clock](#same-clock) |
| `create_generated_clock`, any other ratio | Its own domain; a master for `get_clocks -include_generated_clocks` (`-master_clock`, else `-source`, chained across SDC files) | [generated clocks](#sdc-generated-clocks) |
| `set_clock_groups -asynchronous` / `-logically_exclusive` / `-physically_exclusive` (also the bare form: every clock) | declared_async; `[cdc] async_groups = "all"` makes it suppress | [clock groups](#sdc-async-groups) |
| `set_false_path` naming only clocks: `-from` and `-to`, or one side only (the other side is every SDC clock) | declared_async, as clock groups | [clock groups](#sdc-async-groups) |
| `set_false_path` on a net, port or pin (`-from` / `-through` / `-to`), a black-box pin, or a register name (`get_cells a_q_reg`, `a_q_reg_3_`, `a_*_reg`, `a_q_reg*`; `get_pins a_q_reg/D`, `/CE`, `/CLR`, `-through a_q_reg/Q`, the pin in any case, #437) | suppress, in CDC and RDC alike | [false paths](#sdc-async-groups), [objects](#sdc-objects) |
| `set_false_path` on a hierarchical instance (`get_cells u_sync`, a path `u_top/u_sync`, `gen_blk[0].u_sync`, or a flattened netlist name `gen_blk_0__u_sync`, #343, #351), alone or with other options | suppress the crossings whose capturing (`-to`) or launching (`-from`) flop is under the instance, in CDC and RDC alike (one element of an array or loop: that element's copy, #349); `-through` an instance suppresses the crossings whose paths pass through its pins (one end under it, or every combinational path through a process under it), and is a `sdc_undecided_false_path` entry when only some paths do; an instance with no flop under it (`-from` / `-to`), or no crossing passes through (`-through`), is a `set_false_path` entry | [false paths](#sdc-async-groups), [objects](#sdc-objects) |
| `set_false_path` with several options including a net | suppress only the crossings that match every option together; a `-to` port (`get_ports`) is a path endpoint and matches no crossing | [false paths](#sdc-async-groups) |
| `set_false_path -through` a net on the combinational path (assigns, combinational `always`) from the launching flop to the crossing net, in one option or several | suppress when every path from the launching flop passes through the option's nets; when only some do, or the path cannot be followed, the crossing stays listed and the command is a `sdc_undecided_false_path` entry | [false paths](#sdc-async-groups) |
| `set_false_path` on a pin of a hierarchical instance (`get_pins u/d`, a module port), alone or with other options | suppress only the crossings whose paths pass that pin, not every one on its net: those that go on into `u` (an input pin) or come out of it (an output pin) (#515); a `get_nets` object (`get_nets u/d`) names the whole net | [false paths](#sdc-async-groups) |
| `set_false_path` on some bits of a vector (`get_nets {w[3:0]}`, `get_cells {w_reg[0]}`, `get_cells w_reg_0_`), with a glob too (`{w_reg[1?]}`, #705) | suppress only the crossings whose bits are all named, by one command or by several; one that also takes another bit, or whose bits are not known, stays listed, and the command is a `sdc_partial_false_path` or `sdc_undecided_false_path` entry (#692) | [bits](#false-path-bits) |
| `set_false_path` with only one of `-setup` / `-hold` or `-rise` / `-fall`, or an object named only by `-rise_*` or only by `-fall_*` options | Nothing alone; halves on the same net or clock pair combine, across SDC files | [false paths](#sdc-async-groups) |
| `set_case_analysis 0` / `1` (`zero`, `one`, `1'b0`, `1'b1`) on a net, port, pin or a register's output pin (`get_pins sel_reg/Q`, `/q`, #403, #437); `rise` / `fall` tie nothing | tie; a flop reading the tied net itself stays listed; a tied mux select passes only the operand it picks | [case analysis](#sdc-case-analysis) |
| `set_input_delay -clock C` on an input port (`-clock C`, `{C}`, `[get_clocks C]`) | The port is launched in `C`'s domain: a flop of another clock reading it is a crossing | [input delay](#sdc-input-delay) |
| `set_multicycle_path`, `set_max_delay`, `set_min_delay`, `set_output_delay`; `set_input_delay` without one known clock or on a port that is not an input | Stored, not read by CDC / RDC | — |
| Tcl `set`, `lappend`, `foreach` / `if` over known values, `{*}` and `[list ...]` | Evaluated; a command with an argument that cannot be evaluated is not read, with a warning | [control flow](#sdc-control-flow), [lists](#sdc-tcl-lists) |
| `if {[llength [get_ports -quiet p]] > 0}`, absence tests, `else`, `\|\|`, `get_nets` / `get_pins` / `get_cells`, `foreach v [get_ports -quiet p]` | The guarded commands are read under a guard that the analysis decides from the design | [guards](#sdc-guards), [wider](#sdc-wider-guards), [foreach](#sdc-foreach-guards) |
| Query flags `-quiet`, `-verbose`, `-hierarchical` / `-hier`, `-nocase`; `-include_generated_clocks` | Not object names: `-hierarchical` makes a name without a path one of every level ([top level](#sdc-top-level-names)), `-quiet`, `-verbose` and `-nocase` are dropped, and `-include_generated_clocks` adds the generated clocks. Any other flag (`-filter`, `-regexp`, `-of_objects`, ...): the command is not read, with a warning. A unique prefix of an option (`-include`, `-q`) is that option; an ambiguous one is not known | [query flags](#sdc-query-flags), [prefixes](#sdc-query-option-prefixes) |
| Any other query (`get_registers`, `all_inputs`, a proc), or one that names nothing (`[get_ports {}]`) | The command is not read, with a warning; a `set_clock_groups` keeps its other groups, a generated clock is read without its `-source` | [unread queries](#sdc-unread-queries) |

What the analysis cannot apply is never dropped silently. Each name or
command that does nothing, or does less than it seems to, is a build
`warning:`, a `query cdc` / `query rdc` note and an entry of the
`clock_domains` payload's `unmatched_names` (at most 10 listed,
`unmatched_name_count` exact), sorted by `source` in this order, then by
name. The `sdc_undecided_false_path` entries, found while the crossings are
matched, take their place in this order too (#322):

| `source` | What it is | Keys |
|---|---|---|
| `static` | A `[cdc] static` pattern that ties no net; optional `in_block`, last, as for `set_false_path` (#476) | — |
| `same_clock` | A `[cdc] same_clock` member that matches no net; optional `in_block`, last, as there (#476) | `group` |
| `set_case_analysis` | An SDC case-analysis object that ties no net; optional `flattened` / `flattened_count`, as for `set_false_path` (#392), and `indexed`, as for `set_false_path` (#427), and `declared_in` with `below` or `top_units`, and `in_block`, as there (#582, #476) | `file`, `line` |
| `sdc_same_clock` | A `-source` or own object of a divide-by-1 / combinational generated clock that matches no net, or cannot say which of several copies it names (`declared_in`), so it merges nothing (#413); optional `flattened` / `flattened_count` and `indexed`, as for `sdc_clock` (#413), and `below` or `top_units` (#582), or `in_block` (#476) | `group` |
| `sdc_clock` | An own object of a `create_clock` / `create_generated_clock` that matches no net; optional `flattened` / `flattened_count`, as for `set_false_path` (#392), and `indexed`, as for `set_false_path` (#427), and `declared_in` with `below` or `top_units`, as there (#582); optional `reason`, last (#532): `copies` (the object fits several copies and names none), `port` (only an internal net has the name of a `get_ports` object) or `bare` (a name without a query, which is not read), with `copies`, at most three full paths, plus `copy_count` past that; or `in_block`, as for `set_false_path` (#476). `query: "cells"` or `"clocks"` for a `get_cells` or `get_clocks` object, which no clock can be on (#411) | `clock`, `file`, `line` |
| `sdc_clock_copies` | An own object of an SDC clock that fits several copies of a net which are analysed as one, so that the clock is defined on each (#532); `copies` / `copy_count` as for `sdc_clock` | `clock`, `file`, `line` |
| `sdc_clock_source` | A `-source` object of a generated clock that matches no net, so the clock has no master from it (#533); not one that an `sdc_same_clock` or `sdc_generated_clock` entry covers. Optional keys as for `sdc_clock` | `clock`, `file`, `line` |
| `sdc_port` | A `get_ports` object (of a clock, `set_false_path` or net-tying `set_case_analysis`) that matches only sub-module ports; still applied, or names nothing (`ambiguous: true`) | `clock` or `command`, `file`, `line`, `declared_in` |
| `set_false_path` | A false-path object that waives nothing; `query: "clocks"` for a `get_clocks` object that names no clock, `query: "cells"` for an instance with no flop under it (#329), plus `role: "through"` for a `-through` instance no crossing passes through (#340); optional `flattened` (at most three readings, plus `flattened_count` past that) when a flattened `get_cells` name splits into several instance paths (#372), or a `get_nets` / `get_pins` / register object under such a name into several paths (the readings name the whole object, #392), then `flattened_instance: false` for those, as their readings are not instance paths (#396); optional `indexed`, last, when the object names an instance array or a generate loop by a plain step, which names no element (#427): the object with an every-element index in its own style (`u[*]/a_q`, `u[*][*]` for a 2-D array, `g[*].u/a_q` for a loop, Quartus `u:*:a_q`); optional `below`, last, when a `get_cells` name without a path or `-hierarchical` has instances below the top level only: at most three paths that name them, plus `below_count` past that, or `top_units` when `[build].top` names several units, one inside the other, that each hold one (#521); the same for a register, pin or net name without a path, after `declared_in`, the modules that have one (#582); and for a path whose first step is only further down than the top level, then `relative: true` and, where the object also reads as a flattened name from the top level, `flattened_name_of` with those paths (#647); and optional `in_block`, last, when only generate blocks have a net of the name: where, as `unit.block.net`, at most five, plus `in_block_count` past that, then `in_block_names`, how to write it from the top level, at most three, plus `in_block_name_count` past that (#476) | `file`, `line` |
| `set_clock_groups` | A `-group` object that names no clock, so its command declares nothing for it (#531); `matches` (at most 3, plus `match_count` past that) when it is a pattern: a group is read by name only | `file`, `line` |
| `sdc_guard` | An object a guard needs that does not exist, or (`negate: true`) must be absent and exists: the commands under it are not read; optional `in_block`, last, as for `set_false_path` (#476) | `query`, `file`, `line` |
| `sdc_port_waiver` | A `get_ports` false path that matches a top-level port but waives some crossing only through a sub-module port | `file`, `line`, `declared_in`, `command`, `waived`, `waived_count` |
| `sdc_half_false_path` | A one-check, one-transition or one-edge false path that no other false path of the build completes | `name` (its objects), `file`, `line` |
| `sdc_undecided_false_path` | A false path that the graph cannot match to a crossing, which stays listed: several options it cannot match together, a `-through` net or instance, or a pin of a hierarchical instance (#429, #515), on only some of the combinational paths into the crossing (#327, #340), or an instance object, a register name or a net under one element of an array or loop it cannot match (#329, #343, #350, #387; past the element cap, or a net the elements share, #349) | `name`, `file`, `line`, plus `reason` when it is one of these at every crossing (#590): `instances` (a net stands for several instances, whose module has too many, more than 4096, to be analysed one by one) or `bits` (the command names bits, and which ones the crossing takes is not known, #692) |
| `sdc_partial_false_path` | A false path on some bits of a vector (`{w[0]}`, `{w_reg[0]}`, `w_reg_0_`) that covers some of the bits a crossing takes, or may take, but not all of them, so the crossing stays listed (#692) | `name` (its objects), `file`, `line` |
| `sdc_pin_feed_through` | A `-to` input pin or `-from` output pin of a hierarchical instance (`get_pins u/d`, `get_pins u/q`) that the path of a crossing passes on its way to (from) a flop outside the instance: no end of that path, so the crossing stays listed (#518). Also when the same line waives other crossings; not when some other line waives every crossing of this kind. Since #522 also a pin whose path ends in the reset of a flop, and a `-from` inout pin, which cover no path past logic | `file`, `line`, `role` (`to` / `from`), `listed` (the names of the crossings' nets, at most 5, plus `listed_signal_count` past that), and last `reason` (`reset` / `inout`) in the cases of #522 |
| `sdc_generated_clock` | A generated clock whose master is not known, while some `get_clocks -include_generated_clocks` object is read; for `reason: "source"`, an optional `object` (the first `-source` object that names no net and that a hint says how to write), then `flattened` / `indexed` / `in_block` for it, as for `sdc_clock` (#413, #476) | `file`, `line`, `reason` (`source`, `master_clock`, `chain`) |
| `sdc_other_top` | A path that names something at the top level of one unit and fits only further down in another unit that nothing instantiates, with no `[build].top` to say which the file is for (#647): `named_in`, the units it names something in (at most five, plus `named_in_count` past that), and `below`, the paths that name the others (at most three, plus `below_count` past that). It does take effect on what it names. `role: "source"` for a `-source` object of a generated clock | `file`, `line`, `command` or `clock`, `named_in`, `below` |
| `sdc_port_direction` | A `get_ports` object of a false path with several options that matches a port of the wrong direction: a `-from` output port (no path startpoint) or a `-to` input port (no path endpoint); that match waives nothing (#342). Since #347 also the `-from` object of a single-option false path that matches a top-level output port, and since #348 a `-through` object that matches an output port (no flop-to-flop path passes through it): with other options any output port, alone a top-level one. Since #365 also a lone `-to` input port of a configured top that is also instantiated by another unit (`applied: true`, `declared_in`): the net reading is kept and warned rather than silent | `file`, `line`, `role` (`from` / `through` / `to`), plus `applied` and `declared_in` when kept as its net (#365) |
| `sdc_pin_direction` | A `-to` object of a false path that matches an output pin of a hierarchical instance (`get_pins u/q`, a module port), or a `-from` object an input pin (`get_pins u/d`): no path endpoint or startpoint, so it is read as a point on the path, alone and with other options: it waives the crossings on its net that pass it (#515) and none into or out of the flop behind it (#391). A `-to` input or inout pin and a `-from` output pin are not noted: they follow the path past the pin, as `-through` does (#429, #522). But a `-to` object that names only clock pins (`get_pins u/cb`) is, as no crossing passes them (#430) | `file`, `line`, `role` (`from` / `to`), `direction` (`output` / `input`), plus `flop` (the object naming the flop behind the pin: `u/q_reg/D`, `u/q_reg` for a flop it captures only through its reset, `u/a_q_reg` for a `-from`) when one captures (`-to`) or launches (`-from`) a crossing; plus `pins` (at most three, with `pin_count` past that), the pins the entry is about, when a glob matches something else as well (#431); plus `flops` when there are several, and `clocks`, the SDC clocks on a clock pin (each at most three, with `flop_count` / `clock_count` past that, #430) |

A bare name that matches nets only outside the top-level units also
carries `declared_in`. See [names that match no net](#unmatched-names) and
the sections linked above. In `query cdc` / `query rdc`, the `static`,
`same_clock`, `set_case_analysis`, `sdc_same_clock`, `sdc_clock` and
`set_false_path` entries share one `note: matches no net, so it ...:` line
(`waives nothing` when every entry is `set_false_path`, `ties or merges
nothing` when none is, and `ties, merges or waives nothing` when mixed,
#372); every other source has a line of its own. Since
#330 these include `note: SDC guard object does not exist, so the
commands under it are not read: nope (get_ports, c.sdc:5).`, its
`negate` twin `note: SDC guard object exists, so the commands that need
it absent are not read: ...`, and `note: generated clock's master is
not known, so -include_generated_clocks does not add it: cdiv (c.sdc:3;
its -source objects carry no clock).`, whose reason is the build
warning's, and since #342 `note: set_false_path get_ports object of the
wrong direction (a -from or -through output port or a -to input port), so
that match waives nothing: qb (-from, c.sdc:3).` (the `-through` output
port since #348), and since #391 `note: set_false_path object matches a
pin of a hierarchical instance, which is no path startpoint or endpoint,
so it is read as a point on the path, not as the flop behind it: u/q
(-to output pin, c.sdc:3; name -to [get_pins u/q_reg/D]).`, and since #518
`note: set_false_path -to or -from a pin of a hierarchical instance that
the path only passes, so it stays listed (use -through): u/d (-to,
c.sdc:3; listed: w).`, and since #522 `note: set_false_path -to or -from a
pin of a hierarchical instance that does not cover a path past it, so it
stays listed (use -through): u/rn (-to, c.sdc:3; path into a reset; listed:
r).` (`-from an inout pin` for the other case), and since #647 `note: SDC path names
something at the top level of one unit and fits only further down in another: p/r
(set_false_path, c.sdc:3; names only what the top level of unit_tb has: ...).`. Every one of
these decisions is made when the
summaries are computed, so `update` gives what `build` gives after an HDL
or SDC edit ([incremental](incremental.md#what-an-update-re-evaluates-for-sdcxdc)).

## Caveats — reports, not gates

- <a id="like-named-modules"></a>**Modules of one name in several files are all
  analysed.** A compile takes one of them; the reports show the crossings of each,
  with its file. When they include the same header, each has its own copy of what
  the header declares (#512), and the build warns: `module 'top' is defined in
  a.sv and b.sv, each with cap.svh included in it: every one is analysed, though a
  compile takes only one; leave the others out of the build (exclude, or a
  filelist)`. A net that goes through a module that several of them instantiate can
  be reported under the name it has in another one of them.
- **CDC findings are *suspects*, not violations** — an SDC `set_false_path`
  on a net or endpoint covering a crossing, or a `set_clock_groups` /
  clock-to-clock `set_false_path` covering a *synchronized* one (#276, see
  below), marks it `declared_safe`, and the report partitions it out of the
  active list (a `cdc_suppressed_count` keeps it visible); a net an SDC `set_case_analysis`
  ties hands no domain on (#222, counted in `static_suppressed_count`, see
  below); a crossing between clocks the `[cdc] same_clock` config declares
  one domain, or an SDC divide-by-1 / combinational generated clock and its
  source, is not listed (#248, #250, counted in
  `same_clock_suppressed_count`, see below); everything else is worth
  reviewing.
- <a id="sdc-async-groups"></a>**Asynchronous clock groups keep unsynchronized crossings listed (#276).**
  To a timing tool, `set_clock_groups -asynchronous` (or
  `-logically_exclusive` / `-physically_exclusive`) and a clock-to-clock
  `set_false_path -from [get_clocks a] -to [get_clocks b]` mean "do not time
  these paths". A CDC review reads them the other way: the clocks are
  asynchronous, so every crossing between them needs a synchronizer. Such a
  domain-level declaration therefore suppresses only the crossings it covers
  that have a recognized synchronizer (`n_flop`, `gray`, `handshake`,
  `async_fifo`); an unsynchronized one, the unsafe `multi_bit_n_flop`
  included, stays in `cdc_suspects` and in `cdc_suspect_count` /
  `unsynchronized_count`, with `declared_async: true` (last in the entry,
  present only when true) so a reviewer sees the SDC declares its clocks
  asynchronous; `query cdc` marks it `[SDC: declared async]`. A
  `set_false_path` on a net, port or pin (`-from` / `-to` / `-through`
  objects) is a deliberate waiver and still suppresses every crossing it
  covers. A `set_false_path` with only one of `-setup` / `-hold` (or of
  `-rise` / `-fall`) still has the other check timed, so it is no waiver:
  it neither suppresses a crossing nor marks one `declared_async`, and
  the build warns once per SDC file with the lines of such commands
  (#280, said after linking since #307); with both flags of a pair it is a full false path. Likewise an
  object named only by `-rise_from` / `-rise_to` / `-rise_through` (or
  only by the `-fall_*` options) of one role covers one edge, so that
  false path alone waives nothing and a clock named that way marks no
  crossing `declared_async`; the same warning names it (#297). False
  paths that together cover both edges of an object waive it like a
  plain option: a `-rise_to` and a `-fall_to` on the same object, in one
  command or two. A one-edge object of another role restricts the whole
  command (`-rise_from [get_clocks a] -to [get_ports x]` covers `x` only
  for paths launched on `a`'s rising edge). Checks and transitions
  combine the same way (#305): a `-setup` and a `-hold` false path (or a
  `-rise` and a `-fall` one) on the same objects, or on the same clock
  pair (`-from [get_clocks a] -to [get_clocks b]`, a clock-level
  declaration: unsynchronized crossings stay listed `declared_async`),
  waive like one plain command, and combine with
  one-edge objects too (`-hold -through n` with `-setup -rise_through n`
  and `-setup -fall_through n`). `-setup -rise` with `-hold -fall` leaves
  setup on falling data and hold on rising data timed, so it waives
  nothing. Since #307 the warning is said after linking, from the same
  cover both builders waive through: it names only the commands that the
  false paths of all SDC files of the build, by any name of the same net
  (`get_nets a_q` and `get_nets u_sub/x`; `get_pins u_sub/x` completes only
  the crossings that pass the pin, #515), leave uncovered, one line per
  SDC file, and each is a `sdc_half_false_path` entry of `unmatched_names`
  (`name`: the command's objects; `file`, `line`), in the order of the
  [source table](#sdcxdc-support-at-a-glance). A half whose objects match no net or clock pair at all (only
  cells, or names that match nothing, said on their own) is not said: a
  plain false path there would waive nothing either; a half whose
  objects span several options (#314, below) is said when some crossing
  it matches stays timed, and a single-option half is not said when
  every crossing on its nets is waived with them. A `-through` half alone
  in its line is judged by the crossings past logic too (#523): with
  `assign m = ~a_q`, `-setup -through [get_nets a_q]` is not said when
  `-hold -from [get_clocks a] -to [get_cells q_reg]` completes it for the
  crossing on `m`, and is said while another crossing it matches, on `a_q`
  or past it, stays listed. A false path whose objects span several options
  and include a net reads them together (#314): `-from A -through N -to B`
  waives a crossing only when its launch matches `-from` (the launch
  clock, or the net its launching register drives), its net matches every
  `-through` option (the crossing net, the launching register's net, or a
  net on the combinational path between them, #327 below; the objects of
  one option are alternatives, and repeated `-through` options must all
  match) and its capture matches `-to` (the capture clock, or a
  net its capturing register drives); an absent option matches anything.
  A `-to` port (`get_ports`, or a bare name, which is read as one) is a
  path endpoint of its own, not a name for the flop behind it (#324): the
  path into the flop that drives output port `qb` ends at that flop, so
  `-from [get_clocks a] -to [get_ports qb]` (an output I/O exception),
  `-from [get_cells a_q_reg] -to [get_ports qb]` and `-through [get_nets
  a_q] -to [get_ports qb]` waive no crossing, and say nothing: the command
  is read, it only covers no flop-to-flop path. Name the flop to waive the
  crossing into it: `-to [get_pins qb_reg/D]` or `-to [get_cells qb_reg]`
  (#316). A `-to [get_nets qb]` keeps the reading above (a net the
  capturing register drives), whether or not `qb` is also a port's net,
  and so do a `-from` input port (no register drives it, so it matches no
  launch) and a `-from [get_pins qb_reg/Q]` (the flop that drives `qb`).
  A pin of a hierarchical instance (`get_pins u/q`, where `q` is a port
  of the module `u` instantiates, not a cell pin) is no path endpoint or
  startpoint either (#391): the path `a_q_reg/Q -> q_reg/D` ends at the
  flop inside `u`, before it reaches `u/q`. It is a valid through point,
  and in every option, alone and with others alike, it names the paths
  that pass that pin, not every one on its net (#515): an input pin
  (`u/d`) those that go on into `u`, an output pin (`u/q`) those that
  come out of it, an inout pin or one of no known direction either. So
  where `u/d`, another copy's `v/d` and a flop of the parent are on one
  net, `-through [get_pins u/d]` waives the crossing into `u` and leaves
  the other two listed; and where `src u` launches `q` and also captures
  it inside, `-through [get_pins u/q]` waives the capture outside `u`
  only. Until #515 `-through` such a pin, and `-to` / `-from` one on the
  crossing's own net, was read as the net and waived all of them,
  silently. A path straight through `u` passes both pins. To waive every
  crossing on the net, name the net: `get_nets a_q`, or `get_nets u/d`,
  which names the whole net too. In a `-from` or `-to` option the pin
  waives the crossings on its own net that pass it, and a `-to` input or
  inout pin and a `-from` output pin also those past logic (#429, below), but an output
  pin in `-to`, or an input pin in `-from`, never those into or out of the
  flop behind it. So `-to [get_pins u/q]`, where
  `q_reg` captures `a_q` and drives `q`, waives nothing, and so does
  `-from [get_clocks a] -to [get_pins u/q]`, which #324 read as "a net the
  capturing register drives" and so waived the crossing into `q_reg`
  until #391. Array elements (`{u[1]/q}`, `{u[*]/q}`) are read the same
  way. Where a crossing passes the pin (`src u(.q(m)); always_ff
  @(posedge cb) y <= m;`), `-to [get_pins u/q]` and `-through [get_pins
  u/q]` both waive the crossing on `m`, alone or joint. A `-to` input pin
  (`-to [get_pins u_sync/d]`) waives the crossing on its net into the flop
  it feeds inside `u_sync`, with other options too (#324's reading, the net
  the capturing register drives, matched nothing there before #391).
  With logic between the pin and the flop (`assign t = ~d; always_ff
  @(posedge cb) q <= t;` in `u`), the crossing is on `t`, not on the pin's
  net. A `-to` input pin follows the path past it, and a `-from` output
  pin the path before it (`leaf u(.q(y)); assign t = ~y;` captured in the
  parent), as `-through` does, alone and with other options (#429; until
  then only `-through [get_pins u/d]` waived that crossing, and `-to`
  waived nothing, silently). A bit select of the pin's net bound to a
  submodule (`sync s(.d(d[i]))` in `u`) is such a step too. The pin keeps
  its role: `-to [get_pins u/d]`
  covers a crossing captured by a flop inside `u` (at any depth), `-from
  [get_pins u/q]` one launched inside `u`. So a path that only feeds
  through `u` (`u/d` to `u/q` to a flop in the parent) is covered by
  neither, unless the crossing is on the pin's own net: which paths a
  timing tool covers there is not clear, so the narrower reading is taken;
  write `-through` to waive it. Since #518 the line is said when it leaves
  such a crossing listed, also when it waives another one (into a flop of
  `u`): a `sdc_pin_feed_through` entry with the nets of those crossings, and a
  warning that reads `SDC set_false_path -to object 'u/d' (c.sdc:3) is no
  endpoint of a path that passes this pin and ends outside the instance: the
  crossings on w stay listed; use -through to name such a path` (`-from
  object 'u/q' ... is no startpoint of a path that passes this pin and starts
  outside the instance`). It is not said when the other options of the
  command would not match the crossing, or when the paths cannot be followed
  (past the bound of the walk). The path has to pass the pin itself, not
  only its net: another copy of the module, an inverter in the parent on
  the same net, or a second pin of `u` stays listed, as for `-through`.
  When only some of the paths from the launching
  register pass a named pin, or the graph cannot tell (a module with logic
  or flops analysed once for an instance in `u` and one elsewhere), the
  crossing stays listed and the command is a `sdc_undecided_false_path`
  entry, as for a `-through` net. Nothing past the first flop is covered,
  and a crossing into a reset past the pin (CDC or RDC) is not either
  (`-through` the pin covers it). An inout pin has two readings (#522). In
  `-to` it reads as an input pin: `-to [get_pins u/d]` waives the crossing
  past logic into a flop inside `u`, on the paths that enter `u` by the pin;
  a path that `u` launches onto the net and reads back passes no pin and
  stays listed. In `-from` it covers only the crossings on its own net:
  whether the path starts there is not clear for a pin that goes both ways,
  so one past logic stays listed, also when a flop of `u` launches it. A pin
  of no known direction reads as an inout one. Since #522 the crossings left
  listed for one of these two reasons are said as well: a
  `sdc_pin_feed_through` entry with `reason: "reset"` or `reason: "inout"`,
  and a warning that reads `SDC set_false_path -to object 'u/rn' (c.sdc:3)
  does not cover a path that passes this pin and ends in the reset of a flop:
  the crossings on r stay listed; use -through to name such a path` (`-from
  object 'u/d' ... matches an inout pin of a hierarchical instance, which
  covers no path that passes it and goes on through logic`). A `-to`
  output pin and a `-from` input pin are said: a `sdc_pin_direction` entry of
  `unmatched_names`, last in the source order, with `file`, `line`,
  `role`, `direction` and, when a flop inside the instance on the pin's
  port captures (`-to`) or launches (`-from`) a crossing, `flop`; and a
  warning that reads `SDC set_false_path -to object 'u/q' (c.sdc:3)
  matches an output pin of a hierarchical instance, which is no path
  endpoint: it is read as a point on the path, waiving only the crossings
  on its net that pass it, not those into the flop behind it; name that
  flop (-to [get_pins
  u/q_reg/D])`. The flop's object keeps the pattern's own spelling
  (`{u:1:q_reg/D}`); a `-to` flop that captures only through its reset is
  named by its cell (`-to [get_cells u/q_reg]`, a data pin would not cover
  it, #316), and a `-from` one always is (`-from [get_cells u/a_q_reg]`,
  the flop that reads `u/d`). The flop is one of the instance's own unit, also behind
  plain copies and inversions (`assign q = q_int;` gives `u/q_int_reg/D`, #430), with its
  generate block (`u/gg.g_q_reg`). Several are all named (`flops`): `-from [get_cells
  {u/a_q_reg u/b_q_reg}]`. For a clock pin, `-from [get_pins u/ca]` or `-to
  [get_pins u/cb]`, the note names the SDC clock (`clocks`) and the flops it clocks
  there: `name -to [get_clocks b] for every flop on the clock, or -to [get_pins
  u/q_reg/D]`. In a `-to` it is said only of an object that names clock pins alone: in
  `{u/*}` they are left out without a word, as the other pins waive. A `-to [get_nets u/q]` names a net, not a
  pin, and keeps the net readings above: alone the crossings on `q`'s net,
  with other options the net its capturing register drives (it waives the
  crossing into `q_reg`). A glob reads each of its matches by itself (#431):
  where `s` is a net in `u`, `-from [get_clocks a] -to [get_pins {u/[qs]}]`
  waives what the list `{u/s u/q}` does, the crossing into the flop `s`. Until
  #431 every match was read as a pin, so it waived nothing, and a glob in
  `-to` waived the crossings on a net it matched, which the list keeps. The entry of such a
  mixed glob has `pins`, last: the pins it is about (`["u/q"]`; at most three,
  plus `pin_count` when there are more). Inout pins and pins of no known direction have
  no `sdc_pin_direction` entry.
  A `-from` output port is no path startpoint either (#342): a timing
  tool warns and ignores it, so `-from [get_ports qb] -to [get_clocks a]`
  waives no crossing launched by the flop that drives `qb` (name that flop
  instead: `-from [get_pins qb_reg/Q]` or `-from [get_cells qb_reg]`).
  Each such `-from` output port, and each `-to` input port (no path
  endpoint, so it matched nothing already), is said: a `sdc_port_direction`
  entry of `unmatched_names`, after every other source but
  `sdc_pin_direction` (#391), with `file`,
  `line` and `role`, and a warning that reads `SDC set_false_path -from
  object 'qb' (c.sdc:3) matches an output port, which is no path
  startpoint; as in a timing tool, that match waives nothing` (`-to ...
  matches an input port, which is no path endpoint; ...`). The other
  objects of the command still match: `-from [list [get_clocks b]
  [get_ports qb]] -to [get_clocks a]` waives the crossings launched on
  `b`. Inout ports and ports of no known direction are read as before.
  No path between two flops passes through an output port either (#348):
  a path through it ends there, and a timing tool times `qb_reg/Q ->
  y_reg/D` through the net, not the port object. So `-through [get_ports
  qb] -to [get_pins y_reg/D]` (or `-from [get_clocks b] -through
  [get_ports qb] -to [get_clocks a]`) waives no crossing launched by the
  flop that drives `qb`, even though `y` reads `qb` inside the design;
  name the net or the pin instead (`-through [get_nets qb]`, `-through
  [get_pins qb_reg/Q]`). The match is said like a `-from` one, with `role:
  "through"` and a warning that reads `SDC set_false_path -through object
  'qb' (c.sdc:3) matches an output port, through which no path between two
  flops passes; as in a timing tool, that match waives nothing`. Only the
  port match is left out of its option: `-through [list [get_ports qb]
  [get_nets qb]]` still waives through the net (and so does the `-from`
  twin, which #342 read as one object). A `-through` input or inout port
  keeps the net reading. Alone too, a `-from [get_ports qb]` (or a bare `-from
  qb`) whose match is a top-level output port, of a configured `[build]
  top` or a unit nothing instantiates, waives nothing and is said the same
  way (#347): the crossings launched by the flop that drives `qb` stay
  listed. A lone `-through [get_ports qb]` is read the same way (#348). A sub-module port that carries that port (bound to it by name,
  `sub u_b(.qb(qb))`, as #294 counts it) waives nothing either, in any
  instance, and no other `get_ports` match of the object waives them through
  the net it shares with that port. A non-port object (`get_nets`,
  `get_pins`, or a register name) of the same name in the same `[list ...]`
  keeps its own nets (#368), as in the joint case (`-from [list [get_ports
  qb] [get_nets qb]]` and `-through [list [get_ports qb] [get_nets qb]]`
  still waive through the net while noting the port match). Every other
  sub-module match keeps the
  block-level reading of its net (#271, #294):
  with `side u_s(.qb(s))`, `-from [get_ports qb]` still waives the
  crossings on `s` (and the `sdc_port_waiver` entry says so). A lone `-to
  [get_ports d]` on an input port keeps the #271 / #294 net reading
  (waiving the crossings on the port's net, below). When the matched port
  belongs to a configured `[build] top` that is also instantiated by another
  unit (#365), that net reading is kept rather than dropped, but is no
  longer silent: the build emits a warning and adds a `sdc_port_direction`
  entry with `role: "to"`, `applied: true` and `declared_in` naming the
  configured top(s), and `query cdc` / `query rdc` prints its own note.
  The joint form (`-from ... -to [get_ports d]`) keeps the #342 drop, and a
  configured top that no other unit instantiates is unaffected.
  So `-from [get_clocks b] -through [get_nets a_q]` waives no crossing of
  `a_q` launched on clock `a`, `-through [get_nets a_q] -to [get_clocks
  b]` only its crossing into `b`, and `-from [get_ports d] -to [get_nets
  a_q]` (the path into `a_q`) none out of `a_q`. A false path naming a net
  in one option only (`-to [get_nets x]`, `-through {x y}`) still waives
  every crossing on it (a lone `-through` also those past it, #327
  below), and one naming only clocks is a clock-level
  declaration as above; one mixing clocks and a net is not. A clock
  false path with clocks on one side only (#315) covers every clock on
  the other: `-from [get_clocks a]` reads as `-from [get_clocks a] -to
  [get_clocks *]` (every crossing launched on `a`), `-to [get_clocks b]`
  as `-from [get_clocks *] -to [get_clocks b]`, in that direction only,
  with the #276 rule (synchronized crossings suppressed, unsynchronized
  ones listed `declared_async`) and the half and one-edge rules above.
  "Every clock" is every SDC clock the build reads (not guarded off,
  #283); a crossing whose other clock is no SDC clock is not covered. A
  command naming anything else on the other side (a `-through`, a `-to`
  cell) is not one-sided. Halves and
  one-edge objects combine per crossing, across commands of either kind.
  A `-through` net may also lie on the combinational path from the
  launching register to the crossing net (#327): with `assign m1 = ~a_q;
  assign m2 = m1 ^ d;` and `m2` captured on clock `b`, `-from
  [get_clocks a] -through [get_nets m1] -to [get_clocks b]` and a lone
  `-through [get_nets m1]` both waive the crossing on `m2`. The paths are
  the nets each combinational process (a continuous assign, a
  combinational `always`) reads into the net it drives, followed back from
  the crossing net to the launching register's nets, stopping at clocked
  processes; a combinational `always` that drives several nets is read as
  feeding each of them from all it reads. The option matches when every
  path from the launching register passes through one of its nets (`-through
  [get_nets {p1 p2}]` covers `assign m = p1 | p2;` with both `p1` and `p2`
  driven from `a_q`); when only some do (`-through [get_nets p1]` alone),
  the crossing stays listed as undecided, below. A net that feeds the
  same logic from outside (`d` above) or is on no path into the crossing
  matches nothing, as before. The walk is bounded: it examines at most
  4 096 read edges per crossing, and only when some false path names a
  `-through` net or a hierarchical pin (#429, #515); past the bound
  the paths are not known, and a `-through` false path whose other options
  match is undecided. A lone
  `-through` on the launching register's net (`-through [get_nets a_q]`)
  now covers the crossings past it too, as every path out of `a_q` passes
  `a_q`. In the RDC view the crossing net is the reset at the flops, so a
  `-through` on a reset tree's combinational nets is read the same way.
  A crossing is one entry however many registers of its launch clock reach
  it, and `driver_id` names the nearest. A false path that starts at, or
  passes, only some of them (`-from [get_cells a1_q_reg]`, `-through
  [get_nets a1_q]`, `-from [get_cells u1]`, with `assign m = a1_q ^ a2_q;`)
  leaves the others timed, so the crossing stays listed (#517): `driver_id`
  is then the nearest register that is timed, `confidence` and the
  synchronizer are read from it, and the entry ends with
  `waived_launchers`, the processes of the waived registers (`top.always@4`,
  or `src.always@3 (top.u1)` for a per-instance copy; at most 5, with
  `waived_launcher_count` when there are more). `query cdc` adds a line `SDC
  waives only the paths launched by top.always@4, not by top.always@5`. Once
  every register is waived, by one command or several, the crossing is. The
  registers are those that the crossing report itself follows: not one that
  reaches the net only past a reset, a tied net or a process of another
  clock, nor one that the assignments rule out, nor one that writes only bits
  of the net that the reader does not take: with `assign w[0] = a0; assign
  w[1] = a1;`, a false path from `a1_reg` waives the crossing into a reader of
  `w[1]` (#722), and so does it with `assign w = {a1, a0};` (#664). Before #517 the named
  register decided for all of them. `rdc_crossings` has always kept the
  launchers apart.
  When the graph cannot tell whether a crossing matches (its capturing
  register process drives several nets and `-to` names only some of
  them; likewise a `-from` net of a launching process; a `-through` net
  or instance, or a hierarchical pin (#429, #515), on only some
  of the combinational paths into the crossing, #327, #340; or an
  instance object, #329 below, standing for flops it cannot tell from
  another instance's), the
  crossing stays listed and the command is a `sdc_undecided_false_path`
  entry of `unmatched_names` (`name` the command's objects, `file`,
  `line`; in the order of the source table above), with the warning `c.sdc: 1
  set_false_path command(s) the graph cannot match to a crossing (line
  3): a -from or -to net is one of several nets its register process
  drives, a -through net or instance is on only some of the
  combinational paths into the crossing net, or an instance object
  stands for flops it cannot tell from those of other instances, so the
  crossings they may waive stay listed`.
  Two lone `-through` commands that each cover some of the paths are each
  said, and the crossing stays listed: they are not combined.
  <a id="false-path-bits"></a>**An object can name some bits of a vector (#692).**
  `{w[0]}`, `{w[3:1]}`, `{w_reg[0]}`, `{w_reg[0]/C}`, `w_reg_0_` and `w_0_` name those bits
  only; until #692 each waived the crossings of every bit, silently. The bits are followed from
  the launching flop to the capturing one ([which bits a reader takes](#vector-bits)), and **a
  crossing is waived only when each bit that crosses is waived**, by one command or by several:
  with `x <= w[0]; y <= w[1]; z <= w;`, `-through [get_nets {w[0]}]` waives `x` only, and
  `{w[0] w[1]}`, `{w[1:0]}`, `{w[*]}`, a `foreach` over the bits and one line per bit waive what
  `w` does. `-to [get_cells {z_reg[0]}]` names a bit of the capturing register in the same way.
  - What stays listed for another bit is a `sdc_partial_false_path` entry, with the build warning
    `c.sdc: 1 set_false_path command(s) that name only some of the bits a crossing may take
    (line 3), so it stays listed` and a `query cdc` note.
  - Flops in a generate loop with known bounds take the bits of its iterations (#664): `{w[3:2]}`
    waives `for (genvar k = 0; k < 2; k++) ... g[k] <= w[k + 2];`, `{w[3]}` alone does not.
  - An index outside the range names no net (`{w[7]}` of `logic [1:0] w`), and the command says
    so. Of a range, only the part inside counts.
  - Not known, so that the crossing stays listed with a `sdc_undecided_false_path` entry: a bit
    of a net whose dimensions are not known (a struct, a type without a declaration, a parameter that differs per
    instance), of a black box's pin, or more indexes than the net has dimensions. Naming the
    whole net always works.
  - Not told apart: which bit goes to which in a copy of a whole vector (`x <= w`, `assign z =
    w`). `-from {w_reg[0]} -to {x_reg[0]}` for each bit leaves the crossing listed, with the
    note; so does one command on `{z[0]}` and one on `{w[1]}`.
  A `-from` / `-to` object may name a flop by its synthesized register
  name (#316), as Vivado and Design Compiler name an inferred flop:
  `get_cells a_q_reg` (a bus bit `a_q_reg[3]` or `a_q_reg[*]` names the
  whole register), or `get_pins a_q_reg/C` (also `CK`, `CP`, `CLK`, `Q`,
  `QN`) in `-from` and `get_pins a_q_reg/D` in `-to`, the pin in any case
  (`a_q_reg/d`, `/clk`, #437; see below), with an instance path
  `u0/a_q_reg` naming `u0`'s copy only (#262). It names the net `a_q` when
  the name is not an instance's (an exact match wins) and a
  clocked process drives `a_q`. Only an instance the written name reaches
  counts (#415): one in a generate block is named with its scope (`g.a_q_reg`,
  `g/a_q_reg`), so it does not shadow the register `a_q_reg` of the module
  around it, and under a path the instances of that path decide (`u0/a_q_reg`
  is the register unless `u0` itself holds an instance `a_q_reg`, whatever
  other modules hold). A glob path is a set of names: `{u*/a_q_reg}` names the
  register of `u0` and the instance of `u1`. The flattened name of such an
  instance (`u1_a_q_reg`, `g_a_q_reg`) is that instance's; one that also
  reads as another register (`u_x_s_reg` for the instance `u_x/s_reg` and
  the register `u/x_s_reg`) names neither, with the ambiguity warning. A
  `-from` register is the launch flop and
  a `-to` register the capture flop, matched together as above even when
  it is the command's only option: `-to [get_cells qb_reg]` waives the
  crossings into `qb`, not those launched from it, where `-to [get_nets
  qb]` waives every crossing on `qb`. A `-to` `D` pin does not cover a
  crossing into the flop's asynchronous reset (every reset-domain
  crossing, and a CDC net the capturing process resets on); `get_cells`
  does. Since #328 a register name may also be:
  - a Design Compiler bit after `change_names -rules verilog`
    (`a_q_reg_3_`, `mem_reg_1__2_`), naming the bit that
    `a_q_reg[3]` does ([bits](#false-path-bits)), but only when `a_q` is a vector (a packed or VHDL
    range, or an integer type) or, since #589, has unpacked dimensions
    (`logic a_q [4]`) or a named type (`word_t a_q`, whose width is not
    looked up): a one-bit `b_q` has no `b_q_reg_0_`. `get_nets a_q_3_` and
    `get_nets mem_1__2_` name such a net's bit in a false path (#589), as
    `get_nets {a_q[3]}` does, when no net has the name as written. A
    `set_case_analysis` reads neither the array, the named type nor the
    `get_nets` form. The
    two bit forms never read one name two ways (`x_reg_3__reg` is the
    register of a signal `x_reg_3_`);
  - a glob stem (`get_cells a_*_reg`, `*_reg`, `?_q_reg`, `[ab]_q_reg`,
    `get_pins q*_reg/D`): every flop whose signal matches the stem. A
    cell glob also matches the instances it names, as before; one that
    matches no flop and no instance is said;
  - <a id="sdc-register-globs"></a>a glob anywhere else in the cell's name (#705:
    `ab_reg*`, `u/a*`, `{v_reg[?]}`, `v_reg_*_`, `get_pins {v_r*/Q}`). **It counts as the list
    of the names that it fits.** A register `v` has the name `v_reg`, which is all of it, and as
    a vector `v_reg[3]` and `v_reg_3_` for each bit; an array of vectors has an index for each
    dimension.
    - `{w_reg[1?]}` of `logic [15:0] w` names the bits 10 to 15, and a crossing of another bit
      stays listed ([bits](#false-path-bits)). `{k_reg[?]}` with fewer indexes than `k` has
      dimensions names whole words, as `{k_reg[1]}` does. Which bits a glob fits is not known if
      the width is not; one that fits `v_reg` itself (`v_reg*`, `v*`) always names all of it.
    - `ab_reg*` names a register `ab_reg2` too, `a*` every one that starts with an `a`, and both
      name the instances that they fit, too. A `*` does not cross a `/`.
    - Brackets with digits, `?` and `*` behind the `_reg` or at the end are an index, not a
      class of characters. `v_reg_[12]_` is a class: the bits 1 and 2. An index behind a glob
      (`*_reg[0]`, `*_reg[*]`) names no register of one bit, as its flop has none.
    - In the flattened name of an instance only a glob for the bits is looked for (`u_v_reg*`,
      `{u_v_reg[1?]}`), not `u_v*`.
    - A `set_case_analysis` on `get_pins {s_reg*/Q}` reads it so, too. `get_nets {v[?]}` and
      `get_ports {v[?]}` name bits of a net in both commands, `get_nets v_?_` in a false path.
      A clock is on the whole register, so its object takes only a glob that fits all of it;
  - an enable or reset pin in `-to`: `CE` (`E`, `EN`) covers what `D`
    does (in RTL the enable is part of the logic into `D`), and a set,
    reset, clear or preset pin (`R`, `RN`, `RST`, `RSTN`, `CLR`, `CLRN`,
    `CDN`, `PRE`, `PREN`, `S`, `SN`, `SDN`, `SET`) covers only the
    crossings into the flop's asynchronous reset, the reverse of `D`:
    `-to [get_pins qr_reg/CLR]` waives the reset-domain crossing into
    `qr` and a CDC net its process resets on, not a data crossing into
    `qr`. A synchronous reset is part of the logic into `D` in RTL, so a
    crossing into it is a data crossing, which `R` does not cover (it
    stays listed);
  - a register's output pin in `-through` (`-through [get_pins
    a_q_reg/Q]`, also `QN`), matched as the launch, as `-from [get_pins
    a_q_reg/Q]` is;
  - any of these pins in lower or mixed case (#437; `a_q_reg/d`,
    `a_q_reg/Clk`, `qr_reg/clrn`), or as a glob that names one pin in
    either case (`{a_q_reg/[dD]}`), in SV and VHDL: a pin name is the
    library's, not an HDL identifier. This holds for every separator and
    path form, for `set_case_analysis`, clocks and `-source`, and the
    messages keep the spelling written. Quartus's `ena` is read as `CE`,
    and its `prn` and `aclr` as `PRE` and `CLR`; its `sclr` (a synchronous
    clear, part of the logic into `D`) is not read, nor is a glob that may
    name several pins (`a_q_reg/*`, `a_q_reg/[dr]`). A real net, port or
    black-box pin of the name written keeps the object: where `u1` holds
    an instance `s_reg` with a port `d`, `u1/s_reg/d` is that port (and in
    SV `u1/s_reg/D` names nothing), and so is a glob that matches both it
    and a register (`{u*/s_reg/d}`: the port alone, though `{u*/s_reg/D}`
    names the registers). Beside a black-box cell the glob matches, a
    lower-case glob path names the cell's pins only;
  - `w_reg[0]` beside an instance `w_reg` that is not an instance array:
    no element of it, so the register `w`. An element of an instance
    array (`sub w_reg[3:0] (...)`, index in range) still wins and names no
    net, as `get_cells w_reg` itself does.

    <a id="sdc-dc-bit-instance"></a>That rule covers the Design Compiler
    spelling too since #475: beside that array, `w_reg_0_` and `m/w_reg_0_`
    are the element `w_reg[0]`, and `w_reg_0_/D` matches no net. Before, they
    named the register `w`, so its crossing was waived in place of the
    element's, with no warning. `w_reg_7_`, past the array's bounds, is the
    register, as is `w_reg_0_` where the array is in a generate block
    (`g_w_reg_0_` is its element). A glob path (`{u*/w_reg_0_}`) names the
    registers only, and the Quartus form (`{m:w_reg_0_}`) matches no net.

  A register name whose signal does not exist or is not a flop, another
  pin (`-to [get_pins a_q_reg/Q]`, `-from [get_pins a_q_reg/CLR]`,
  `-through [get_pins a_q_reg/D]`), or a register cell in `-through`
  (`-through [get_cells a_q_reg]`: a path passes a pin, not a cell)
  still matches no net and is said as a `set_false_path` entry.

  A `get_cells` object that names a hierarchical instance (#329;
  `get_cells u_sync` names the one of the [top level](#sdc-top-level-cells),
  a path or a glob the instances it matches) stands for the flops under it: the clocked
  processes of the module it instantiates and, transitively, of the
  modules inside. `-to [get_cells u_sync]` waives the crossings whose
  capturing process is under `u_sync` (into its data or its reset, so
  the reset-domain crossings into its flops too), `-from [get_cells
  u_src]` those whose launching process is under `u_src`, and with other
  options the instance is one option of the joint match above: `-from
  [get_clocks a] -to [get_cells u_sync]` waives only the crossings
  launched on `a` into `u_sync`. A register name (`u_sync/q_reg`, #316)
  is read as before. Where one module is analysed once for an instance
  the object names and one it does not (`sync u_a (...); sync u_b
  (...);`, `-to [get_cells u_a]`), the module is analysed per instance
  path, as for a net object (#279), so only `u_a`'s crossings are
  waived; if it still cannot be told (past the expansion bounds), the
  crossing stays listed and the command is undecided. Before #329 an
  instance object waived nothing and said nothing.

  <a id="sdc-top-level-cells"></a>**A `get_cells` name without a path is one of
  the top level (#521).** As in a timing tool, `[get_cells p]`, `[get_cells
  {p*}]`, `{u[1]}` and `{gen[0].p}` name the instances that a top-level unit
  declares, and no `p` further down. `-hierarchical` (`-hier`) names the `p` of
  every level, and a path (`w/p`) says which one. Until then such a name took
  every level, the reading of #329, so **a waiver that relied on that no longer
  waives anything**. The build says so, and gives the paths: `SDC set_false_path
  object 'p' (c.sdc:3) matches no net; it waives nothing; without a path or
  -hierarchical it names top-level instances only, and those of that name are
  further down: use get_cells -hierarchical, or a path (w/p), or set
  [build].top to the unit the file is for`. (`below` in the `unmatched_names`
  entry, and in the `query cdc` note.)

  | with `leaf p` in `top` and `other p` in `top.w` | waives, before | now |
  |---|---|---|
  | `-to [get_cells p]` | the crossings into both | into `top.p` |
  | `-to [get_cells -hierarchical p]` | into both | into both |
  | `-to [get_cells w/p]` | into `top.w.p` | into `top.w.p` |
  | `-to [get_cells p]`, only `w` has a `p` | into `top.w.p` | nothing, with the warning |

  The top level is what `get_ports` takes for it (#269): the unit `[build].top`
  names, and every unit that nothing in the build instantiates. So

  - with several such units (two testbenches), the name is the `p` of each: each
    is a design of its own;
  - a block built on its own is its own top level. In a build with the unit
    around it, or with its testbench, it is not, and its constraint file needs
    `[build].top`, paths or `-hierarchical`;
  - when `[build].top` is itself instantiated in the build and the unit around it
    has a `p` too, the name is the one of `[build].top`. When `[build].top` names
    both units, it is neither's, and the warning lists the units (`top_units`);
  - a module that a `p` of one such unit and an instance of another name in
    another unit share is [analysed apart](#sdc-tops-apart): only the crossings
    into `p` are waived (#584; past the expansion limit, none);
  - `current_instance` and XDC's `SCOPED_TO_REF` are not read: a file scoped to a
    block is read like one for the top level.

  `-hierarchical` does not reach into a generate block (`g.p`, #401). A
  name with a path [starts at the top level](#sdc-path-from-top) too.

  <a id="sdc-top-level-names"></a>**So is a register, pin or net name without a
  path (#582).** `[get_cells a_q_reg]`, `[get_pins a_q_reg/Q]`, `[get_nets a_q]`
  and globs (`{*_q_reg}`) name what the top level declares. They stood for the
  `a_q` of every module, so one line hid the crossings of modules it was not
  meant for. The rule holds for the objects of `set_false_path`,
  `create_clock`, `create_generated_clock` (its own and `-source`) and
  `set_case_analysis` (there also for a bare word). **A waiver, a clock or a tie
  that relied on the old reading no longer takes effect**, and the build says
  so: `SDC set_false_path object 'a_q_reg' (c.sdc:3) matches no net; it waives
  nothing; without a path or -hierarchical it names the top level only, and that
  name is in 2 modules (m1, m2) further down: use -hierarchical, or a path
  (u/a_q_reg, v/a_q_reg), or set [build].top to the unit the file is for`
  (`declared_in` and `below` in the entry).

  | with `a_q` in `top`, in `m1 u` and in `m2 v` | names, before | now |
  |---|---|---|
  | `[get_cells a_q_reg]`, `[get_pins a_q_reg/Q]`, `[get_nets a_q]`, `[get_nets {a_*}]` | `a_q` of all three | `a_q` of `top` |
  | the same with `-hierarchical` | all three | all three |
  | `[get_cells u/a_q_reg]`, `[get_nets u_a_q]` | that of `m1` | that of `m1` |
  | `[get_nets a_q]`, `top` has none | those of `m1` and `m2` | nothing, with the warning |

  When some module further down has the name and the top level has it too, the
  top level's is named and nothing is said. A name without a path that is a
  flattened one (`u_a_q` for `u/a_q`) is still split, but only when no module has
  a net `u_a_q`. `-hierarchical` also stands for every copy of a module whose
  copies are analysed apart; without it, a name that fits two copies names
  neither. `get_ports` keeps its own rule (#269), Quartus' `get_registers`
  is not read at all, and the `[cdc] static` and `[cdc] same_clock` patterns of
  `hdl-kgraph.toml` keep theirs.

  <a id="sdc-path-from-top"></a>**A path starts at the top level (#647).** With
  `leaf p` in `mid`, and `mid x` and `mid y` in `top`, `p/r` names nothing: `p` is
  no instance of the top level. A timing tool looks for it there and finds
  nothing, while the graph took the `p` of every level, so `set_false_path
  -through [get_nets p/r]` hid the crossings of `x/p` and `y/p`. The rule holds for
  paths to instances, nets, registers and pins (those of black-box cells
  included), in each form a path has: `p/r`, Quartus's `p:r`, a flattened `p_r`,
  another `set_hierarchy_separator`, and a first step in a generate block or an
  array (`g.p/r`, `p[0]/r`). It holds for the objects of `set_false_path`,
  `create_clock`, `create_generated_clock` (its own and `-source`) and
  `set_case_analysis`. The top level is the one of
  [`get_cells p`](#sdc-top-level-cells): the unit `[build].top` names, which wins
  where both have the name, and every unit that nothing instantiates, so
  `u_chip/x/p/r` still works from a testbench around `top`. **A block's own SDC file
  in a build with the unit around it names nothing any more**, unless `[build].top`
  is the block. The build says so: `SDC set_false_path object 'p/r' (c.sdc:3)
  matches no net; it waives nothing; a path starts at the top level, and this one
  fits only further down: write the full path (x/p/r, y/p/r), or set [build].top to
  the unit the file is for` (`below` and `relative` in the entry).

  | with a `p` in `x` and in `y`, none in `top` | names, before | now |
  |---|---|---|
  | `p/r`, `{p:r}`, `p_r`, `p/r_reg`, `p/r_reg/Q` | those of `x/p` and `y/p` | nothing, with the warning |
  | `x/p/r`, `x_p_r` | that of `x/p` | that of `x/p` |
  | `{*/p/r}`, and `-hierarchical` with `p/r` | those of both | those of both |

  **Where `p` is at the top level and further down too, `p/r` is the one at the top
  level**, and nothing is said, as for `[get_cells p]`. With a `p` in `top` and one in
  `top.y`:

  | | names, before | now |
  |---|---|---|
  | `p/r`, `p/r_reg/Q`, `p/u_bb/A`, both `p` of one module, no other instance of it | those of both | that of `top.p` |
  | the same, the module has other instances | nothing, with a warning | that of `top.p` |
  | the same, the two `p` of different modules | nothing, with a warning | that of `top.p` |
  | `{p:r}`, `p_r` | nothing, with a warning | that of `top.p` |
  | `set_case_analysis` on any of these | ties both | ties that of `top.p` |
  | a clock or a `-source` on `p/r` | nothing, with a warning | that of `top.p` |
  | `y/p/r`, `y_p_r` | that of `y/p` | that of `y/p` |

  So a crossing of `y/p` that a waiver of `p/r` hid is listed again, and a constraint
  that did nothing for want of a choice now takes effect on `top.p`. Where both `p` are
  of one module, the module is analysed per instance path (#279) to tell them apart.
  Past the expansion limit it cannot be: then nothing is waived, tied or clocked, and
  the object is reported as one that matches no net (a `[get_cells p]` as undecided).
  Two `p` that are both at the top level, in two units nothing instantiates, are both
  named.

  The units that nothing instantiates include testbenches. In a build that holds them,
  a testbench with a `p` of its own (for a test of that block) is a top level with a
  `p`, while the `p` of a chip that another testbench instantiates is further down:
  `p/r` of the chip's SDC file then names the testbench's only. Which of the two the
  file is for cannot be told, so the build says it, for every command: `SDC
  set_false_path object 'p/r' (c.sdc:3) names only what the top level of unit_tb has: a
  path starts at the top level, and in another top-level unit this one fits only
  further down: write the full path (u/p/r), or set [build].top to the unit the file is
  for` (a `sdc_other_top` entry of `unmatched_names`, and a line in `query cdc`). With
  `[build].top` set to the chip, the path names the chip's `p`, too. Nothing is said
  with `[build].top` set, or where the `p` further down is in the design that also has
  one at the top.

  A path with `-hierarchical`, or with a glob as its first step (`*/p/r`, `p_*`), is
  read at every level, as before. Where the copies are analysed apart, a path with
  `-hierarchical` still has to [say which one](#sdc-ambiguous-path), and only the
  glob names them all. For a path with `/` that also reads as a flattened name of
  the top level (`u_v/r` for `u/v/r`), the warning gives that one too
  (`flattened_name_of`); it is not taken in its place.

  A `-through` instance (#340; undecided before) stands for the paths
  through its pins, as timing tools read a hierarchical cell given to
  `-through`. A crossing passes through them when one end is under the
  instance and the other is not: launched by a flop under it and
  captured outside, or launched outside and captured (data or reset) by a
  flop under it. A crossing between two flops outside passes through
  when every combinational path from the launching register to the
  crossing net (the #327 walk above) takes a step of a combinational
  process under the instance: with `pass u_buf(.pi(a_q), .po(x));` (`assign
  po = pi;`) and `x` captured on clock `b`, `-through [get_cells u_buf]`
  waives the crossing, as `-through [get_pins u_buf/po]` and `-through
  [get_nets x]` do. When only some paths do (`assign m = z ^ c_q;` with
  `z` from the instance), or the paths cannot be followed, the crossing
  stays listed and the command is undecided. A crossing between two
  flops under the instance does not pass through its pins and is not
  waived; nor is one on a net that only feeds the instance (captured
  outside it). With other options a `-through` instance is one option
  of the joint match, as a `-through` net. An instance no crossing, CDC or
  RDC, passes through is a `set_false_path` entry with `query: "cells"`
  and `role: "through"`, and the warning `SDC set_false_path object
  'u_tap' (c.sdc:3) names an instance no crossing passes through; it
  waives nothing` (`query cdc` adds `an instance no crossing passes
  through`). An element of an instance array or generate loop (#343,
  #349 below) is read as for `-from` / `-to`. An instance with no flop under it (`-to [get_cells u_comb]`, a
  purely combinational block, or a black box) is a `set_false_path`
  entry with `query: "cells"`, and the warning `SDC set_false_path object
  'u_comb' (c.sdc:3) names an instance with no flop; it waives nothing`
  (`query cdc` adds `an instance with no flop`).

  An instance can also be named by a hierarchical cell path or an
  element (#343): `get_cells u_top/u_sync`, `get_cells -hierarchical
  u_a/u_b/u_sync`, `get_cells {u_arr[1]}`, `get_cells {u_arr[*]/u_sync}`,
  and the cells of a generate loop as Vivado names them,
  `gen_blk[0].u_sync` (or `gen_blk[0]/u_sync`). An unnamed block is
  named by its IEEE 1800 §27.6 name, `genblk<n>` (see "A path names each
  instance's generate scope" below for how `<n>` is counted), and by that
  name only (#419): with an unnamed loop `genblk1` and two unnamed `if`
  blocks `genblk2` and `genblk3`, `-to [get_pins genblk2.u/q_reg/D]`
  waives `genblk2.u` alone (before #419 any `genblk<n>` step matched any
  unnamed block, so it waived all four copies), `genblk3[0].u/...`
  (`genblk3` is no loop) and `genblk7.u/...` (no such block) match no
  net, with the usual `matches no net; it waives nothing` warning and
  `unmatched_names` entry, and `set_case_analysis 0 [get_nets
  genblk2.u/sel]` ties `genblk2.u`'s `sel` only. Leading zeros count:
  where the scope declares `genblk3`, the block is `genblk03` and
  `genblk3.u` names nothing. A glob matches these names as it matches
  labels (`{genblk*.u}`), and the `/` (`genblk2/u`) and flattened
  (`genblk2_u`, `genblk4_0__genblk1_u`) forms read the same names. A
  graph whose IR does not hold the names (a file an hdl-kgraph from
  before #393 parsed, still in the database's IR cache, or a block pass 1
  could not number) matches no unnamed block with a `genblk<n>` step,
  so the crossings stay listed, and warns once per file and step: `SDC
  path step 'genblk2' may name an unnamed generate block in top.sv, whose
  IEEE 1800 §27.6 name the graph does not record (...): it matches no
  block there; run `hdl-kgraph build` to re-parse the file`. (The old
  reading, any `genblk<n>`, is the over-reach #419 fixes, so it is not
  kept as a fallback.) When no instance has the name itself, pass 2 reads it
  as steps: the last is the instance, the steps before it are the
  generate blocks around it in its module, then its parent instance
  (which must instantiate that module), and so on up. The first step
  must be in a [top-level unit](#sdc-path-from-top) (#647). A glob may stand in any step (`u_*/u_sync`). The path then
  names that instance only where it is reached through those parents:
  with `mid u_top (...);` and `outer u_a (...);` (holding `mid u_b`),
  `-to [get_cells u_top/u_sync]` waives the crossing into
  `u_top/u_sync`, not the one into `u_a/u_b/u_sync`, because `mid` is
  analysed per instance path (#279). `[*]` names every element of an
  instance array or iteration of a generate loop (and still triggers #279
  per-instance expansion when the instantiated module is shared with
  other instances, e.g. `{u_arr[*]}` or `{gen_blk[*].u_sync}`, #366). A
  step with no index names no element of an instance array and no
  iteration of a generate loop (#427, below).
  An index that names only some (`u_arr[1]`, `gen_blk[0].u_sync`) names
  that element alone (#349): pass 2 records the element on the edge
  (`selects`), and the analysis expands the array or loop per element,
  as #279 expands a module per instance path.  An array of constant size (`u_arr [1:0]`, or sized by a parameter or
  localparam, #370), or a loop whose bounds are integer literals or
  constant expressions over parameters, localparams, generics and
  instantiation overrides (`for (genvar i = 0; i < N; i++)`, VHDL `for i
  in 0 to N - 1`, `mid #(.M(3)) u_mid`, #370), gets one copy per
  element: with `sync u_arr [1:0] (...)`, `-to [get_cells {u_arr[1]}]`
  waives the crossing into `top.u_arr[1]` and leaves the one into
  `top.u_arr[0]` listed, and `-to [get_cells gen_blk[0].u_sync]` waives
  `top.gen_blk[0].u_sync` and leaves `top.gen_blk[1].u_sync`.
  The copies are listed under `instance_contexts` with the other
  per-instance contexts. When a loop or array bound cannot be evaluated
  (an unknown parameter or conflicting overrides across instances), past
  64 elements, or past the per-instance expansion budget (#180), the
  array or loop is not expanded into a phantom copy: the command stays a
  `sdc_undecided_false_path` entry and the crossings stay listed (#370).
  When an `if ... generate` or `case ... generate` is nested inside a
  `for ... generate` loop (SV or VHDL, #371), its conditions are
  evaluated per iteration: per-element expansion creates copies only for
  iterations where every enclosing condition holds, naming an absent
  iteration matches no net (`it waives nothing`), and an unevaluable
  condition stays undecided.
  A path to an instance with no flop is said as above. A path
  that matches no instance (a wrong parent, a level skipped, an index
  out of range or on a non-array, an index past a loop's literal or
  parameter-resolved bounds (#349, #370), a generate block that is not
  there) still matches no net. VHDL designs read the same way (#352): the
  labels of the `for ... generate`, `if ... generate` and `case ...
  generate` statements and of the `block` statements around an instance
  are its steps, matched in any case (VHDL is case-insensitive), and a
  loop index may also be written in the VHDL path-name form
  `gen_blk(0)` / `gen_blk(*)` that simulators print (VHDL only). So
  `{gen_blk[*]/u_sync}`, `{u_mid/gen_blk[*].u_sync}`, `{gen_blk(*)/u_sync}`,
  `g_if/u_si` and `{outer[*]/inner/u_sn}` name their instances, and
  `{gen_blk[0]/u_sync}` names iteration 0 as in SV. An `if` / `case` generate
  is one step, named by its statement label; the VHDL-2008 alternative
  labels (`when alt: ...`) are not steps. Since the labels are now
  recorded, a VHDL path that skips one (`u_mid/u_sync` for an instance
  in `u_mid`'s `gen_blk`) matches no net, as in SV. Since #373 Quartus's
  `:` hierarchy and loop-index form (`gen_blk:0:u_sync`,
  `gen_blk:*:u_sync`, `u_top:u_sync`, `u_arr:1`, and register paths such
  as `gen_blk:0:u_sync:q_reg` / `u_top:u_sync:q_reg:D`) is read too.
  A register path of one instance step (`p1:a_q_reg`, `p1:sel_reg:Q`,
  `p1:q_reg/D`, a glob `{p*:a_q_reg}`) is read the same way since #412, as
  is a `:` before the cell or pin of a `/` path (`m/p1:a_q_reg`,
  `p1/q_reg:D`), for `set_false_path`, `set_case_analysis`, clocks and
  `-source`: each names what `p1/a_q_reg` names, `p1`'s copy only
  (before, it matched no net). An instance that a VHDL configuration binds
  (`for all : leaf_c use entity work.leaf_e`) is read as one of that entity in
  every form of a path (#480). `leaf:s_reg` stays unmatched where
  `s_reg` is an instance of the unit `leaf`: that is Quartus's
  `entity:instance` name of it, no register, also where an instance is
  called `leaf`. That holds at any depth (#478): `m:leaf:s_reg`,
  `w_m/leaf:s_reg` and `g:0:leaf:s_reg` match no net where `m` (or the
  block `g`) declares such an `s_reg`, or may, when the path reads several
  ways; an `s_reg` declared elsewhere does not count, so `n:leaf:s_reg` is
  the register `s` of `n/leaf`. Write `m/leaf/s_reg` for the register and
  `m/s_reg` for the instance. <a id="sdc-quartus-entity-step"></a>Since #513
  the rule holds for every step, not only the last: where `leaf` is an
  instance that holds a `p`, and `p` also an instance of the unit `leaf`,
  `{leaf:p:q_reg}`, `{leaf:p:a_q}`, `{leaf:p}`, `{m:leaf:p:q_reg}` and, with
  `set_hierarchy_separator |`, `{leaf:p|q_reg}` match no net (before, they
  named the first one's, with no warning). Only a `:` joins such a pair:
  `leaf/p/q_reg` names the first and `p/q_reg` the second. An index
  (`u:1`) is no instance. A glob that matches the unit (`{le*:p:q_reg}`) is
  refused as well, except a bare `*` (`{*:p:q_reg}`), which stands for any
  instance. A flattened or folded net name (`leaf:u_n`,
  #417) yields to such an instance too. A glob that names an instance
  called as the cell (`{[uv]:s_reg}`) names that instance only, where
  `{[uv]/s_reg}` also names the register `s` of the others.
  Other hierarchy separators are honoured when declared with
  `set_hierarchy_separator <char>` in the SDC file (scoped sequentially
  to that file, overriding any default) or `[sdc] hierarchy_separator` in
  `hdl-kgraph.toml` (for example `|` for `u_top|u_sync`,
  `u_top|u_sync|q_reg|D`, or `u_top|u_sync|d`); undeclared separators
  still match no net.

  A `get_nets` / `get_pins` object in that form that names one element of
  an instance array or one iteration of a generate loop names that
  element's net alone (#387): with `leaf u [2:0] (...)`, `-through
  [get_nets {u:1:a_q}]` (or `-from`) waives `u[1]`'s crossing on `a_q`
  and leaves `u[0]`'s and `u[2]`'s listed, and in a loop `g` whose
  iteration 1 is an `if`-generate that is off, `{g:2:on:u:a_q}` waives
  `g[2].on.u`'s only (`{g:1:on:u:a_q}` still matches no net). Pass 2
  records the element on the edge (`via`, `element`, `selects`), and the
  analysis splits the array or loop per element, as for `get_cells` /
  `get_pins` (#349), in the CDC and RDC views. Where it cannot tell the
  element's net from the others' (the array or loop is not split: past 64
  elements, unknown bounds, past the expansion budget; or every element is
  bound to one net, such as a broadcast `.d(a_top)`), the command is a
  `sdc_undecided_false_path` entry and the crossings stay listed; it never
  falls back to the module net, which stands for every element. Before
  #387 every such object waived the crossing in every element. A
  `set_case_analysis` on such a net ties only that element's copy, and one
  the analysis does not split ties nothing (a `set_case_analysis` entry,
  "matches no net; it ties nothing"); a Quartus path through a plain
  instance (`{p1:sel}` with `p1` and `p2` both instantiating the module)
  ties `p1`'s copy only. A clock on such a net (`create_clock [get_nets
  {u:1:div}]`) names that element's copy for `set_clock_groups` and
  clock-to-clock `set_false_path`; one the analysis does not split names
  no net, and says so (an `sdc_clock` entry); since #388 one it names is
  no longer reported as matching no net. `{u:*:a_q}` names every
  element, as before.

  The Vivado / SV form reads the same since #388: `{u[1]/a_q}`,
  `{u[*]/a_q}`, `g[2].on.u/a_q`, `g[*].on.u/a_q` and the flattened
  `g_2__on_u/a_q` (#351) are read with the `get_cells` step reader and
  bind the leaf net (or pin) in the module the last instance instantiates,
  with the same `via` / `element` / `selects` as the Quartus form, so each
  gives exactly what `{u:1:a_q}`, `{u:*:a_q}`, `{g:2:on:u:a_q}` or
  `{g:*:on:u:a_q}` gives, for `set_false_path`, `set_case_analysis` and
  clocks, in the CDC and RDC views. Before, they matched no net, and
  `{u[1]/a_q}` next to an instance `u1` waived `u1`'s crossing (a glob
  reading of `[1]`). A plain instance path (`u1/a_q`, `u/sel`) is read by
  name as before, an instance whose name the path's step spells exactly
  wins over a flattened reading, and an index out of range (`{u[7]/a_q}`)
  or an absent iteration (`g[1].on.u/a_q`) still matches no net. A `[*]`
  step names every element's copy also when another object splits the
  array or loop (before, that read as one object naming two copies and
  matched no net; the register form `{u[*]/a_q_reg}` too).

  <a id="sdc-indexed-step"></a>An index in a path step is never a glob
  character class (#474). `[0]`, `[12]`, `[*]` or `[7:0]` after a name, in
  any step and in every query (`get_cells`, a register, `get_pins`,
  `get_nets`, a clock's object or `-source`, `set_case_analysis`, `[cdc]
  static`), names an element of the instance array or an iteration of the
  loop of that name. With no such array or loop, or past its end, the
  object matches no net, with the usual warning, also where the text would
  match as a class: until #474 `[get_cells {u1[0]}]` and `{u1[0]/q_reg}`
  waived the unrelated instance `u10`, silently, the bare `{u1[0]}` even
  beside a real array `u1`. In detail:

  - `u[12]` is element 12 of `u`, not `u1` and `u2`: write `u[1-2]` for
    those. `u1[1:0]` names no element, as before: write `{u1[*]}` or one
    index per object.
  - Any other bracket is a class (`u[ab]`, `u[1-3]`, `u[!0]`), and so is a
    number of several digits in the middle of a name (`u[12]*`,
    `gen_blk_[01]__u_sync`), unless it is the index of an instance in a
    flattened name without a glob (`{m_g[12]_u}`, #530). One digit there is
    an index (`u1[0]*` does not match `u10`), but for one between two `_`,
    where a flattened name spells
    an element (`u_[0]__a_q`).
  - A glob elsewhere in the step keeps the index one: `{u*[0]}` names
    element 0 of every array it matches, and no `u10`.
  - A name that holds the brackets is named as written: `{u1[0]}`,
    `{u1[0]/q_reg}` and `{g[0].u/a_q}` name the SystemVerilog instances
    `\u1[0] ` and `\g[0].u ` (the backslash is no part of an escaped name),
    `{\u1[0]\}` the VHDL extended identifier.

  <a id="sdc-slash-names"></a>An instance may hold a `/` in its own name
  (#529): a flattening tool writes the element `u1[0]` of `m` as `\m/u1[0] `,
  and its SDC still says `m/u1[0]/q_reg`. When a path names nothing step by step,
  several of its parts are read as one such name, for the instance, and for a
  register, pin or net in it:

  | Design | SDC object | Names |
  |---|---|---|
  | `leaf \m/u1[0] (...)` | `{m/u1[0]}`, `{m/u1[0]/q_reg}`, `{m/u1[0]/a_q}` | that instance, and what is in it |
  | the same, and a real `u1[0]` in `m` | `{m/u1[0]}` | the real one |
  | the same | `{m\/u1[0]}`, `{m\/u1[0]/q_reg}` | `\m/u1[0]`: `\/` is a `/` in a name |
  | `\a/b/c `, and `c` in `\a/b ` | `a/b/c` | neither, with a warning that lists `a\/b/c` and `a\/b\/c` |

  A glob is compared part by part, so its `*` matches no `/`: `{m/u*/q_reg}`
  names `\m/u1 ` and not `\m/n/u1 `. A path with a `\/` must mark every `/` of a
  name so. A VHDL extended identifier is written as it is, `{\m/u1\/q_reg}`.
  A net folded into such a name with a `_` (`{m/u1_a_q}`) matches no net, with
  the warning.

  A generate-scope instance is named apart from a same-named instance or
  instance array in its parent (#394). With `leaf u [2:0] (...)` and
  `if (1) begin : g leaf u (...); end` in one module, `g.u/q_reg/D`,
  `g/u/q_reg/D`, the flattened `g_u/q_reg/D`, `[get_cells g.u]`,
  `[get_cells g.u/q_reg]` and `-through [get_nets g.u/a_q]` name `g.u`
  alone, and so do nested scopes (`g.h.u`), the path one level down
  (`m/g.u`), two blocks `g1.u` / `g2.u` with no other instance of the
  module, and a VHDL `g: if ... generate` (#352); `set_case_analysis` and
  `create_clock` on such a net reach `g.u`'s copy only. The array's
  elements stay listed, and `{u[*]/q_reg/D}` names the array alone. Pass
  2 already bound these objects through `g.u` (`via`); the per-instance
  expansion (#279) read that chain by its names, and `u` names the array
  too, so the module was not expanded and the object matched no net (a
  `set_case_analysis` tied every copy; `{u[*]/…}` matched no net
  either). The expansion now also reads a bound object's chain by its
  instance ids. The `clock_domains` labels name the two copies apart
  since #393 (`top.u`, `top.g.u`; see the `instances` labels below).

  A plain path does not reach into a generate scope (#401). An instance
  in a generate block or loop is named with its scope (`g.u`, `g/u`,
  `g_u`, `g[0].u`, `g.h.u`), never by its name alone, as a timing tool
  reads the path: with `leaf u (...)` and `if (1) begin : g leaf u (...);
  end` in one module, `u/q_reg/D`, `[get_cells u/q_reg]`, `-through
  [get_nets u/a_q]`, `[get_cells u]`, `set_case_analysis 0 [get_nets
  u/sel]` and `create_clock [get_nets u/div]` name `top.u` alone, also
  when the copies are on other clocks (there they matched no net), one
  level down (`m/u/...` names `m.u`), beside a generate loop and in VHDL.
  With no `u` in the module's own scope (two blocks `g1.u` / `g2.u`, a
  loop `g[i].u`), `u/...` and `[get_cells u]` match no net and are warned,
  where before they reached every generate copy, silently. A leaf name
  in `get_cells` (#329) follows the same rule: `[get_cells u_sync]` no
  longer names a `u_sync` inside `gen_blk[i]`; write `gen_blk[*]/u_sync`.

  The same holds for a net or register declared in a generate block, or in
  a VHDL generate statement or block (#476). `u/a_q`, `u:a_q`, `u_a_q`,
  `u/a_q_reg/Q`, a glob (`u/*`) and `-hierarchical a_q` name the `a_q` of
  the unit itself, never the one of its block `gg`, in a false path, a
  `set_case_analysis`, a clock and a `-source`. Before, they named both,
  silently, so a waiver for the one hid the crossings of the other. When
  only a block has the name, the object matches no net and the build says
  where it is: `SDC set_false_path object 'u/a_q' (c.sdc:3) matches no net;
  it waives nothing; leaf.gg.a_q is declared in a generate block, which a
  name without the block does not reach: write u/gg.a_q`. The
  `unmatched_names` entry carries that as `in_block` (module, blocks, net; a
  loop as `g[*]`, an unnamed block by its `genblk<n>` name) and
  `in_block_names` (what to write, at most three), and `query cdc` prints it. The
  names of `[cdc] static` and `same_clock` and the conditions of an SDC file
  follow the same rule ([below](#block-nets-config)).

  <a id="block-nets-config"></a>**In `[cdc]` and in SDC conditions (#476).**
  `static = ["a_q"]` tied the `a_q` of a block `gg` too, and a
  `same_clock` name or a guard (`if {[llength [get_nets -quiet a_q]] > 0}`)
  found it. Now each needs the blocks, all of them, with `.` or `/`:
  `gg.a_q`, `u/gg.a_q`, `lp[*].l_q` for a loop. A name without them names the
  nets outside blocks alone, and one that only a block has names nothing, with
  the same hint (`in_block`, `in_block_names`).

  - In `[cdc]` a name still starts at any level (`gg.a_q` is that of every `u`
    when one module alone has such a block, else of a top-level unit), and
    the last step may be a glob (`gg.*`). A glob stands for no block. Of a
    module that is not analysed per instance, a tie holds in every instance,
    as for any other net; else in the copies that stand for the instance named.
  - An instance in a block is named with its blocks for such a net
    (`lp[*].w/gg.a_q`). A net outside blocks, below an instance in a block, still
    cannot be named with a path in `[cdc]`, and a guard reads that instance by its own
    name.
  - In a guard the path starts at the top level. A guard on a glob or on a name
    with an index is not read, so no guard can name a net in a loop: neither
    `{lp[0].l_q}` nor `{lp[*].l_q}`. The commands under it are not read, and the
    build warning names the condition: `...; a condition on a name with an index
    ('lp[0].l_q' in line 1) is not read, ...: write the command outside it`.

  A name with the block names the net or register in it, in each form a path
  to an instance has: `u/gg.a_q`, `u/gg/a_q`, `u:gg:a_q`, `u_gg_a_q`,
  `u/gg.a_q_reg`, `u/gg.a_q_reg/Q`, and `gt.t_q` for a block of the top level.
  Every block is named, outermost first (`gt.nn.n_q`), an unnamed one by its
  `genblk<n>` name, also when it holds only the next block (`genblk1.gg.a_q` in `if (1)
  begin if (1) begin : gg`, #690); VHDL in any case. A path of blocks alone starts at the top
  level, also with a glob (`*/a_q`); `-hierarchical gg.a_q` finds the block at
  every level.

  - A loop takes `[*]`: `{lp[*].l_q}` is the net of every iteration. The graph
    holds one net for all of them, so one iteration (`{lp[0].l_q}`, `lp_0__l_q`,
    VHDL `lp(0).l_q`) names nothing, nor does the loop without an index, also
    when it runs once: `... top.lp[*].l_q is declared in a generate loop, whose
    iterations are not told apart, so a name of one, or without an index,
    reaches none: write {lp[*].l_q} for all of them`. Above an instance an
    iteration is told apart: `{lp[0].u/gg.a_q}` is of `lp[0].u` alone.
  - A glob after the blocks fits their nets alone (`u/gg.*`). One in the path
    may stand for a block (`u/*/a_q`) where no instance it fits has such a net;
    `u/*` and `*_q` do not look into blocks.
  - A net whose own name is the flattened one (`gg_a_q`) wins. A flattened name
    that also reads another way (a block `h` in `g` and an instance `g_h`) names
    neither, as for instances (#351), and is warned with the readings.
  - `{\gg.a_q }` is the SV escaped net. If a design has that and the block's
    net, `gg.a_q` without the backslash may be either, and names neither.

  Nor does a plain step reach into an instance array or a generate loop
  (#427): arrays and loops read a missing index one way. A timing tool
  names the elements of `leaf u [1:0] (...)` `u[0]` and `u[1]` (Vivado) or
  `u:0` and `u:1` (Quartus), and the iterations of `for (...) begin : g
  leaf u (...); end` `g[0].u` and `g[1].u` (`g:0:u`), so it matches no
  element for a path that names the array or the loop with no index. The
  graph now reads such a path the same way: `-through [get_nets u/a_q]`,
  `[get_pins u/a_q]`, `[get_cells u/q_reg]`, `[get_pins u/q_reg/D]`,
  `[get_cells u]`, Quartus `{u:a_q}`, `set_case_analysis 0 [get_nets
  u/sel]`, `create_clock [get_nets u/div]`, a step above a plain instance
  (`m/v/a_q` with `mid m [1:0]`), an array in a generate loop
  (`{g[*].u/a_q}`), a loop step (`g/u/a_q`, `g.u/a_q`, `[get_cells g/u]`,
  `gen_blk.u_sync`, Quartus `{g:u:a_q}`, an unnamed loop's `genblk1.u`,
  a VHDL `for ... generate` label `u_mid/gen_blk/u_sync`, in any case) and
  a flattened name that reads as such a path (`u_q_reg`, `g_u`) name no
  element. An `if` / `case` generate block takes no index and is named
  by its label as before (`g.u`, `genblk2.u`, #401, #419). The crossings
  stay listed, in the CDC and RDC views, and the build warns, suggesting
  the index in the path's own style: `SDC set_false_path object 'u/a_q'
  (c.sdc:3) matches no net; it waives nothing; it names an instance array
  or generate loop without an index, which names no element: write
  {u[*]/a_q} for every element` (`{u[*][*]/a_q}` for a 2-D array,
  `{g[*].u/a_q}` / `{g[*]/u/a_q}` for a loop, `{u:*:a_q}` / `{g:*:u:a_q}`
  for Quartus's form; the `set_case_analysis` and clock warnings end the
  same way). A loop label is hinted only where the steps after it spell
  the blocks and instance inside that loop and the step before it, if
  any, names an instance, so a path that skips a level (`outer/u_sn` for
  `outer[i].inner.u_sn`) gets the plain warning. The `unmatched_names`
  entry carries that form as `indexed`, and `query cdc` / `query rdc`
  print it on the note line (`u/a_q (set_false_path, c.sdc:3; an instance
  array or generate loop needs an index: u[*]/a_q)`). The indexed forms
  read as before: `{u[*]/a_q}`, `{u[1]/a_q}`, `{u:*:a_q}`, `{u[*]}`,
  `{m[*]/v/a_q}`, `{g[*].u/a_q}`, `{g[0]/u/a_q}`, `{g:*:u:a_q}`,
  `gen_blk(0)`, the flattened elements `u_1_` and `g_0__u`, and globs
  (`u*/a_q`, `[get_cells u*]`, `u_*`, `g*/u/a_q`, `{genblk*.u}`), which
  match every element as a timing tool's glob does. **This reverses two
  earlier readings**, where a missing index named every element of an
  array, and every iteration of a loop, and the crossing was waived,
  silently: add `[*]` to such an object to keep waiving every element.

  A flattened netlist name is read too (#351). Design Compiler and other
  flows that flatten the hierarchy fold a path into one name:
  `gen_blk[0].u_sync` becomes `gen_blk_0__u_sync`, `u_top/u_sync`
  becomes `u_top_u_sync` and `u_arr[1]` becomes `u_arr_1_`. When no
  instance has the name and the path reading above finds nothing, pass 2
  splits each plain step (between `/`) into instance names and generate
  labels of the design joined by `_`, reading `_<n>_` after a name as the
  index `[n]`, and resolves the path those steps spell. Tools that keep the
  brackets write `gen_blk[0]_u_sync` and `m_u_arr[1]`; they name the same
  (#530), also with a register or net folded in (`{m_u_arr[1]_q_reg}`) and
  beside a glob (`{m_u*[0]}`). `{m_s_reg[0]}` is bit 0 of the register `s` of
  `m` only if `m` has no element `s_reg[0]`, as for `m_s_reg_0_`. So
  `get_cells u_top_u_sync` reads as `u_top/u_sync`, `gen_if_u_gi` as
  `gen_if/u_gi`, `u_g/g_on_u_h` and `u_g_g_on_u_h` as `u_g/g_on/u_h`, and
  `gen_blk_0__u_sync` as `gen_blk[0].u_sync`, with the same verdicts (the
  last names iteration 0, as its path form does). A real instance with the name
  wins: with `rsync u_p_u_q` beside `u_p/u_q`, `get_cells u_p_u_q` names
  `u_p_u_q`. A name that more than one reading matches names none of
  them: with `xa u_x` holding `y_z` and `xb u_x_y` holding `z`,
  `get_cells u_x_y_z` still matches no net, and pass 2 adds the warning
  `SDC get_cells name 'u_x_y_z' (c.sdc:3) reads as 2 flattened instance
  paths (u_x/y_z, u_x_y/z); it names none of them, so name one by its
  path` (listing at most three). Since #372 pass 2 also records those
  readings on the constraint, so the `set_false_path` entry in
  `unmatched_names` carries `flattened` (at most three readings, plus
  `flattened_count` past three) and `query cdc` / `query rdc` print them
  on the note line (`u_x_y_z (set_false_path, c.sdc:3; reads as 2
  flattened instance paths: u_x/y_z, u_x_y/z)`). Since #392 the same holds
  for a `get_nets` / `get_pins` object or a register name under such a
  prefix: the warning names the object's own query and the whole object,
  with its readings (`SDC get_nets name 'u_x_y_z/n' (c.sdc:3) reads as 2
  flattened paths (u_x/y_z/n, u_x_y/z/n); it names none of them, so name
  one by its path`; `get_pins` for `u_x_y_z/q_reg/D`, `get_cells` for
  `u_x_y_z/n_reg` and a folded `u_x_y_z_q_reg`), and its `unmatched_names`
  entry carries `flattened` too, for `set_false_path`, `set_case_analysis`
  and `sdc_clock` (a `create_clock` object) alike, so `query cdc` / `query
  rdc` print the hint on the note line. Before, the warning said
  `get_cells name 'u_x_y_z'` (the instance prefix) and the hint was
  missing. Since #396 the entry of such an object also carries
  `flattened_instance: false` (after `flattened` / `flattened_count`),
  and the note says "flattened paths", as the warning does: `u_x_y_z/n
  (set_false_path, c.sdc:3; reads as 2 flattened paths: u_x/y_z/n,
  u_x_y/z/n)`, likewise for `get_pins u_x_y_z/q_reg/D`, a register
  `get_cells u_x_y_z/n_reg`, a folded `u_x_y_z_q_reg` and the
  `set_case_analysis` / `create_clock` entries. A `get_cells u_x_y_z`
  instance keeps `reads as 2 flattened instance paths: u_x/y_z, u_x_y/z`
  and its entry has no `flattened_instance` key. Since #397 a reading counts for such an object only if the
  object (the net, the pin's port or register, or the register) exists
  under it, as for a folded register: with `u_x/y_z` holding `n` and
  `u_x_y/z` not, `get_nets u_x_y_z/n`, `get_pins u_x_y_z/n_reg/Q`,
  `get_cells u_x_y_z/n_reg` and `get_pins u_x_y_z/e` name `u_x/y_z`'s
  object, through that chain (`via`), with no warning, for
  `set_false_path`, `set_case_analysis` and `create_clock` alike (globs
  such as `u_x_?_z/n` too); an object under no reading
  (`u_x_y_z/nosuch`) gets the plain "matches no net", with no
  `flattened` hint; one under several lists only those readings. An
  object refused this way (no reading, or several) is not bound again by
  its bare leaf name: it has no CONSTRAINS edge (before, it had edges
  with no `via` to every net of that name, which the analyses did not
  waive anything by, as the path named no real instance).
  Since #424 the same holds for an object whose path has a step that
  names no instance, generate label or flattened name of the design
  (`nosuch/q_reg`, `u1/nosuch/a_q`, `g/s_reg/q_reg` where `g` holds no
  `s_reg`, `nosuch.u1/a_q`, a glob `{nosuch*/a_q}` that matches none, a
  path that starts with the top module's own name), for
  `set_false_path`, `set_case_analysis`, `create_clock` and
  `create_generated_clock` (its `-source` and its own object): it matches
  no net, with the same warning and
  `unmatched_names` entry as before, and has no CONSTRAINS edge. The
  graph knows a generate label only from an instance inside the block. A
  path whose steps all name something is still read by name (#316). A
  `create_clock [get_nets nosuch/div]` therefore no longer promotes the
  clock `div` to `sdc_create_clock` evidence: its domain keeps the
  `min_confidence` it has without the line. A real
  instance of the prefix's name still wins (#351): with `u_x_y_z` in the
  design, its own nets decide and no reading is tried. At most 256
  readings are tried per name. Since #373 a flattened step may also carry shell globs
  (`*`, `?`, `[..]`): `gen_blk_*__u_sync` and `{gen_blk_[01]__u_sync}`
  match the design's flattened instance spellings across `_<n>_` indices
  and `_` joins (collapsing to `[*]` when every element of a loop or array
  matches, and waiving only the matched subset otherwise), staying capped
  at 256 and warning with the same ambiguity hint when a matched spelling
  reads as several different instance paths (such as `u_x_?_z` for
  `u_x/y_z` and `u_x_y/z`).

  <a id="sdc-folded-net"></a>Since #417 a net whose instance path is folded
  into its own name is read too, as a register folded into its instance's
  name is (#373, below): `[get_nets m_u_a_q]` is the net `a_q` of `m/u`, and
  so are `m/u_a_q` (a path, then a folded name), Quartus `{m:u_a_q}` and
  `[get_pins m_u_a_q]`; `u_1__a_q` is `{u[1]/a_q}`, `g_u_a_q` is `{g.u/a_q}`
  and `gen_blk_0__u_a_q` is `{gen_blk[0].u/a_q}`. A flattened path before a
  `:` (`{m_u:a_q}`) resolves with it. This holds in every option of
  `set_false_path`, in `set_case_analysis`, `create_clock` and the `-source`
  of a `create_generated_clock`, in SV and VHDL (there in any case, an
  extended identifier as written: `{M_U_\B_q\}`). The rules:

  - A real net, port or instance the name reaches as written wins, and no
    folded reading is tried. A name with no path that some module's net has
    (`u_a_q`) is that net's, so at the top level or with `-hierarchical` it
    names it, and else nothing (#582); under a path (`m/u_a_q`) only the
    nets of the units the path reaches count, and a black-box cell keeps
    its pins.
  - Otherwise the name is split at each `_` into an instance path and a net
    or port of the unit there. Exactly one reading that holds the net
    resolves, through its chain (`via`); several name none of them, with the
    warning and the `flattened` hint (`SDC get_nets name 'u_x_y_n' (c.sdc:3)
    reads as 2 flattened paths (u_x/y_n, u_x_y/n); ...`); none is the plain
    `matches no net`, with no CONSTRAINS edge.
  - A glob (`{m_u_a_*}`, `{m_?_a_q}`) is a set of names (#418, below): real
    nets it matches decide alone, else it names every folded net it matches,
    and is refused when one of those names reads several ways. It is split
    at a `_` it writes, not inside a `*`: `{m_u*q}` finds only nets of `m`.
  - As with `u/a_q`, the path starts at an instance of any unit, so `u_a_q`
    names the `u` of every copy of its parent that `u/a_q` names.

  A glob in the path of a net, pin or register is a set of names, so a real
  instance it matches does not settle it, as one an exact name spells does
  (#418). Only the readings that hold the object count, in this order:

  1. The real instance paths the glob matches. Where one holds the object,
     the glob names every one that does, as before (`{u*/n}` with `u1/n` and
     `u2/n` names both, which is no ambiguity), **and no flattened name
     besides**: with `n` under the real `u_x_y` and under `u_x/y_z`,
     `{u_x_*/n}` names `u_x_y/n` only, and `u_x/y_z/n`'s crossing stays
     listed. Name it by its path to waive it too. Real paths through a
     generate scope come next (`{*/u_h/n}` for `h.u_h`).
  2. Else the flattened names it matches: with `u_x/y_z` holding `n` and the
     real `u_x_y` not, `{u_x_*/n}`, `{u_x_y*/n}`, `[get_cells
     {u_x_*/n_reg}]` and `[get_pins {u_x_*/n_reg/Q}]` name `u_x/y_z`'s
     object, through that chain (`via`), with no warning. Several names that
     each read one way are all named (`u_x/y_z/n` and `u_x/w/n`), as for a
     glob that matches no real instance; one name that reads several ways
     (`u_x/y_z/d` and `u_x_y/z/d`) refuses the object, with the ambiguity
     warning and the `flattened` hint. In a path of several steps each glob
     step may be real or flattened (`{u_c*/u_x_*/n}` for `u_c1/u_x/y_z/n`);
     an exact step that names an instance names that one only.
  3. Else it names no net: the plain `matches no net` warning, and no
     CONSTRAINS edge by its leaf name.

  This holds for `set_false_path`, `set_case_analysis`, `create_clock`, a
  generated clock's `-source` (#413) and the pins of black-box cells (#416),
  in SV and VHDL (there in any case). A `create_clock` object that ends in
  the third case, or is refused as ambiguous, keeps the edge it had (#424,
  above). A `get_nets` or `get_pins` glob that matches a real black-box
  cell is left to that cell's pins, with the `matches no net` warning where
  it has none of that name. Before, a glob whose steps each matched some instance was
  read as a real path only, so `{u_x_*/n}` matched no net.

  A register name under such a path (#350) is read the same way:
  `get_cells {u_arr[*]/q_reg}`, `{u_m[*]/u_sync/q_reg}`,
  `{gen_blk[*].u_sync/q_reg}`, `gen_if/u_gi/q_reg`, and the pins
  (`get_pins {u_arr[*]/q_reg/D}`). When the instance part has an index,
  a generate scope, or a step that names no instance, pass 2 resolves it
  as above, then binds the register's net in the module that instance
  instantiates. The edge records the chain down to that instance (`via`)
  and a partial index (`element`), and the analysis keeps the copy of
  the net that chain reaches. `[*]` or an if-generate block names
  every element's flop, so the crossings into them are waived. One
  index (`{gen_blk[0].u_sync/q_reg}`, `{u_r[0]/m_reg}`,
  `{u_arr[1]/q_reg}`) names that element's flop, on its own copy (#349,
  #369), when the flop's net is that element's own: an internal net, an
  output bound to a loop slice (`.q(q[i])`), or an instance-array port
  whose actual's width equals `element_count * formal_width`
  (`sync u_arr [1:0] (.q(qa))` with `logic [1:0] qa` or `logic qa [1:0]`,
  per IEEE 1800 §23.3.3.5, #369). When an array port connects to an
  equal-width actual replicated across every element (such as a 1-bit
  broadcast input `.d(a1)` or 1-bit shared output `.q(qs)`), the
  elements share that net and per-element net, pin, or register objects
  on it stay `sdc_undecided_false_path`. A plain instance path (`u_top/u_sync/q_reg`) is read
  by its names as before (#316). A path that matches no instance, or an
  instance whose module has no such register, still matches no net.
  Before #350 every such name matched no net and waived nothing. The
  instance part may be a flattened name (#351): `gen_blk_0__u_sync/q_reg`
  reads as `{gen_blk[0].u_sync/q_reg}` and `u_top_u_sync/q_reg` as
  `u_top/u_sync/q_reg`. Since #373 a register folded into its instance's
  flattened name (`u_top_u_sync_q_reg`, `gen_blk_0__u_sync_q_reg`,
  `u_arr_0__q_reg`, `u_g/g_on_u_h_q_reg`, with Vivado `[0]` / Design
  Compiler `_0_` vector bit forms and `/D` pins) is read too when no real
  signal has the full stem name, using the same element, undecided and
  ambiguity rules (with readings such as `u_x/y_z/q_reg, u_x_y/z/q_reg`
  listed when ambiguous); a net folded the same way is [read
  too](#sdc-folded-net) (#417).
  Reset-domain
  crossings follow the same rule: each is
  unsynchronized in its reset domain by construction, so clock groups no
  longer suppress any; an `rdc_crossings` entry between declared-asynchronous
  clocks ends with `declared_async: true`, and only a `set_false_path` on
  the reset counts in `rdc_suppressed_count`. A crossing a `[cdc]
  same_clock` group also covers is that group's (`same_clock_suppressed_count`)
  unless it is declared safe. `[cdc] async_groups = "all"` restores the
  behaviour before #276, payload byte for byte:

  ```toml
  [cdc]
  async_groups = "all"   # default "synchronized"
  ```

  The mode is stored with the build (the `cdc_async_groups` meta key), so
  `update` recomputes the summaries when only it changes, the SQL fallback
  reads it, and `merge` carries it (the sources' mode when they agree, else
  `"synchronized"` with a warning; `merge --config` sets it).
- <a id="sdc-instance-paths"></a>**SDC objects reach only the instances their path names (#262).** A
  module instantiated on several clocks is analysed once per instance path
  (#180), so one of its nets stands for several copies. A `set_false_path`
  endpoint (`-from [get_pins u0/src_q]`), or a clock defined on a pin
  (`create_clock [get_pins u0/clk_b]`, and through it `set_clock_groups`
  and clock-to-clock `set_false_path`), covers only the copies whose
  instance path ends like the object's path (instance-name globs, from the
  leaf up; above a copy's own path through the hierarchy), if the path
  [starts at the top level](#sdc-path-from-top) (#647): `u1`'s crossing
  stays listed. The error is on the side of reporting too much: an object
  that names no copy, or one copy of two in one elaboration without saying
  which (a bare `get_nets src_q`, a `get_ports clk_i` that pass 2 matched
  to a sub-module's port by name), declares nothing. A glob path
  (`u*/src_q`) covers every copy it matches; a net with a single copy (a
  top-level port, a module instantiated once) keeps its verdict.

  <a id="sdc-ambiguous-path"></a>Only a glob, a `[*]` or a `:*` in the
  *instance path* makes an object name every copy. One in the net, register
  or pin after it does not say which instance is meant (#477): with a `u`
  under both `x` and `y`, `{u/a_*}`, `{u:a_*}`, `{u_a_*}`, `{u_a_*_reg}` and
  `{u:u_bb:*}` (a black-box cell) match no net, as `u/a_q` does (since #647 also
  because they start [below the top level](#sdc-path-from-top)), while
  `{x:u:a_*}` names `x`'s copy and `{*:u:a_*}` both. The same holds where the
  two `u` are in different modules (`x` an `m1`, `y` an `m2`), for an exact
  name too (`{u:a_q}`, `u_a_q_reg`). Before, the `:` and flattened forms
  waived both, with no warning. Copies that no one elaboration holds together
  are not ambiguous: a `u` under each of two top-level modules, or in each
  arm of an `if`-generate. Not covered: `set_case_analysis` ties every
  copy that an ambiguous path fits, such as one with `-hierarchical` (a path that
  starts at the top level and further down is not ambiguous: it ties the [one at
  the top](#sdc-path-from-top) only, #647), and `[get_cells -hierarchical u]` names
  every instance it matches.

  <a id="sdc-two-modules"></a>The two instances need not be of one module
  (#521). With `leaf p` in `top.v` and `other p` in `top.w`, `-hierarchical`
  with `{p/q_reg}`, `p/q_reg/D`, `{p/*_reg}`, `{p:a_q}` or `p_a_q_reg` fits a net
  of each, and matches no net: nothing is waived, and the build warns. Write a
  path that only one fits (`w/p/q_reg`), or a glob that means every one
  (`{*/p/q_reg}`). Without `-hierarchical` these name nothing, as `top` has no `p`.
  **If `top` has a `p` itself, that one wins** (#647): `p/q_reg` is `top.p`'s, as
  a path [starts at the top level](#sdc-path-from-top), and the crossing of
  `top.w.p` stays listed. From #521 to #647 the two were a tie, and neither was
  waived; before #521 both were, with no warning. Two `p` that no
  one elaboration holds together (two top-level modules, the arms of an
  `if`-generate) both keep the waiver.
- <a id="sdc-vhdl-case"></a>**VHDL names in an SDC object match in any case (#423), extended identifiers as written (#436).** Basic VHDL
  identifiers are case-insensitive (IEEE 1076 §15.4) and the VHDL parser
  lowercases them, so each step of an SDC object's path that is looked up
  in a VHDL unit matches in any case: an instance step (in the top-level
  unit for the first step, else in the unit the previous instance
  instantiates), the leaf net, pin or port (in the unit the last instance
  instantiates), a register cell (`N_REG`, `N_reg`; a `_reg` suffix in
  another case names a VHDL register only), and globs (`{U_X/*/N}`).
  Generate labels already did (#352). So `[get_nets U_X/Y_Z/N]`, spelled as
  in the source, names `u_x/y_z/n`, for `get_nets`, `get_pins`,
  `get_cells` (instances and registers) and `get_ports` objects of
  `set_false_path`, `set_case_analysis`, `create_clock` and
  `create_generated_clock` (its object and `-source`), and the objects of an
  `if {[llength [get_ports -quiet CA]] > 0}` guard (#283), in pass 2 and in the
  analyses alike, so the binding and the `matches no net` check agree. An
  SV or Verilog step stays case-sensitive, also in a path that crosses
  languages: under an SV top `U_X/n` does not name the instance `u_x`, and
  under a VHDL top `U_X/nq` does not name the SV net `Nq`. Black-box pins
  (#271) follow the same rules (#416).

  A flattened name (#351, #373, #417) follows the same rule since #479, piece
  by piece: `M_U/A_Q`, `M_U_A_Q_reg` and `[get_cells M_U]` name the VHDL
  `m/u`, while under SV instances `M` and `U` only `M_U/a_q`,
  `M_U_a_q_reg` and `[get_cells M_U]` do. There `m_u/a_q` names nothing, and
  nor does `m/u/a_q`. A generate label counts as the unit it is in
  (`GEN_0__u/a_q`), and in a path that crosses languages each piece is read by
  its own (`M_U_L` for an SV `M` over a VHDL `u` over an SV `L`), in a glob
  too. Before, SV pieces matched in any case, which waived or tied an instance
  the object does not name, and an upper-case VHDL name matched no net.

  An extended identifier (`\N\`) is case-sensitive (IEEE 1076 §15.4.3).
  Pass 1 stores it as written, backslashes included, as every name it can
  be: `\N\`, `\n\` and the basic `n` are three signals, and likewise for
  entities, architectures, packages, ports, generics and labels. In an SDC
  path such a step matches in the exact case and the basic steps next to it
  in any case: `{U_X/\N\}` and `{u_x/\N\}` name `u_x`'s `\N\`,
  `{U_X/\n\}` only another net, if there is one; `{U_X/n}` names neither.
  Globs too: `{U_X/\N*}` finds `\N_Ext\`, `{U_X/\n*}` does not, `{U_X/*}`
  finds both. The brackets of a whole extended identifier are part of the
  name (`{\bus[3]\}`). The tools that take a name (`search`, `drivers`,
  `instances-of`, their MCP twins, `[cdc] static`) read it the same way.
  Tcl needs a space between a backslash and a closing brace: write
  `{U_X/\N\ }`. The SDC reader takes `{U_X/\N\}` as well, but the braces
  of such a file do not balance, so its `if` and `foreach` commands are
  not evaluated and the lines in them are read as they stand.

  Limits, all of which list a crossing rather than hide it: a `/` or `:`
  inside an extended identifier is read as a path separator, so
  `{u_x/\a/b\}` matches no net (with the warning; a glob such as `{u_x/*}`
  finds it), and the register cell of an extended signal (`\N\_reg`) is
  not read: name the net. In a mixed-language design a basic VHDL name
  binds a Verilog module in any case, as before; an extended one binds only
  a module or port whose escaped name is spelled the same, backslashes
  included, never the plain `Leaf` for `\Leaf\`.
- <a id="sdc-instance-expansion"></a>**An SDC path naming one instance expands its module (#279).** A module
  that makes its own clocks (an MMCM black box, a PLL or divider model, a
  generated clock net) and is instantiated twice has no clock port bound to
  different actuals, so #180 alone analyses it once for both instances. An
  SDC clock or `set_false_path` endpoint object that names its net by an
  instance path (`create_clock [get_pins u0/u_mmcm/CLKOUT0]`,
  `[get_nets u0/clk_out0]`, `set_false_path -from [get_pins u3/same_q]`)
  while the same elaboration holds an instance the path does not name now
  expands that module per instance path, with the #180 machinery: each
  instance's crossings carry their own clocks and constraints. With every
  instance constrained, the crossing is declared for each
  (`occurrence_count: 2`, both instances named); with only `u0`
  constrained, `u0`'s copy is declared and `u1`'s is listed on its own,
  without the mark. The module is expanded from the deepest instance whose
  path is unique (`m0/u0` with two `btop` under one `nmid` expands `btop`;
  `p0/u0` with `npair` instantiated twice expands `npair`), and it is
  listed in `instance_contexts`. Nothing is expanded for an object with no
  path, one that names no instance, one that names every instance (a glob
  such as `u*/clk_out0`), or a clock object whose other instances are only
  under other tops (testbenches); for a false path those
  [count](#sdc-tops-apart). The decision is made at analysis time from the
  stored graph and the SDC, by both builders. Even when #180 already expands
  the target module under a different parent (so the module keeps a real
  copy for its other parents), a register, pin or net path into an
  unexpanded parent still triggers #279 expansion along that parent (#367),
  so both expansions run together. If the expansion exceeds the
  #180 budget, the module stays analysed once and the object declares
  nothing, as before.
  Instances of the expanded modules that no path to them passes, at any
  depth below another module or top, share one more analysis (#662): their
  crossing is listed in a row whose `instances` is empty.
  A `set_false_path` object on the *other* side of a port expands, too
  (#516). With `dst u (.d(x))` and `dst v (.d(y))` on the same clocks, one
  analysis of `dst` makes `x` and `y` one net, so `-through [get_nets x]`,
  `-from [get_cells x_q_reg]` or `-from [get_cells s1]` (the instance
  driving `x`) used to waive the crossing into `v` as well. Every module
  whose ports merge the named net with another net
  is now analysed per instance path: nets, pins, registers, black-box pins
  and the outputs of `-from` / `-through` instances count. A name of the
  shared module's own net (`[get_nets -hierarchical d]`) does not, as it
  names the net in every instance. Past the #180 budget
  the false path is undecided: both crossings stay listed, with a
  `sdc_undecided_false_path` entry. <a id="sdc-port-copies"></a>A `get_ports`
  object counts, too (#583): `-to [get_ports x_o]` on an output `x_o` of the
  top level, or `-from [get_ports x_i]` in a testbench around the chip, waived
  the crossing of every net that a module merges with the port's. As
  the reset and scan ports of a SoC go into many modules, one is only split
  for a port when a crossing may run through what it merges the port's net
  with: something drives and something reads those nets, not all on one known
  clock (nor, for resets, one reset). Otherwise no crossing of another port can
  be waived, and none is split. A module analysed per instance for this
  reason follows the rule for sub-module ports [below](#sdc-objects): a
  `get_ports` name that is also the name of one of its ports no longer
  reaches that one.

  <a id="sdc-tops-apart"></a>**The other instance may be under another top (#584).**
  Two units that nothing instantiates (a chip and the testbench of one of its
  blocks, two testbenches) are two designs, and their clocks never meet, so #180
  analyses a module they share once for both. A false path is not a clock: with
  `dst u (.d(x_q))` in `top1` and `dst v (.d(y_q))` in `top2`, `-through [get_nets
  x_q]`, `-to [get_cells u]`, `-to [get_pins u/d]` or `-to [get_ports x_o]` waived the
  crossing of `top2` as well. `dst` is now analysed per instance path for such an
  object, too, and only `top1`'s crossing is waived. For a `get_cells`
  instance this includes the modules below it that another top uses. A name or
  path that both tops have (`x_q` in each, `u` in each) still names each top's own,
  and `[build].top` changes nothing here: a unit nothing instantiates is a design
  of its own beside the configured one. Past the #180 budget nothing is waived,
  with a warning. A `create_clock` or a `set_case_analysis` on such a net still acts on
  the one analysis of both, but for a path that fits at the top level and further
  down, too (`p/r`, [above](#sdc-path-from-top)): it is told apart for them, too
  (#647).

  Since #296:
  - an object under an SDC guard that fails (#283) is not read, so it
    expands nothing either: the payload is the one without it, plus the
    `sdc_guard` entry;
  - a net-tying `set_case_analysis` object expands its module the same
    way, and ties only the copies its path names (below);
  - the `sdc_create_clock` promotion of CLOCKED_BY edges (#223) reads the
    same expansion: a clock on one instance's net promotes the
    module-level edge only when every instance in that elaboration is
    constrained. A clock object pass 2 bound through an instance chain
    (`g.u/div` beside an array `u` or an instance `v`, `{u[1]/div}`,
    `{u:1:div}`) is read by that chain, as the clock view reads it
    (#387, #394), not by its names (#402): `{u[1]/div}` on a two-element
    array, or `g.u/div` beside `v`, promotes nothing, and `g.u/div` plus
    `v/div` promotes the edge. On an array with constant bounds each
    element is its own copy (#349), so `{u[0]/div}` plus `{u[1]/div}`
    promotes it; when the elements are not split (bounds unknown), an
    object naming one element backs no copy, so naming each element one
    by one promotes nothing either, while `{u[*]/div}` does.
- <a id="cdc-registers"></a>**Each suspect names its source and destination registers (#824).**
  A suspect names the net read at the destination and the process that
  launches it; with logic between them, the registers are not in the row.
  `source_registers` lists the registers of the launch clock whose values reach
  the crossing net, walked back through combinational processes: through the
  assignments onto each net on the way (their data and index reads, the
  process's conditions and any read no assignment names), or through every read
  of a process with no such facts, so a register is not left out for want of
  them; a net that hands no domain on (a tied net) is not passed.
  `destination_registers` lists those the reader loads from the crossing:
  per assignment (`e <= a1[0]; t <= a2[1];` gives `a1 -> e`, `a2 -> t`),
  through a blocking temporary to the register it feeds, and every register the
  reader drives when the net is a condition there, a read no assignment names,
  or the process has no facts. Both are qualified by declaration
  (`top.a1`, `src_reg.q` for a register in a module below), sorted, the union
  over the entry's occurrences, at most 5 each (`source_register_count` /
  `destination_register_count` past that), appended last to the entry and
  present only when not empty. `query cdc` prints them on a `registers:` line
  (`top.a1, top.a2 -> top.q`); `query cdc --by-destination` lists one finding
  per destination register instead, with every source register that reaches it
  and its crossings under it (most unsynchronized first; an entry with no
  known destination is listed last, under `(destination register not known)`).
  With `--json` it prints those groups (`destination_register`,
  `source_registers`, `crossings`).
- **Each suspect is classified by its synchronizer (#190), never dropped.**
  `synchronizer` is `null` or `{kind, stages, confidence, evidence}`, and
  `unsynchronized_count` (next to `cdc_suspect_count`) counts the `null` ones
  plus the unsafe kind; those are listed first, so the capped list leads with
  what needs review. `query cdc` prints `sync=<kind>/<stages>@<confidence>` or
  `UNSYNCHRONIZED` per crossing, with the reason for a `null` one
  (`UNSYNCHRONIZED(logic_before_sync: timer.assign@230)`, see below).

  | kind | recognized when | counts as |
  |---|---|---|
  | `n_flop` | the reader copies the crossing net into a register (no operator, no non-constant select) that is copied into another register in the same domain, and so on; every register before the second stage feeds **only** the next stage. From the second stage on, a register that also feeds logic, a condition or another process ends the chain there, complete: logic after a synchronizer belongs to the capture domain (#253: `m1 <= req; m2 <= m1; m3 <= m2;` in one process with `en = m2 & ~m3` is a 2-flop, as with `m3` in a process of its own). In an edge-sensitive process a read after a blocking assignment sees its value, not a register (#261): `m1 = a; m2 <= m1;` and `m1 = a; m2 = m1;` are one flop, `m2 = m1; m1 = a;` two; where the order is not certain (only some `if`/`case` branches assign, a part select, a loop) the stage is not counted on that path. A register a blocking assignment sets and nothing reads (no process, no port) is no branch of the chain. Stages chain within a process, across processes and through plain `assign` buffers (`stages` is the count, a lower bound for an array/vector that shifts into itself; a register that [only holds](#cdc-holds) is one stage) | synchronized |
  | `gray` | a multi-bit crossing into an n-flop synchronizer whose launching register is loaded from `b ^ (b >> 1)`, `b ^ {1'b0, b[7:1]}` with all of `b`, or `{b[7], b[7:1] ^ b[6:0]}` (directly or through its combinational next-state), e.g. async-FIFO pointers | synchronized |
  | `handshake` | a crossing the reader only *copies*, in a process whose condition — the capture enable — is derived from a control that another crossing from the same domain synchronized: the req/ack (mux-recirculation) scheme. The enable is the synchronized net itself, or reaches it through one combinational net (`d_start = armed_q && req_m`, an edge detect `req_m & ~req_d`) and at most one register of the capture domain loaded straight from a single-bit (`n_flop`) one (#235: a registered edge detect, `start_q <= req_m & ~req_d`, or a register loading constants under it); a register loaded from logic of it (a decode) or from a gray pointer (a registered FIFO `empty`) does not count. The same qualification written as logic in front of the flop counts too (#821): the crossing is the only combinational driver of the reader's input, it selects on such an enable, and every other net it reads from another domain is one that the select's value drops: a hold mux `s2 ? data_a : dout`, a gate `s2 & pulse_a` or `!s2 || pulse_a`. A mux with data of another domain on both arms, a gate on the raw control, data of a third clock, or a gated net used in logic stays unsynchronized. A bitwise `~s2 | pulse_a` is not read as an inverted select (#236). `via` names the request's synchronizer: the process of its first stage, by declaration (`cdc_sync.always@114`). That the data is held stable meanwhile is not checked | synchronized |
  | `async_fifo` | data read out of a gray-pointer async FIFO's memory (#218), recognized from the memory, not from the reader: the launching process is the only writer of a net it writes only at an index computed from write-domain registers (`mem[wr_ptr] <= d`); the crossing is that net, or combinational logic of it at any depth with no other write-domain register in the cone, and every read of it is at an index computed from read-domain registers (`mem[rd_ptr]`); the write-index register is the pointer (binary, next to the gray one, or the gray one) that a `gray` crossing carries into the read domain, and the read-index register one carried back. Logic after the read belongs to the read domain, so a registered `empty` or a reader that uses the data in logic does not change it. That the reader only reads while the FIFO is not empty is **not** checked, as with `handshake`. `stages: null`; confidence is the weakest of the crossing and the two pointer synchronizers | synchronized |
  | `multi_bit_n_flop` | a multi-bit crossing (packed range, unpacked dimensions of more than one element (`reg q [7:0]`, `logic q [8]`; #509), parametric width, non-scalar type, any named type (`byte_t q;`; #514: the typedef is not looked up, so a one-bit type counts too, a false alarm on the safe side); the second port of `output reg [7:0] y, q` has the range of the first, #482) into an n-flop with no gray evidence: each bit resolves on its own cycle. The width is that of the declared net, unless a single constant bit of it crosses (`assign w = q[1];`, then `w` through two flops, #548): that is an `n_flop` if every read of the net that can reach the capture clock takes that same bit, see below. A bus through one synchronizer module per bit is a bus, too ([#570](#cdc-bit-synchronizers)) | **unsynchronized** |

  `null` when the crossing net, or a register before the second stage, feeds
  logic or a condition ("combinational logic between the flops", "first stage
  read elsewhere"), or when logic or a mux sits between the launching
  register and the crossing (it can glitch). **Confidence:** structural
  evidence is the minimum of the CLOCKED_BY/READS/DRIVES edges it rests on
  (a `` `ifdef `` both-branches read is 0.6). **Hints** — an `ASYNC_REG`-style
  attribute (`(* ASYNC_REG = "TRUE" *)`, `attribute ASYNC_REG of s1 : signal is "TRUE";`, any `*sync*`/`*cdc*` attribute) on
  a first-stage register, else a `*sync*` / `*meta*` / `*_ffN` name — are
  used only when the structure is *inconclusive* (a first stage fanning out
  to several flops, none of which uses it in logic (#685); a [VHDL process that is not
  understood](#vhdl-processes)), never against a disqualifying structure, and are capped at
  **0.6** with `stages: null`. Not recognized: a FIFO memory whose pointers
  are not both `gray` (binary pointers synchronized bit by bit stay
  `multi_bit_n_flop`, and their memory `null`; a memory read at a
  write-domain index, or at a read-domain register that no synchronized
  pointer belongs to, is `null` too), pulse/toggle synchronizers as such
  (their single-bit leg is an `n_flop`), and a negedge/posedge pair of one
  clock is treated as one domain.

  <a id="cdc-synchronizer-bits"></a>**A synchronizer on one bit of a vector (#685).** With
  `at u(.d(a), .q(ov[0])); at u2(.d(b), .q(ov[1]));` only what reads `ov[0]` is behind `u`,
  so each bit has the verdict it has on a net of its own. A bit is known as
  [below](#vector-bits). If it is not (`ov[i]` with a run-time index), or if one process
  reads both bits, the readers of all of them count: logic behind any gives
  `logic_in_chain`, and no attribute or name overrides it. For a `handshake`, too, the
  enable has to read a synchronized bit: `ov[1]` with one flop is no request because
  `ov[0]` has two, and `ov[i]` is one only if both have.

  **One constant bit of a wide net (#548).** `q[1]`, `q[K]` or `q[1][2]` through
  two flops is an `n_flop` when it is certain that one bit crosses: every read
  of `q`, or of a net or port that is `q` under another name, whose value can
  reach a register of the capture clock takes that same element, and the
  element is a single bit. A read counts
  through any depth of combinational logic, as an enable or a reset, and in a
  skipped `` `ifdef `` branch; one that only reaches other clocks does not. The
  crossing stays `multi_bit_n_flop` when any of that is unknown: a slice or a
  variable index, an element that is itself a vector, a type name that does not
  lead to one plain packed vector or one-bit type, a parameter that instances
  give different values, that is overridden by position where an `` `ifdef ``
  branch holds a parameter or an override, or anywhere by `defparam`, a VHDL
  process as a reader, or a black box on the net. One bit that comes through a part
  select, a copy or a port with [known places](#vector-bits) is one bit, too (#752): `assign
  t = w[1:1];`, or `rx u (cb, w[2:1], r);` where `rx` reads `v[0]` only. Not when a net
  on the way goes to a black box, an instance array or an expression on a port, or a
  hierarchical name may read it.
  A hierarchical reference (`u.q[2]`, `bus.q[2]`, `$root.top.q[2]`, a VHDL
  external name) [can be a crossing of its own](#hierarchical-names), and it
  counts here, too: every net it can mean by its name, wherever the reference stands
  (a skipped branch, a function nobody calls), is taken to be read in any clock.
  The name before the dot is used only where a module is analysed per instance
  (`u_a.d` leaves the net `d` of `u_b` alone), so a struct or class member of the
  register's name can keep it wide for nothing. An `initial` or `final` block, a
  `force`, a `let`, a clocking block, a modport expression or a checker instance
  that reads the register keeps it wide, too; an assertion or a covergroup is no
  reader.
  A select on a port (`.d(q[1])`) reads the bit that it names.

  <a id="cdc-shared-constants"></a>**An index from a package (#587).** `K` in `q[K]` may be a
  parameter, a localparam or an enum member of the module, of a package that it imports (`pk::*` or
  `pk::K`, in the module, its header or the file, or handed on by an `export`) or of `$unit`: what
  the file declares outside its units, with its headers. `q[pk::K]`, `q[$unit::K]`, `K - 1`, a
  localparam with the value `K` and a parameter with the value `pk::K` are known, too, and so are
  loop bounds, ranges and selects on ports with such names. A net of the module is what it says,
  whatever a package has under the name. `K` stays a run-time index when no package of the build
  has it, when the build lacks a package that may have it, or when two imported packages do. A constant that two
  `` `ifdef `` branches declare has no known value, so its crossing is wide.

  <a id="cdc-shared-loop-variable"></a>**A loop variable that processes share (#750).** With
  `integer i;` in the module and `for (i = 0; ...)` in processes on two clocks, `i` is no crossing:
  each loop sets it before its process reads it, so it is read like the variable of
  `for (int i = 0; ...)`. The same goes for the loops of functions and tasks, for combinational
  processes, and for a read behind the loop in the same block. `i` stays listed when a process may
  read what another left in it: with no such loop, in front of it, behind one that an `if` or an
  `` `ifdef `` may skip, with `for (; i < 4; ...)`, or if the process may wait in between (`#1`,
  `@(...)`, `wait`, `fork`, a task that is not known to do none of it), has a non-blocking write
  or a `force` of `i`, or calls a function or task that uses `i`. What the bounds, the step or
  another write give to `i` counts as a condition of all that the process loads.

  <a id="cdc-generate-stages"></a>**Flops in place in a generate loop (#749).** In
  `for (genvar g = 0; g < 4; g++) always_ff @(posedge cb) begin m[g] <= q[g]; o[g] <= m[g]; end`
  the genvar is one constant per iteration, so the two flops are stages, as in `m <= q; o <= m;`.
  Each iteration has to read a part of its own: `[g]`, the select that is written
  (`m[g*8+:8] <= q[g*8+:8]`), or a net that the loop declares. What several iterations may read
  (`o[g] <= m;`, `m[0]`, `m[g/2]`) stays `logic_in_chain`, as does a run-time index.
  Any other index of the genvar (`q[3-g]`, `q[N-1-g]`, `q[g+1]`, `q[2*g+:2]`), also in an `assign`
  or `always_comb` in front of the flops, is taken for a constant if its value is known in each
  iteration, no two iterations use the same bit of a net in the process, and none is out of the
  range (#773). So `m[g] <= q[g]; o[g] <= m[3-g];`, where an iteration reads the flop of another
  one, stays `logic_in_chain`. The same goes for an index with a function, a parameter of the
  module that differs between its instances, or a parameter that the loop or the process
  declares, and for a loop with more than 64 iterations.
  All of this holds for `for i in 0 to 3 generate` in VHDL, too (#813).

  <a id="cdc-bit-synchronizers"></a>**A bus through one synchronizer per bit (#570).** In
  `for (genvar g = 0; g < 4; g++) sync1 u(.clk(cb), .d(q[g]), .q(r[g]));` the port of `sync1`
  has one bit, but its copies resolve in different cycles, so the crossing is judged like `q`
  through flops in place: `multi_bit_n_flop`, or `gray` when `q` holds a gray code. The same goes
  for an instance array (`sync1 u [3:0] (.d(q), ...)`), for instances written one by one (`q[0]`,
  `q[1]`), and where the synchronizer is some levels further down. The memory of a FIFO whose gray
  pointers cross this way is `async_fifo`. All bits of a register that get into one clock count
  together, also those read in place. One bit stays an `n_flop`, however many synchronizers
  take it, and so do registers of one bit and two bits that go to two clocks. Bits that are not known, as in
  whose bounds have no value, count as a bus; one bit whose index has no value (`q[K]`) is one bit.
  With an instance per bit in front of the bus (`rg u1 (.c(ca), .d(d), .q(w[1]));`) all bits of
  `w` count in the same way: `w[1]` alone is an `n_flop`, `w[0]` and `w[1]` are a bus (#811).
  Registers that share a name are told apart, too (#812): the outputs of several instances of a
  module (`.q(x0)`, `.q(x1)`, then `assign w[0] = x0; assign w[1] = x1;`, or `q => w(0)`,
  `q => w(1)` in VHDL) and a net that a generate loop declares (`logic p; ... assign w[i] = p;`).

  **A register that bundles unrelated bits** (two status bits, or the input pins that a test
  harness shifts through one register) reads as a bus, too: nothing in the design says that no one
  reads the bits together. Give such bits registers of their own, or waive each one that is
  independent, by its flop or by its synchronizer:

  ```tcl
  set_false_path -from [get_cells {pins_q_reg[0]}]
  set_false_path -to [get_cells u_rx_sync]
  ```

  A waived bit still counts for the verdict on the others, so these stay listed until they are
  waived, too.

  <a id="cdc-element-gates"></a>**A read that enables a clock gate (#625)** reaches the
  clock that is gated, not every clock. When `q[1]` enables a gate of the launching
  clock or of a third one (a latch and an AND in a cell, also one level down, or `assign
  en = q[1]; assign g = ca & en;`), only `q[0]` crosses into `cb`, and its two flops are an `n_flop`. This
  holds only where the graph shows that the gated clock is not the capturing one: neither
  is made of the other through a divider, an inverter, a mux, another gate or SDC's
  `create_generated_clock -source`, and a third clock shares no origin with the capturing
  one. The crossing stays wide when that is not known, as with a black-box gate or PLL, an
  undriven clock or one bit of a clock vector, when the gated clock is also read as data
  in the capturing clock, and when the bit is a clock itself. Three forms stay wide although
  the bit does not cross: the bit selected in the gate's own expression (`ca & q[1]`), a gate
  written as `en ? ca : 1'b0`, and a gate of a divided or muxed clock that clocks nothing else.
  Indices are compared by their value: `q[1]` in one place and `q[K]` in another are one bit if `K`
  is 1. In one process they are compared as written, so there both together stay wide. So does one
  bit read in two modules unless the net has the same numeric range in both.

  <a id="unsynchronized-reasons"></a>**Every `null` says why (#203).** A
  `null` entry carries `why`, the reason: the first check that failed, in the
  order the classifier makes them (a `multi_bit_n_flop` has a kind and needs
  none). These are findings about the RTL, not gaps in the tool:

  | `why` (reason) | case |
  |---|---|
  | `logic_in_chain` | the reader uses the crossing net in logic, a mux select or a condition; or a register before the second stage feeds logic, or fans out to several processes with no attribute/name hint to rescue it (none does if one of them uses it in logic) |
  | `logic_before_sync` | the capture side may be fine, but the crossing net is not a plain copy of the launching register: logic, a mux or a second register drives it, and that can glitch (`assign irq_o = en & pend;` in front of a 2-flop synchronizer; registering `irq_o` gives `n_flop`). [An inverter alone](#cdc-inverters) is not such logic. `via` is that process's qualified name (`timer.assign@230`) |
  | `no_synchronizer` | no second register stage follows the capture (a single flop, or the net is not registered at all) |
  | `unknown` | the walk reached a process without register-transfer facts (an IR built before #190, or a [VHDL process that is not understood](#vhdl-processes) with no hint), so no verdict can be given; rebuild, or read the RTL |

  The reason is part of the grouping key, so the occurrences merged into one
  entry share it.
- <a id="cdc-inverters"></a>**An inverter is no glitch logic (#606).** It has one
  input, which changes once per edge of the launching clock, so `assign n = ~a_q;` in front
  of a synchronizer is `n_flop`, as `assign n = a_q;` is, and so is `m <= ~a_q; q
  <= ~m;` inside one. Counted as inverters: `~x`, `!x` of one bit, several in a
  row, a `not` primitive, a module that only inverts, `.d(~a_q)` on a port, and
  `not a_q` in a [concurrent VHDL register](#vhdl-concurrent-registers). Still
  logic: `~a_q & b_q`, `~(a & b)`, `~|v`, `!v` of a bus or of a net whose width
  is not known, and a mux. The other rules hold: `~v` of a bus is what `v` is
  (`multi_bit_n_flop`), a first stage that also feeds something else is
  `logic_in_chain`, and an inverter without a synchronizer behind it is
  `no_synchronizer`. Where the tool is stricter than for a plain copy: behind an
  inverter a name or an attribute makes no synchronizer, a gray code is not
  looked for (`~ptr` is `multi_bit_n_flop`), a register that toggles or holds
  its own value is no second stage, a synchronized request with an inverter on
  its way qualifies no `handshake` or `async_fifo`, and one bit of a register
  through a port select counts as one only if the synchronizer reads a one-bit
  net. Everything that needs the polarity reads an inverted net as before: reset
  synchronizers and the RDC view, clock gates, `set_case_analysis`, and clock and
  net aliases. A VHDL port map (`d => not a_q`) reads the same (#803).
- <a id="cdc-holds"></a>**A register that holds is one flop (#621).** `if (en) q <= a_q; else q
  <= q;` is what `if (en) q <= a_q;` is: `no_synchronizer`. The hold may stand first (`q <= q;
  if (en) ...`), in a `case`, or come through nets of the same module that only copy the
  register (`assign n = q;`, `n = q;` in an `always_comb`, a `buf`), and it may be some bits of
  a bus: in `s <= {s[1], a_q}` bit 1 holds. A bit that loads another bit is a stage: `s <=
  {s[0], a_q}`, `s[1] <= s[0]`. The bits are compared where the declaration and the selects are
  numbers; a concatenation or a part select with a parameter counts as a shift. Not followed: a
  hold through an instance (`else q <= n;` with `buffer u (.i(q), .o(n));`), which still counts
  as a second stage. A first flop whose hold goes through a net feeds that net too, so two such
  flops are `logic_in_chain`.
- <a id="cdc-target-index"></a>**A run-time index is read on either side of an assignment
  (#623).** `assign w[i] = e;` lists `w` as launched by the register behind `i`, with
  `logic_before_sync`, like `w[i] = e;` in an `always_comb` and like `assign n = v[i];`. So do
  `w[i+:1]`, `{w[i], p}`, `sa[i].a` and a gate output `and g (w[i], ...)`. A constant, a
  parameter and a genvar are not read. In front of a member (`sa[K].a`) and in the target of an
  `assign`, a name the module does not declare counts as a constant when a package is imported.
  Elsewhere (`v[K]` on the right, `v[K] <= ...`) it is one if the build has the
  [package](#cdc-shared-constants).
- <a id="cdc-members"></a>**A struct member is read wherever it stands (#620).** `q <= (s.a);`
  lists what `q <= s.a;` lists, with the same verdict. The parser takes a member for a
  method call at the start of parentheses (`(s.a & d)`), of an index (`v[s.a]`) and of an
  assignment pattern (`'{s.a, d}`), and used to read nothing there. A method call
  (`v.or()`, `state.next()`, `queue.pop_front()`, `h.get()`) reads its object, and what it
  returns is logic. So does a member with the name of a built-in method (`pkt.last`,
  `s.next`, `s.size`): the two cannot be told apart. `pkg::K` and a method of an instance
  (`u_bfm.get()`) read no net. What a method changes in its object (`queue.push_back(x)`)
  is not followed.
- <a id="vhdl-concurrent-registers"></a>**A concurrent VHDL assignment that waits for a clock edge is a register
  (#519).** `q <= d when rising_edge(clk);` is a flip-flop on `clk`, like the
  process with the `if`. The edge is `rising_edge` / `falling_edge`, or
  `clk'event` or `not clk'stable` beside a comparison of `clk`, in any condition of the
  assignment or, for a `guarded` one, in the condition of its block; `q <= d when
  clk'event;` counts, too, if it loads nothing without the event (#646). In `q <=
  '0' when rst = '1' else d when rising_edge(clk);` a reset-named net whose
  level loads a constant before the edge is an asynchronous reset, also for
  the RDC view; one with another name (`kill`) is data, so it stays
  in the CDC view only. Two of them in a row are an `n_flop`. Only the synthesis form
  counts as a copy: a value or condition of any other kind (`rising_edge(clk) or
  en = '1'`, another value after the edge) is logic.
- <a id="vhdl-processes"></a>**A VHDL process is judged like an `always_ff` or an `always_comb`
  (#796).** `s1 <= a_q; s2 <= s1;` behind `if rising_edge(clk)` is an `n_flop` with 2 stages, and one
  flop is `no_synchronizer`, with any name. All verdicts apply: `gray`, `handshake`, `logic_in_chain`
  and the others, also in a mix of both languages. A concurrent assignment and a process without a
  clock are followed in the same way: `t <= a_q and e;` in front of the flops is `logic_before_sync`.
  - The clocked forms are `if rising_edge(clk)` (or any [form of the edge](#vhdl-process-clock)) alone,
    in an `elsif` or in an `else` behind an asynchronous reset, several of them in a row, and one
    `wait until` at the start or the end of the process.
  - A conversion (`std_logic_vector(x)`, `to_x01(x)`, `unsigned'(x)`) is a copy. So are `s <= s(0) &
    d;` (also as a concurrent assignment), each element of `for i in 1 to 3 loop s(i) <= s(i - 1);
    end loop;` and a delay (`after 1 ns`).
  - A variable counts as what it was given on each way to the place that reads it: `v := a_q; s1 <=
    v;` copies `a_q`. A counter in a variable is logic.
  - **Not understood**, so that the crossing stays `unknown` or is judged by its name: a process with
    a variable that is a stage itself (`s2 <= v; v := a_q;`), a call of a procedure, `force`, an
    assignment outside of the edge that is no reset branch, and an edge inside of another condition
    (`if en = '1' then if rising_edge(clk) then`).
- <a id="vhdl-process-clock"></a>**The clock of a VHDL process (#646)** is the net of a
  `rising_edge` or `falling_edge` call, or the one whose event an `if`, an `elsif`, a
  conditional assignment or a `wait until` tests beside its level: `clk'event and clk = '1'`,
  `not clk'stable and clk = '0'`. Behind such an edge, or beside a call of an edge function,
  another `'event` is a test of data. Two forms count only when the process waits for nothing
  else: `if clk'event then` without a level, if every value is loaded there or in a branch
  before it, and `wait until clk = '1'` as the only wait, without a timeout. If that wait
  tests several nets, the clock is the only one with a clock's name. A process that drives a
  signal and tests an event, or waits so, but has no clear clock gets the
  [build warning](#cdc-clock-by-use) of #631 with the nets that may be it. `wait on clk`
  followed by a test of its level, and several waits for a level, are not read.
- <a id="vhdl-names-and-targets"></a>**VHDL names and targets (#624).** A signal or port may have
  the name of an object of a standard library (`error`, `read`, `write`, `line`, `input`, `note`):
  it counts as a net where the architecture, its entity or a package they use declares it, and not
  in a process with a variable of that name. The library's own objects (`severity error`,
  `write(l, s)`) are no nets. An edge function may stand with its library
  (`ieee.std_logic_1164.rising_edge(clk)`). `with sel select m <= a when '1', b when others;` drives
  `m` from `sel`, the values and the choices, and `(a, b) <= ...` drives both. They are
  judged like [a process](#vhdl-processes).
- <a id="vhdl-component-bindings"></a>**VHDL component bindings (#418, #686).** An instance of a
  component is one of the entity that binds it, in this order:
  1. a component configuration in a configuration declaration, in the block configuration of
     its own block (`for rtl`, `for g`, `for g(0 to 3)`, `for g(alt)`), also in that of an
     instance around it (`for u : mid_c use entity work.mid; for rtl ...`);
  2. a configuration specification among the declarations of its own architecture, block or
     generate statement;
  3. the entity, or the SystemVerilog module, that has the name of the component;
  4. a binding of 1 or 2 in a block around its own. The language leaves such an instance
     unbound; its crossings are listed all the same.

  In 1 and 2 a label comes before `all` before `others`. `use entity`, `use configuration` and
  `use open` are read, and `port map` where it renames ports. Every configuration declaration of
  the design counts, whichever is elaborated. Where two of them, or the iterations of
  (`for g(0)`), bind one instance to different entities, it has an edge to each at confidence
  0.6, and crossings of all of them are listed, in every iteration. An index that is no number
  (`for g(k)`) may leave iterations out, unless it is the range of the loop as written there.
  An instance that nothing binds, or `use open` leaves open, is a black box, as an
  instance of a SystemVerilog module without a source: the build counts it, its unit and ports,
  under `unresolved`, and `hdl-kgraph query unresolved` lists it. A connection by position goes
  by the order of the component's ports, then by name or by the `port map` of the binding
  (#696); by the order of the entity's if the build does not hold the component.
  <a id="vhdl-component-generics"></a>A generic has the value of the binding's `generic map`,
  else that of the instance, else the default of the component, else that of the entity (#697).
  This decides how long a generate loop is, so which iterations a waiver leaves. A value that is
  not known (no declaration of the component in the build, a constant of a package) makes the
  length unknown: a waiver of one iteration then waives no other one.
- <a id="vhdl-object-aliases"></a>**VHDL object aliases (#691).** With `alias x : std_logic is
  q;`, `x` is read as `q`: a crossing, a clock and an SDC path have the name `q`, and no net `x`
  is listed. An alias of a part is that part, in its own numbering: with `alias x :
  std_logic_vector(1 to 4) is v(6 downto 3)`, `x(2)` is `v(5)`. The build warns where it cannot
  tell what an alias stands for:
  - the elements of an alias of a whole object that another file declares with another range;
  - a bit of an alias used as a clock, where the alias has a type such as `byte_t`: it is read as
    all of the object;
  - an alias used where another net has the name of its object.

  An alias of an external name (`<<signal ...>>`) [is that name](#external-names). `work.pk.x`, an alias with its
  package in front, is read if the same file holds the package.
- **A crossing is found whatever the depth of the logic in front of it
  (#213).** A net driven by combinational processes (no clock) takes the
  domains of every register reaching it through them, to a fixpoint: `assign
  masked = src_q & mask; assign irq = |masked;` is reported exactly like
  `assign irq = |(src_q & mask);` (`logic_before_sync`, `via` the `assign`
  driving `irq`), and a combinational loop terminates. `driver_id` is the
  launching register: the strongest path's (confidence is the minimum along
  it), then the shallowest, then the smaller id, so the result never depends
  on edge order. A clocked process passes no domain on: a register
  launches on its own clock, and one clocked by several domains is skipped,
  not treated as logic. A reset net (a RESETS target) takes a domain only
  as it did before #213 — from a register
  driving it directly or through one combinational process (a reset
  synchronizer's DFT output mux), so a reset deasserting in another domain is
  reported exactly as before. Followed deeper, a reset tree would carry its
  launchers' domains (a PLL lock, a JTAG-driven scan mux) to every flop it
  resets and every datapath it gates — about 1 800 more suspects on the
  validation SoC, all on reset networks; reset-domain crossings are
  analysed separately (#225, below). <a id="cdc-reset-data"></a>What a reset net did take it
  hands on into logic (#641): a soft-reset or enable register is read as data, too, so with
  `assign c = rst_q & e;` its crossing in `c` is listed like that of any register. Only into
  another reset net it hands nothing. So the data view leaves out, without a count: a
  register that gets to a reset net only through two or more processes, one that is a reset
  itself and drives another reset net through logic, and in both cases the data logic behind
  that net. The reset-domain view has the reset's own path.
  <a id="cdc-shared-reset-buffer"></a>A net is a reset per instance (#651): when one module
  (a buffer, a synchronizer cell) drives a reset in one instance and data in another, `bf
  u1(.i(r_q), .o(rst_n)); bf u2(.i(x), .o(w));`, it is [analysed per
  instance](#cdc-per-instance), so the limit applies to `rst_n` and the crossing in `w` is
  listed. Where that is not possible (more than 4096 instance paths or 16 levels, or one
  instance that binds the port in two `` `ifdef `` branches), `rst_n` and `w` stay one net, which then counts
  as data: the crossing is listed, and with it can come rows that are not real, one for each
  reader of any net joined there and for the reset tree behind it. `cdc_analysis` does not
  tell of this case. The clock network — every net carrying a clock to a
  clock pin through logic: a gated clock, a clock mux's inputs, a PLL model's
  pass-through output — takes a domain through one process at most too, so
  a synchronized clock-switch enable does not ride the clock path to a PLL
  model that reads its own output clock; such a net, too, passes on
  what it took. A clock gate's **enable** is not on that network (#227): of
  a gate (`clk & en`, an ICG's `clk_i & en_latch`, the #216 `gate_terms`
  facts) only the clock term carries the clock — a clock, a net gated from
  one, or else a net a clock reaches through logic (`mclk & en` behind a
  `?:` mux) — so the enable and its fan-in take domains at any depth, like
  any data read by a flop. So do an AND-OR clock mux's **selects** (a gate
  with several clock terms, `dft_clk_switch`'s `en_a_q`): capping them would
  hide the clock switch's own handshake into its synchronizer. A `?:` clock
  mux's select (`dft_scan_mode` into `dft_clk_mux`) cannot be told from its
  data inputs and stays capped, as does a gate with no recognizable clock
  term; on the validation SoC lifting the cap on those `?:` selects changes
  no crossing. Whatever the cap still cuts is counted, never dropped
  silently: `clock_capped_count` (present only when above 0) is the number
  of distinct (signal, launch domain, reader, capture domain) crossings
  found with the clock-network cap lifted and not with it, and `query cdc`
  prints a note with it (in place of `no CDC suspects found` when nothing
  else is listed). On the validation SoC it is 32 in both modes, all
  `pll_clk_w` read by the RNM PLL model: the false crossings the cap exists
  for.
- <a id="sdc-input-delay"></a>**An input port with `set_input_delay -clock` is launched in that clock
  (#822).** A primary input has no flop in the design to give it a domain, so
  a flop of `clka` reading `din` was no crossing at all, even with
  `set_input_delay 1 -clock CB [get_ports din]`. Since #822 the constraint
  launches the port in `CB`'s domain, as if a `CB` flop drove it: a `clka`
  flop reading it is an unsynchronized crossing (`din`, `CB` to `clka`,
  launched by the constraint), and a two-flop synchronizer on it is found
  as one. The clock is `-clock CB`, `{CB}`, `"CB"` or `[get_clocks CB]`
  (`-quiet` allowed), and must name one clock the SDC creates with a net;
  a glob, several clocks or an unknown name launch nothing, and neither
  does the constraint on an output or inout port. A flop of `CB` itself
  reading the port is no crossing.
- <a id="sdc-case-analysis"></a>**Quasi-static controls tied by SDC case analysis hand no domain on
  (#222).** A DFT scan-mode bit launched by a TCK register and fanned out
  into functional logic makes every net that logic feeds a crossing, though
  the control never toggles in mission mode. An SDC
  `set_case_analysis 0|1 <objects>` (also `zero`/`one`; `rise`/`fall` only
  restrict transitions and tie nothing) ties the nets it names: a tied net
  hands no domain on through combinational logic, so the
  logic it gates is not a crossing because of it. A flop that reads the tied
  net itself is still a crossing and stays listed — the control is still
  launched in one domain and sampled in another, and it changes when the
  chip enters or leaves test mode; declare that one safe with
  `set_false_path -from` on the net if it is reviewed. A net in a module
  is tied in every instance of it, except that a path naming some instances
  ties only those copies (#296):
  `set_case_analysis 0 [get_nets u0/sel]` on a module instantiated twice
  expands it (#279) and hides `u0`'s crossing only, and `static_nets`
  names the copy (`ctop.u0.sel`). <a id="sdc-tie-instances"></a>A tie goes
  through the ports of the instances on the tied net, and only of those
  (#657). With `bf u1(.i(a)); bf u2(.i(b));` and `a` tied, the crossing of `b`
  through `u2` is listed, whatever `u2` has there: another net, a part of one, an
  expression, a constant or nothing. The module is analysed per instance
  for it. An input pin (`[get_pins v/en]`) is tied behind the pin only: the
  net in front of it, and another instance `w` on that net, are not (#657). An
  output pin, and any `get_nets` or `[cdc] static` name, is the whole net. So is an
  input pin of a black box, as the direction of its pins is not known. If a
  module has too many instances to analyse it per instance (4096 paths), a
  tie on some of them does not hold, and a warning says so (`... is one net with
  those of other instances, which are not analysed apart; it ties nothing`;
  `not_apart: true` in the `unmatched_names` entry). <a id="sdc-tie-bits"></a>A name of
  some bits (`{s[3]}`, `{s[3:0]}`, `[get_pins s_reg_3_/Q]`) ties those bits (#693). When
  all bits are tied, by one command or by several, that is a tie on `s`. Else `s` still
  launches, and a tie on `s[3]` hides only what a process or a connection without a
  clock makes of `s[3]` and of no other bit of `s` (`bf u0(.i(s[3]))`, `assign y =
  s[3] & e;`); a generate loop over `s` reads all its bits. A port
  on a part of `s` (`.i(s[3:2])`) takes the tie to its own bit (`i[1]`), if every
  connection of the port that is analysed as one has it there. It does not go on to a bit of
  another vector: with `assign w[0] = s[0]; assign w[1] = s[1];`, a tie on `s[0]` leaves the
  crossing of `w[0]` listed. For `s` as a condition see
  [below](#sdc-tie-selects). A bit that the net does not have, or of a net whose
  dimensions are not known (a struct, a parameter that differs per instance), a name with fewer
  indexes than the net has dimensions, and a bit of a black box's pin tie nothing, and a
  warning says so (`... names no bits that are known to be of the net; it ties nothing`;
  `bits_unknown: true`). Bits of a VHDL net are only read as a whole net. A name without a query is a
  pin or port, as with `get_pins`, in each way Tcl writes a word (#481): `u0/sel`, `{u0/sel}`,
  `"u0/sel"`, `[list u0/sel u1/sel]`, `u0/sel\[0\]`; the value may be in braces or
  quotes, too. The Quartus form `{u0:sel}` reads the
  same, and `{u:1:sel}` (or `{u[1]/sel}`, #388) on an instance array ties only element 1 (#387,
  [false paths](#sdc-async-groups)). The objects are `get_ports`, `get_pins`,
  `get_nets` or a bare name, resolved by name and then narrowed, so one
  pattern does not tie same-named nets all over an index. A synthesized
  register's output pin names the net the flop drives (#403): `[get_pins
  p1/sel_reg/Q]` ties `p1`'s `sel` exactly as `[get_nets p1/sel]` does, in
  every form `set_false_path` reads a register name (a Vivado bit
  `{p1/sel_reg[0]/Q}`, a flattened `p1_sel_reg/Q`, a generate scope
  `g/u/sel_reg/Q`, an element `{u[1]/sel_reg/Q}` or `u_1__sel_reg/Q`, a
  `set_hierarchy_separator` path, a bare `sel_reg/Q`); a clock's own object
  (`create_clock` / `create_generated_clock [get_pins p1/div_reg/Q]`, `Q`
  or `QN`) is read the same way. The `-source` of a generated clock may also
  name the clock pin of a register ([below](#sdc-source-clock-pin), #533).
  Else only the output is read, because only it
  is a net here: a constant on an input pin (`D`, `CK`, a reset) is not
  carried through the flop, and a clock defined on its clock pin reaches
  that flop alone (not the net feeding it), so neither is tied or clocked.
  A constant on `QN` is the complement and is not carried back to `Q`'s
  loads, so `set_case_analysis` does not read `QN` either. A `get_cells
  sel_reg` cell is no object of `set_case_analysis` or of a clock, nor of its
  `-source` (they take pins and ports, #411). Each of these matches no net, and its warning names the output
  pin to use instead (`... matches no net; it ties nothing; 'D' is an
  input pin of the register, ...: name its output pin 'p1/sel_reg/Q' ...`).
  For a cell as the `-source` it names the clock pin first (`p1/div_reg/C`), as
  the output of the divider is the generated clock itself. The note of `query cdc`
  and `query rdc` says the same (#414); in the JSON, the entry's `source` and
  `name` are what the hint is made of.
  The narrowing:
  - a hierarchical path (`u_dft_ctrl/scan_mode_o`, globs allowed) keeps the
    nets declared in a unit the path's instances reach, matched from the
    leaf up, if its first instance is one of the [top
    level](#sdc-path-from-top) (#647);
  - a name without a path is one of the [top level](#sdc-top-level-names)
    (#582; until then a name that one net has tied it wherever it is), and with
    `-hierarchical` ties every net of that name;
  - `get_ports` of a name that one port has ties it, wherever it is;
  - `get_ports` of a name that several have (`scan_mode_i` in an index of
    testbenches) ties only those in a top-level unit: a configured
    `[build].top` when there is one, else a unit nothing instantiates. A
    testbench's top-level port reaches the DUT's through the port binding,
    so the DUT net is tied too.

  Nothing is dropped silently. `static_nets` names the tied nets
  (`static_net_count` counts them) whenever a constraint ties any;
  `static_suppressed_count` (present only when above 0) counts the
  crossings the ties hide — those found with the tied nets handing their
  domains on and not without, per instance path like `cdc_suspect_count`, so
  `cdc_suspect_count + cdc_suppressed_count + static_suppressed_count` is the
  count without the ties (hidden crossings go through the #224 assignment
  refinement like listed ones) — and `static_suppressed` names the nets
  they are on (most first, at most 5). `clock_capped_count` is measured
  with the ties in place. `query cdc` prints a note with them. A design
  without SDC (or whose SDC lacks the DFT ties) can list the nets in the
  config instead (#237), with no file added to the corpus:

  ```toml
  [cdc]
  static = ["u_dft_ctrl/scan_mode_o", "u_dft_ctrl/u_tap/*_o"]
  ```

  Each entry is exactly `set_case_analysis 0 [get_nets <entry>]`: the same
  candidates (every parsed port or signal named like the leaf, a bit select
  dropped, globs allowed) and the same path / bare-name / top rules, merged
  with the SDC ties, so the payload is byte-identical to the equivalent SDC
  line — config ties are reported in `static_nets` like SDC ones, and stop
  the RDC walk below too. `.` is accepted as the hierarchy separator
  (`u_dft_ctrl.scan_mode_o`). The list is stored with the build (the
  `cdc_static` meta key), so the SQL fallback ties the same nets, and a
  change to it is applied by `update` like an SDC edit: nothing is
  re-parsed, the whole-design summaries are recomputed. `merge` unions the
  lists of its sources (#263, see [merge-design.md](merge-design.md)).

  <a id="cdc-quasi-static"></a>**`static` or `quasi_static` (#827).** A `static` net is tied to 0, so
  use it for a mode pin that holds one value in the mode you analyse (scan mode
  off). A configuration register that is written rarely and stable while another
  clock reads it has *some* value, not 0: tied, the logic it selects is read as if
  it were 0, and a real crossing behind it disappears (`mode_a ? da_q : 1'b0`
  hides `da_q`). List such a register as quasi-static instead:

  ```toml
  [cdc]
  quasi_static = ["u_regs/cfg_mode_q"]
  ```

  The patterns name nets by the `static` rules, but nothing is tied: no mux or
  gate is resolved, and every crossing through the logic the register controls
  reads as without the setting. Only an unsynchronized crossing *on the register
  itself* (a flop of the other clock reads it, directly or through port
  connections, by either name) is set apart; a net that an `assign` copies it to
  is a net of its own, so list that one too. It stays listed, ends with
  `quasi_static: true`, is not counted in
  `unsynchronized_count` / `unsynchronized_group_count`, and is counted in
  `quasi_static_count` (appended last, present only when above 0); `query cdc`
  marks it `[quasi-static]` and prints a note with the count. A synchronized read
  of the register reads as before, and one that an SDC constraint declares safe
  stays in `cdc_suppressed`. A pattern that names no net is a build warning
  (`[cdc] quasi_static pattern 'mode_x' matches no net; it marks nothing`) and an
  `unmatched_names` entry with `source: "quasi_static"`. The RDC view does not
  read the list. It is stored with the build (the `cdc_quasi_static` meta key),
  so the SQL fallback, `update` (a change recomputes the summaries without a
  re-parse) and `merge` (the union of its sources' lists) agree.

  <a id="sdc-tie-selects"></a>A mux whose select is tied passes only the operand the tied value picks
  (#236). The parser records, per process, what a select tied to 0 or to 1
  does not pick (the `select_drops` fact): the other operand of a `?:`; in
  an `always` block, the `if`/`else if` arms it skips or does not reach and
  the `case` items it does not match (`default` when none does, on a `case`
  of the select with 1-bit labels); the other operands of an `&` / `&&`
  chain it makes 0 and of an `||` chain it makes 1, and of an
  `and`/`nand`/`or`/`nor` primitive. A select test is the bare net, `!s`,
  `~s` (in a condition), or a comparison with a 1-bit literal. A
  select of several bits is 0 when every bit is tied to 0, and true as soon as one is tied to
  1 (#693): that decides `s`, `!s`, `s == 0`, `s != 0` and the `1'b0` item of a `case`,
  but not `~s`, `s == 1'b1` or an item `1'b1`. A net of a named type counts as one of
  several bits. Under the ties a process no longer reads a net only
  those parts read, so with `set_case_analysis 0` on `scan_mode`,
  `assign y = scan_mode ? scan_d : func_d;` passes `func_d`'s domain only,
  and a flop sampling `scan_mode ? scan_d : q` no longer captures `scan_d`.
  The crossings that hides are counted in `static_suppressed_count` like the
  others, and the counts still add up. A net tied to 0 by one constraint and
  to 1 by another stays tied, but its muxes are not evaluated. Not folded:
  a bitwise `|` (a 1-bit `1` sets only bit 0 of a wider result) and an `&`
  operand `~s` (sized to the other operand before it is inverted), constants
  carried through logic (a net an AND makes 0 is not itself a tie), a
  `casez`/`casex`, and a select that is a bit of a bus.

  <a id="sdc-tie-copies"></a>A plain copy or inversion of a tied net has its value, too (#428): with
  `set_case_analysis 0` on `scan_mode`, `assign func_mode = ~scan_mode;` ties
  `func_mode` to 1 for the muxes it selects. Followed, in chains and through
  the ports of a buffer or inverter cell, are an `assign` or a declaration of a
  bare name behind any number of `~` / `!`, a combinational `always` that
  assigns the net once and under no condition, `buf`, `not` and a user-defined
  primitive that does the same. `static_derived` names the nets
  (`static_derived_count` counts them). Not followed: any
  other logic, a net or source of more than one bit (or of a named type, whose
  width is not known), as one tied bit says nothing of a copy of the vector, a
  net with another driver, one that something without source may drive (a pin of an
  instance whose module is not in the sources, an output port that its module does not
  drive, an `inout` port), a copy in an `if`/`case` generate block or in one
  `` `ifdef `` branch, an inversion in the connection of a port or gate (`.sel(~e)`), and `[cdc] static` nets, which have no value. A
  net with a tie of its own keeps it. An input port that several instances
  connect to different nets does not hand such a value on, unless the module is
  analysed per instance: the crossings behind it stay listed. Tie that port
  itself (`[get_pins u_mux/sel]`) to hide them.
- <a id="cdc-reset-reads"></a>**`[cdc] reset_reads = "rdc"`: a net read only as an asynchronous reset
  is no CDC data crossing (#820).** `always @(posedge clkb or negedge rst_a_n)
  if (!rst_a_n) ...` reads `rst_a_n` in its reset test. So a reset launched by
  a `clka` register is a CDC suspect, `rst_a_n clka -> clkb UNSYNCHRONIZED`,
  once per process it resets, as well as a
  [reset-domain crossing](#reset-domain-crossings). That stays the default.
  With

  ```toml
  [cdc]
  reset_reads = "rdc"   # default "cdc"
  ```

  such a read is left out of the CDC list, and only the RDC view reports the
  reset. The read stays a data read when the process also uses the net in an
  assignment (`q <= rst_a_n`), an index or a task call, and when the reset is
  synchronous (`always @(posedge clkb) if (!rst_a_n)`). A condition on the
  process's own reset (`else if (rst_a_n)`) counts as reset logic, as it
  already does for the process's data (#622). A reset that pass 1 finds by
  name only, as in a VHDL `process (clkb, rst_a_n)`, keeps its CDC entry,
  because the RDC view does not report it. The mode is stored with the build
  (the `cdc_reset_reads` meta key), so `update` recomputes the summaries when
  only it changes, the SQL fallback and `review` read it, and `merge` carries
  it (the sources' mode when they agree, else `"cdc"` with a warning; `merge
  --config` sets it).
- <a id="reset-domain-crossings"></a>**Reset-domain crossings are a separate view (#225), not CDC suspects.**
  `query rdc` (and the `rdc_*` keys of the `clock_domains` payload) walks
  each **asynchronous** reset back through combinational logic of any depth
  — a PLL lock ANDed in, a scan reset mux, synchronized resets ANDed
  together — to the registers driving it; their clock domains are the
  reset's launch domains. A register ends the walk, so a reset a
  synchronizer re-times in domain B is launched in B, and an undriven
  reset input launches nothing. A reset launched in domain A that resets
  flops clocked in B is reported, unless those flops are a recognized
  **reset synchronizer**: two or more stages loading a constant,
  asynchronously asserted by the reset (`q1 <= 1'b1; q2 <= q1;`,
  `rst_n_q <= {rst_n_q[0], 1'b1}`, `sync_q[0] <= 1'b1` / `sync_q[g] <=
  sync_q[g-1]` in a generate loop), only those flops driving the stages
  (a plain rename of a stage, `assign rst_n = s2;`, is no other driver,
  #252) and nothing but the reset in their conditions. Blocking assignments
  count as for `n_flop` (#261): `s1 = 1'b1; s2 = s1;` loads `s2` from the
  constant, one stage, so it is no synchronizer. Each crossing says why:
  `logic_after_sync` (a synchronizer of B drives the reset too, but logic
  after it — an AND of resets, a scan reset mux — mixes in the A register),
  `sync_in_other_domain` (the A register is itself a reset synchronizer: the
  reset is synchronized to A, not to the flops' B) or `no_synchronizer`.
  The view is resolved like the reset tree (#201): a reset mux or
  synchronizer instantiated on several resets is analysed per instance
  path, and a launcher is paired only with flops some top elaborates with
  it. The list is grouped for review, not per flop: one entry per reason
  and set of launching registers that reach exactly the same flops through
  the same resets (`launchers`, `launch_domains`, `reset_domains`,
  `resets`, `flop_count`, and the shortest path's `depth` and `via`, the
  process driving the reset), at most 20, cut round-robin over reasons
  (`rdc_crossings_truncated`, `rdc_crossings_omitted`); `rdc_count` and
  `rdc_flop_count` stay exact. None of it is counted in
  `cdc_suspect_count`, and a design with no crossing has no `rdc_*` key. A
  net an SDC `set_case_analysis` or the `[cdc] static` config ties (#222,
  #237) stops the walk — a scan-mode
  select tied to 0 launches nothing through the DFT reset muxes it drives —
  and the walk does not follow the operand a tied select does not pick
  (#236): the mux's scan reset launches nothing either. That holds for
  synchronous resets (#238) too, and their "already listed by the CDC
  report" check drops the same reads as the CDC bridge, so a reset the tie
  takes out of the report's one-process reach is listed in the RDC view.
  `rdc_static_suppressed_count` counts the (reset, launcher, domain
  pair) crossings that hides. On the validation SoC the list has 11 entries
  (43 flops): the PLL models' lock registers deasserting `core_rst_n` /
  `cpu_core_rst_n` into the PLL output clocks, the board's reset
  synchronizers in `clk_sys_i` / `clk_cpu_i` whose output is used raw in
  `core_clk`, the TAP's scan-mode register behind every DFT reset mux, and
  `bad_cdc`'s `soft_rst_q`. **Synchronous resets** (#238): a reset read as
  a condition in a clocked process is data to the CDC report, which lets it
  take a launch domain through one combinational process at most; a
  launcher two or more processes away is reported here instead, as
  `sync_reset_no_synchronizer`. A launch domain the CDC report already
  gives the reset (a register driving it directly or through one process)
  stays the CDC report's, so each crossing is in exactly one of the two
  views and `cdc_suspect_count` is unchanged. A launcher or flop clocked by
  several domains (#212) is not skipped: a launcher and flops on exactly the
  same clocks are not paired, otherwise the entry is marked `ambiguous` and
  counted in `rdc_ambiguous_count`. SDC exceptions apply as in the CDC
  report: `set_clock_groups -asynchronous` (or `-logically_exclusive` /
  `-physically_exclusive`, in both views since #238) both ways,
  `set_false_path -from/-to` clocks one way, a `set_false_path` on the reset
  net; `rdc_suppressed_count` counts the (reset, launcher, domain pair)
  crossings dropped. An entry whose launchers are analysed per instance
  names their paths (`launcher_instances`, first 3;
  `launcher_instance_count`). On the validation SoC (both modes) this adds
  four `sync_reset_no_synchronizer` entries (15 in all): the launchers of
  the asynchronous entries reaching, two processes away through
  `dft_rst_mux`, the flops that use `core_rst_n`, `cpu_core_rst_n` and
  `pll_subsystem.rst_n_regs` synchronously — among them the board reset
  synchronizer `nexys_video_top.always@96` (`clk_cpu_i`) and the TAP's
  `jtag_tap.always@380` into `apb4_register_bank`. Not modelled: the #193
  `` `ifdef `` alternative mark.
- <a id="reset-data-crossings"></a>**Data paths between reset domains of one clock (#823).** `query rdc`
  (and the `rdc_data_*` keys of the `clock_domains` payload) also lists a register under one set of
  asynchronous resets whose value reaches, directly or through combinational logic of any depth, a
  register of the **same** clock under another: while the source's reset asserts alone, the source
  changes asynchronously to the clock and the reader can go metastable.
  ```verilog
  always @(posedge clk or negedge rst_a_n) if (!rst_a_n) a <= 1'b0; else a <= d;
  always @(posedge clk or negedge rst_b_n) if (!rst_b_n) q <= 1'b0; else q <= a;
  ```
  lists `RESET_DATA(top.rst_a_n -> top.rst_b_n)  clk` / `top.always@2 -> top.always@3 reads a`.
  A source reset that also asserts every reset of the reader is not a crossing: a reader reset that
  the source reset drives through combinational logic (`rst_i_n = rst_a_n & por_n`) or through a
  register it resets asynchronously (a reset synchronizer, whose output asserts with it), at any
  depth. So `rst_a_n -> rst_i_n` is not listed, but `rst_i_n -> rst_a_n` is, since `por_n` asserts
  `rst_i_n` alone. Polarity is not checked. A register with no asynchronous reset is neither side, and
  a path between clocks is a CDC crossing, not one of these. One entry per pair of registers, by
  declaration (`launcher`, `reader`, `signals`, the first 3, `signal_count` past that, `clock`,
  `source_resets`, `reader_resets`, and `via`, the first combinational process on the way) and
  pair of reset sets, so two instances of one module with their resets swapped are two entries; a
  process analysed per instance path (#180) adds `instances` (`launcher path -> reader path`, the
  first 3) and `instance_count`. At most 20 are listed (`rdc_data_crossings_truncated`);
  `rdc_data_count` counts them, and all are present only when some pair is found.
  <a id="reset-data-qualifier"></a>**A qualifier is named (#823).** A reader that loads under a
  condition driven, directly or through combinational logic, by a register of the same clock that
  every source reset the reader's resets do not imply also resets (`if (en_a) q <= a;` with `en_a`
  reset by `rst_a_n`) is held off while the source reset asserts, when that register's reset value
  disables the load. The entry ends with `qualifier`, that register's net (`top.en_a`), and
  `query rdc` adds `[qualified by top.en_a]`. It stays listed and counted: the facts record a
  process's conditions, not which assignment each guards, and the reset value is not compared with
  the condition, so it is for review. An enable reset by only some of the source resets, one of
  another clock, or a crossing net that is itself the condition (the enable's own path, `en_a`
  into `q`) is no qualifier.
  <a id="reset-data-implies"></a>**Declared reset order (#823).** When the reset tree is outside
  the design (two ports, a reset controller modelled elsewhere), only a declaration can say that a
  reset never asserts alone:
  ```toml
  [rdc]
  implies = [["rst_a_n", "rst_b_n"]]
  ```
  declares that asserting `rst_a_n` always asserts `rst_b_n`, so `rst_a_n` implies `rst_b_n` as a
  reset it drives does: `a (rst_a_n) -> q (rst_b_n)` is not listed, `q (rst_b_n) -> p (rst_a_n)`
  still is, and a register under `rst_b_n` can now qualify a path out of `rst_a_n`. Pairs chain
  (`[a, c]` and `[c, b]` imply `[a, b]`). Each pattern resolves like a `[cdc] same_clock` member (the
  leaf by name or glob, a hierarchical instance path from the leaf up, an ambiguous bare name only on
  a top-level unit). `rdc_data_implied_count`, after the other `rdc_data_*` keys and present only
  when above 0, counts the entries the declarations hide, and `query rdc` prints it. A pattern that
  matches no net is a build warning, `[rdc] implies pattern 'X' matches no net (pair: X implies Y);
  it implies nothing`, and an `unmatched_names` entry with `source: "rdc_implies"` and its `pair`.
  The declarations are not checked against the design, and they do not change the clock-to-clock
  reset crossings (`rdc_crossings`). The pairs are stored in the `rdc_implies` meta key, so the SQL
  fallback, `update` (a change recomputes the summaries) and `merge` (the union) read them.
  A reset picked by an `if`/`case` generate or `` `ifdef `` counts every
  alternative as upstream, so a crossing that only one alternative has can be missed; review each
  entry.
- **`` `ifdef `` alternatives are marked, not counted twice (#193).** With no
  defines, both branches of every `` `ifdef `` on an undefined name are kept,
  and the declarations of the non-selected branch carry `conditional` (their
  edges are at 0.6). A crossing whose signal, driver or reader process is such
  a declaration exists in one configuration only: it carries `conditional:
  {"alternative": <kind> | null}` instead of `null`. `alternative` names a
  recognized (safe) synchronizer on the **same crossing** in the selected
  branch — the same driver and domain pair, and the same signal (the
  alternative adds another reader of it) or the same reader process (the
  alternative feeds it through another net). Such a crossing is **not
  counted** in `unsynchronized_count` (`conditional_excluded_count` says how
  many were left out) and is sorted after the counted ones. The typical case is
  a synchronizer with a simulation-only delay model (an extra register and a
  mux in front of the first stage). `alternative: null` — nothing synchronizes
  it in the selected branch — still counts. The evidence is the
  preprocessor's branch stamp, not a macro name; with explicit defines nothing
  is stamped, so nothing is marked or left out. Not covered: an alternative
  that only adds a read edge to an otherwise unconditional process and signal
  (edges carry no branch stamp), and alternative-branch logic that *disqualifies*
  the selected branch's synchronizer (e.g. a mux reading a plain first-stage
  register) — the selected crossing then reads as unsynchronized.
- **Clocks follow ports and whole-net assigns, not logic (#198).** Two nets
  are one clock when a port connection's actual is a bare identifier, or when
  a continuous assign copies one into the other (`assign clk_o = clk_i;`, bare
  identifiers on both sides) and either net is a clock. A gated or muxed clock
  (`clk & en`, `sel ? a : b`) or a data copy is not
  followed as an alias (a gated clock joins its source's *domain* instead, next
  item); a bit select (`clks[0]`) is where bits of a vector clock flops
  ([below](#clock-vector-bits)). A copy inside an `if`/`case` generate branch is not followed either
  — generate conditions are not elaborated, and a stub PLL's passthrough branch
  (`assign core_clk = pll_clk;`) must not merge the PLL output with its
  reference — nor one in an `` `ifdef `` alternative kept with no defines. The
  same holds for the copies of a module that is **only instantiated** in such
  code: every instance of it sits in an `if`/`case` generate branch or an
  `` `ifdef `` alternative, or inside modules that are themselves only
  instantiated that way (a stub PLL passthrough next to the real PLL model).
  The check climbs at most 16 levels and stops at a recursive instantiation;
  either answers "unconditional", so the copy is followed. A module also
  instantiated anywhere unconditionally has its copies followed. Port
  connections inside generate branches are followed as always. So a clock
  that only conditional code connects stays a separate domain and its
  crossings are reported.
- <a id="clock-vector-bits"></a>**The bits of a clock vector are clocks of their own (#661).**
  With `always_ff @(posedge ck[0])` and `always_ff @(posedge ck[1])`, `ck[0]` and `ck[1]`
  are two domains, named like that, and a crossing between them is listed. Each bit that is
  on a clock pin is followed to its source, through ports, part selects and concatenations
  (`.k({cb, ca})`, `.k(ck[2:1])`), instance arrays, struct members, `assign ck[1] = cb;`,
  `assign ck = {cb, ca};` and the generate loops with known bounds. **Bits with the same
  source are one clock**: `assign ck = {2{clk}};`, and a gated clock per bit (`assign gck[i] =
  clk & en[i];`), lists nothing between `gck[0]` and `gck[1]`. Bits of a black box's output
  or of a register (a divider) have no source in common, so they are apart. An instance in a
  loop is then analysed per element where the elements are on different clocks, and a
  process in a loop per clock.
  - <a id="clock-register-bit"></a>**Only the bits that are clocks count as clocks (#688).** With
    `always_ff @(posedge g[1]) z <= g[2];`, `g[2]` is data, and its crossing from the clock
    of `g` to `g[1]` is listed, also through ports. Reading the clock bit itself as data lists
    nothing, as for a clock register of its own. A bit counter is the usual case: `g[2]` read
    on `g[1]` is a crossing, unless SDC says that they are one clock. An index that is not
    known (`g[i]`) may be another bit, so it is listed. If the bit on the clock pin is not
    known, all of `g` counts as one clock (`undecided_clock_bits`). A bit that is a clock only
    behind a port is data in all other places.
  - In VHDL, `ck(0)`, `ck <= cb & ca;`, `ck <= (others => clk);` and `gck(i) <= clk and en(i);`
    are read the same way. A concurrent assignment of whole scalar signals (`clk2 <= clk;`) is
    not: as before, both are domains.
  - An SDC object or a `[cdc] same_clock` member that names one bit (`[get_ports {ck[0]}]`,
    `"u_pll.ck[1]"`) means that bit; one that names the whole net means all of them. So do a
    `[cdc] static` pattern and `set_case_analysis` (#693).
  - Where the bit is not known, the net stays one clock, and a build warning and
    `undecided_clock_bits` in the payload (`count`, `pins`, the first 5) say where: a run-time
    index (`posedge ck[sel]`), a loop with unknown bounds or more than 64 iterations, and a gate all of whose terms may
    be the clock (`gck[i] = clk & en[i]` where no process drives `en` and `clk` clocks
    nothing itself).
- <a id="vector-bits"></a>**A row counts the bits that its reader takes (#632).** With `v[0]`
  written on `ca` and `v[1]` on `cb`, a flop on `cb` that reads `v[1]` is no crossing, and
  one that reads `v[0]` is one from `ca`. From the parts of the net that the reader names,
  the bits are followed back through `assign`, `always_comb`, gates and ports (part selects,
  instance arrays, generate loops around an instance) to the registers that write them. **A
  row is dropped only if no register of its launching clock writes one of these bits**; a
  row that stays names a register that does. The CDC and the RDC view do the same, so a
  vector with a reset synchronizer per bit lists only the bits used on another clock.
  - A bit is known by a constant index or range, also with a parameter, by the variable of a
    generate loop with known bounds around an instance, and by a member of a `struct`
    declared in place or by a `typedef`. All else reads or writes the whole net: a run-time index, a member of a `union`, a sum that may wrap (`v[1'b1 + 1'b1]`), a net
    with several declarations, and a port with other dimensions than the net on it.
  - <a id="process-loops"></a>**A `for` or `foreach` loop in a process counts as its iterations
    (#797).** With `for (int i = 0; i < 4; i++) begin m[i] = a[i]; m[i+4] = b[i]; end`, `m[5]` is of
    `b[1]` only. The loop may count up or down by any constant step, as may a generate loop, and
    its bounds may be parameters. The index counts as not known, so that it takes the whole net, in
    a loop that ends on a signal or on a second condition (`i < 4 && en`), where the body writes the
    variable, behind the loop, for more than 256 values in one statement, and where the bit goes
    through a variable of the process (`t = a[i]; m[i] = t;`).
  - <a id="parameter-values"></a>**A parameter with several values stands for the bits it
    selects in all instances of its module (#753).** `rx #(.K(2)) u0` and `rx #(.K(3)) u1` read
    `w[2]` and `w[3]` through `w[K]`: no crossing if both are written on the clock of the reader.
    One instance with `K = 1` keeps the row, which stands for all instances. The values must
    all be known: an override by a genvar (`#(.K(g))`) or by `defparam` makes the select read the
    whole net, as do more than 64 combinations of values and a sum with a sized value (`w[K + 1]`
    with `K = 2'd3`). Named overrides in `` `ifdef `` branches count with [the values of all
    branches](build-inputs.md#ifdef-parameters) (#760), those by position as not known.
  - <a id="process-variables"></a>**A variable of a process stands for what it is made of (#767).**
    With `t = v[1]; y = t; z = v[2];` in an `always_comb` that declares `t`, `y` is of `v[1]` and `z`
    of `v[2]`. All that the process assigns to `t` anywhere counts, in whatever order. A net that the
    variable hides keeps its own sources outside of that block.
    A clocked process is read in the order of its statements: `t = s; q <= t;` loads `q` with `s`
    (#801). What goes through a variable counts as logic there where the variable is also used in a
    condition, an index, a loop or a call, where it may hold a value of an earlier edge, and where
    it brings a register its own value back. As an index, a variable picks one bit only if it is the variable of a `for` loop
    over constants, or the last assignment in front of it, in the same block or one around it, sets
    it to a constant or an iteration. Any other index is a multiplexer (`logic_in_chain`), and so is
    the counter of a `repeat` or `while` loop.
    In a generate loop, a copy of the genvar in an `int` (`automatic int k = g;`) counts as the
    genvar; a shorter variable may be the same in two iterations and does not.
  - **A bit without a writer in the graph keeps its rows.** Something may write it in a way
    that the graph does not record: a black box. A constant is known (#798): behind
    `assign v = {a, 1'b0};`, `assign v[0] = 1'b0;` or `v <= a & '0';`, a flop that reads `v[0]` has no row. One that
    goes through an operator (`{a, 1'b0} ^ {1'b0, b}`) looks like a value that is not known and
    keeps it. A value in the declaration (`logic [1:0] v = 0;`) or in an `initial` block is no writer.
  - **A copy is followed bit by bit (#664)**: `assign v = {b, a};`, `assign {y, x} = v;`,
    `assign v = x;`, `assign v[1:0] = ~x[2:1];`, the same in a generate loop (`assign v[g] =
    x[g];`), and in an `always_comb` or `always @*` without `if`, `case`, a loop, a call or a
    local variable in the copy. A concatenation on a port (`.d({b, a})`, `.q({y, x})`) is
    such a copy too, but not on an instance array. The places count from the right end, whatever the
    ranges (`[0:3]`, `[7:4]`). It takes nets, parts with constant bounds, constants with a size,
    `~`, concatenations of these and `{3{...}}` with a number, and both sides must have the same, known width. Else each
    bit of the target takes all of the source, as before: an operator, `!`, a cast, a
    replication with a parameter, `{<<{x}}`, a sign or zero extension, an unknown width, a range against the
    direction of its net, a run-time index, or a target that the same statement or block also
    writes in another way.
  - **An `` `ifdef `` inside a statement (#664)** may give a compile other bits than the text that
    is read. Where the statement is not read once per branch (#737), all bits count: in a copy,
    in what a process or a port takes of a vector, and behind a range, a type or a parameter with
    such a branch in it. This is so for an optional element (`` {a, `ifdef X b, `endif c} ``),
    an index in a generate loop without `begin` (`` x[`ifdef X g `else 1-g `endif] ``), more than
    8 choices in one statement, and a branch around the name or the parameters of an instance. A
    synchronizer beside such a read is `multi_bit_n_flop`, as another bit may cross, too.
  - **A macro with another text per branch (#664)**, as `` `define IDX 0 `` in an `` `ifdef `` and
    `` `define IDX 1 `` in its `` `else ``, or in a branch that overrides the first (#771), counts in the same way: behind `` x[`IDX] ``, a
    parameter `` K = `IDX `` or `` #(.I(`IDX)) `` all bits are listed. The kind of a synchronizer
    goes by the text that a compile without defines has. A macro that names another net per branch
    still stands for [the one net](build-inputs.md) of that compile.
  - The verdict on a synchronizer follows the same bits. With `assign w = v;`, a flop that
    reads `w[1]` is no second stage of a synchronizer that ends in `v[0]`: the crossing is
    `no_synchronizer`, not `n_flop`. An enable `w[1]` is no `handshake` through that
    synchronizer either. Behind an assignment that is not followed bit by bit, the enable counts
    as a `handshake` only if every bit that the assignment reads of the synchronized net has a
    synchronizer. If it is a copy or a concatenation all the same (`{ack, u.v}` with a union
    `u`), every net in it has to be such a request (#765), as the enable may be any of them;
    with an operator (`en = ack & valid;`) one of them is enough.
    A bit that is a constant (`w[0]` behind `assign w = {ack, 1'b1};`) is no request (#786).
    What stands in front of a synchronizer is judged for the bits it takes, too (#751): with
    `sy u (cb, w[0], q);`, a flop on another clock or logic that makes `w[1]` is no
    `logic_before_sync`. One process that makes several bits of a net is judged as a whole.
  - The members of a `typedef struct` are told apart behind a port, too, when both sides have
    this one type, and in a copy or a concatenation (#765): behind `assign w = {s, y};` or
    `assign w = {s, y.a, y.b};`, `w[1]` is the member `a`. It needs a known width of every member
    of the type. So are those of a `struct` without a `typedef` in a copy or a concatenation
    (#664), but not behind a port. A `union` is not followed.
  - A process in a generate loop reads and writes the bits of each of its iterations (#664):
    `for (genvar g = 0; g < 2; g++) always_ff @(posedge ca) v[g] <= d[g];` writes `v[0]` and
    `v[1]`, no other bit. A bound may be a parameter, an `if (g > 1)` around the process counts.
    A net declared in the loop is one net for all iterations.
  - <a id="vhdl-bits"></a>**VHDL bits and record fields (#664)** are told apart like those of
    SystemVerilog: `v(0)`, `v(3 downto 2)`, `m(1, 0)`, `r.a` and `r.w(1)` in a process, a
    concurrent assignment or a port map, also in a `for ... generate` and with a generic as index.
    A copy (`w <= b & a;`, `w <= (b, a);`, `w <= v;`) is followed bit by bit, from the left end of
    both sides, on a port as well (`d => b & a`).
    An index may be a `constant` of the architecture, the entity or a package (`v(K)`,
    `v(pk.K + 1)`), a based literal (`16#1#`), an attribute of a net (`v'high`, `v'length - 1`),
    the parameter of a `for ... loop` (the bits of all its iterations), or a variable. A variable
    has a value where each way to the place has set it to a constant expression in the same run
    of the process; `if` and `case` give it one per branch. An aggregate may have names, also with
    `others` if the range of its target is in numbers (`w <= (1 => b, others => a);`), or be the
    target (`(b, a) <= v;`). A record is copied field by field (`t <= s;`,
    `t <= (a => x, b => y);`), through a port of the type as well.
    The whole net counts behind a run-time index, a variable that a loop or a procedure changes
    or that keeps its value from the run before, a constant with no value in the build (its
    package gives it in the body, or a function makes it), a constant of a block, and where fields of a record stand side by side (`w <= r.a & r.b;`) or a field that is
    a vector is copied to another net (`w <= r.d;`).
  - Not told apart (#664): a `union` in a copy, and two `` `ifdef `` branches that connect two
    bits of one net to a port. Their false rows stay.
- <a id="port-expressions"></a>**An expression on a port is followed like an `assign` in front of the
  instance (#520).** `sync u (.d(~a_q), ...);` lists what `assign t = ~a_q;`
  and `.d(t)` list, with the same verdict: logic (`&`, `?:`, a cast, a
  function call, a run-time select `v[i]`) in front of a synchronizer is
  `logic_before_sync`, with the instance as `via`; `(a_q)`, `{a_q}`,
  `{v[1]}` and `v[p::K]` with a package constant are plain copies, and `~a_q` is
  [an inverter](#cdc-inverters). This holds for named and
  positional connections, for the members of a struct (`.d(s.a)`), and for
  an output, which drives every net it names (`.q({x, y})`). An expression on
  a reset port (`.rn(!r_q)`) counts in the CDC and in the RDC view. With several
  names in it the confidence is at most 0.6. <a id="vhdl-actuals"></a>A VHDL port map is read
  the same way (#803): `d => not a_q` and `d => to_x01(a_q)` are an inverter and a copy, `d => a_q
  and e`, `d => f(a_q)` with a function of the design and `d => v(i)` with a signal `i` are logic,
  and `d => r.a` is one field of a wide register.
  <a id="vhdl-port-pieces"></a>A VHDL port that is connected by its elements or fields (`d(0) => a,
  d(1) => b`, `d.x => a`) is one connection of the port to all of them (#789), `b & a` in the order
  of its bits; if the order is not known, as for fields or a port of a named type, each bit
  counts as read of all. A conversion of the port (`std_logic_vector(q) => v`, `to_x(q) => v`)
  connects it like the port alone.
  <a id="vhdl-port-selects"></a>Only a static part of a declared VHDL net is known
  to be a copy (#574): behind `d => v(1)` two flops are `n_flop`, and different
  bits through a synchronizer each, a slice `v(2 downto 1)`, `v(i)` in a `for ...
  generate` or `v(G)` with a generic `G` are `multi_bit_n_flop`. An index may be a `constant` of the
  architecture, the entity or a package, and an end of the range of a net (`v(v'high)`), also in
  a calculation (`v(K - 1)`, #803). A constant whose value is no number in the build counts as
  different bits. An index that nothing declares stays `unknown`. Not
  followed: an expression on a clock port (`.clk(clk & en)`), so it neither joins
  nor creates a domain.
- **A bit or part of a net bound to a port is linked to the net (#224).** A
  port connection whose actual is one identifier with only constant or
  genvar selects — `.q_o(x[s])` with `s` the variable of an enclosing
  generate `for` loop, `.q_o(x[3])`, `.d_i(x[3:0])`, `.d_i(x[i*W +: W])` with
  `W` a parameter — is a *directed link*: data flows from the formal to `x`
  for an output (from `x` to the formal for an input, both for an inout), as
  through a plain `assign`. So a generate loop of synchronizers writing
  `x[s]` drives `x`, `x` is in the destination domain, and logic of `x` read
  in yet another domain is a crossing launched by the synchronizers' output
  flop. The net is the unit of a row: `x` takes the domains of every bit's driver, so
  a bus is synchronized only if all its drivers are, and a crossing on one
  bit is reported on the whole bus, unless [the bits that the reader
  takes](#vector-bits) are known to have no driver of that domain. A link is never an alias: `.a(bus[0])`
  and `.b(bus[1])` on one instance do not make `a` and `b` one net, so a
  harness gathering every output of a design into one bus does not merge
  them inside it. No such link: a select by a run-time index (`x[sel_q]`) or
  by a name the design does not declare (which bit is driven is not known
  statically) and a VHDL `x(1)` or `x(i)` actual, which are followed as
  [expressions](#port-expressions) (also onto a reset port), and any link touching a clock
  net — `.clk(clks[0])` and `.clk(clks[1])` stay two domains. A link onto a reset
  port (`.rst_n(r[0])`) counts in the CDC and in the RDC view (#622), and a link is
  not the one process through which a reset net takes a domain; the reset
  tree and `subsystems` do not follow it. A combinational process hands the
  domains it reads to every net it drives, so before a crossing is
  classified its net is traced back through the assignments themselves
  (each assignment's data and index names, the process's conditions, and
  any read no assignment names): a crossing no assignment chain links to a
  register of its launch domain is not a crossing and is dropped — an AXI
  crossbar's `awvalid`, assigned from the crossbar's own state in the
  process that also routes the FIFOs' write data, is no crossing from the
  CPU clock — and the launcher is the nearest register of that domain on
  such a chain. A cone through a process without assignment facts (VHDL, an
  old IR) is kept as reported. The link's confidence is the
  connection's (0.6 when the select names a genvar, as for any
  multi-identifier actual). Through a link the synchronizer's width is judged
  on the net it reads, not on the source bus, so a bit of a bus synchronized
  by a one-bit synchronizer is `n_flop`. Logic combining the read data of
  several recognized async FIFOs (an AXI bridge's address and data FIFOs
  feeding one crossbar) is `async_fifo` too, once each FIFO has a crossing
  recognized on its own.
- **`s++`, `s--` and streaming targets are writes (#660).** `s++;` drives and
  reads `s` as `s = s + 1;` does: a blocking assignment of logic, so it is no
  synchronizer stage. The same holds for a member (`s.a++`), an element
  (`v[k]++`, which reads `k`) and a step inside an expression (`q <= s++;`,
  `if (s++ > 3)`). A streaming concatenation on the left side (`{<<8{a, b}} <=
  x;`, also in an `assign` or as an output argument of a task) drives each of
  its operands, as logic, since the bits change places. The variable that a
  `for` loop starts and steps (`for (i = 0; i < 4; i++)`) gets no edge from its
  step, also when the module declares it.
- **Gate primitives, task outputs and subroutine bodies drive and read (#239).**
  A gate or switch primitive (`and`, `or`, `nand`, `nor`, `xor`, `xnor`,
  `not`, `buf`, `bufif0/1`, `notif0/1`, `nmos`/`pmos`/`rnmos`/`rpmos`,
  `cmos`/`rcmos`, `tran`/`rtran`/`tranif*`/`rtranif*`) is a combinational
  process of its own, named `<type>@<line>`, inside a generate loop or not:
  it drives its output terminals (every terminal but the last for `not` /
  `buf`, the first otherwise) and reads the others (inputs, enables, MOS
  controls); a pass switch drives and reads both sides. Its assignment facts
  are those of the equivalent `assign` (so #224's refinement keeps its
  crossings), a bare-name AND/OR/NOT gate is a #216 gate, and a `buf` of a
  bare name is a #198 whole-net copy. A bit-select terminal (`x[g]` with `g`
  a genvar) drives or reads the whole net, as an `assign x[g] = ...` does.
  A call to a task or function the module declares drives its `output` /
  `inout` / `ref` actuals and reads its `input` / `inout` ones, by position
  or by name; each output depends on every input. An argument of a skipped
  `` `ifdef `` branch takes no place in a compile without defines (#510), and a
  subroutine that several branches declare is each of them (#575, see
  [build inputs](build-inputs.md#ifdef-subroutines)). What the callee's body
  reads (or writes) of the module's own ports, nets and variables — through
  its own calls too — is read (or written) by the calling process; a read
  inside a condition (`if (f())`) is a condition read. So `find-signal-drivers`,
  `--readers`, the CDC and RDC views and the reset tree see them. Not
  followed: a subroutine declared in another file outside a package, an
  `obj.f()` call (the arguments of both stay reads), what a package's
  subroutine moves through the package's own variables, and pull gates
  (`pullup`/`pulldown` drive a constant).
- **Tasks and functions of a package in another file (#576).** Their calls,
  as `pkg::t()` or by an imported name, drive and read their arguments as
  those of a subroutine in the same file do, in clocked and in combinational
  processes and also in an expression. Pass 1 keeps the arguments of every
  package task and function (`attrs["arguments"]` of the `TASK` or `FUNCTION`
  node), and the build parses a file again if a call in it has an `output`,
  `inout` or `ref` argument there. A name that several packages imported with
  `*` declare may be each of them, so what each does is at 0.6. The call of a
  name that no file of the build declares drives nothing: add the package's
  file to the build.
- **A clock or reset that depends on an `` `ifdef `` (#639).** Without defines, an
  instance whose branches connect different clocks, resets or signals (#640), or a clock
  or reset net that branches drive differently (#689), is analysed once per choice. A crossing that the compile without defines does not have carries
  `only_with`, the defines it needs (`"X"`, `"X, !Y"`), last in its entry, in
  `cdc_suspects` and in `rdc_crossings`; its confidence is 0.6 at most, and it counts
  in every count. `ifdef_compiles` lists the choices that were analysed, and
  `ifdef_compiles_left_out` (`count`, `with`, `instances`, `instance_count`) those past
  the limit; both are present only when there are some. `instances` names a net that
  branches drive by its own name. See
  [build inputs](build-inputs.md#ifdef-clocks).
- **User-defined primitives are gates, flops and latches (#629).** The table of a
  `primitive` is read for what it does at each change of an input, not for how it is
  written, so the rows that a cell library adds against pessimism, for a notifier
  or for a supply do not matter. An instance is then followed as this code would be:

  | Table | Followed as |
  | --- | --- |
  | no state, one input, copies or inverts it | `buf` or `not` |
  | no state, otherwise | a gate of all its inputs |
  | takes its data at one edge of one input | `always @(posedge ck)`, with the asynchronous sets and resets |
  | follows its data at one level of one input | `always_latch` |
  | any other state (no clock, two clocks, both edges, more than 10 inputs) | a gate of all its inputs, with a warning |

  The primitive may be declared in another file. An inverted clock pin (`~ck`) is
  the other edge. A flop whose clock pin is open or a constant is followed as a
  gate of all its inputs. A name that no file declares is a black box, as for a
  module. If two files declare a primitive differently, an instance that may be of
  either is a gate of all its inputs, with a warning; if a module and a primitive
  have one name, an instance that may be of either is followed as both, at
  confidence 0.6. Such an instance is never a stage of a synchronizer. A primitive
  is no module: it is not in `hierarchy` tops, `query modules` or the unused modules
  of `lint`. Not done: a constant on an input is not looked up in the table, so a
  buffer with a supply pin, or a scan mux with its select tied off, counts as logic
  in front of a synchronizer (`logic_before_sync`); the state of a table whose clock
  cannot be told is not followed; the ports of a primitive are not in
  `tools port-map`, and `lint` does not report its open terminals.
- **A synchronizer written inside a task (#272).** In an edge-sensitive
  process, a call to a task declared in the same file (in the module, a
  package or `$unit`) is read as if the task's body were written at the
  call, each formal renamed to the net bound to it, under #261's
  statement-order rules: `task sync2(); m1 <= a; m2 <= m1; endtask` and
  `task sync2(); m2 = m1; m1 = a; endtask` called from `always @(posedge
  clk_b)` are `n_flop/2`, `m1 = a; m2 = m1;` in a task is one flop, and
  `task cp(); m1 = a; endtask` then `m2 <= m1;` is one flop. A condition
  inside the task is a condition of the caller. The call is inlined only
  when that renaming is exactly the task's copy-in/copy-out: every argument
  is a bare net (no select, operator or default; the arguments of a skipped
  `` `ifdef `` branch may be left out, #510), an `input` formal is never
  assigned, an `output` one is assigned with `=` only and never read, an
  `inout` / `ref` one with `=` only, a net bound to a formal the body writes
  is named no other way, the task's own locals carry no value, and a
  package or `$unit` task touches only its formals. Not inlined — the call
  keeps the conservative `logic` facts above, so a synchronizer behind it
  stays `logic_in_chain`: a body with a timing control (`#`, `@`), `wait`,
  `return` / `disable`, an event trigger or a call of its own (so no
  recursion), an `obj.t()` call, a task that touches a net whose name means
  another net at the call (#476), and any call from a combinational process.
  A function call is logic, as before (`m1 = id(a); m2 <= m1;` stays
  `logic_in_chain`).
- **Nets of one name in generate blocks (#476).** `a_q` in `begin : gg` is the
  `a_q` that `gg` declares, else that of the block around it, else that of the
  module, in SV and VHDL (generate statements and `block`s), as the languages
  have it. So each net has the readers and drivers of its own, and two flops
  `s1`, `s2` in one block are a synchronizer whatever another block calls
  `s1`. Two nets count, both at 0.6, where the inner one is in an `` `ifdef ``
  branch and the reader's own branches do not say whether it is there, or is
  declared after the reference. A reader in the same branch means the inner
  one, a reader in its `` `else `` the outer one. For a connection of an
  instance that is a [choice of nets](build-inputs.md#ifdef-clocks): each
  compile is analysed with its own. A process has one clock for all compiles,
  so one whose clock name means two nets is in `ambiguous_processes`, and the
  analysis is `partial`: build with the define, and once without it. An
  instance port that uses a clock name before the block declares it joins both
  clocks, and the crossings between the two are **not** listed there: declare
  it first. When one process says a name for two nets (its own, and one a
  function it calls reads), neither gets a synchronizer from it. All nets of
  the name count in a module with a syntax error, and for a name that no block
  around it declares. For `gg.a_q`, see [hierarchical names](#hierarchical-names).
- **Variables of a package and of `$unit` (#573).** `logic v;` in a package, or
  outside of any module, is one net for the whole design. A crossing through it is
  listed whether the units say `pk::v`, `v` after an `import` (`pk::*` or `pk::v`, in
  the unit, its header or the file), `v` or `$unit::v`, and as an operand, a target, a
  clock, a reset or the actual of a port. So is one through a signal of a VHDL package
  (`use work.pk.all;`, `work.pk.v`, or `pk.v` behind `use work.pk;` in the same file, #804). A unit's own `v` hides the others, an import of
  the name comes before one of the whole package, and a package hands on what it
  imports only with an `export`. Two packages that a unit imports whole and that both have a
  `v` are both meant, at 0.6. Parameters, `const`s, enum members and functions of a
  package are no nets. `$unit` ends with the file (and what it includes). A width counts as
  declared: two flops do not synchronize a `logic [7:0]`. A package that is not in the build
  gives a warning (`package 'pk' (of `pk::v`) is not in the build`), and a crossing
  through `pk::v` is not listed; a bare `v` imported from it is an undeclared net,
  whose width is not known, so two flops on it read `multi_bit_n_flop` (an implicit
  net of a connection or an `assign` has one bit). The body of a function or task may use
  the variable, too (#704): one of the module sees what the module sees, one of a package
  the package's own variables and what the package imports, each also what its own body
  imports, and the process, `assign`,
  declaration, gate or port expression that calls it reads or writes them, also through
  other subroutines and other files. What a package's function reads is logic, as
  that of any function is. Not followed: a variable
  of `$unit` that a package's subroutine uses, for a call in another file; a
  variable that such a subroutine gives to an output argument of one in another file; a static
  member of a class (`cls::v`), and an SDC object (`get_nets v` names a net of the
  hierarchy). `lint` says nothing of such a variable, as classes use them, too. If two
  testbenches that are never run together use one variable, a crossing between them is
  listed.
- <a id="bind"></a>**`bind` (#578).** The instance of a `bind` directive is one of the module it is bound
  to, as if it were written at the end of its body: its connections name the nets of that module, and
  what crosses there is listed. The directive may stand in any file or module, and its target may be a
  module, an interface, a VHDL entity or an instance (`bind top.i1 mon u (…);`,
  `bind core : top.i1 mon u (…);`). A bound assertion module adds no crossing.
  - A module has one body in the graph. A directive for some of its instances counts for all of them,
    which can give a row too many; the build warns (`` u is taken to be in every instance of core ``).
  - A target that the build does not have gives a warning (`` bind x: the build has no such module or
    instance; what u connects to is not followed ``).
- <a id="wildcard-connections"></a>**`.*` connects what the instance does not connect by
  name (#720).** In `dst u (.c(ca), .d(), .*);`, in either order, `c` is on `ca` and `d` is
  open, also where the parent has a net `c` or `d`. If the connection by name is in an
  `` `ifdef `` branch, the `.*` connects the port in the compiles that do not read it (see
  [build inputs](build-inputs.md#ifdef-clocks)). Of a module that is not in the sources only the
  ports connected by name are known.
- <a id="hierarchical-names"></a>**Hierarchical names (#571).** A name that
  leads to a net of another unit is read as a port that the unit does not declare:
  downwards (`u.q`, `u.v.q`, `g[0].u.q`), upwards (`top.a_q`, or `p.q` of an instance `p`
  beside the unit or further up), from the top (`$root.top.u.q`, `glbl.g`), into a generate
  block (`g.q`) and into an interface that the unit holds (`b.q`, `b.m.q`). It may be an
  operand, a target, a clock, a reset, the actual of a port, or stand in a function or task of
  the unit or of `$unit`, and lead into a VHDL entity. Each instance has a net of its own, and an upward
  name means the net of the parent that the instance has. The indices of a path are not told
  apart: `g[1].q` is `q` of every `g`.
  - If something else has the first name, too, the innermost declaration that the reference sees
    decides: `p.q` is a member of a struct `p` of its own block, before it is a net of the instance
    `p` of the module. A `p` in another block, function or struct says nothing. `top.p.q` in `top` skips
    what the blocks around it declare.
  - **A testbench leaves the rows of the design alone.** What only looks is no part of the
    design: an `always`, an `assign` or a monitor on `u_dut.u_sync.m`, in a unit that nothing
    instantiates and that is not in `[build] top`, does not break the synchronizer. The row
    names the unit in `read_by_name` (at most 5, with `read_by_name_count` past that), and
    `query cdc` says `[first stage also read by tb by name]`. Within the design such a read
    counts as any other. A flop of the testbench that reads a net of another clock by name has
    a row of its own.
  - A `force` writes its target and reads its value, as an assignment does, and a `release` does
    neither, so a testbench that forces a register of another clock is not its reader. A forced
    net is no stage of a synchronizer. The same holds for `<= force` and `<= release` in VHDL. A
    VHDL file that uses `force` or `release` as a name anywhere uses it as one everywhere;
    `a <= release;` on its own is taken for the statement.
  - A net that somebody waits for by name (`@(posedge u_dut.q)`) or puts on a clock pin of a
    testbench is a clock there; that does not make it a clock of the design.
  - A name that leads to no net gives one warning per unit (`` `p.zz` in `top`: no such net in
    the design; a crossing through it is not listed ``): a typing error, a black box, a file
    that is not in the build. Parameters and functions are no nets, and give none.
  - <a id="external-names"></a>**An external name of VHDL** follows the same rules:
    `<<signal .tb.u_dut.q : std_logic>>` from the top level, `<<signal u.q : std_logic>>` in the
    architecture, generate statement or block that holds it, and one of these further out for each `^.`
    in front. `@work.pk.v` is the signal of the package. As in the language, nothing is searched for:
    a name with one `^.` too few leads to no net, and gives the warning. An alias of such a name counts
    as the name, from where the alias is declared, also in the package or entity of another file. The
    graph calls the net `\<<u.q>>\`; a crossing is listed under the name of the signal it leads to.
    An `<<variable ...>>` gives the warning, as the graph has no variables.
  - <a id="interface-ports"></a>**A net of an interface port (#572)**, `b.q` of `bif b`, `bif.m b`
    or `interface b`, is a port, too, connected to `bus.q` where an instance has `.b(bus)` or
    `.b(bus.m)`. It is part of the design and counts as any port does, also as a clock or a reset, or
    where a unit hands `b` on to one below. `.x(q)` of a modport makes `b.x` the net `q`, and
    `.y(w[2])` a part of `w`, whose synchronizer reads `multi_bit_n_flop`. Two instances of an interface have nets of
    their own, and so have [the elements](#path-index) of an array of them. If the build does not hold the
    interface, nothing is known of its nets, and the build warns (`` `nob` (of `b.d` in `rx`) is not
    in the build: a crossing through it is not listed ``).
  - <a id="interface-calls"></a>**A task or function of an interface or a module (#721)**, called as
    `b.put(x)` or `b.get()` through a port, or as `i.put(x)` or `u.f()` through an instance, moves the nets
    that its body names: the caller reads or drives `b.d`. This holds in any file, also where the
    subroutine calls others, and with or without `import` in the modport. What a function reads is
    logic, as anywhere; a task that only copies is walked as if its body stood in the process.
    `b.cb.q` of a clocking block is the net `q`, and `x` of `input x = q;` too. The event of the block is no
    clock of the process that only uses it, so a crossing counts between the writer and that
    process. A process that waits for the block itself (`always @(b.cb)`, `@(i.cb)`, `@(cb)`) is on the
    clock of the block's event. Not followed, with a warning: a call or such a wait through
    several instances (`x.u.f()`), upwards (`top.f()` in a unit below) or through a port of type `interface`.
  - <a id="path-index"></a>**An index in a name (#727)** says which element is meant, for a read and a
    write: `bus[1].d` of an array of interfaces, `g[1].u.q` of an instance in a generate loop or
    `u[1].q` of an array of instances is that of element 1 only, and `.b(bus[j])` in a loop over `j` is
    another interface in each iteration. The index is a number or a constant expression of parameters
    (generics in VHDL) that have one value in all instances of the unit. An element that does not exist gives the
    warning for a net that is not in the design. Any other index means every element, so that
    no crossing is lost, but one too many can be listed: a variable, a function (`$clog2(N)`), a
    parameter of a package or a constant of an architecture, a genvar of the reader's own loop (`g[k].q`), a
    parameter that a block, a loop or a subroutine hides, and any index of more than 64 elements. A
    net or variable that a loop declares is one for each iteration if it is only used by names with a
    constant index; if the loop itself uses it, it is one net for all of them.
  - Not followed: a name through a class or a `virtual interface`. An SDC object names the net of the instance
    (`u/q`), not the name in the code. One bit of a wide register that is read by name
    (`u.w[3]`) counts as the whole register, so its synchronizer reads `multi_bit_n_flop`.
- **Limits.** Three forms that are rare in design code are not followed, so a crossing through one is not
  listed: a process whose clock event stands in its body (`always begin @(posedge clk); q <= a; end`,
  `initial forever @(posedge clk) ...`), a net `alias` (`alias a = b;`) and a `let`.
- **A synchronizer in a package task of another file (#284).** The same
  inlining covers a package task called as `pkg::t()` or by the name an
  `import pkg::*` / `import pkg::t` (in the module or at file scope)
  brings in, whether the package is declared in the caller's file or in
  another one. Pass 1 parses each file alone, so for the second case it
  keeps the text of every package task whose body could be inlined
  anywhere (no timing control or call, only its formals touched, at most
  4 KiB) on the `TASK` node (`attrs["inline_source"]`), and a
  process that looks up another file's package task or function records the
  `pkg.name` names it looked up (`attrs["task_calls"]`). Once every file
  is parsed, the build parses such a caller again with those tasks, so
  `sync_pkg::sync2(a_q, s1, s2);` with `sync2` in `sync_pkg.sv` is
  `n_flop/2` like the same task written in the module. A call that
  does not inline still drives its arguments (#576), as logic. Code of a skipped
  `` `ifdef `` branch does not keep a task from being inlined, in the same file
  neither (#576): with a `return` or a `$display` under `` `ifdef DBG ``, `sync2`
  is `n_flop/2` without `DBG`. If that code writes an argument, the write counts
  as logic. `update` re-parses the callers of a package task whose text or
  arguments changed (`update` lists them as `calls package task <pkg.task>`), so
  it gives what `build` gives.
- **A clock gated from one source clock is in that clock's domain (#216).**
  Logic between a gated clock and its own source runs on the same clock edge,
  so it is not a crossing. The evidence is structural, never a name: a clock
  net driven by gates — continuous assigns (or `wire` initialisers) of bare
  identifiers combined with `&`, `|`, `&&`, `||`, `~`, `!` only (`clk & en`,
  `clk | ~en`, `~(~clk | en)`, `~clk`), including the `assign gclk = clk &
  en_latch;` inside an ICG module, reached through its port bindings and
  judged per instance path when the module is instantiated on several clocks
  — where every gate driving it has **exactly one clock term**, all of them
  name the **same** source, and every other term (the enables) is driven by
  a process of the design. A clock term is a `CLOCKED_BY` target or a net a
  gate derives from one. The gated net must itself clock something or feed
  another gated clock (gated from gated is transitive); a gate of a clock read
  only as data is not joined, so its reads stay data reads. Gates inside
  `if`/`case` generate branches and `` `ifdef `` alternatives count, because
  every alternative must agree on the source: an ICG module whose arms are a
  behavioural latch + AND, a `BUFGCE` model and an ICG cell model is one
  gated clock; arms that gate from different clocks cancel it.
  - **Not gated, so their own domains:** a mux of two clocks (`sel ? a : b`
    is not a gate unless its select is tied, below; an AND-OR mux has two clock terms), a divider (a
    register), a PLL/MMCM output, a gate with an undriven term (a top-level
    `scan_clk` that clocks nothing is not known as a clock, so it is not
    trusted as an enable either — the crossing stays reported), and a library
    ICG cell **without a body** (a port-only stub or an unresolved cell: no
    structure to read, and a cell name is not evidence; give the analysis a
    behavioural model, as `tools/dft/*_cell_models.v` do on the validation
    SoC, or declare the cell, [below](#cdc-clock-cells)). A procedural gate (`always_comb gclk = clk & en;`) and VHDL are not
    recognised yet (a VHDL one of [bits of a vector](#clock-vector-bits) is).
  - <a id="tied-clock-mux"></a>**A clock mux whose select is tied passes the clock it picks (#819).**
    With `set_case_analysis 0 [get_ports scan_mode]`, `assign gclk = scan_mode ?
    scan_clk : clk_n;` is `clk_n`, so `gclk` is gated from `clk_n` (and `clk_n = ~clk`
    from `clk`): one `clk` domain, and no `clk -> gclk` crossing. The mux is a `?:`
    of two bare names in a continuous assign or a `wire` initialiser, on a select
    test as [tied selects](#sdc-tie-selects) read it (`s`, `!s`, `s == 1'b0`, ...);
    the tie is a `set_case_analysis` of `0` or `1` on the select or on the net it
    is bound to. The picked net must be a clock by the rules above: a mux that
    picks a top-level `scan_clk` clocking nothing else stays its own domain, and
    its crossings are listed. In a module analysed per instance (#180) each
    instance is judged on its own select, so a mux whose select is tied in `u_a`
    only joins `u_a`'s copy; in a module that is not, every instance's select must
    be tied to one value. Not read: a nested `?:`, an operand that is an
    expression or a literal, a procedural mux, VHDL, a select tied to both values,
    a `[cdc] static` net (no value), a value carried through logic
    ([tie copies](#sdc-tie-copies)), and the RDC view, which still reads the mux
    output as a clock of its own. The mux is listed in its source domain's `gated`
    like a gate (`via` is its assign). An IR built before #819 has no mux facts,
    so the mux output stays its own domain until a rebuild.
  - <a id="cdc-clock-cells"></a>**A declared library clock cell passes its clock (#819).** A cell name is
    not evidence, but the config can say which cells pass a clock from one pin to
    another, so a library-cell netlist needs no behavioural models:

    ```toml
    [cdc]
    clock_cells = [{ cell = "ICG_*", clock_in = "CK", clock_out = "Q" }]
    ```

    `cell` is a glob on the instantiated module name (or its last dotted part,
    `lib.ICG_X1`); `clock_in` and `clock_out` are pin names. An instance of a
    matching cell **with no body** (unresolved, or a port-only stub) whose two pins
    are each connected **by name** to one net is a gate of one clock term: its
    `clock_out` net is gated from its `clock_in` net, by the rules above (the
    input must be a clock, the output must clock something), so it joins the input
    clock's domain and is listed in its `gated` with `via` the instance's
    qualified name. The enable pins are not read: the declaration says the cell
    passes the clock. A cell with a body is read by its structure and ignores the
    entry; pins bound by position, an expression on a pin and the RDC view are not
    read. An entry that passes no clock is a build warning and an
    `unmatched_names` entry with `source: "clock_cells"` (`name` the pattern, plus
    `clock_in`, `clock_out` and `instances`, the number of matching instances):
    `[cdc] clock_cells cell 'X' matches no instance; it passes no clock`, or
    `... matches N instance(s), none with CK and Q each connected by name to one
    net; it passes no clock`. The list is stored with the build (the
    `cdc_clock_cells` meta key), so the SQL fallback, `update` (a change
    recomputes the summaries without a re-parse) and `merge` (the union of its
    sources' lists) agree.
  - **Reported in the domain, not as crossings.** The gated net is listed in
    its source domain's `gated` as `{clock, from, via}` — `from` is the net it
    is gated from (the domain's clock, or another gated clock), `via` the
    qualified name of the gating process nearest the net (the ICG module's own
    gate before a cell model inside one of its arms); rows that read the same
    are listed once with `count`. Its processes count in the domain's
    `process_count` / `signal_count`, and its name is not an alias. A
    crossing between a gated clock and its source is not a suspect, so it is
    neither listed nor in `cdc_suspect_count` / `unsynchronized_count`: those
    counts stay exact counts of crossings between distinct domains, and every
    gated clock is named in `domains`. `query clock-domains` prints a
    `gated:` line per member. An IR built before #216 has no gate facts, so the
    gated clock stays its own domain (crossings reported) until a rebuild.
- <a id="same-clock"></a>**Clocks declared one domain (#248).** A clock mux, a PLL output or a
  generate branch that passes a clock through is its own domain (see above),
  even in a build where it is the very same net: on the validation SoC, in
  the default `PLL_IMPL = "STUB"` build, `core_clk` is `clk_i` through the
  PLL stub's `assign out_clk_o = ref_clk_i`, the scan clock mux and two
  generate branches. Telling such a pass-through apart from a real PLL needs
  parameter evaluation the tool does not do, so the config says it, for the
  build being checked:

  ```toml
  [cdc]
  same_clock = [["clk_i", "clk_sys", "u_pll_sub/core_clk"]]
  ```

  Each group is a list of clock-net patterns with the `[cdc] static` rules
  (a hierarchical path from the leaf up, `.` or `/`, globs; a bare name
  matching several nets only on a top-level unit), and its domains are one
  clock — the alias roots of the nets it names, per instance path (#180):
  a pattern with a path names only the copies of a per-instance net whose
  instance path ends like it (`u_pll_sub/core_clk` is not `u_cpu_pll_sub`'s
  copy of the same port), a bare name or a glob every copy. Groups that
  share a clock are one domain. A crossing between two domains of one
  group is then treated like one between a gated clock and its source: it
  is neither listed nor counted in `cdc_suspect_count` /
  `unsynchronized_count`, but counted in `same_clock_suppressed_count`, per
  instance path like `cdc_suspect_count`, so the two add up to the count
  without the declaration. It is taken out last, after the synchronizer
  classification, so every other entry reads exactly as before; an SDC
  `set_clock_groups` / `set_false_path` still wins (the crossing stays in
  `cdc_suppressed`), and the crossings the clock-network cap or a
  case-analysis tie hide are counted as before. The RDC view honours it
  too: a reset launched in `clk_i` resetting `core_clk` flops is not a
  reset-domain crossing when they are one clock, and such (reset, launcher,
  domain pair) crossings are counted in `rdc_same_clock_suppressed_count`.
  `same_clock` lists the declared groups (`same_clock_group_count`, at most
  5) as `{clocks, domain_count, domains}`: the patterns, and the clock
  domains they matched, named as the CDC list names them (at most 5), so a
  pattern that matched nothing shows. All four keys are appended last and
  present only when non-empty; `query cdc` prints a note with the count.
  The groups are stored with the build (the `cdc_same_clock` meta key, in
  a canonical order), so the SQL fallback reads the same ones, and a change
  is applied by `update` without a re-parse or a full rebuild, like
  `[cdc] static`; `merge` unions the groups of its sources (#263). Declare only what holds for the build you check: in the
  SoC's RNM PLL mode `core_clk` is a different clock, and those crossings
  are real.

  SDC can say the same (#250): a `create_generated_clock` that is its
  source's own clock is one more group, of its `-source` objects and its
  own:

  ```tcl
  create_generated_clock -name core_clk -source [get_ports clk_i] -divide_by 1 [get_pins u_mux/clk_o]
  create_generated_clock -name scan_clk -combinational -source [get_pins u_cmux/clk0_i] [get_pins u_cmux/clk_o]
  ```

  That is `-divide_by 1` or `-multiply_by 1` (every ratio given is 1), or
  `-combinational`, with no `-invert`, `-edges`, `-edge_shift` or
  `-duty_cycle`; any other ratio, or a phase or edge change, keeps the
  generated clock a domain of its own. Both objects are read by the path
  rules of any [SDC clock object](#sdc-instance-paths) (#413): a net, port
  or pin by its instance path, a register's output pin (`[get_pins
  p1/div_reg/Q]`), a flattened (`p1_div_reg/Q`) or Quartus (`{p1:div}`)
  name, an array element (`{u[1]/div}`; with no index it names none), a
  generate scope (`g.u/div`, `g/u/div`, `genblk1.u/div`), a VHDL name in
  any case and a black-box pin. The group holds only the net copies those
  name: `-source [get_nets u/div]` is the `u` of the module itself, never
  one in a generate block. An object that names no copy, or a bare name or
  path that fits several copies analysed apart (`div`, or `u/div` with a
  `u` under two instances), merges nothing, stays listed and is an
  `sdc_same_clock` entry. Before #413 both objects were compared by net and
  instance name alone, so `u/div` also merged the `u` of block `g` and hid
  its crossing without a warning, and the other forms matched nothing. The
  `[cdc] same_clock` patterns above keep the name reading. A target the CDC view does not
  keep as a domain root (a PLL macro's output pin upstream of a generate
  `assign`, say) matches nothing new, and the group's `domain_count` shows
  it. A Tcl variable or `lindex` target is not evaluated, so such a clock
  declares nothing. The SDC groups merge with the configured ones (groups
  sharing a clock are one domain), come after them in `same_clock`, and
  alone carry `"source": "sdc"`; an SDC group the config already lists is
  named once, as configured. They are read from the graph, so an `.sdc`
  edit reaches `update` like any other, and a payload with configured
  groups only is as before.

  <a id="unmatched-names"></a>**A name that matches no net is reported (#254).** A `[cdc] static`
  pattern, a `[cdc] same_clock` member, an SDC `set_case_analysis 0|1`
  object or an object of a #250 generated clock (`-source`, or its own
  object) that resolves to no net does nothing, which looked the same as a
  tie that hides no crossing — a typo (`scan_mod` for `scan_mode`), or an
  RTL rename that silently disarmed a tie. "Matches no net" uses the
  resolution above, on the built graph: no parsed port or signal named
  like the leaf, a path no instance reaches, or a bare name declared in
  several units of which none is top-level; a name declared only in a file
  the build excludes matches nothing. `build` and `update` print one
  `warning:` line per name (an SDC object with its `file:line`, a
  `same_clock` member with its group), `status --errors` prints the same
  lines after the per-file diagnostics, and `query cdc` / `query rdc`
  print one `note:` line naming them. The clock payload lists them last,
  present only when some name is unmatched: `unmatched_name_count` and
  `unmatched_names` (at most 10), each `{source, name}` with `source`
  `static`, `same_clock`, `set_case_analysis` or `sdc_same_clock`, plus
  `group` for the two same-clock sources and `file` / `line` for
  `set_case_analysis`; sorted by source, then name. A config and
  constraints whose names all match give the same output and payload as
  before. The warnings are recomputed with the summaries, so `update`
  after fixing the name clears them, whether the fix is in the config
  alone (no re-parse) or in the `.sdc`. A #250 generated clock's own
  object that matches nothing makes no group at all (pass 2 keeps no
  edge for it), so only its `-source` objects, and own objects that
  resolve but are dropped by the path or top rule, are named there.
  Since #264 every SDC clock's own objects are checked the same way —
  each `create_clock` and every `create_generated_clock`, whatever its
  ratio (`-divide_by 2 [get_pins u_nodiv/clk_o]`, with no `u_nodiv`):
  pass 2 resolves a clock's object by its leaf name alone, so a typo in an
  instance path still landed on some net, and a port typo left a clock on
  nothing, both without a word. A name without a path is one of the [top
  level](#sdc-top-level-names) here too (#582). Each is a `sdc_clock` entry, in the order of
  the [source table](#sdcxdc-support-at-a-glance), with `clock` (the clock's name) and `file` / `line`, and
  the warning reads `SDC clock 'div_clk' object 'u_nodiv/clk_o'
  (clocks.sdc:7) matches no net`. An object a same-clock group already
  names (#250 or `[cdc] same_clock`) is named once, under that group.
- <a id="sdc-objects"></a>**SDC objects on black boxes, sub-module ports and other tops (#271,
  #269).** A pin of a cell whose module the corpus does not parse (a
  vendor primitive such as `MMCME2_BASE`, or any black box) declares no
  net, but the instance's connection list says which net it is bound to:
  `[get_pins u_mmcm/CLKOUT0]` names the net in `.CLKOUT0(clk_out0)`, in
  the scope enclosing the instance, and the rest of the path is checked
  like any `get_pins` path (`a/u_mmcm/CLKOUT0` needs an instance `a` of
  the unit declaring `clk_out0`). Only a binding to a plain identifier
  names a net (`.O(clk[0])` or an expression does not). This holds for
  an SDC clock's own objects (so its `set_clock_groups` /
  `set_false_path -from/-to [get_clocks ...]` apply, and its
  CLOCKED_BY evidence is upgraded), the #250 same-clock groups (own
  objects and `-source`), `[cdc] static` / `same_clock` patterns, and
  (#282) a net-tying `set_case_analysis` object and a `set_false_path`
  `-from` / `-to` / `-through` object: `set_case_analysis 0 [get_pins
  u_bb/Y]` ties the net bound to `Y` exactly as `[get_nets sel]` does,
  without a warning, and `set_false_path -through [get_pins u_bb/A]`
  suppresses the crossings on the net bound to `A`, in the CDC and the
  RDC lists alike. A pin bound to an expression still names nothing: a
  `set_case_analysis` on it is still a `set_case_analysis` entry of
  `unmatched_names` with its warning, and a `set_false_path` on it
  covers nothing and is a `set_false_path` entry (#281, below).

  The cell's path follows the rules of every other SDC path (#416). A
  plain `u_bb/A` names the `u_bb` of the module's own scope, never one in
  a generate block; that one is `g/u_bb/A`, `{g.u_bb/A}`, the flattened
  `g_u_bb/A` or Quartus `{g:u_bb:A}` (`genblk1.u_bb/A` in an unnamed
  block, #419). A cell in a generate loop or an instance array needs an
  index or a glob (`{g[*].u_bb/A}`, `{g[0].u_bb/A}`, `{u_arr[1]/A}`);
  without one the object matches no net and the warning shows the indexed
  form (`indexed`, #427). A cell inside a scoped copy is named through it:
  `create_clock [get_pins {g1.u/pll/CO}]` is on the `CO` net of `g1.u`
  alone. A VHDL cell, label or pin matches in any case, an SV one as
  written. Where the graph cannot tell which net a pin is on, the object
  is not applied: a net that each iteration of a loop declares, named
  through some iterations only (`{h[0].u_in/A}`), and a net name that two
  scopes of the module declare. A `set_false_path` on such a pin is a
  `sdc_undecided_false_path` entry and its crossings stay listed; a
  `set_case_analysis` or clock on it matches no net.

  `get_ports` names a port of
  the design a timing tool runs on, but pass 2 resolves it by name to the
  ports of every module: an SDC clock whose `get_ports` object matches
  only sub-module ports (no configured top, no unit nothing instantiates)
  is a `sdc_port` entry of `unmatched_names`, with `declared_in`, and the
  warning `SDC clock 'b' object 'clk_b' (c.sdc:2): get_ports matches no
  top-level port, only a port of psub; the clock is applied to it`. The
  clock is still applied there (a block-level constraint file names its
  block's ports), unless the module is analysed per instance (#262): then
  the object cannot say which instance, names none, and the entry carries
  `ambiguous: true` (`... in several instances; it names none of them
  (name one with get_pins <instance>/clk_b)`). Since #281 the same check,
  with the same top-level rule, `declared_in` and `ambiguous`, covers the
  `get_ports` objects of `set_false_path` (`-from` / `-to` / `-through`)
  and of a net-tying `set_case_analysis`: `set_false_path -to [get_ports
  x]` with no top-level port `x` still suppresses the crossing on the
  sub-module port `x`, but is now a `sdc_port` entry whose `command`
  (`set_false_path` / `set_case_analysis`, last, in place of `clock`)
  names the command, with the warning `SDC set_false_path object 'x'
  (c.sdc:3): get_ports matches no top-level port, only a port of sub;
  the false path is applied to it`. A `get_ports` name that matches a
  top-level port and also other modules' ports still applies to all of
  them; since #294 a `set_false_path` object whose sub-module matches
  alone waive some crossing (no top-level match of that object, and no
  other SDC declaration, waives it; with several launching registers, at least
  one of them only that way, #585) is a `sdc_port_waiver` entry, in the
  order of the [source table](#sdcxdc-support-at-a-glance), with `file` / `line`, `declared_in` (the sub-modules
  whose ports waive), `command`, `waived` (the signals, first 5;
  `waived_signal_count` past that) and `waived_count` (the crossings),
  and the warning `SDC set_false_path object 'x' (c.sdc:3): get_ports
  matches a top-level port and also a port of sub; only the sub-module
  match waives 1 crossing (x), not the top-level port (if intended, name
  it with get_pins <instance>/x)`. A sub-module port that an instance
  binds to a matched port of its parent (`.x(x)` from a testbench wrapper
  into the design top, then on into a block) carries the top-level port
  and counts as one, so an object whose crossings all go through such
  ports says nothing. `query cdc` prints these on a separate
  `note: get_ports matches no top-level port:` line (#271, #281) and a
  `note: waived only through a sub-module port, ...` line (#294). A `set_false_path`
  object that waives nothing (a port typo, a wrong instance path, a
  black-box pin bound to an expression) is a `set_false_path` entry, in
  the order of the [source table](#sdcxdc-support-at-a-glance), with
  `file` / `line`, and the warning `SDC
  set_false_path object 'nosuch' (c.sdc:3) matches no net; it waives
  nothing`: a pattern counts when some PORT / SIGNAL it matches names a
  net copy as the false path applies it (#262), when it is a black-box
  pin bound to a net (#282), or when it matches a clock (not checked
  here) or an instance with a flop under it (#329; one with none is said,
  above, and a `-through` instance is said when no crossing passes
  through it, #340). A `get_ports` pattern with a trailing bus bit
  select (`[get_ports {sw[*]}]`, `[get_ports led[3]]`, as a Vivado XDC
  names the bits of a bus) finds the bus port by its name without the select,
  as `get_pins` / `get_nets` do; in a `set_false_path` it names those bits only
  ([bits](#false-path-bits), #692). Only a bit select is read so (#298): a
  trailing `[N]`, `[*]` or `[N:M]` range (repeated, as `mem[1][2]`);
  any other bracket is a glob character class, so `[get_ports {x[ab]}]`
  matches the ports `xa` / `xb`, not `x`, and `[get_pins {u/x[ab]}]` the
  leaves `xa` / `xb` (the `[cdc] static` patterns read their leaf the
  same way). The steps above the leaf follow the same rule
  ([an index is no class](#sdc-indexed-step), #474). A `get_clocks` object of a `set_false_path` that names no
  clock is a `set_false_path` entry with `query: "clocks"`, last, and the
  warning says so: `SDC set_false_path object 'nosuch' (c.sdc:3) names no
  clock; it waives nothing` (#298; `query cdc` adds `get_clocks names no
  clock` to it). A
  constraint file may also belong to a top other than the configured
  one (a board wrapper's XDC next to `top = ["soc"]`): an SDC clock's
  bare object counts on a unit nothing instantiates too, so
  `[get_ports clk]` of the wrapper is not "matches no net" because a
  sub-module also has a `clk`. A typo still is, with any `top`. A
  `[cdc] static` / `same_clock` name, SDC `set_case_analysis` or
  generated-clock object that does match nets, but only outside the
  top-level units, keeps its effect (none) and gets a `declared_in` list
  and its own warning: `[cdc] static pattern 'clk' is declared in 2
  modules (board, leaf), none of them top-level; it ties nothing; name one
  by its instance path`. A `set_false_path -from [get_ports d]` is not
  followed to the first register: it covers the paths that start at `d`
  (into the flop `dq` reading it), while a crossing reported on `dq` is
  launched by `dq`'s own clock, a path a timing tool still times; so the
  crossing stays listed; clock groups or a clock-to-clock false path
  declare it.
- <a id="sdc-control-flow"></a>**SDC inside Tcl control flow (#264).** Constraint files are Tcl; the
  SDC pass 1 runs literal `set`, and since #264 also `foreach` over a
  braced list, a `[list ...]`, or a variable holding one (`set pins [list
  u_dft/scan_mode_o]; foreach x $pins { set_case_analysis 0 [get_pins $x]
  }` ties the net exactly like the plain command), `lappend` of literals,
  and `if` / `elseif` / `else` whose condition compares literals,
  variables and `[llength ...]` of such a list (`== != < > <= >= eq ne`,
  `!`, `&&`, `||`). Nothing else is evaluated: an object query
  (`get_cells -hierarchical -quiet -filter ...`) has no value here, so a
  condition on one, a loop over one, and the bodies of `while`, `for`,
  `proc`, `switch`, `catch` or `eval` are not run — and not guessed. Their
  constraint commands (`create_clock`, `create_generated_clock`,
  `set_false_path`, `set_case_analysis`, ...) are counted instead, and the
  build prints one warning per file, with the preprocessor warnings
  (`build -v`, `status --errors`): `c.sdc: 1 SDC constraint command(s)
  inside Tcl control flow not evaluated (line 8); they constrain nothing`.
  Where the file tests a name with an index (`{u/lp[0].en}`, `{bus[3]}`), which
  is not read, the warning names it (#476).
  A variable such a body sets is forgotten, so a later use of it is not
  guessed either. Before #264, a one-line body was skipped silently and
  the lines of a multi-line body were read as top-level commands, with
  their loop variable unset and both `if` branches at once.
- <a id="sdc-clock-names"></a>**Clock names in braces, quotes and with an index (#531).**
  `create_clock -name {clk_b}`, `"clk_b"`, `{b[0]}`, `"b\[0\]"` and `b\[0\]` name
  the clocks `clk_b` and `b[0]`, as Tcl takes these characters out. So do the
  names of `get_clocks`, `-group` and `-master_clock`, and of a UPF
  `create_power_domain` / `-domain`. They were stored as written, and no command
  could name such a clock: a `set_clock_groups` with it had no effect, silently,
  and the crossings it declares asynchronous had no `declared_async`.
  A `-group` object that names no clock is now a `set_clock_groups` entry of
  `unmatched_names`, with the warning `SDC set_clock_groups object 'clk_x'
  (c.sdc:3) names no clock; it declares nothing`. A pattern (`-group [get_clocks
  {clk_*}]`) is not read in a group; the entry lists the clocks to write instead
  (`matches`).
- <a id="sdc-clock-objects"></a>**A clock object that defines the clock on no net (#532).**
  What `set_clock_groups` and clock-to-clock false paths say of such a clock
  has no effect. The build warned only when no net has the name of the object.
  Now it does for every object that defines the clock on nothing:

  | Object | Warning |
  |---|---|
  | `[get_nets p/div]`, with `p/div` and `x/p/div` | `matches no net; it fits 2 copies (p/div, x/p/div) and names none of them: a longer path names one, a glob in the path all of them` |
  | `[get_ports div]`, `{div}`, and `div` is an internal net | `...; no port has the name: write [get_nets div] for the internal net` |
  | `div`, `u/div` (no query, no braces), a port or not | `...; a name without a query is not read: write [get_ports div], or [get_nets div] for an internal net` |

  When the two copies are of one module and analysed as one, the clock is
  defined on both, as before, and a `sdc_clock_copies` entry says so.
  Which crossings are listed does not change. A clock on a port that clocks no
  register, and one without any object (a virtual clock), are not mentioned.
- <a id="sdc-source-clock-pin"></a>**`-source` on the clock pin of a register (#533).**
  Tools write the source of a divided clock as the clock pin of the register that
  divides it. It is read as the net that clocks this register:

  ```tcl
  create_clock -name a -period 5 [get_ports ca]
  create_generated_clock -name d -divide_by 2 -source [get_pins div_reg/CK] [get_pins div_reg/Q]
  ```

  Here `d` is generated from `a`, as with `-source [get_ports ca]`. The pin is
  `C`, `CK`, `CP` or `CLK`, in any case, and the register has any form that a
  false path reads: `p/div_reg/CK` in an instance, in that copy only, `{dv_reg[1]/C}`
  for an element, a flattened or a VHDL name. When the processes that drive the
  register have several clocks, or a glob fits registers of several, the object
  names no master and the warning says so. A clock's own object is not read this
  way: `create_clock [get_pins div_reg/CK]` stays refused.

  A `-source` that matches no net is always said, `SDC generated clock 'd'
  -source object 'nope' (c.sdc:2) matches no net`, and is an `sdc_clock_source`
  entry. Before, it was said only for a divide-by-1 clock and where a waiver
  asks for `-include_generated_clocks`.
- <a id="sdc-query-flags"></a>**Object query flags (#309).** The options of a `get_ports` /
  `get_pins` / `get_nets` / `get_cells` / `get_clocks` query are not
  object names. `-quiet`, `-verbose`, `-hierarchical` (`-hier`),
  `-nocase` and `-include_generated_clocks` are dropped, wherever the query appears (a clock's objects
  or `-source`, `-from` / `-through` / `-to` and their `-rise_*` /
  `-fall_*` forms, `set_case_analysis`, `-group`, delay and multicycle
  objects): without `-hierarchical` a name is one of the [top
  level](#sdc-top-level-cells) (#521, #582) and a path [starts
  there](#sdc-path-from-top) (#647); and
  `-nocase` could only add objects whose names differ by
  letter case. `-include_generated_clocks` is recorded and modelled since
  #311 (next item). Any
  other flag (`-filter`, `-regexp`, `-of_objects`, ...) changes what the query matches in a
  way not modelled, so the command is not read at all, and the file
  warns once: `c.sdc: 1 SDC command(s) with an object query option not
  modelled (-filter; line 5); they constrain nothing`. A `-clock` value
  is stored verbatim, never resolved, so its query is not looked at.
  Before #309, `[get_nets -quiet a_q]` gave the objects `-quiet` and
  `a_q`: `-quiet` was stored, listed in `unmatched_names` and warned as
  a net that matches nothing (and named an unnamed clock), and a
  `-filter` value was read as a name.
- <a id="sdc-unread-queries"></a>**Object queries that are not read (#609).** Only `get_ports`,
  `get_pins`, `get_nets`, `get_cells`, `get_clocks` and `all_clocks` are read. A
  command with another one (`all_inputs`, Quartus' `get_registers`, a proc, a
  misspelt name), or with one that names nothing, is not read at all, and the file
  warns once: `c.sdc: 1 SDC command(s) with an object query that is not read or
  names nothing (all_inputs; line 3); they constrain nothing`. `status --errors`
  prints it. Before, only the option was dropped:

  | Command | Read as, before | Now |
  |---|---|---|
  | `set_false_path -from [all_inputs] -to [get_clocks B]` | `-to [get_clocks B]`: every crossing into `B` declared asynchronous | not read |
  | `set_false_path -from [get_registers c_q] -to [get_cells q_reg]` | `-to [get_cells q_reg]`: it waived the crossings of other registers too | not read |
  | `set_false_path -from [get_registers a_q]` | nothing, without a word | not read |
  | `set_clock_groups ... -group A -group B -group [get_registers a_q]` | `A` and `B` | the same, with a warning |
  | `create_generated_clock -source [get_attribute ...] ... [get_nets c_q]` | without its `-source` | the same, with a warning |
  | `set_false_path -from [all_clocks] -to [get_clocks B]` | `-to [get_clocks B]`, which says the same | the same |

  To have the first ones read, name the objects: `[get_cells c_q_reg]`,
  `[get_clocks A]`. Delay and multicycle commands, which this analysis does not
  read, give no warning.
- <a id="sdc-query-option-prefixes"></a>**Abbreviated query options (#326).** As in Vivado, DC/PrimeTime
  and OpenSTA, a flag may be any unique prefix of a query option:
  `[get_clocks -include ca]` (or `-include_gen`, `-i`) is
  `[get_clocks -include_generated_clocks ca]`, `-q` is `-quiet`, `-hi`
  is `-hierarchical`. A prefix is judged against every option those tools
  document for that query, modelled or not, so one shared by two options
  (`get_nets -h`: `-hierarchical` or `-hsc`), one naming an option not
  modelled (`-reg` for `-regexp`; `get_cells -include` is
  `-include_replicated_objects`) or one of no option still makes the
  command not read, and the warning names the flag as written:
  `c.sdc: 1 SDC command(s) with an object query option not modelled
  (-h; line 4); they constrain nothing`. The `-quiet` of an existence
  guard (`if {[llength [get_ports -q d]] > 0}`, #283/#304) is read the
  same way. Before #326, any abbreviation dropped the command, so
  `set_clock_groups -asynchronous -group [get_clocks -include ca] -group
  [get_clocks cb]` declared nothing.
- <a id="sdc-generated-clocks"></a>**`get_clocks -include_generated_clocks` (#311).** `set_clock_groups
  -asynchronous -group [get_clocks -include_generated_clocks clk_a] -group
  [get_clocks clk_b]`, the usual XDC idiom, groups `clk_a` and every clock
  generated from it, directly or through a chain of generated clocks,
  across SDC files. A generated clock's master is the clock its
  `-master_clock` names when given, else every other clock defined on a
  net its `-source` objects name (read like the clock's own objects, #413:
  a register's output pin, a flattened or Quartus name, an array element, a
  generate scope or a black-box pin too, and only the copy the path
  names). The same applies to a clock-to-clock
  `set_false_path` object (`-from [get_clocks -include_generated_clocks
  clk_a] -to [get_clocks clk_b]`) and to a clock object of a joint false
  path (#314: `-from [get_clocks -include_generated_clocks clk_a]
  -through [get_nets x] -to [get_clocks clk_b]` matches a crossing on `x`
  launched by a clock generated from `clk_a`) and of a one-sided clock
  false path (#315: `-from [get_clocks -include_generated_clocks clk_a]`
  alone covers what `clk_a` and its generated clocks launch to every
  clock; the generated clocks are among "every clock" too), in the CDC
  and the RDC views, so a
  synchronized crossing from a generated clock is suppressed and an
  unsynchronized one is listed with `declared_async`. A `get_clocks`
  object that names no clock (#298) still does, whatever its flags. Pass 1
  records the flagged patterns in an `include_generated_clocks` attr (per
  group of a `set_clock_groups`, `[role, pattern]` pairs of a
  `set_false_path`) and a generated clock's `-master_clock` in
  `master_clock`, both present only when given. While some object that is
  read carries the flag (not one in a group or command a failed guard
  turns off, #325), a generated clock whose master is not known adds nothing and
  is a `sdc_generated_clock` entry of `unmatched_names`, after
  `sdc_undecided_false_path` in the source order, with `file` / `line` and `reason`: `source` (its `-source`
  objects carry no clock, or it has none), `master_clock` (it names no
  clock) or `chain` (its masters are generated clocks whose chain never
  reaches a `create_clock`, a loop); the warning reads `SDC generated
  clock 'cdiv4' (c.sdc:5): its -master_clock names no clock; get_clocks
  -include_generated_clocks does not add it`. When a `-source` object
  names no net and a hint says how to write it, the warning ends with it
  (`...; -source object 'u/div' matches no net; it names an instance array
  or generate loop without an index, which names no element: write
  {u[*]/div} for every element`) and the entry carries `object` (#413).
  Before #311 (and under
  #309) only the named clocks were read, so `cdiv` (generated from
  `clk_a`) → `clk_b` crossings were not declared.
- <a id="sdc-tcl-lists"></a>**`{*}` and `[list ...]` in SDC arguments (#270).** `set g {}; foreach
  c {a b} { lappend g -group [get_clocks $c] }; set_clock_groups
  -asynchronous {*}$g` splices the list into the command, as Tcl does, so
  it declares `a` and `b` asynchronous. Before #270 it read as the bare
  `set_clock_groups -asynchronous` ("all clocks asynchronous") and hid
  every crossing. `{*}[list ...]`, `{*}{...}` and an argument `[list
  $ga]` (or a variable holding one) are evaluated the same way, and
  `lappend` / `[list ...]` keep an object query (`[get_clocks $c]`) as an
  element. An argument that cannot be evaluated is never dropped: a
  `{*}` or `[list ...]` of an unknown variable, or an unknown `$var` in
  an object argument (`-from`, `-to`, `-through`, `-group`,
  `set_false_path` / `set_case_analysis` objects), means the whole
  command is not read, and the file warns once: `c.sdc: 1 SDC
  constraint command(s) with an argument not evaluated ({*}, [list ...]
  or an unknown variable; line 4); they constrain nothing`. Suppressing
  too little is the safe error. The bare `set_clock_groups -asynchronous`
  with no `-group` keeps its meaning. A `set_clock_groups` with a `{*}`
  argument that names no `-group` does not (#278): it is not read, with
  the same warning, even when the list is known to be empty (before
  #278 it read as the bare form, as Tcl runs it). Pass 1 may believe a
  list empty that a command it does not follow filled, and the bare
  form hides crossings the SDC never declared.

  Pass 1 follows `set`, `lappend`, `foreach` and `if` only. Since #278 a
  variable another command may write is forgotten, so neither an empty
  nor a stale non-empty value of it is used: one the command names as a
  bare word (`append g ...`, `lassign [f] g`, `regexp {re} $s g`, `eval
  lappend g ...`, a proc call `add g a` that may `upvar` it), as `::g`
  (`lappend ::g ...`, `set ::g ...`) or through a known `$var` holding
  its name; one a `[...]` substitution may write (`set n [llength
  [lappend g x]]`, `if {[catch {lappend g x}]} {}`; object queries and
  `list`, `llength`, `lindex`, `expr`, `string`... write none); and
  every variable after `source`.

  One common shape is read in part. A list is built with `lappend` under
  a condition pass 1 cannot evaluate, for example the clock exists only
  when its port does:

  ```tcl
  foreach _c {core_clk cpu_clk tck} {
      if {[llength [get_clocks -quiet $_c]] > 0} {
          lappend _async_groups -group [get_clocks $_c]
      }
  }
  if {[llength $_async_groups] > 2} {
      set_clock_groups -asynchronous {*}$_async_groups
  }
  ```

  `[llength [get_clocks -quiet NAME]]` is 1 for a clock the same file
  created with `create_clock -name NAME` earlier in the evaluated code,
  the guard it was created under for one created under a port guard
  (#283, below), and unknown otherwise. An `if` with an unknown condition whose body
  only `lappend`s known items to a known list records them as an
  optional part of the list. `[llength ...]` of such a list has several
  possible values, and a condition is known when it holds, or fails,
  for every one of them. `set_clock_groups` splicing the list declares
  only the groups that are sure: the optional ones can only add pairs,
  so the result is a subset of what the SDC declares. The file warns
  `c.sdc:18: set_clock_groups leaves out 1 group(s) that a Tcl condition
  not evaluated may add; their clocks are not declared`. With fewer
  than two sure groups, or anywhere other than `set_clock_groups`, such
  a list is unknown.
- <a id="sdc-guards"></a>**SDC commands under a port-existence guard (#283).** An SDC file
  guards an optional port so that one file serves several netlists:

  ```tcl
  if {[llength [get_ports -quiet tck_i]] > 0} {
      create_clock -name tck -period 100 [get_ports tck_i]
  }
  ```

  Pass 1 does not know the design's ports, so before #283 the body was
  skipped with the "inside Tcl control flow not evaluated" warning, and
  the validation SoC's `tck` clock and its clock group stayed unread.
  The condition is now kept symbolic: the commands under it are read,
  each with a `guard` attr naming the objects it needs
  (`[{query, name, line}]`, the line that of the `if`), and the analysis
  decides it once the top-level ports are known. A `ports` object exists
  when a port of that name belongs to a top-level unit, as for the
  `sdc_port` note (#271): a configured top (`[build].top`) or a unit
  nothing instantiates. A `cells` object (`get_cells -quiet u_a/u_b`)
  exists when its instance path, from the leaf up, starts in a top-level
  unit. When the guard holds, the commands read as if unguarded; when it
  fails, none of them is read (no clock, no constraint, no clock-group
  member), and a `sdc_guard` entry of `unmatched_names` says so (`query`,
  `name`, and the `file` / `line` of the `if`): `SDC guard get_ports
  -quiet 'tck_i' (c.sdc:103) matches no top-level port; the SDC commands
  under it are not read`. Since the guard is decided at analysis time,
  `update` after an HDL change that adds or removes the port gives what
  a fresh `build` gives.

  The condition is `[llength Q]` or `[sizeof_collection Q]`, alone or
  `> 0`, `!= 0` or `>= 1`, and `&&` of those, where Q is `get_ports` or
  `get_cells` (`-quiet` or not) of one literal name (a known `$var`
  counts), or `get_clocks -quiet` of a clock this file created under a
  guard. A `lappend` body under such a condition keeps its chunk with the
  guard, so the SoC's `foreach _c {core_clk cpu_clk tck} {...}` shape
  above declares `tck`'s group whenever its guard holds (the group alone
  is left out when it fails; with fewer than two groups left the command
  declares nothing, never the bare form). A variable the body changes is
  forgotten after it. A glob or a non-literal name, `all_*`, `-filter`
  and any other object query stay unknown and keep the warning.
- <a id="sdc-wider-guards"></a>**Wider existence guards (#295).** These forms are read the same way,
  each guarded command carrying its guard, decided at analysis time:

  | Form | Guard |
  |---|---|
  | `[llength [get_ports -quiet p]] == 0` (`< 1`, `<= 0`, `![llength ...]`) | `p` absent: `{query, name, line, negate: true}` |
  | `if {G} {...} else {...}` / `elseif {H}` | the `else` under `!G`, an `elseif` under `!G && H` |
  | `[llength [get_nets -quiet u_j/s1]] > 0`, `get_pins -quiet u_j/tck` | a net / pin named by its leaf, declared in a unit its instance path reaches from a top-level unit; a `get_pins` of a black-box cell (#271) when the cell binds that port |
  | `G1 \|\| G2` | `{any: [[...], [...]]}`: one of them holds |
  | `[llength $g] > 2`, `g` holding guarded `lappend` chunks | the combinations of the chunks' guards (at most 4 distinct) where it holds |

  `!` of `&&` (an `else` of a two-object guard) is an `any` of the
  negated objects. When a guard fails, its `sdc_guard` entry names the
  objects that make it fail; an object that must be absent and exists
  carries `negate: true`: `SDC guard get_ports -quiet 'jtck' (c.sdc:5)
  matches a top-level port; the SDC commands that need it absent are not
  read`. A guard testing more than 16 objects stays unknown, as does an
  `elseif` or `||` with an unknown side. A clock created in both branches
  of an `if` / `else` exists when either guard holds. The CLOCKED_BY
  confidence upgrade (#223) decides the guards with the configured tops
  (`[build].top`), as the payload does; before #295 it counted only a
  unit nothing instantiates as top-level.
- <a id="sdc-foreach-guards"></a>**`foreach` loops over one object as existence guards (#304).**
  `foreach VAR [get_ports -quiet NAME] { BODY }` (or `get_cells` /
  `get_nets` / `get_pins`, `-quiet` or not, one literal name or a known
  `$var`; or `get_clocks` of a clock this file created under a guard)
  runs its body once when the object exists, so the body is read under
  that guard (`line` that of the `foreach`), with `$VAR` bound to the
  object (`[get_ports NAME]`); after the loop `$VAR` is not known. A
  `lappend` body keeps its chunk with the guard, also when an outer
  `foreach` over a literal list runs the loop once per name:

  ```tcl
  set _dft_in {}
  foreach _dft_p {scan_mode_i scan_en_i scan_rst_ni scan_clk_i scan_in_i} {
      foreach _dft_x [get_ports -quiet $_dft_p] { lappend _dft_in $_dft_x }
  }
  if {[llength $_dft_in] > 0} { set_false_path -from $_dft_in }
  ```

  `[llength $_dft_in] > 0` is the `any` of the chunks' guards (a test
  of whether a chunk was appended, `> 0` or `== 0`, is read with any
  number of chunks; other comparisons with at most 4 distinct guards, as
  in #295). A command over such a list is read once per part of it, each
  part under its guard (the known items unguarded): the `-from` /
  `-through` / `-to` list of `set_false_path`, `set_multicycle_path`,
  `set_max_delay` and `set_min_delay`, and the trailing object list of
  `set_input_delay`, `set_output_delay` and `set_case_analysis`, which
  constrain each object of the list alike. Above, that is five false
  paths, each needing its port. A guard item a part already implies is
  dropped. Any other use of such a list (a `-group`, inside `[get_ports
  $list]`, twice in one command, a chunk appended under a condition not
  known) is not read, with the "argument not evaluated" warning; before
  #304 a list with a chunk under an unknown condition was read as its
  known items only. A loop over a glob, several names, a `-filter`, an
  `all_*` query or with several variables keeps the "inside Tcl control
  flow not evaluated" warning.
- **Worked example: a PLL stub and its reference clock (#251).** The
  validation SoC's PLL subsystem, cut down (the fixture
  `tests/fixtures/same_clock_pll/pll_stub_soc.sv` has this shape, and a
  test builds it with the config below as written here):

  ```systemverilog
  module pll_subsystem #(parameter string PLL_IMPL = "STUB") (...);
    dft_clk_mux u_ref_cm (.clk_i(clk_i), .scan_clk_i(scan_clk_i),
                          .sel_i(scan_mode_i), .clk_o(ref_clk_w));
    assign ref_clk_o = ref_clk_w;          // the reference, out to the parent
    pll_clkgen_stub u_pll (.ref_clk_i(ref_clk_w), .out_clk_o(pll_clk_w), ...);
    if (PLL_IMPL == "STUB") begin : g_core_clk_stub
      assign core_clk = pll_clk_w;         // the stub: out_clk_o = ref_clk_i
    end else begin : g_core_clk_pll
      dft_clk_mux u_core_cm (.clk_i(pll_clk_w), ..., .clk_o(core_clk));
    end
  endmodule
  ```

  The tool sees three domains: the reference port `clk_i`; the scan-muxed
  reference, which `ref_clk_o` and the stub's output alias (the stub's
  unconditional assign is followed, #198; `u_soc.pll_ref_clk` in the
  SoC's reports); and `core_clk`, since neither the
  mux select nor the generate condition is evaluated. A parent that clocks
  logic from `ref_clk_o` therefore crosses into and out of both other
  domains. In a stub build checked in functional mode (scan select 0) the
  three are one clock, so the group names the reference port, the
  scan-muxed reference and the PLL output:

  ```toml
  [cdc]
  same_clock = [["clk_i", "u_pll_sub/ref_clk_o", "u_pll_sub/core_clk"]]
  ```

  Leaving `u_pll_sub/ref_clk_o` out (the #248 example) keeps every
  crossing to and from the reference. On the SoC (the four excludes, with
  `clk_sys` added for the Nexys Video top) the reference adds 49 hidden
  crossings to #248's 45 with no defines (`cdc_suspect_count` 1 146 to
  1 097, `unsynchronized_count` 279 to 278) and 33 to 29 with
  `-D SYNTHESIS` (742 to 709, 187 to 186), all between `u_soc.pll_ref_clk`
  and `u_soc.core_clk` / `clk_i` (mostly the synchronized
  `apb_cdc_bridge` into the PLL registers, which run on the reference);
  `rdc_count` goes from 14 to 11 in both modes (see
  [benchmarks](../scale/benchmarks.md)). The declaration describes one
  build configuration, so check that it holds for yours:
  - it is right for a stub (`PLL_IMPL = "STUB"`) checked in functional mode;
  - it is wrong for an RNM or real-PLL build: `core_clk` is then another
    clock and its crossings are real (the reference is still `clk_i` in
    functional mode, so `["clk_i", "u_pll_sub/ref_clk_o"]` alone still
    holds there);
  - it is wrong for scan mode, where the mux selects `scan_clk_i`. The
    scan mux belongs to the scan select, not to a group: do not add
    `scan_clk_i` to one, tie the select with `[cdc] static` (above) for a
    functional-mode check, and check scan mode in a build without this
    declaration (an SDC `set_case_analysis 1` on the select, since a
    `[cdc] static` entry ties to 0).
- <a id="cdc-per-instance"></a>**A module instantiated on more than one clock is analysed per instance.**
  Aliasing is name-level, so a module has one node per formal port shared by
  every instance of it; binding it to different actuals would merge those
  actuals with each other, turning two asynchronous clocks into one domain in
  which nothing "crosses" (#176). The analysis detects such a port (a formal
  binding nets that no single-actual, and therefore unaggregated, port binding
  also connects) and then **expands just the modules that own one — plus the
  sub-hierarchy inside them — once per instance path** (#180): each instance's
  copy of the module aliases to *its* actuals, so the domains stay distinct and
  the crossings inside each copy are reported. Its confidence is capped by
  that path's port bindings, and the expanded modules are listed in
  `instance_contexts`.
  - **The report is grouped by site (#193).** A crossing inside a module used N
    times is found N times; it is reported **once**, with `occurrence_count: N`
    and a few of its instance paths in `instances` (e.g.
    `async_axi_fifo.u_fwd`; which ones, below). Its domains are named relative to its `scope`, the
    module it occurs in: by that module's own net in each domain (its clock
    port, or the net it generates the clock on), e.g. `cdc_gray_fifo`
    `wr_clk_i -> rd_clk_i` — whichever top-level clocks drive those ports. So
    one SoC instantiated by four tops, or one FIFO used by ten testbenches on
    ten different clocks, is one entry per crossing, and adding a top adds
    occurrences, not entries. Occurrences are merged only when they agree on
    signal, driver and reader process, relative domains and instance paths
    inside the scope, synchronizer verdict (or `why`), `conditional` mark and SDC verdict;
    `confidence` is the lowest of them. A crossing outside every per-instance
    module keeps its absolute domain names and `scope: null`. Likewise each
    `domains` entry is one clock-net **declaration** (`qualified_name`
    `soc_top.core_clk`), with the per-instance copies merged into it
    (`instance_count`, `instances`; 0 and `[]` for an ordinary net).
  - **Per-top copies of one clock fold (#210).** A design instantiated by
    several tops has its clock declared once per top — each testbench's own
    `tck_i` drives the SoC's `tck_i` port — and since #180 each copy is a
    domain of its own. Copies that are *the same clock* are one entry, with
    `declarations` in place of `qualified_name` / `file` / `line`: one
    `{qualified_name, file, line}` per copy, sorted, every one kept, with
    `instance_count` / `instances` for a per-instance copy (the SoC's own
    port under a top that ties it off, `soc_top.tck_i` in
    `nexys_video_top.u_soc`) and `min_confidence` where it differs from the
    entry's (the lowest). Same clock means, structurally, all of: the copies
    clock exactly the same processes (by declaration); they reach exactly the
    same declarations of the expanded design through alias tracing (the
    ports and nets of the per-instance copies, their own top-level nets
    aside); no elaboration contains two of them (the coexistence test above,
    applied to the copies' roots); and they report the same name, aliases,
    counts and no collapse. The name is never evidence: two testbenches'
    unrelated `clk` nets clock different registers and stay apart; two gated
    clocks of one design that clock one shared SRAM model
    (`rv32i_icache.data_gclk`, `rv32i_dcache.data_gclk`) coexist and stay
    apart; and a testbench that wires its `sys_clk` to the SoC's *io* port
    reaches a different port and stays apart, even when a module used in
    both clock orders makes the two clocks clock the same process
    declarations. Block-level testbenches that drive the same logic through
    a sub-block's port (`tb_mbist_tap.tck_i` into `dft_ctrl`) fold among
    themselves, not with the SoC-level copies. A folded entry counts once in
    the list; `domain_instance_count` sums its declarations' copies and
    every other count is unchanged. `query clock-domains` lists the
    declarations under the entry; `review` and `mental_model` read a folded
    entry as the entries it stands for, so their output does not depend on
    the shape.
  - **A scoped entry lists the real clocks it connects (#196).** The relative
    names say nothing about which clocks drive the module, so a scoped entry
    also has `clock_pairs`: each distinct pair the occurrences resolve to,
    named by declaration, with its occurrence count — pairs that occur under a
    configured `[build].top` first (as for `instances`), then most frequent first —
    e.g. `{"soc_top.cpu_gated_clk -> soc_top.core_clk": 12,
    "soc_top.core_clk -> soc_top.cpu_gated_clk": 8, ...}` for `cdc_gray_fifo`'s
    `wr_gray_q`. A clock is named relative to the top: by the net it is in the
    module the top instantiates (`soc_top.tck_i`, a port, rather than each
    harness's own `tck_i`), so one design under several tops adds
    occurrences, not pairs. Only when that module has no net in the domain,
    or the crossing's scope *is* that module, is it the domain's root
    declaration, which can be a top's own net (`tb_apb_cdc_bridge.s_clk`). At
    most 4 pairs; `clock_pairs_truncated: true` when more. Unscoped entries
    have no `clock_pairs` (their domain names are absolute already).
  - **Listed paths cover distinct uses (#197).** `instances` holds at most 4
    paths, chosen, not the first 4 alphabetically. Occurrences that differ
    only by the top above them are one use, listed relative to the design —
    `soc_top.u_cpu_axi_cdc.u_w_fifo.u_wr_ptr_to_rd`, the instance's qualified
    name in the graph — while a use under one top keeps its full path
    (`tb_cdc_gray_fifo.u_d2.u_wr_ptr_to_rd`). A path through a configured top
    (`[build].top`) is always listed relative to it, and those uses come
    first, then uses shared by several tops, then the rest (testbenches,
    harnesses). Within that order each pick shares the shortest leading path
    with those already listed, so the list spreads across parents before it
    lists siblings. `instances_truncated: true` is added when a use was left
    out; `occurrence_count` stays exact.
  - <a id="cdc-shared-synchronizer"></a>**A synchronizer cell is judged in each place it is used
    (#656).** `sync2 u1(.d(a_q)); sync2 u2(.d(b_q & e));` on one clock has one
    port `d`, so what is in front of it, and what follows its output, was that of
    one of the uses, and the right one could hide the wrong one. A module is
    analysed per instance too when a verdict rests on a net that its instances
    connect to different things: what drives a crossing net, back to the
    launching register (`logic_before_sync`, a bus), what reads a register
    before the second stage (`no_synchronizer` and `logic_in_chain` for a
    one-flop cell that needs a second flop behind it; two instances of a cell
    behind one first flop are two second flops), an enable that qualifies
    data (`handshake`), a FIFO's pointers. So is a buffer that carries data of
    two clocks, or its readers would each get a crossing from both. More generally,
    so is any module whose instances share a net with a register that reaches the crossing
    in none of them (#723): it would go in by a port of one instance and out by that of another,
    stand for the register that a hierarchical name (`u0.rb`) means in another instance, or
    drive an input of the design that goes into the same port. A constant, an open port, an input
    of the design, a register on the reader's clock, or one that reaches the crossing on another
    way, too, is no reason. No other module is: a cell stays one whose uses differ only where no verdict looks,
    or where none has a second flop, so that each is unsafe whatever drives it
    (`why` is then the reason of any of them). The report has
    - **one entry for the equal safe uses**: same process, clocks, kind and
      stages. `instances` names the uses, `sources` the nets they cross on
      (`["top.a_q", "top.c_q"]`, at most 4; `source_count` when there are more;
      a bus of which each use takes a bit is named once, a net in a generate
      block with its block, `top.gg.a_q`), and `signal_id` /
      `driver_id` are those of one of them. A hundred right uses are one entry,
      with `occurrence_count: 100`; `cdc_suspect_count` counts each. A module that is
      analysed per instance for its clocks keeps an entry per crossing net;
    - **an entry of its own for each net with an unsafe use**, since each is to
      be fixed.

    Where the uses cannot be told apart (more than 4096 instance paths or 16
    levels, or one instance with more `` `ifdef `` branches for the port than are
    analysed apart, #640, or with one net whole in a branch and in logic in the
    other), the entry has the strictest verdict of any use:
    `logic_before_sync` with the logic of one of them in `via`,
    `no_synchronizer`, `multi_bit_n_flop`; and no use is a `handshake` or an `async_fifo`. So it can call unsafe what is
    right: a one-flop cell with a second flop behind every use, say. No warning
    says that the entry stands for several uses.
  - **A path names each instance's generate scope (#393).** Each step of
    an instance path reads as the instance's name preceded by the generate
    blocks around it in its unit, so two copies never share a label: with
    `if (1) begin : g1 leaf u (...); end` and `if (1) begin : g2 leaf u
    (...); end` in `top`, the copies are `top.g1.u` and `top.g2.u` (both
    read `top.u` before, and where every listed copy read alike the entry
    fell back to `instances: ["leaf"]`); `g.u` beside an instance array `u`
    is `top.g.u`, the array `top.u` and its elements `top.u[1]`. A loop's
    copy that stands for every iteration reads `top.g[*].u`; an iteration an
    SDC object names has its own step, `top.g[0].u`, as before (#349). An
    unnamed block reads by its IEEE 1800 §27.6 name, `genblk<n>`, `<n>`
    being the position of its generate construct among those of its scope
    (an `else if` chain or a `case` is one construct, with an `if` or `case` that is in it
    without `begin` / `end`; leading zeros when the
    scope declares that name): `top.genblk1[*].u`, `top.genblk2.u`,
    `top.o.genblk1[0].genblk1.u`. An element an SDC object names through an
    unnamed block reads the block's own name too (`{genblk*[0].u}` reads
    `top.genblk1[0].u`); an SDC object names an unnamed block by that name
    only (#419, above). VHDL generate labels read the same way (`rtl.g1.u`). Where two
    distinct paths would still read alike, the steps they first differ at
    are told apart as node ids are: the first (by line) keeps its label,
    each other appends its source line (the two sides of an `` `ifdef ``:
    `top.u`, `top.u@12`), or its file name and line when it is in another
    file (two definitions of one module: `u_core`,
    `u_core@sram_model.sv:24`). Several on one line append what their node ids
    do (`top.u`, `top.u@9`, `top.u@9:94`, #420). This holds in `instances`,
    `instance_contexts`, `launcher_instances`, the domain and reset-tree
    `instances` and the `query cdc` / `query rdc` text, and since #420 in the
    names of nets and domains: `static_nets` and `static_derived`
    (`top.g2.u.sel`), `driver_domain` / `reader_domain`, the `domains` of
    `same_clock` and those of the reset-domain crossings (`g1.u.div`); crossings
    from `g1.u.div` and `g2.u.div` that no module's own names describe are two
    entries, as those from `u0.div` and `u1.div` are. The
    counts beside these lists count nets and domains, not their
    names. `domains` and `instance_contexts`
    pick their (full) paths the same way; their `instance_count` is the
    number of paths, so a list there is cut exactly when it is larger. The
    optional keys are present only when they say something: the payload is
    read whole into an assistant's context.
  - **Counts** — `cdc_suspect_count` and `unsynchronized_count` count
    *occurrences* (one per instance path, as before); `cdc_group_count` and
    `unsynchronized_group_count` count the entries before the cap; `cdc_site_count`
    counts distinct (signal, driver, reader); `domain_instance_count` counts
    the per-instance domain copies merged into `domains`. Lists (suspects,
    instance paths, `instance_contexts` paths) are capped; counts are exact.
  - **Listing order and the cap (#207).** `cdc_suspects` (and
    `cdc_suppressed`) list at most 50 entries: first the entries that count as
    unsynchronized, then the synchronized ones, then the `` `ifdef ``
    alternatives not counted because the selected branch synchronizes them;
    within each, by signal name and then ids, so the order is total. A cut
    list adds `cdc_suspects_truncated: true` (`cdc_suppressed_truncated`), and
    `query cdc` then says how many it lists; `unsynchronized_group_count`
    larger than the list means unsynchronized entries were cut.
  - **Every entry: `query cdc --all` (#825).** The stored summary keeps the
    cap, so `query cdc --all` (with `--json`, the whole list) computes the
    summary again from the database, uncapped, with the `[build].top` and
    `[cdc]` settings it was built with. Nothing is cut, so the payload has no
    `cdc_suspects_truncated` or `cdc_suspects_omitted`, and the counts are
    those of the capped one. It reads SQLite as the build's clock summary
    does, never loading the whole graph, and takes about as long. A cut
    `query cdc` names the option in its `listing ...` line.
  - **Which entries a cut list keeps (#217).** Cut by name, one busy clock
    pair could fill the 50 entries and push every crossing of another pair
    out. So the tiers above are filled in order, and in the tier where the
    cap falls the entries are picked round-robin over (clock pair, reason)
    groups: the first entry of every group, then the second, and so on. The
    pair is the entry's first `clock_pairs` key (or its own
    `driver_domain -> reader_domain`), the reason its `why` (its synchronizer
    kind when it has one). Groups that occur under a configured `[build].top`
    go first in each round (as for `clock_pairs`, #204), then by pair and
    reason; inside a group, by signal name. With one launch process per
    group, whenever there are at most 50 groups, each has an entry listed
    (but see #234 below). The picked entries are listed in the
    order above, and a list that is not cut is exactly what it was. A cut
    list also gets `cdc_suspects_omitted` (`cdc_suppressed_omitted`) when
    unsynchronized entries were left out: how many per group,
    `{"soc_top.core_clk -> soc_top.cpu_clk: no_synchronizer": 12}`, first 50
    groups; `query cdc` prints it under the count. Synchronized entries and
    not-counted alternatives left out are not broken down
    (`cdc_group_count` / `unsynchronized_group_count` count them).
  - **One wide launch process cannot crowd the list (#234).** A group is
    a clock pair as the tops name it, so one launching register seen under
    many tops (an MBIST controller under three testbenches and the SoC, a
    harness shift register) is many groups, and inside one pair its
    crossings could sort ahead of another launcher's by name: on the
    validation SoC `timer_irq` and `sw_rst_n` fell out that way. So in the
    tier where the cap falls, each next entry is the one whose launch
    process (`driver_id`) has been listed least, then whose (clock pair,
    reason) group has been listed least; ties go as above (configured-top
    groups, pair and reason, signal name). Every launch process gets an
    entry before any gets a second, and a launcher's further entries go to
    its pairs listed least, so a launcher that crosses into several pairs
    still spreads over them. With a single launch process this is exactly
    the round-robin above. A group can now go unlisted while there are
    fewer than 50 groups, when its only launcher already fills its share
    with other groups; `cdc_suspects_omitted` still counts it.
  - **Default-valued keys are left out (#207).** The payload is read whole
    into an assistant's context, so an entry omits a key that holds its
    default: in `cdc_suspects` / `cdc_suppressed`, absent `scope` and
    `conditional` mean `null` and absent `declared_safe` means `false` (every
    `cdc_suppressed` entry has `declared_safe: true`); in `domains`, absent
    `collapsed` means `false`, absent `instance_count` / `instances` mean `0`
    / `[]` (an ordinary net; also inside a folded entry's `declarations`),
    and absent `aliases` means `[clock]` (the net goes by no other name). `synchronizer: null` is a verdict and is always
    present. Read these with a default (`entry.get("scope")`).
  - A formal that binds different nets only in **different top-level units**
    (one DUT under several testbenches, each on its own clock) is *not* a
    collapse: no single elaboration contains two of those nets, so the merge
    hides nothing and the DUT is not copied per testbench.
    This is judged over the whole merged domain, not one port at a time: a
    testbench that ties a DUT's two clock ports to its one clock, while the
    real top drives them from two clocks, would otherwise chain the top's two
    clocks into one domain. That case is expanded per instance like any other
    collapse.
  - <a id="cdc-shared-clock-buffer"></a>**A module on a clock in one instance and on data in
    another (#658)** is a collapse, too, where the one on data has no plain net on its
    ports: `bf u1(.i(clk), .o(k)); bf u2(.i(a_q & e), .o(v[0]));`. It is expanded per
    instance, so the crossing in `v[0]` is listed. If `k` clocks nothing itself, but only
    goes into a clock gate or mux, the module stays one for both, and `clock_capped_count`
    tells of the crossing (above).
  - What the expansion cannot resolve stays **`cdc_analysis: "degraded"`**:
    the domain is marked `collapsed` and the port and nets are listed in
    `alias_collapses`, and **`cdc_suspect_count` is then a lower bound, not a
    clean bill of health.** That happens when a module's expansion exceeds
    4096 instance paths or 16 levels — in practice a recursive
    instantiation, whose generate condition the syntactic tier does not
    evaluate. `"complete"` means every collapse site was resolved and no
    process was skipped (next item).
  - **Which edge term is the clock (#212).** With one edge term in an
    `always` sensitivity list, it is the clock. With several, structure
    decides first: the terms the outermost `if` / `else if` chain tests in
    the async-reset form — `if (!x)`, `if (~x)`, `if (x)`, `if (x == 1'b0)`,
    `if (x == 0)`, parenthesised or inside `begin`/`end` — are asynchronous
    resets (or sets), `RESETS` at 1.0 with `evidence: "reset_test"`, and the
    term never tested is the clock. <a id="cdc-reset-bits"></a>A term can be a part
    of a net (#622): `negedge r_q[0]` with `if (!r_q[0])`, `r_q[i]` or `s.a` is
    a reset like a one-bit net, and its `RESETS` edge says `part: true`. The other
    bits of `r_q` stay data: a condition on them counts, and they hand their clock
    domain on through logic. The graph has one net per vector, so a bus whose bits
    are synchronized resets of different clocks is listed in `rdc_crossings` when
    one bit of it resets a flop, though each bit may go to its own clock. Reset-like names are the fallback
    (`evidence: "sensitivity"`): `rst`/`reset`/`clr`/`clear` with polarity,
    `sync` and direction suffixes, and one free word before a polarity
    suffix (`rst_tck_n`, `rst_a_n`, `rst_core_n`, `rst_sys_n_i`), while
    `rst_count` and `reset_value` (no polarity suffix) stay data. Bus-protocol
    resets carry the bus's letter in front (#226): `aresetn`/`areset`,
    `s_axi_aresetn`, and — with a polarity suffix, since `preset` is an
    ordinary word — `presetn`, `preset_n`, `prst_n`, `hresetn`, `hrst_n`
    (`preset`, `preset_val`, `hreset` stay data). The same rule is the only
    evidence for a *synchronous* reset (`if (!presetn)` in
    `always_ff @(posedge pclk)`, `RESETS` at 0.4 with `evidence: "name"`): a
    reset it misses is recorded as a data condition of the process, and logic
    driving it carries a clock domain into it as into data, so a reset
    combined two processes from a register in another domain was reported as
    a crossing (a recognised reset net takes a domain through one process at
    most, #213). Structure
    is ignored when the chain tests *every* edge term (that is not the
    template and would leave no clock). A reset misread as a clock used to
    make every process it reset look multi-clock and silently drop out of
    the CDC analysis, and the reset net was exempt as "a clock net".
    VHDL processes are not affected: their clock comes from
    [the edge they test](#vhdl-process-clock), never from the sensitivity list, and the
    wider name rule only adds name-heuristic `RESETS` there.
  - <a id="cdc-clock-by-use"></a>**The clock is the edge the body does not read (#631).** Where
    names and plain tests leave no single clock, the body decides: of the edges, a flop reads
    all but its clock. So `en_q` is an asynchronous control (`RESETS` with `evidence:
    "body_read"`) and `clk` the clock in `always_ff @(posedge clk or negedge en_q)` with
    `if (!en_q || x)`, `if ((en_q) == 1'b0)`, `q <= en_q ? d : 1'b0;`, `case (en_q)` or
    `q <= d; if (!en_q) q <= 0;`, also through a function or task the module declares. The
    same rule finds a clock with a reset-like name (`posedge clr`) that the body does not read,
    if it reads the other edge. A body that waits (`#5;`, `@(posedge x)`, `wait`) or drives
    nothing is no flop, and its edges stay as they are.
    If no edge or several are not read, the clock is not clear: nothing
    into or out of the process is listed, and the build says so in one warning
    for all such processes, with the place of the first 5 (`top.sv:18 (a or b)`).
  - **Skipped processes: `cdc_analysis: "partial"` (#212).** A process still
    clocked by two or more domains (two real clocks in one sensitivity list,
    or two terms neither structure nor name can tell apart) has no single
    domain, so the CDC analysis skips it: nothing it drives or reads is
    checked. The payload then says `"partial"` and adds
    `ambiguous_process_count` (exact, counted once per process, not per
    instance path) and `ambiguous_processes`, the first 5 by name as
    `{process, clocks}` (`{"process": "y.always@2", "clocks": ["clk_a",
    "clk_b"]}`); both keys are absent when nothing was skipped.
    `cdc_suspect_count` is then a lower bound; `query cdc` prints a warning
    naming them and `mental_model` adds a trust warning. `"degraded"` wins
    over `"partial"` when both apply.
  - **Reset groups** (`query reset-tree`, #201) go through the same
    resolution, with the `RESETS` targets as the roots: a module instantiated
    on two resets is analysed per instance, a testbench tying two reset ports
    does not merge the real top's resets, and a whole-net `assign rst_o =
    rst_i;` joins its two nets when one of them is on a reset path (not in an
    `if`/`case` generate branch, an `` `ifdef `` alternative, or a module only
    instantiated in one; a copy on a reset path never merges clocks, which
    have their own view). Each group lists real `process_ids` (a per-instance
    copy of a process is reported as the process); a group is headed by the
    net it resolved to. A reset net *declared inside* a module analysed per
    instance is one group per instance path; copies that report identically
    are one entry with `instance_count` and up to 4 `instances`, as for clock
    domains (0 and `[]` for an ordinary net). What the expansion cannot
    separate keeps the `collapsed` flag. The text report adds a `declared:`
    line when several groups share a name (`rst_n` under each testbench) or
    the group lists instances.
- **Power domains** (`query power-domains`, UPF M10) list each
  `create_power_domain` with its resolved element instances and its
  isolation/retention strategies — the power-intent analogue of the
  clock-domain report. A `.upf` element the design lacks (or the `.`
  design-root element) is reported unresolved rather than invented. An element is
  written as an instance is in SDC: `u1[0]` or `u1[*]` for an instance array (`u1`
  names none of its instances), `g[0].w` or `g[0]/w` in a generate loop (#528). It
  starts below the top-level unit, so `top/u2` is unresolved; write `u2`.
- **Protocols** (`query protocols`, #170) are recognised from port-name
  families, never from behaviour: `axi`/`axi-lite` (the `aw`/`w`/`b`/`ar`/`r`
  channels sharing a prefix, `axi` when burst/ID signals are present), `apb`
  (`psel`/`penable`/…), `ahb` (`htrans`/`haddr`/…) and `valid-ready` pairs
  with opposite directions (AXI-Stream lands here). Each group becomes a
  `PROTOCOL` node with a `SPEAKS_PROTOCOL` edge from its unit; the role comes
  from directions (`awvalid`/`psel`/`htrans` out ⇒ master, `valid` out ⇒
  source). Confidence: **0.4** partial (required signals missing, or handshake
  directions unknown), **0.6** the complete required-signal set, **0.8**
  complete *and* confirmed by a declared SV `modport` that lists every member
  with consistent directions (an interface's per-modport roles are in
  `modports`). A name of a modport has the direction that it has in the compile that reads the
  modport; one that only a skipped `` `ifdef `` branch has is kept, but no name continues its direction (#541). `_i`/`_o`/`_in`/`_out` suffixes and `i_`/`o_` prefixes are
  ignored. Not modelled: a module whose port is an interface *type*
  (`axi_if.master m`) — follow the interface's own `PROTOCOL` node — and any
  protocol whose signals do not follow these names.
- **Subsystems** (`query subsystems`, #171) are the design's organizing layer,
  derived from the **hierarchy**: every direct child instance of a top-level
  module/entity (VHDL: of its architectures) is a subsystem `top/instance`,
  sized by its sub-tree — `unit_count` distinct units, `instance_count`
  elaborated instances, `depth`. Relations between siblings of one top:
  `connected` (their port bindings reference the same parent data net),
  `shared_clock` / `shared_reset` (the same parent net, classified as a clock
  or reset by its alias root in the clock / reset report's resolved aliasing,
  #201 — per instance, copies followed; a clock wins), and `shared_protocol` (both
  units speak the same protocol family). An instance in a header that several
  files include in a module of the same name is a subsystem of each of them
  (#557, #512). `weight` is the number of shared nets
  or families; each piece of evidence takes the **min** confidence of the edges
  it comes from (a named binding 1.0, a `.*` binding capped at 0.8, protocols
  0.4/0.6/0.8) and the relation reports the **strongest** evidence. A net
  shared by more than 64 siblings is global plumbing and is counted in
  `high_fanout_skipped` rather than expanded pairwise. Not Louvain: community
  detection (`metrics --communities`) is order-sensitive across NetworkX
  versions, while this report is persisted and byte-identical between `build`
  and `update`. Relations stop at the top's direct children (a net shared deep
  inside two subsystems is not seen), and a `collapsed` clock alias (see above)
  can misclassify which bound nets are clocks.
- **`lint` always exits 0**; it is a report, not a gate. Signal-level
  checks skip files with parse errors and implicit-net stubs so a finding
  is worth reading; confidences below 1.0 mark heuristics.
- **`metrics`** computes fan-in/fan-out and betweenness centrality on the
  module-level instantiation projection; `--limit/-n` caps the listing,
  `--communities` adds Louvain community (subsystem) suggestions.

## Waiving lint findings

Known-benign findings (an intentional open port, a module only a future
top instantiates, a signal driven through a construct the graph does not
model) can be waived so the remaining report stays worth reading. Waivers
live in `hdl-kgraph.toml` — discovered from the build root, `--config PATH`
/ `--no-config` override — or in extra files passed with `--waiver-file`:

```toml
[[lint.waivers]]
check  = "open-port"             # required: exact check name
name   = "soc_top.u_dbg"         # glob on the finding name
reason = "debug port, tied off"  # required: the reviewable justification

[[lint.waivers]]
check  = "unconnected-port"
module = "fifo_*"                # glob on the owning module: one waiver
reason = "status outputs unused" # covers every instantiation
```

- `check` plus at least one of `name`/`module`/`file` is required; all
  given criteria must match. `reason` is mandatory — a waiver is a
  reviewed decision, not a mute button.
- `name` and `module` are case-sensitive globs (like `tools search-nodes`); a
  dotted `name` pattern matches the qualified name, a plain one the last
  segment. `file` globs the root-relative path, like `[build].exclude`.
- An index in a `name` or `module` pattern is no character class (#527):
  brackets that hold only a number, a range or `*` (`u1[0]*`, `u1[10]*`,
  `u1[3:0]`, `u1[*]`) do not match `u10`. A finding carries no index (`top.u2`
  stands for every element of `leaf u2 [1:0]`), so such a waiver matches
  nothing and is reported stale; write `top.u2`. Only an escaped name that holds
  the brackets (`\u1[0]`) matches. `[0-9]`, `[!9]` and `[ab]` stay classes: for
  `u1_rx` and `u2_rx` write `u[1-2]_rx`, not `u[12]_rx`, which an SDC name may use.
  In a `file` pattern each bracket is a class.
- Waived findings are dropped from the report; the footer counts them
  (`3 finding(s), 2 waived`) and `--show-waived` lists them with reasons.
  `--json` returns `{"findings", "waived", "unused_waivers", "counts"}`.
- A waiver that matches nothing is reported stale on stderr (the exit
  code stays 0), so waiver lists do not rot as the design evolves.

`lint` also honors `[build].top` from the config as `--top` exemptions
for `dead-module` (CLI flags are additive).

## Visualization

`visualize` writes a single self-contained HTML file — D3 is vendored and
the graph data embedded, so it opens air-gapped and can be attached to a
review or bug report as-is. The page opens on a collapsible hierarchy view;
a second tab is a force-directed graph with node-kind / edge-kind / community
filters and a "colour by community" toggle (Louvain subsystems). Searching by
name highlights the matched node, its neighbors out to the chosen number of
relationship hops (the "hops" selector next to the search box, default 1), and
the relationship lines between them, dimming the rest of the graph so a node's
local context stands out.

- The default payload is the module-level projection, which stays
  responsive on large designs; `--full` embeds every node and edge.
- `--top NAME` roots the hierarchy view at a module (an unknown name is an
  error, like `tree`).
- `--title TEXT` sets the page title (defaults to the build root's name);
  `--open` launches the result in a browser after writing it.
- `--layout auto|live|static` (default `auto`) picks the layout tier: `live`
  runs the in-browser force simulation, `static` ships precomputed coordinates
  so the graph view paints without a client-side freeze (needs the `[layout]`
  extra — `pip install 'hdl-kgraph[layout]'`), and `auto` routes by graph size.
  A missing `[layout]` extra falls back to `live`, never an error.
- `--kinds KIND` / `--exclude-kinds KIND` (both repeatable) restrict the plot to
  the node kinds of interest *before* the layout is solved, so positions are
  computed over the smaller graph for a more compact view — e.g.
  `--kinds module --kinds instance` or `--exclude-kinds signal --exclude-kinds port`.
  Edges to a dropped node fall away with it. Most useful with `--full` (the
  default projection is already module-level); an unknown kind is an error that
  lists the valid kinds.
- `--collapse` shows one supernode per subsystem (Louvain community) instead of
  every unit; double-click a supernode in the browser to expand it in place, and
  searching auto-expands the subsystem(s) containing a match. Adding `--full`
  makes it two-level — communities of units, each expandable to its leaf nodes.
- Large payloads are gzip-compressed inline automatically (decoded in the
  browser via `DecompressionStream`); small graphs stay plain JSON.
- A payload still past the inline size limit *after compression* is refused
  with guidance (drop `--full`, narrow with `--top`, or `export`);
  `--force-inline` writes it anyway.
- Scaling strategy for very large designs: [viz-scalability.md](../scale/viz-scalability.md).

`export` is the escape hatch for designs too large for the inline HTML
artifact: `--format graphml|gexf|json` writes the graph for Gephi
(OpenOrd/ForceAtlas2) or Cytoscape, which handle graphs the browser cannot.
Enums, the line span, and free-form `attrs` are flattened to scalar
attributes (`attrs` is serialized to JSON as an `attrs_json` string —
non-JSON values are stringified via `json.dumps(..., default=str)`).
