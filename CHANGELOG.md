# Changelog

All notable changes to **hdl-kgraph** are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
As of `1.0`, the public CLI and graph schema are stable: breaking changes bump
the major version, and schema changes ship with a migration.

## [Unreleased]

### Added

- **`[rdc] implies` declares reset order (#823).** A reset-domain data path from a flop under
  `rst_a_n` to one of the same clock under `rst_b_n` was listed whenever the design did not show
  `rst_a_n` asserting `rst_b_n`, as when both are ports. `[rdc] implies = [["rst_a_n", "rst_b_n"]]`
  declares that it does: that direction is not listed (counted in `rdc_data_implied_count`, which
  `query rdc` prints), the other still is, pairs chain, and a register under `rst_b_n` can qualify a
  path out of `rst_a_n`. A pattern that matches no net is a build warning and an `unmatched_names`
  entry. Stored in the `rdc_implies` meta key; `update` recomputes the summaries when it changes
  and `merge` unions it. No schema or IR version change.
- **RDC data paths name a qualifier (#823).** A reset-domain data path whose reader loads under an
  enable that a register of the same clock, reset by the source reset, drives (`if (en_a) q <= a;`)
  is held off while that reset asserts. Its `rdc_data_crossings` entry now ends with `qualifier`
  (the enable register's net) and `query rdc` marks it `[qualified by ...]`. It stays listed and
  counted for review: which assignment the condition guards, and the reset value, are not checked.
- **`[cdc] clock_cells` for library clock cells with no body (#819).** An ICG or clock buffer
  instantiated as an unresolved library cell made its output a clock domain of its own, and every
  path between it and its input clock was listed as a crossing, because a cell name is not
  evidence. `clock_cells = [{ cell = "ICG_*", clock_in = "CK", clock_out = "Q" }]` declares such
  cells: an instance with no body whose two pins are connected by name passes its input clock, as a
  clock gate does, and is listed in that domain's `gated`. An entry that passes no clock is a build
  warning and an `unmatched_names` entry. Stored in the `cdc_clock_cells` meta key; `update`
  recomputes the summaries when it changes and `merge` unions it. No schema or IR version change.
- **CDC entries name their source and destination registers (#824).** A CDC row named the net
  read at the destination and the launching process, so with logic between them the registers
  were not in it, and triage per register pair was hard. Each entry now lists
  `source_registers` (the launch clock's registers whose values reach the crossing, through
  combinational logic) and `destination_registers` (those the reader loads from it, per
  assignment), appended last and present only when known; `query cdc` prints them on a
  `registers:` line, and `query cdc --by-destination` lists one finding per destination register
  with every source register that reaches it. No schema or IR version change.
- **RDC: data paths between flops of one clock under different asynchronous resets (#823).**
  `query rdc` said `no reset-domain crossings found` for a register under `rst_a_n` read by one of
  the same clock under `rst_b_n`, the usual reset-domain-crossing check. It now lists each such pair
  (`rdc_data_crossings` in the `clock_domains` payload, present only when one is found), unless the
  source reset also asserts the reader's: through combinational logic or a reset synchronizer it
  drives.
- **`[cdc] quasi_static` for registers that are stable but not constant (#827).** `[cdc] static`
  ties a net to 0, so for a configuration register that is written rarely the logic it selects
  was read as if it were 0 and a real crossing behind it was not listed. `quasi_static = [...]`
  takes the same patterns but ties nothing: an unsynchronized crossing on the register itself is
  listed with `quasi_static: true`, counted in `quasi_static_count` and not in
  `unsynchronized_count`, and `query cdc` marks it `[quasi-static]`; every other crossing reads
  as without it. A pattern that names no net is a build warning. Stored in the `cdc_quasi_static`
  meta key; `update` recomputes the summaries when it changes and `merge` unions it. No schema or
  IR version change.
- **`[cdc] reset_reads = "rdc"` leaves a reset-only read to the RDC view (#820).** A reset launched
  in `clka` that resets `clkb` flops (`always @(posedge clkb or negedge rst_a_n) if (!rst_a_n) ...`)
  is listed as an unsynchronized `clka -> clkb` CDC crossing once per process it resets, as well as
  in `query rdc`. That stays the default (`"cdc"`); with `reset_reads = "rdc"` it is only in `query
  rdc`. It stays a CDC crossing where the process also reads the net as data, where the reset is
  synchronous, and where pass 1 finds the reset by name only (a VHDL `process (clk, rst_n)`), which
  the RDC view does not report. Stored in the `cdc_reset_reads` meta key; `update` recomputes the
  summaries when it changes, and `merge` carries it. No schema or IR version change.
- **`query cdc --all` lists every crossing (#825).** `query cdc` answers from the stored summary,
  which keeps 50 entries, and there was no way to get the rest short of loading the graph and
  calling `cdc_report`. `--all` (also with `--json`) computes the summary again from the database
  with the settings it was built with, uncapped, without a full graph load. A cut list now names the
  option: ``listing 50 crossing(s), spread over clock pairs (`query cdc --all` lists every one)``. No
  schema or payload change.
- **`set_input_delay -clock` launches the input port in that clock (#822).** A flop of another
  clock reading a primary input was no crossing, since nothing in the design launched the port.
  With `set_input_delay 1 -clock CB [get_ports din]` the port is now in `CB`'s domain, so a `clka`
  flop reading it is an unsynchronized crossing and a synchronizer on it is found. The clock must be
  one known clock (`CB`, `{CB}`, `[get_clocks CB]`) and the port an input. No schema or IR version
  change; needs a rebuild, which `update` does.
- **A warning where a macro picks a clock and another build has another text of it.** With
  `` `define CAP clk_b `` and `` `define CAP clk_a `` under `` `ifdef FPGA ``, ``@(posedge `CAP)`` is
  read as `clk_b` (#511), and a crossing that only the FPGA build has was missing without a word.
  `build`, `update`, `query cdc`, `query rdc` and `query clock-domains` now name the place, both
  clocks and the build (`` `CAP: clk_b here, clk_a with FPGA ``); so does the `clock_domains`
  payload, in `macro_clocks`. The clocks and crossings stay as they are. No schema or IR version
  change; needs a rebuild, which `update` does.

### Changed

- **`build` and `update` are faster: the clock analyses read the graph once (#793).** Most of the
  time of a build went to asking the same graph the same questions again: every edge of some kinds,
  the ports of a module, the copies of a net that an SDC path names, what a bit is made of. Each is
  now answered once while the analyses run. On a design of 18,000 nodes the analyses take about half
  the time in a build (42.6 s before, 21.7 s now) and about a quarter less in an `update` (35.2 s
  before, 26.0 s now). The results are the same to the byte. No schema or IR version change.
- **`port_map` and `tools port-map` answer with one line for each port, parameter and connection
  (#182). Breaking for a script that reads the records: add `--verbose` (`verbose=true` for the MCP
  tool).** `"input logic [7:0] d"`, `"WIDTH=8"` and `".d(a_q)"` take the place of a JSON object each.
  The records cost more tokens than reading the module's file (`bench context`: 33.7% more for
  `apb4_register_bank`); the lines cost 83.4% less than that. `--verbose` prints what was printed
  before, unchanged. No schema or IR version change, and no rebuild.
- **An expression in a VHDL port map is judged like an assignment in front of the instance
  (#803).** `u : sync port map (d => not a_q)`, `d => to_x01(a_q)` and `d => v(K)` with a constant
  `K` read `n_flop`, and `d => a_q and e`, `d => v(i)` and `d => f(a_q)` read `logic_before_sync`;
  all of them read `unknown`. A crossing from a signal of a package that is named with its library
  in such an expression (`d => not work.pk.s`, `d => work.pk.v(1)`) was missing. No schema or IR
  version change; needs a rebuild, which `update` does.
- **`attribute ASYNC_REG of s1 : signal is "TRUE";` in VHDL is a hint for a synchronizer, as the
  attribute in SystemVerilog is (#802).** So is every other attribute with `sync` or `cdc` in its
  name. A first stage that feeds several flops reads `n_flop` with it, not `logic_in_chain`. The
  attributes are in the node of the signal, as for SystemVerilog. No schema or IR version change;
  needs a rebuild, which `update` does.
- **A value that goes through a variable of a clocked SystemVerilog process is no logic (#801).**
  `automatic logic v; v = a_q; s1 <= v; s2 <= s1;` read `logic_in_chain`; it is an `n_flop`, as with a
  `v` of the module. A variable that is also used in a condition, an index, a loop or a call, or that
  may hold a value of an earlier edge, counts as logic, as before. No schema or IR version change;
  needs a rebuild, which `update` does.
- **A gray code that is written with a concatenation is recognized (#800).** A correct pointer behind
  `gray <= bin ^ {1'b0, bin[3:1]}` or `gray <= {bin[3], bin[3:1] ^ bin[2:0]}` read
  `multi_bit_n_flop`; it is `gray` now, as behind `bin ^ (bin >> 1)`. A vector whose range the tool
  does not see at the declaration (a `typedef`) stays as it was in the first form. No schema or IR
  version change; needs a rebuild, which `update` does.
- **A synchronizer in a VHDL process is recognized by its structure (#796).** The tool recorded
  nothing of what a VHDL process loads its registers with. So two correct flops read `unknown`, or
  `n_flop` with a confidence of 0.6 if they had a name like `sync` or `meta`, and logic in front of or
  between them was not found. VHDL processes and concurrent assignments, with variables, loops,
  shift registers and aggregates, are now judged like `always_ff`, `always_comb` and `assign`.
  Names no longer count where the structure is known: one flop called `d_sync` is
  `no_synchronizer`. Crossings that are false go where a combinational process gives the bits of a
  vector different sources, also in a loop, and behind a constant bit (`v <= a & '0';`). A process
  that is not understood (a call of a procedure, a variable that is a stage itself) stays `unknown`.
  A comment
  between two parts of a VHDL statement no longer matters: one behind `rising_edge` hid the
  crossing. No schema or IR version change; needs a rebuild, which `update` does.
- **The iterations of a `for` or `foreach` loop in a SystemVerilog process are told apart, and a
  constant bit is no crossing (#797, #798). False crossings go.** Behind
  `for (int i = 0; i < 4; i++) begin m[i] = a[i]; m[i+4] = b[i]; end`, each bit of `m` counted as made
  of all of `a` and `b`, so a flop on the clock of `b` that reads `m[5]` was listed as a crossing from
  the clock of `a`. The same went for a generate loop with a step other than 1 (`i += 2`). A flop
  that reads `w[0]` behind `assign w = {a, 1'b0};` was listed, too, and so was one behind
  `assign w[0] = 1'b0;`. `{3{1'b0}}` counts as three constants. A bit whose source is not known
  keeps its row. No schema or IR version change; needs a rebuild, which `update` does.
- **VHDL bits are told apart behind a constant, a variable or a loop parameter, and records and
  aggregates are copied part by part (#664). False crossings go.** A flop that read `v(K)` with a
  `constant K`, `v(16#1#)`, `v(v'high)`, `v(n)` with a variable that is set to a constant, or `v(k)`
  in `for k in 0 to 1 loop` counted as a reader of all of `v`, and so did one behind
  `w <= (1 => b, 0 => a);`, `(b, a) <= v;` or a record `t <= s;`. Each now crosses only from the bits
  or fields that it reads. So does the member of a `struct` without a `typedef` in a copy in
  SystemVerilog. Where a value is not certain, the whole net counts as before. A `union`, and two
  `` `ifdef `` branches that connect two bits of one net to a port, stay as they were. No schema or
  IR version change; needs a rebuild, which `update` does.
- **A VHDL port map that connects a port by its elements or through a conversion is followed
  (#789). Crossings that were hidden come back.** `port map (d(0) => a, d(1) => b)`, `d.x => a`
  for a record and `std_logic_vector(q) => v` named no port for the tool, so the nets were
  connected to nothing and `query cdc` said `no CDC suspects found`. The elements of a port now
  make one connection (`b & a`), and are told apart as bits. The value of a generic by position
  (`entity work.x generic map (1)`) is known now, too. No schema or IR version change; needs a
  rebuild, which `update` does.
- **The bits and record fields of VHDL nets are told apart (#664).** A process that reads `v(0)` got
  a crossing from the clock of `v(1)`, too; so did one that reads `r.a` of a record with `r.b` on
  another clock. Such false rows are gone, in processes, concurrent assignments and port maps, and
  behind copies (`w <= b & a;`). `v(k)` with a run-time index, a `constant` or a variable still
  means all of `v`. One bit through two flops (`x <= v(1) when rising_edge(cb);`, then `y <= x`) is
  an `n_flop` now, not a `multi_bit_n_flop`, and a second flop on another bit is no second stage.
  A variable of a process is no longer an undeclared net in the graph.
- **A port with a parameter on the right side of its range (`[W:1]`, `[L+W-1:L]`) is read bit by bit
  (#664)**, on data and on a vector of clocks, where the range is the same in all instances.
  No schema or IR version change; both need a rebuild, which `update` does.
- **The SystemVerilog grammar is `tree-sitter-systemverilog` 0.5 (#775), up from 0.3.** The members
  of a struct are told apart in more places: of `(s.b & c)`, `{s.b, c}` and `.i({s.b, c})`, only
  `s.b` counts as read now, not all of `s`, so a false crossing over another member goes. The count
  of `{N{x}}` is no longer read as data. A net named by way of its own module (`top.a`) counts as
  that net in `assign y = top.a;`. The few valid lists that 0.5 rejects and 0.3 did not, such as
  `{{a, pk::K}, c}`, are read all the same. No schema or IR version change; needs a rebuild, which
  `update` does.
- **A statement that the parser cannot read is named where crossings are reported (#774).** Such a
  statement is dropped, and the crossings over the nets that it writes were missing without a word:
  `query cdc` said `no CDC suspects found`. Now the build warns `top.sv: a statement with a syntax
  error is not read, so crossings over these nets may be missing: y (top.sv:8)`, and `query cdc`,
  `query rdc`, `query clock-domains` and `status --errors` repeat it. The `clock_domains` payload
  has the texts in `unread_statements` (first 5, `unread_statement_count` files), present only
  then. SystemVerilog and Verilog only. No schema or IR version change; a database built before
  gets the warnings with the next `build` or `update`.
- **A list with a struct member in the parentheses of an expression is no longer a syntax error
  (#757). Crossings that were hidden come back.** `assign y = ({v[1], s.b} == 2'b11);`, `({y, s.a,
  s.b})`, `(d ? {v[1], s.b} : 2'b0)` and the same in an `always` block, a port connection or an
  assertion are valid, but the grammar rejects them. The whole statement was lost, and `query cdc`
  did not say so. It is now read as with `(s.b)` in place of `s.b`. The text and the columns in the
  graph stay those of the source, and a real syntax error is reported as before. No schema or IR
  version change; needs a rebuild, which `update` does.

- **`` `ifdef `` branches in front of the ports of an instance are followed (#763). Crossings that
  were hidden come back.** With `` `ifdef FAST fast u ( `else slow u ( `endif .c(cb), .d(a)); ``, or
  only the module, `#(...)`, instance name or range in the branches, the build without defines read
  one of the modules, with a warning, and the crossings into the other were missing. It now reads
  what it reads where each branch holds the whole instance. Not followed, with the warning as before:
  such an instance directly in a `case` generate item or a loop without `begin`, a `bind` and a gate.
  No schema version change; needs a rebuild, which `update` does.

- **A macro whose earlier text a branch overrides counts as one with two texts (#771). Crossings that
  were hidden come back.** With `` `define IDX 0 ``, then `` `define IDX 1 `` under `` `ifndef S ``, a
  compile with `S` reads `v[0]` in `` q <= v[`IDX]; ``, but the build without defines looked at `v[1]`
  only, without a warning. All bits count now, as for a text in a skipped branch (#664). In return, a
  macro counts as one text where every compile has it: in the branch that sets it, in a later branch
  of the same condition, and behind a definition that every compile reads, also in the next files.
  That takes false alarms away. A macro that names a whole net keeps the text of the compile without
  defines (#511). No schema or IR version change; needs a rebuild, which `update` does.
- **A macro that a source defines only without another one no longer counts as always defined (#755).
  Crossings that were hidden come back.** With `` `ifndef SYNTHESIS `define USE_MODEL `endif ``, the
  build without defines dropped the `` `else `` of each `` `ifdef USE_MODEL ``, which a compile with
  `SYNTHESIS` reads, and said nothing. It is kept now, at 0.6. A default, the macros of an include
  guard, and a macro that all branches define still decide the test, as does the same condition
  around it. In return, two flops of one module that stand in opposite branches of a macro give no
  row any more if a source defines the macro in front of the module, not only if none does. No
  schema or IR version change; needs a rebuild, which `update` does.
- **A synchronizer in a generate loop may have any index that is another bit in each iteration
  (#773).** `m[g] <= w[3-g]; o[g] <= m[g];` read as `logic_in_chain`, as did `w[N-1-g]`, `w[g+1]`,
  `w[2*g]` and `w[2-2*g+:2]`, and `assign t[g] = w[3-g];` in front of the flops as
  `logic_before_sync`. These are `multi_bit_n_flop` now. An index that two iterations share
  (`w[g/2]`), one out of the range, and one whose value is not the same in all instances stay
  as they were. No schema or IR version change; needs a rebuild, which `update` does.
- **A crossing behind a variable of a combinational process is no longer hidden (#767).** With
  `automatic logic t; t = v[1]; y = t; z = v[2];` in an `always_comb`, the crossing on `y` was missing
  without a warning, as `z` names the same net: nothing said what `t` is made of. Each output now
  gets the nets behind the variables that it uses, also in an index, a condition or the argument of
  a function or task. An output that does not use the variable no longer gets its nets. Variables of
  the same name in two blocks are kept apart, and a net that a variable hides in one block is read
  outside of it. No schema or IR version change; needs a rebuild, which `update` does.
- **A multiplexer whose index is a variable of the process no longer passes as a synchronizer
  (#767).** `g = d[1:0]; s <= w[g]; q <= s;` with `g` declared in the `always_ff` read as
  `multi_bit_n_flop`; it is `UNSYNCHRONIZED(logic_in_chain)`, as with the index in place. Only the
  variable of a `for` loop over constants and a variable that was last set to a constant pick one
  bit. A synchronizer whose first flop, or source, such a variable also takes to other logic is
  no `n_flop`, either. New false alarm: a counter of a `repeat` or `while` loop in an index. No
  schema or IR version change; needs a rebuild, which `update` does.
- **A crossing that only the compile of a skipped `` `ifdef `` branch has is listed again where the
  branches override a parameter with different values (#760, since #539).** With `` `ifdef X .I(0) `else
  .I(1) `endif `` and `q <= d[I]`, only `d[1]` counted as read, so a crossing on `d[0]` was missing
  without a warning. The bits that a unit reads or writes are now those of the values of all branches,
  and of the default if a compile may give no override. An instance that a hierarchical name or an
  SDC object picks by such a value (`u[K].r`, `u[0]` of `u[K:0]`) no longer hides a row, either.
  Whether a synchronizer takes one bit is still judged by the compile without defines. No schema or
  IR version change.
- **Instances that select different bits by a parameter read only these bits (#753). Fewer false
  alarms.** `s <= w[K]` counted as a read of all of `w` as soon as two instances had different values
  of `K`, so a bit of another clock that no instance reads was a crossing. The select now stands for
  the bits of all known values. The rows of a module still stand for all its instances. No schema or
  IR version change.
- **An enable that is one part of a concatenation is judged by that part, also beside a `struct`
  (#765).** With `assign w = {s, y.a, y.b};`, a synchronized request `s` and an enable `w[1]`, the
  crossing that `w[1]` guards was a `handshake`, although `w[1]` is `y.a`. It is
  `UNSYNCHRONIZED(no_synchronizer)` now, as with one `assign` per bit. The members of a `typedef
  struct` are followed through copies and concatenations for that, which also removes the false
  crossings of these forms. Behind a copy whose bits are not known (a `union`, a `struct` without a
  `typedef`), every net in it has to be a synchronized request; that can be a false alarm. No schema
  or IR version change.
- **An enable that is a constant bit of a concatenation is no handshake (#786).** With `assign w =
  {s, 1'b1};` and a synchronized request `s`, the crossing that `if (w[0])` lets through was a
  `handshake`. It is `UNSYNCHRONIZED(no_synchronizer)` now, as with `assign w[0] = 1'b1;`. No
  schema or IR version change.
- **An unsafe crossing behind a copied vector no longer passes as synchronized (#664).** With
  `assign w = v;` (or `~v`, `{v[1], v[0]}`, a module between them), all bits of `w` counted as
  one. New rows appear, as `UNSYNCHRONIZED(no_synchronizer)`:
  - `always_ff @(posedge cb) v[0] <= a;` and `q <= w[1];`: the flop on the other bit was the
    second stage (`n_flop`), although `v[0]` has none.
  - `if (w[1]) q <= data;` with the synchronizer on `v[0]`: the enable was a `handshake`,
    although `w[1]` has nothing to do with the request.

  Behind an assignment that is not followed bit by bit (a `union`,
  a cast), the enable is a `handshake` only if every bit of the
  synchronized net that the assignment reads has a synchronizer. That can be a false alarm.
- **A crossing follows a copied vector bit by bit (#664). Fewer false alarms.** Behind `assign
  v = {b, a};`, `assign w = v;`, `assign {y, x} = v;`, `assign v[1:0] = ~x[1:0];`, or the same in a
  generate loop, in an `always_comb` or on a port (`.d({b, a})`), each bit took the clocks of the whole source. Now `v[0]` is `a` only,
  in the crossings, the resets and the waivers of an SDC file (`waived_launchers`). It needs a
  plain copy, `~` or a concatenation, with the same, known width on both sides; all else keeps
  every source. The members of a `typedef struct` behind a port are told apart as well.
  A process on one clock in a generate loop (`v[g] <= d[g];`) writes and reads the bits of its
  iterations only. So a `set_false_path` on exactly these bits waives its crossing, which stayed
  listed.
  `byte`, `shortint` and `longint` have their own widths; they counted as 32 bits. Where an
  `` `ifdef `` changes a part of the expression, the range or the parameter that says which bits
  (`` {a, `ifdef X b, `endif c} ``), every source stays, too. So it does for an instance whose unit
  or parameters are in such a branch, and where a macro with another text per branch is in there
  (`` x[`IDX] ``). Such a macro in an index or an override hid the crossing of the other branch
  before, too; it is listed now. Not yet: VHDL.
  See [analyses](docs/usage/analyses.md#vector-bits). No schema or IR version change.

- **A loop variable that several processes share is no crossing (#750). Fewer false alarms.** With
  `integer i;` in the module and `for (i = 0; ...; i = i + 1)` in processes on two clocks, `i` was
  listed from each clock to the other, and a synchronizer in such a loop read as logic. A loop sets
  `i` before its process reads it, so it is read like the `i` of `for (int i = 0; ...)`. `i` stays
  listed where a process may read what another left in it, now with `i++`, too, which was no write
  of `i`. No schema or IR version change.

- **A synchronizer on one bit of a vector is judged by what makes that bit (#751). Fewer false
  alarms.** `sy u (cb, w[0], q);` was `logic_before_sync` when a flop of another clock or logic
  makes `w[1]`, or with one `assign` per bit in front of it. Now it is `n_flop`. Logic in front of
  `w[0]` itself still counts. No schema or IR version change.

- **One bit that crosses through a part select is no bus (#752). Fewer false alarms.** `assign t =
  w[1:1];` in front of two flops, and `rx u (cb, w[2:1], r);` where `rx` synchronizes `v[0]` only,
  were `multi_bit_n_flop`, and so was another read of the same bit. Now they are `n_flop`. Two
  bits that cross are still a bus, and so is a net on the way that something not known may read:
  a black box, a hierarchical name, an instance array, an expression on a port. No schema or IR version change.

- **`` `ifdef `` branches inside a statement are followed (#737). Crossings that were hidden come
  back.** The build without defines dropped a skipped branch that is only a part of an expression, a
  condition, the event of a process, the inside of a port connection, or the only statement of a
  process, and its crossings with it: `` always_ff @(posedge cb) q <= `ifdef X a `else d `endif ; ``.
  Each statement is now read once per branch, with `` `ifndef ``, `` `elsif ``, nested and several
  conditionals, also where a branch tests its own macro again (through a header). Such a crossing is
  at 0.6, or has `only_with` if the branch is in an `assign` or a connection. What is still not
  followed (part of the header of a module, more than 8 choices) gives the warning that
  both branches do not parse, which now names the signals and clocks that the branch reads. No schema version change; needs a rebuild, which `update` does.

- **A crossing between two `` `ifdef `` branches that no compile has together is no longer listed
  (#737).** With one flop in the `` `ifdef X `` branch and the other in the `` `else ``, each pair of
  flops had false rows at 0.6, also where the branches hold whole processes. The same goes for reset
  crossings (`query rdc`). The row stays if another register launches it, if a source defines or
  undefines `X`, or if a header is not found.

- **A type parameter has its position among the parameters (#586). Fewer false alarms.** With
  `#(parameter type T = logic, parameter int K = 0)`, `el #(logic, 3)` set `K` to `logic` and `3` to
  nothing. `T` is a PARAMETER node now, with `is_type`, and `K` is 3. The same goes for parameters
  without the keyword: `#(int K = 0)` and the `int K` of `#(parameter int A = 0, int K = 1)` were left
  out. A bit that a parameter selects (`d[K]`) counts as one bit also when an instance gives `K`
  by position. `lint` has no finding for a type. No schema or IR version change.

- **A header that a skipped `` `ifdef `` branch includes keeps the confidence 1.0 where the
  build without defines reads it, too (#537).** With the `` `include `` in a branch of a file
  that compiles first, its modules, connections and crossings were at 0.6, although a later
  file includes it for real, and a filter on the confidence dropped them. Now the copy of the
  selected code counts, whichever comes first. A file that includes a header twice, in two
  branches or in a branch and outside of it, had each module and each crossing twice; now it
  has them once. No schema version change; needs a rebuild, which `update` does.

- **A named parameter override in a skipped `` `ifdef `` branch has the confidence 0.6 (#539).**
  `` `ifdef S .W(4), `else .W(8), `endif `` gave `W` two values at 1.0, and the widths in the
  design followed the last one, whichever branch it is in. The one of the selected code now has
  1.0 and gives the value, as an override by position and a port connection by name do. An
  override that only a skipped branch has, by name or by position, no longer gives a value: the
  compile without defines has the default. The bit that a synchronizer module picks by a
  parameter (`s <= d[K]`) is judged by that value: `n_flop` instead of `multi_bit_n_flop` where
  the override of `K` is in both branches. A `redundant-override` finding has the confidence of
  its override. No schema version change; needs a rebuild, which `update` does.

- **A bit that a constant of a package or of `$unit` selects is one bit (#587). Fewer false
  alarms.** `s <= q[K];` with `import pk::*;` read as a multiplexer (`logic_in_chain`), as `K` was
  taken for a net that nothing declares, and `q[pk::K]` as all of `q` (`multi_bit_n_flop`). Both are
  `n_flop` now, as with a `K` of the module. `K` may be a parameter, a localparam or an enum member,
  also one of the module, and part of an expression, a loop bound or a range. Nets, names that no
  package of the build has and names that two packages have read as before. `q[1]` in one process
  and `q[K]` in another are one bit if `K` is 1. An `update` after a package lost
  a constant, or got one that another file uses, links the whole design. No schema or IR version change.

- **A comment in a SystemVerilog expression or behind an attribute no longer counts as code (#588).
  Fewer false alarms.** `q <= b ^ /* gray */ (b >> 1);` was no gray code, `{s[2:0], /* in */ a}` no
  shift, `q[1 /* ready */]` not one bit, and `(* ASYNC_REG = "TRUE" *) // first stage` in front of
  the next line no attribute. The parser now reads the code as if the comments were not there, so
  parameter defaults and expressions in the graph have none either. No schema or IR version change;
  a database that another version wrote is rebuilt by the next `update`.

- **A bus through one synchronizer module per bit is no longer `n_flop` (#570). More crossings read
  unsynchronized.** A generate loop, an instance array or instances by hand that give each bit
  of a register a synchronizer of one bit were judged by the width of its port. The bits that get
  from a register into one clock now count together: several are `multi_bit_n_flop`, or `gray` with
  a gray code in the register, and the memory of a FIFO with such pointers is `async_fifo`. One bit
  stays `n_flop`. Independent bits of one register, each through a synchronizer of its own, cannot
  be told from a bus and read `multi_bit_n_flop` as well. In turn, one bit that is read in place and
  through a module is an `n_flop` in both places. No schema or IR version change.

- **`.*` no longer connects a port that the instance connects by name (#720). Crossings that were
  hidden come back.** With `dst u (.c(ca), .*);` in a module that has a net `c`, `ca` and `c` were
  one net, so no crossing between the two clocks was listed, with no warning; and `.data(a), .*`
  gave `a` the crossings of `data`. As in IEEE 1800 §23.3.2.4 the `.*` now leaves such ports out,
  in either order: clocks, resets, data, instance arrays and interface ports, and `.c()` stays
  open. Where the connection by name is in an `` `ifdef `` branch, the `.*` connects the port
  in the compiles without it, and the crossings of each are listed (`only_with`). No schema or IR
  version change.

- **A crossing no longer has the register of another instance as its driver (#723). A few rows
  change or go.** Instances of a module on one clock share the nets at its ports, so a register could
  be listed as the launching one of a net that it reaches in no instance, or two registers of
  one clock domain could make a crossing. The modules on the way are now analysed per instance, as they
  are for two clocks, and the rows of each instance have its own drivers. Uses of a module that are all
  right about their driver stay one entry. No schema or IR version change.

- **`` `ifdef `` branches of a port list may end without a comma, whatever they end with (#735).
  Crossings that were hidden come back.** Where a branch ended in `.name`, `.*` or a plain
  expression and another one followed, or one branch connected by name and the other by position,
  the file did not parse with all branches. The list was then read as in a compile without defines,
  with a warning about the parse only, and the crossings of its other branches were not listed.
  The ports and the parameters of a module header and `#(...)` overrides, whose skipped branches
  were left out in the same way, are read as well.
  Two branches that together make a valid expression (`q` and `.c(c)`) were read as one, with no
  warning at all. No schema or IR version change.

- **A clock net that `` `ifdef `` branches drive differently is analysed in each choice
  (#689). More crossings are listed.** With `assign k = ca;` in a branch that the build
  skips and `assign k = cb;` in the other, a crossing from `k` to `cb` was not listed, with no
  warning. It is listed with `only_with`, as for branches of an instance port, also over
  gates, dividers, buffers in branches, bits of a vector, and for resets. Two buffers in
  two branches that put different clocks on one net made one clock of them, and hid every
  crossing between the two in the whole design, and so did a gate in one branch and an
  assign in the other. Branches that give the net the same clock, such as a clock gate per
  library, cost no second analysis; nor does a cell without contents (a stub with ports
  only) that gets the clock of the other branch. No schema version change; needs a rebuild, which
  `update` does.

- **A crossing that an instance has only with a define is listed beside the one that
  another instance always has (#687).** It was left out. The entry names the instances.

- **A waived register is no longer replaced by one that drives another bit (#722). Fewer false
  crossings are listed.** With `assign w[0] = a0; assign w[1] = a1;` and both flops on one clock,
  `set_false_path -from [get_cells a1_reg]` ended the crossing into a reader of `w[1]`, but it
  came back with the driver `a0`. The same went for the output ports of two instances. Now
  only the registers behind the bits that are read count, for the crossing, for
  `waived_launchers` and for the `sdc_port_waiver` note. Without a waiver nothing changes. No
  schema or IR version change.
- **A glob behind or in the `_reg` of a register name, or in its bits, names the flops that it
  fits (#705). More crossings can be waived.** `get_cells ab_reg*`, `{v_reg[?]}`, `v_reg_*_` and
  `u/a*` matched no net and said so. A pattern now counts as the list of the flop names that it
  fits (`v_reg`, or `v_reg[3]` and `v_reg_3_` for a vector), also for `get_pins {v_reg*/Q}` and
  for `set_case_analysis`: `{w_reg[1?]}` names the bits 10 to 19 only, `ab_reg*` a register
  `ab_reg2` as well. So do the bits of a net (`get_nets {v[?]}`). A cell glob (`u/a*`) still
  names the instances that it fits, too. A clock takes only a glob for a whole register. In turn
  `*_reg[0]` and `*_reg[*]` no longer name one-bit registers, whose flops have no index: they
  waived all of their crossings. No schema or IR version change.

- **The generics of the unit behind a VHDL component are read (#697). More crossings are listed
  where SDC names one iteration of a generate loop.** A value comes from the `generic map` of the
  binding, the instance, the default of the component and that of the entity, in this order; only
  the instance and the entity were read. With `component ge is generic (n : integer := 4)` and an
  entity whose own default is 1, `g : for i in 0 to n - 1 generate` had one iteration, and
  `set_false_path -to u/g[0].f/qr_reg` waived all four without a warning. The names and the order
  of the generics are those of the component; a component configuration that only adds a
  `generic map` or a `port map` counts, too; so does a SystemVerilog module behind the component,
  whose parameters compare in any case. Where the value is not known (the build has no
  declaration of the component, a constant of a package, two configurations that differ), a
  waiver of one iteration waives no other one, and the summary says so
  (`sdc_undecided_false_path`). No schema or IR version change.
- **An unnamed `begin` / `end` that holds only another generate block is part of a path (#690).
  A false path with the wrong name no longer waives.** In `if (1) begin if (1) begin : gg ... end
  end` the outer block was read as a chained `else if`, so `u/gg.a_q_reg` waived and the right
  name, `u/genblk1.gg.a_q_reg`, matched no net. Now it is the other way round, with a warning
  for the wrong name; the same goes for ties, clocks and instances (`genblk1.gg.u`), and for the
  instance paths in the output. A lone `if` or `case` in a `case` item without `begin` / `end`
  adds no block, as in an `else if` (IEEE 1800 §27.5). No schema or IR version change.
- **The other bits of a register of which one bit is a clock are data (#688). More crossings
  are listed.** `always_ff @(posedge g[1]) z <= g[2];` listed nothing, with no warning: all of
  `g` counted as a clock, and a clock read as data is no crossing. `g[2]` is listed now, also
  through ports, in expressions and in VHDL. Reading `g[1]` itself still lists nothing. The bits
  of a counter that are read on a clock made of another bit become rows; a
  `create_generated_clock ... -divide_by 1` or `[cdc] same_clock` says that they are one clock. The
  clock is named `g[1]` instead of `g`, or like a port that it is connected to. A flop on
  `g[1]` no longer makes `s` in `assign g[1] = s;` a driver of the other bits, which gave false
  rows. No schema version change; VHDL needs a rebuild, which `update` does.
- **`query cdc` and `query rdc` say what to write in place of a register's cell or input pin
  (#414).** For `set_case_analysis 0 [get_pins sel_reg/D]`, or a clock on `div_reg/CK` or on a
  cell, the build warning named the output pin to use, but the note said only that the object
  matches no net. The JSON is unchanged.
- **The note on a false path that the graph cannot match gives the right reason in two more cases
  (#590).** When a module has too many instances to be analysed one by one (more than 4096), or when
  the bits a crossing takes are not known, the warning and the note of `query cdc` listed three other
  reasons. Each now has a text of its own, and the `sdc_undecided_false_path` entry has a `reason`
  (`instances` or `bits`), last. The other texts are unchanged. No schema or IR version change.
- **The note on a false path that ends at a pin of an instance says what to write in more cases
  (#430).** `-to [get_pins u/cb]` on a clock pin waived nothing without a word: it now has a
  `sdc_pin_direction` entry and a warning, and both roles name the SDC clock (`clocks`) and the flops.
  A flop behind plain copies or inversions (`assign q = q_int;`) is found, one in a generate block is
  named with its block, and several flops are all named (`flops`). A flop is named only when it
  launches or captures a crossing in that instance. No crossing is waived or listed that was not
  before, and there is no schema or IR version change.

- **A VHDL instance that connects by position goes by the ports of its component (#696). More
  crossings are listed.** With `component ea is port (d, ck : ...)` and `u : ea port map (a, cb,
  q)`, the order of the entity counted: where that is `(ck, d, q)`, `cb` ended at `d` and the
  clock was `a`, so the crossing was missing without a warning. Now the position gives the port
  of the component, and its name, or the `port map` of the binding, that of the entity or
  SystemVerilog module. The component may be in the architecture, a block, the entity or a
  package that is used or named (`work.pk.ea`). If the build does not hold it, the order of the
  entity counts as before. A `use` clause inside an architecture is of that unit; it was taken
  for the next one. No schema or IR version change.

- **A VHDL object alias is a second name of its object (#691). More crossings are listed.**
  With `alias x : std_logic is q;`, `x` was a net of its own: a register written as `q` and
  read as `x`, or the other way round, had no reader, and its crossing was missing without a
  warning. Now `x` is read as `q`, in every declarative region, also for ports, clocks and
  resets, for a part of a net (`v(1)`, `v(6 downto 3)` with a numbering of its own), for an
  alias of an alias, and for an alias of an entity or package in another file. A crossing that
  was listed as `x` is listed as `q`, and an SDC path has to name `q`. New warnings say where
  the elements of an alias are not certain. Aliases of types, subprograms and external names
  are as before. See [analyses](docs/usage/analyses.md#vhdl-object-aliases). No schema or IR
  version change.

- **Every way to bind a VHDL component to an entity is read (#686). More crossings are
  listed.** With `for all : leaf_c use entity work.leaf_e;` in the architecture, a block
  configuration `for g` inside that of the architecture, or `use configuration work.cl`, the
  instance had no entity: every crossing into it was missing, without a warning. Now these
  bind it, by label, list, `all` and `others`, also inside the configuration of an instance.
  A configuration declaration comes before a specification, and both are for the instances of
  their own block. The ports that a binding renames (`port map (cb => clk)`), `u : component
  leaf_c`, `work.pkg.leaf_c`, alternative labels (`for g(alt)`) and `use open` are read, too.
  Where iterations (`for g(0)`) or two configurations bind an instance to different entities,
  it has them all, at confidence 0.6; before, the first configuration won. An instance in a
  generate statement whose component has the name of an entity is bound to that entity, no
  longer by a component configuration outside the statement. SDC paths follow every
  binding (#480). See [analyses](docs/usage/analyses.md#vhdl-component-bindings). No schema
  or IR version change.

- **A synchronizer whose output is one bit of a vector is judged by what reads that bit
  (#685). More crossings can count as unsynchronized.** With `at u(.d(a), .q(ov[0]));
  at u2(.d(b), .q(ov[1]));` and an `ASYNC_REG` flop in the cell, `u` read `n_flop` although
  `ov[0] & en` follows its first flop. So did any `ASYNC_REG` flop (or one named `*sync*`)
  that feeds a further flop and logic in two processes. Both are `logic_in_chain` now. Without the
  attribute the right one, `u2`, read `logic_in_chain`, and is `n_flop` now. Data loaded
  under `ov[1]` with one flop no longer reads `handshake` because another bit of the vector is
  synchronized. If the bit is not known, the stricter verdict holds. No schema or IR version
  change.

- **A `set_false_path` on some bits of a vector waives those bits only (#692). Crossings that were
  hidden come back.** `-through [get_nets {w[0]}]`, `-from [get_cells {w_reg[0]}]` and the
  synthesis names `w_reg_0_` and `w_0_` waived the crossings of every bit of `w`, with no note.
  Now a crossing is waived when every bit that crosses is named, by one command or by several;
  naming all bits (`{w[*]}`, `{w[1:0]}`, a loop) still equals naming `w`. A crossing that also
  takes another bit stays listed, and the new `sdc_partial_false_path` entry in `unmatched_names`,
  a build warning and a note name the command. Where the bits are not known the command is a
  `sdc_undecided_false_path` entry. An index outside the range of the net matches no net. No
  schema or IR version change.

- **A `set_case_analysis` on one bit of a vector ties that bit only (#693). Crossings that were
  hidden come back.** `set_case_analysis 0 [get_nets {s[3]}]` tied all of `s`: `s ? a_q : e` was
  read as `s == 0`, and with 0 on `v[0]` the crossing of `v[1]` was hidden as well. Now a vector
  is false as a condition only when every bit is tied to 0, by one command or by several, and
  true as soon as one bit is tied to 1; what reads another bit stays a crossing. `[cdc] static`
  with a bit does the same. A tie whose bits are not known (an index out of range, a net whose
  width is not known) ties nothing and says so (`bits_unknown: true` in `unmatched_names`). A
  vector that is not 0 no longer counts as `s == 1'b1`, nor as `~s == 0`. No schema or IR
  version change.

- **Bits of an array of vectors on a port are read in the right order (#632). Crossings that were
  hidden come back.** For `logic [3:0] a [0:3]` the vector's range was taken for the first index
  of `a[1][2]`. With such an array on a port `logic [3:0] v [3:0]`, the crossing of the element
  that is read was hidden, and one that is not read was listed. No schema or IR version change.

- **A `set_case_analysis` value goes on through plain copies and inversions (#428). More
  crossings can be hidden.** With `scan_mode` tied, `assign func_mode = ~scan_mode;` left
  `func_mode` a free select, so the crossing that its mux does not pick stayed listed. The value
  now goes on through an `assign`, an `always_comb` that assigns the net once and under no
  condition, `buf` / `not` and buffer or inverter cells, in chains, but through no other logic and
  no net of more than one bit, nor one on a pin of an instance without source, which may drive
  it. The crossings are counted in `static_suppressed_count` (and
  `rdc_static_suppressed_count`), and `static_derived` names the nets. No schema or IR version change.

- **A Design Compiler bit names a bit of an unpacked array or a named type, and of a net (#589).
  More crossings can be waived.** `get_cells a_q_reg_3_` and `get_pins a_q_reg_3_/Q` named the
  register `a_q` for `logic [3:0] a_q`, but matched no net for `logic a_q [4]` and `t a_q`.
  `get_nets a_q_3_` matched no net for any type. Each now names what `{a_q_reg[3]}` and
  `{a_q[3]}` do: the register in a false path or a clock, the net in a false path. A net called `a_q_3_` still wins, and `logic a_q`
  has no such bit. `set_case_analysis` does not read these new names, as one tied bit would tie
  the whole net where it is a select. No schema or IR version change.

- **Each match of a `get_pins` glob in a false path has its own reading (#431). More crossings
  can be waived, and some are listed again.** Where `u/q` is a port of the instance `u` and `s` a net in it, `set_false_path
  -from [get_clocks a] -to [get_pins {u/[qs]}]` waived nothing, while the list `{u/s u/q}` waived
  the crossing into the flop `s`: every match of the glob was read as a pin on the path. For the
  same reason `-to [get_pins {u/[qm]}]` waived the crossing that the flop `m` launches, which the
  list keeps. Now the glob waives what the list does, also in `-from`. The note on the pin (`sdc_pin_direction`) names
  the pins it is about when the glob matches something else as well: a new last key `pins`, plus
  `pin_count` when there are more than three. No schema or IR version change.

- **SDC names reach a VHDL instance that a configuration binds (#480). More crossings can be
  waived, and more nets tied.** With `for all : leaf_c use entity work.leaf_e`, `u/a_q`
  named the net in `u`, but `{u:a_q}`, `{u:a_q_reg}`, `u_a_q` and `u_a_q_reg` matched no net, and
  so did a path through a bound parent (`top_u/u:a_q`), with a generate index
  (`{g(0)/u/a_q}`), or to a net in a generate block (`{u/gg.a_q}`). They compared the
  component's name with the entity's. Now each names what it names for `u : entity
  work.leaf_e`. The bounds of a generate loop take the generics of such an instance, too. An
  instance that is bound to an entity without a file still matches no net. No schema or IR
  version change.

- **`set_case_analysis` reads a name the same way however Tcl writes it (#481). More nets are
  tied.** `set_case_analysis 0 {p1/sel}` matched no net, while `set_case_analysis 0 p1/sel`
  tied it: a name in braces was read as a port. In Tcl both are the same word, as are
  `"p1/sel"`, `[list p1/sel]` and `$l`. Each now ties what the bare name ties, also with several names
  (`{p1/sel p2/sel}`), a register's output pin, a glob, and a net in a generate block. So
  does a name with escaped brackets (`p1/v\[0\]`, also in a list). A value in braces or quotes (`{0}`)
  tied nothing without a word, and is read now. **A tie can also stop working:** `{scan_mode}` tied
  a port `scan_mode` of a sub-module where the top level has none; as for `scan_mode`, it now
  matches nothing, and the build warns. `set_input_delay` and the other commands read a braced
  name as a port, as before. No schema or IR version change.

- **An SDC clock on a cell is reported (#411).** `create_clock [get_cells p1/div_reg]`
  defined no clock and said nothing, so the false paths of that clock did nothing either.
  The same held for an instance (`[get_cells p1]`), a cell that does not exist, a clock
  (`[get_clocks a]`), `create_generated_clock`, and its `-source`. A clock is defined on
  ports, pins and nets. Now the build warns (`SDC clock 'z' object 'p1/div_reg'
  (c.sdc:5) matches no net; a clock is defined on pins and ports, not a cell: name the
  register's output pin 'p1/div_reg/Q'`), and `unmatched_names` has an `sdc_clock` or
  `sdc_clock_source` entry with `query: "cells"` or `"clocks"`, last. For a `-source` the
  warning names the register's clock pin (`p1/div_reg/C`) first, as the output of a divider is
  the generated clock itself. Which crossings are
  listed or waived does not change. The CLOCK node has no CONSTRAINS edge to the instance any
  more, and lists such objects in the attributes `other_objects` and `other_sources`. No schema or
  IR version change.

- **An SDC name without a generate block names no net or register declared in one
  (#476). Waivers, clocks and ties can stop working.** With `begin : gg logic a_q; ...
  end` in `leaf`, `set_false_path -through [get_nets u/a_q]` waived the crossings of
  `gg.a_q` in `u`, also where `leaf` has an `a_q` of its own, and the build said
  nothing. That holds for each form of a name (`u/a_q`, `u:a_q`, `u_a_q`,
  `u/a_q_reg/Q`, `u/*`, `-hierarchical a_q`), in SV and VHDL, and for
  `set_case_analysis`, `create_clock` and `create_generated_clock` (with `-source`),
  too. A timing tool names such a net with its block. Instances already read this way
  (#401). Now such a name is the unit's own net only, and one that only a block has
  names nothing: its crossings are listed again, and the build warns (`... matches no
  net; it waives nothing; leaf.gg.a_q is declared in a generate block, which a name
  without the block does not reach: write u/gg.a_q`). The `unmatched_names` entry has
  `in_block` and `in_block_names`, last.
  The graph records the block of each net, process and instance (attributes
  `generate`, `implicit_blocks` and `blocks`); no node id changes. `merge` of a database
  from an older version keeps the old reading for its nets, and says so. No schema or IR
  version change; the first `update` by this version rebuilds the database (#526).

- **An SDC name with the generate block names the net or register in it (#476).**
  `[get_nets u/gg.a_q]` matched nothing. It now names the `a_q` of `begin : gg` in `u`, and
  `gt.t_q` that of a block of the top level, in each form a path to an instance has:
  `u/gg/a_q`, `u:gg:a_q`, `u_gg_a_q`, `u/gg.a_q_reg/Q`, `genblk1.x_q` for an unnamed block,
  VHDL in any case. It holds for `set_false_path`, `set_case_analysis`, `create_clock` and
  `create_generated_clock` (with `-source`). `{lp[*].l_q}` names every iteration of a loop.
  One iteration (`{lp[0].l_q}`), or the loop without an index, names nothing, as the graph
  holds the net of all iterations as one, and the build says what to write. The iteration
  of an instance above is told apart (`{lp[0].u/gg.a_q}`). A flattened name that reads more
  than one way names nothing (#351), nor does `gg.a_q` in a module that also has the escaped
  net `\gg.a_q `. No schema or IR version change.

- **`[cdc] static`, `[cdc] same_clock` and the conditions of an SDC file name a net in a
  generate block with the block, too (#476). Ties can stop working.** `static = ["a_en"]`
  also tied the `a_en` of `begin : gg`, which could hide its crossings, and
  `if {[llength [get_nets -quiet a_en]] > 0}` held for it. Now such a name is the net outside blocks
  alone, and `gg.a_en`, `u/gg/a_en` or `lp[*].l_en` that of the block. A name that only a block has
  ties nothing, or fails the condition, and the build says what to write. A condition on a
  name with an index (`{lp[0].l_en}`) is not read, as before; the build warning now names it.

- **An SDC path starts at the top level (#647). Waivers, clocks and ties of a
  block's own SDC file can stop working, and some that did nothing take effect.**
  `set_false_path -through [get_nets p/r]` waived the crossings of `x/p/r` and
  `y/p/r`, though `top` has no `p`: a path was matched at any depth, without a
  word. A timing tool matches nothing there. Now a path whose first step is only
  further down names nothing, for `set_false_path`, `create_clock`,
  `create_generated_clock` (with `-source`) and `set_case_analysis`, in each form
  of a path (`p/r`, `p:r`, `p_r`, `g.p/r`, `p[0]/r_reg/Q`, black-box pins, VHDL in
  any case), in the CDC and RDC reports. The build warns with what to write (`...
  matches no net; it waives nothing; a path starts at the top level, and this one
  fits only further down: write the full path (x/p/r, y/p/r), or set [build].top
  to the unit the file is for`). The top level is `[build].top`, which wins, and
  every unit that nothing instantiates, as for a name without a path. This
  reverses the documented reading that a path one instance fits is right wherever
  it stands.
  Where the first step is at the top level and further down too (a `p` in `top`
  and one in `top.y`), the path names the one at the top level only, without a
  warning. That goes both ways. **Crossings can come back:** with both `p` of one
  module that has no other instance, `p/r` waived both, and `set_case_analysis`
  always tied both; now that of `y/p` is listed again. **Crossings can be waived
  that were not:** with the two `p` of different modules, or of one that has other
  instances, for `p:r` and `p_r`, or for a clock or its `-source`, `p/r` was
  ambiguous, matched no net and did nothing; now it is that of `top.p`, which
  reverses the documented rule that the instance at the top does not win (#521).
  Where the two copies cannot be analysed apart (past the expansion limit),
  nothing is waived, tied or clocked, and the build warns; before, both were
  waived.
  A path with `-hierarchical`, one that a glob starts (`*/p/r`) and the `[cdc]`
  patterns of the config read as before, and so does a `p` of each of two units that
  nothing instantiates. If one of two such units has the `p` at its top level and the
  other only further down (a testbench of the block, and one of the chip), the path
  names the first one's. The build warns, unless `[build].top` is set (`... names only
  what the top level of unit_tb has: ... write the full path (u/p/r), or set
  [build].top to the unit the file is for`; `unmatched_names` source
  `sdc_other_top`). The `unmatched_names` entries carry
  `below` / `below_count` / `top_units`, then `relative` and `flattened_name_of`,
  last. An `update` of an older database brings its summary up to date, once. No
  schema or IR version change.

- **A register, pin or net named without a path is one of the top level only
  (#582). Waivers, clocks and ties can stop working.** `[get_cells a_q_reg]`,
  `[get_pins a_q_reg/Q]`, `[get_nets a_q]` and globs (`{*_q_reg}`) stood for the
  `a_q` of every module, so `set_false_path -from [get_cells a_q_reg]` hid
  crossings of modules it was not meant for, without a word. A timing tool looks
  such a name up in the top level only. Now so does the graph, for
  `set_false_path`, `create_clock`, `create_generated_clock` (with `-source`)
  and `set_case_analysis`, in the CDC and RDC reports. `-hierarchical` names those
  of every module: write it, or a path (`u/a_q_reg`), or set `[build].top` to the
  unit the file is for. A name that only a lower level has names nothing, and the
  build warns with the modules that have it and these forms (`... matches no
  net; it waives nothing; without a path or -hierarchical it names the top level
  only, and that name is in 2 modules (m1, m2) further down: use -hierarchical,
  or a path (u/a_q_reg, v/a_q_reg), or set [build].top to the unit the file is
  for`). This reverses a documented rule of `set_case_analysis`, that a name one
  net has ties it wherever it is; with `-hierarchical` several nets of the name
  are now all tied. `-hierarchical` also names the net in every copy of a module
  whose copies are analysed apart, where the name matched nothing before.
  `get_ports`, names with a path, Quartus' `get_registers` and
  the `[cdc]` patterns of the config read as before. The `unmatched_names`
  entries carry `below` / `below_count` / `top_units`, last, after
  `declared_in`. An `update` of an older database brings its summary up to date,
  once. No schema or IR version change.

- **`[get_cells p]` without a path names the instances `p` of the top level only
  (#521). Waivers can stop working.** `set_false_path -to [get_cells p]` waived
  the crossings into the instance `p` of every level, the documented reading of
  #329, with or without `-hierarchical`. A timing tool looks such a name up in
  the top level only, so the graph hid crossings that the tool still times. Now
  `[get_cells p]`, `{p*}`, `{u[1]}` and `{gen[0].p}` name top-level instances, for
  `-from`, `-to` and `-through`, in the CDC and RDC reports; `-hierarchical`
  (`-hier`) names those of every level, and a path (`w/p`) one of them. When only
  a lower level has the name, the object waives nothing and the build warns with
  what to write (`... matches no net; it waives nothing; without a path or
  -hierarchical it names top-level instances only, and those of that name are
  further down: use get_cells -hierarchical, or a path (w/p), or set [build].top
  to the unit the file is for`); when some are at the top level, those further
  down are listed without a warning. The top level is `[build].top` and every unit that
  nothing instantiates, so a block's own SDC file in a build with the unit
  around it needs one of the three. New optional last keys `below` /
  `below_count` / `top_units` of a `set_false_path` entry in `unmatched_names`.
  Paths read as before. An `update` of an older database
  brings its summary up to date, once. No schema or IR version change.

- **An SDC path that names an instance array or a generate loop with no
  index names no element (#427); such a false path no longer waives
  anything.** Two documented readings are reversed: "`[*]`, or no index at
  all, names every element" held for instance arrays, and a loop step with
  no index named every iteration. With `leaf u [1:0] (...)`,
  `set_false_path -through [get_nets u/a_q]` (and `[get_pins u/a_q]`,
  `[get_cells u/q_reg]`, `[get_pins u/q_reg/D]`, `[get_cells u]`, Quartus
  `{u:a_q}`, a step above a plain instance such as `m/v/a_q`, an array in a
  generate loop `{g[*].u/a_q}`) waived the crossing in every element,
  silently; with `for (...) begin : g leaf u (...); end`, so did
  `g/u/a_q`, `g.u/a_q`, `[get_cells g/u]`, Quartus `{g:u:a_q}`, an
  unnamed loop's `genblk1.u` and a VHDL `u_mid/gen_blk/u_sync`; and
  `set_case_analysis` / `create_clock` on such a path tied or clocked
  every element. A timing tool names the elements `u[0]`, `g[0].u` (or
  `u:0`, `g:0:u`) and matches nothing for that form, so the crossing is
  still timed there. Now the object matches no net, as a plain path into
  a generate scope does (#401): the crossing stays listed in the CDC and
  RDC views, the build warns (`...; it names an instance array or
  generate loop without an index, which names no element: write
  {u[*]/a_q} for every element`, in the path's own style:
  `{u[*][*]/a_q}` for a 2-D array, `{g[*].u/a_q}` / `{g[*]/u/a_q}` for a
  loop, `{u:*:a_q}` / `{g:*:u:a_q}` for Quartus), and the
  `unmatched_names` entry (`set_false_path`, `set_case_analysis`,
  `sdc_clock`) gains `indexed` (last, only when present), which `query
  cdc` / `query rdc` print on the note line. Add `[*]` to keep waiving
  every element. `{u[*]/a_q}`, `{u[1]/a_q}`, `{u:*:a_q}`, `{u[*]}`,
  `{g[*].u/a_q}`, `{g[0]/u/a_q}`, `gen_blk(0)`, the flattened elements
  `u_1_` / `g_0__u` and globs (`u*/a_q`, `u_*`, `{genblk*.u}`) read as
  before, as do `if` / `case` generate blocks (`g.u`, `genblk2.u`). Pass 2
  binds no plain `get_cells u` to an array and no plain loop step
  (`clocks.unindexed_array_step`), and the analyses of both builders skip
  such an array step (`Hierarchy.arrayed`). No schema or IR change.

- **A `set_false_path` `-from` / `-to` pin of a hierarchical instance is read
  as its net in every form (#391); the joint form waives less.**
  `get_pins u/q`, where `q` is an output port of the module `u`
  instantiates (not a cell pin), is no path endpoint: the path into the flop
  that drives `q` ends at that flop. Alone, `-to [get_pins u/q]` waived the
  crossings on `q`'s net (usually none) and said nothing; with other
  options, `-from [get_clocks a] -to [get_pins u/q]` read it as "a net the
  capturing register drives" (#324) and **waived the crossing into
  `q_reg`, which it no longer does**. A hierarchical pin in a `-from` or
  `-to` option now matches only the crossings on its net, alone or joint
  (a through point, as `-through [get_pins u/q]` always was), so the two
  forms agree; array elements (`{u[1]/q}`, `{u[*]/q}`) likewise. A joint
  `-to` input pin (`-from [get_clocks a] -to [get_pins u_sync/d]`) now
  waives the crossing on its net into the flop it feeds, as the lone form
  does. A `-to` output pin and a `-from` input pin are said: a build
  warning (`SDC set_false_path -to object 'u/q' (c.sdc:3) matches an output
  pin of a hierarchical instance, which is no path endpoint: it is read as
  its net, waiving only the crossings on that net, not those into the flop
  behind it; name that flop (-to [get_pins u/q_reg/D])`), a `query cdc` /
  `query rdc` note and a new `unmatched_names` source,
  `sdc_pin_direction` (last in the source order; `file`, `line`, `role`,
  `direction`, and `flop` when a flop inside the instance captures or
  launches a crossing). `get_nets u/q`, `-through [get_pins u/q]`,
  register pins (`u/q_reg/D`) and names that match nothing read as
  before. No schema or IR change.

- **`update` keeps the design-wide summaries when an edit changes nothing they
  read (#454).** Recomputing the clock / CDC / RDC, subsystem, power, protocol
  and UVM summaries was about 80% of a one-file `update` on a real SoC, however
  small the edit. Now an edit that changes no stored node or edge (a comment,
  white space) keeps them, with the derived `TEST_COVERS` edges and the SDC
  `create_clock` evidence: about 8 s becomes about 0.7 s on a 435-file SoC. An
  edit that moves a line, a change of the SDC, `[build].top` or a `[cdc]`
  setting, another version of the tool and a migration all recompute them, and
  an unfinished earlier update rebuilds as before. A recompute now builds the
  clock view and its scans once instead of once per summary, which saves about
  1 s of the 7 to 9 s an edit that changes logic takes there. The meta key
  `summary_inputs` is new; no schema bump, and the first `update` of an older
  database recomputes as before. An interrupted `update` for a `[cdc]` change
  alone could leave the summaries of one setting in a database called up to
  date with the other; the next `update` now recomputes them or rebuilds.

- **`clock_domains` instance paths name each copy's generate scope
  (#393); a payload label change.** An instance inside an `if` / `case`
  generate block or an unnamed generate loop was labelled by its
  qualified name alone, so `g1.u` and `g2.u` both read `top.u` in
  `instances` (a waived copy and a listed one looked the same, and
  where every listed copy read alike the entry fell back to
  `instances: ["leaf"]`), and an unnamed loop's copies read `top.u`.
  Each instance path step now reads with its generate blocks:
  `top.g1.u`, `top.g.u` (beside an array `u`, which stays `top.u`),
  `top.g[*].u` for a loop's copy standing for every iteration, and an
  unnamed block by its IEEE 1800 §27.6 name (`top.genblk1[*].u`,
  `top.genblk2.u`; pass 1 records it as the new optional INSTANCE attr
  `implicit_blocks`). An element an SDC object names through an unnamed
  block reads that name too. VHDL generate labels read the same way.
  Where two distinct paths would still read alike, the steps they first
  differ at are told apart as node ids are: by source line (the two sides
  of an `` `ifdef ``: `top.u`, `top.u@12`), or by file name and line for
  two definitions of one module (`u_core@sram_model.sv:24`). This applies to `instances`,
  `instance_contexts`, `launcher_instances`, the domain and reset-tree
  `instances` and the `query cdc` / `query rdc` text, the same for
  NetworkX and SQL. Named-loop element labels (`top.g[0].u`) and array
  element labels (`top.u[1]`) are unchanged, and what is waived, listed
  and counted is unchanged: only labels, and with them which uses fill
  the 4 listed `instances` slots. Domain names (`u.ca`) are unchanged.
  No schema bump: an IR from before this change reads an unnamed block
  as `genblk`, kept apart by line where needed; rebuild once for the
  §27.6 names. On the SoC every count and every payload with the labels
  left out is byte-identical to before; 25 / 19 of 83 label lists change
  without the SDC (no defines / `-D SYNTHESIS`), 35 / 25 of 133 with it;
  320 copies that shared 120 labels in the per-instance analysis (6 in 3
  with `-D SYNTHESIS`) now share none; the clock-domains row costs +168 /
  +92 graph tokens without the SDC and +204 / +106 with it (grep 22 160;
  see [benchmarks](docs/scale/benchmarks.md)).

### Fixed

- **`update` binds a positional connection to a module with no body as `build` does (#836).**
  The ports of a module with no body are the names its instances connect, in the order they are
  first named, and a positional connection binds by that order. After a changed file renamed such a
  pin (`.Q(gclk)` to `.Z(gclk)`), `update` kept the old port first in line, so a positional
  instance still bound `CELL.Q` where a full `build` binds `CELL.Z`; and an instance of the module
  in a file that did not change was not re-linked at all. Both linkers now drop the stub ports no
  surviving reference binds before re-linking, and re-link every instance of a module with no body
  that a changed file instantiates.
- **`tree` keeps generate scopes, and `--enrich` lists each instance once (#826).** `tree`
  printed an instance in a generate block by its bare name, so the `u` of an `if (SEL)` branch,
  the `u` of its `else` and a third `u` beside them read alike, and the branch not taken was
  listed as a plain child. Now an instance reads with its blocks (`B.u`, `g[*].m`), one in an
  `if`/`case` generate branch is marked `[conditional]`, and the `get_hierarchy` payload carries
  `scope` / `conditional`, present only then. With `--enrich`, the slang overlay matched
  elaborated instances by bare name, so each same-named instance took every copy: `tree` listed
  three `m` with five `u` each and `discrepancies` reported `mid.u ... elaborates to 2 instances`
  twice. It now matches by generate scope: an unrolled instance is listed as its copies
  (`g[0].m`, `g[1].m`), one in a branch not taken is left out (`elaborated_count: 0`), and a
  discrepancy names its scoped path (`top.g[*].m`).
- **A clock mux whose select `set_case_analysis` ties passes the clock it picks (#819).** With
  `scan_mode` tied to 0, `assign gclk = scan_mode ? scan_clk : clk_n;` was a clock domain of its
  own, so a flop of `clk` read by a `gclk` flop was listed as an unsynchronized `clk -> gclk`
  crossing although `gclk` is `~clk`. Now the mux is read like a gate of the operand the tie picks
  (#216): `gclk` is in the `clk` domain, listed under its `gated`. A mux that picks a net that is not
  a clock, or whose select is untied, tied to both values or tied in only some instances of a module
  analysed as one, stays its own domain. Pass 1 records the mux (`mux_terms`); rebuild once for an
  older IR. No schema or IR version change.
- **A hold mux or gate on a synchronized select qualifies the data it passes (#821).** Data
  captured as `dout <= s2 ? data_a : dout` or `pq <= s2 & pulse_a`, with `s2` the synchronized
  request, was listed as an unsynchronized `logic_in_chain` / `logic_before_sync` crossing although
  `if (s2) dout <= data_a` was a `handshake`. Now the mux or gate is read like that enable: the
  crossing is a `handshake` whose `via` names the request's synchronizer. A mux on the raw control,
  data of another domain on both arms, data of a third clock, or a gated net used in logic stays
  listed. No schema or IR version change.
- **A comment-only edit keeps the summaries where the whole design is linked again (#817).** With a
  VHDL file, a `bind`, a configuration or `--enrich`, `update` computed the clock, CDC, RDC and other
  design-wide summaries again although no row had changed. Now it compares the rows first, as the
  incremental link does (#454). No schema or IR version change.
- **VHDL flops in a generate loop are stages (#813).** In `for i in 0 to 3 generate` the parameter in
  `m(i) <= aw(i); z(i) <= m(i);` was taken for a run-time index, so the crossing read
  `logic_in_chain`; behind a copy (`w(i) <= aw(i);`) it read `logic_before_sync`. Now it is judged as
  in SystemVerilog, also with another index (`aw(3 - i)`) and with signals of the loop. A PROCESS of
  a VHDL file may have the attr `loop_parts`. No schema or IR version change; needs a rebuild, which
  `update` does.
- **A bus whose bits come from instances of one module is a bus (#812). Crossings that read
  `n_flop` are listed as unsafe now.** With `rg r0 (.q(x0)); rg r1 (.q(x1));` and `assign w[0] = x0;
  assign w[1] = x1;` both bits seemed to come from the one register `rg.q`, so two flops on all of
  `w` read `n_flop`. The same in VHDL (`q => w(0)`, `q => w(1)`), and with a register or an instance
  per iteration of a generate loop. Also, a net with the name of a generate loop's variable, in any
  module, kept one bit of a bus wide. No schema or IR version change; needs a rebuild, which
  `update` does.
- **One bit of a bus that instances drive bit by bit is an `n_flop` (#811).** With
  `rg u1 (.c(ca), .d(d), .q(w[1]));` two flops on `w[1]` read `multi_bit_n_flop`, for the width of
  `w`. Now the bits of `w` that get into the clock count; two of them stay a bus, also with a
  synchronizer each. No schema or IR version change; needs a rebuild, which `update` does.
- **A VHDL signal named with its package counts as that signal (#804).** Behind `use work.pk;`,
  `pk.s` was read as a field of a net `pk` that nothing declares: a crossing from `s`, or into a
  process clocked by `pk.ck`, was missing without a warning. So was one into a process clocked by
  `work.pk.ck`. `use work.pk;` has to be in the same file. No schema or IR version change; needs a
  rebuild, which `update` does.
- **A build no longer reads design files from its own `.hdl-kgraph/` directory (#758).** Nor from
  `.git/`, `.hg/` and `.svn/`. A module in an HDL file there became part of the design, with no
  warning, and `status` listed hook scripts. A filelist or a `sources` glob that names such a
  directory still reads it. No schema or IR version change.
- **A lint waiver with an index no longer waives another instance (#527). Findings that were hidden
  come back.** `name = "top.u1[0]*"` was read as a character class, so it waived `top.u10`, and
  `module = "leaf[0]"` waived `leaf0`. Brackets that hold only a number, a range or `*` (`[0]`, `[10]`,
  `[3:0]`, `[*]`) are now an index. No finding carries one, so such a waiver matches nothing and is
  reported stale: name the array (`top.u2`). Write a class of digits as `u[1-2]_rx`; `u[12]_rx` is an
  index here, other than in an SDC name. `file` patterns are unchanged. No schema or IR version change.

- **A name of a modport continues no direction of a skipped `` `ifdef `` branch (#541).** In `modport
  master (output tlast,` then `` `ifdef S `` with `input dbg,`, then `tvalid, tdata, ...)` the names behind the
  branch were inputs in a build without `S`, so `query protocols` lost the role of the bus (0.4 instead of
  0.8, `missing: direction`). They now continue the entry before them in the same compile, as ANSI ports
  do (#488). A name that stands in both branches is stored once, as the compile has it: with `.x(a)` in the
  skipped branch and `.x(b)` in the other one, `p.x` was the net `a`, which could hide a crossing.
  No schema or IR version change.

- **A port of an interface has no direction behind another port either (#542).** `bus_if.m b` and `bus_if b`
  behind an `output` were stored as outputs, so `lint` reported `output port 'b' is never driven`. They
  have no direction now, as the first port of a list has none. A port of a `typedef` (`output logic a, byte_t
  b`) keeps that of the port before it. No schema or IR version change.

- **Two flops per bit written in place in a generate loop are a synchronizer (#749).** `m[g] <= w[g];
  o[g] <= m[g];` read as `logic_in_chain`, because the genvar counted as a run-time index. It is
  now `multi_bit_n_flop`, as without the loop, also through a net that the loop declares. The
  crossing stays listed as unsynchronized; data that a synchronized request enables in such a
  loop (`if (req_s) o[g] <= w[g];`) is a `handshake`. A run-time index, and a first flop that several
  iterations read, stay `logic_in_chain`. No schema or IR version change.

- **`power_domains` reads the same after an `update` as after a `build` (#592).** The keys of a
  strategy came in the order of the UPF parser after a build and sorted after an update. Now they
  have one order in both. No schema or IR version change.

- **A variable of a package or of `$unit` is followed into functions and tasks (#704).** A bare
  `v` of an imported package in a task or function of a module, and any variable that a
  package's own subroutine uses (`function g(); return v; endfunction`, called as `pk::g()`),
  hid the crossing through it, with no warning. Now the caller reads or writes the variable: a
  process, an `assign`, a declaration or a port expression, also when the subroutine
  is in another file or calls another one, or imports the package in its own body. A function called
  in an input of a gate primitive (`and u(w, d, f(d))`) is followed, too, and so is an `import` in a block
  of a process. **More crossings are listed.** Arguments, locals and
  constants of that name are no variables. No schema or IR version change.

- **A constant index of a hierarchical name means that element only (#727).** `i[1].d` of an array of
  interfaces, `g[1].r` of a net in a generate loop and `g[1].u.q` of an instance in one were read as
  every element, so a driver of `i[0].d` on another clock was listed as a crossing into a reader of
  `i[1].d`. **Fewer false crossings are listed.** The index may be a number or an expression of
  parameters, and `.b(i[j])` in a loop is another interface in each iteration. An index that is not
  known (a variable, the genvar of the reader's own loop) still means every element, so that no
  crossing is lost; one that does not exist gives a warning. No schema or IR version change. See
  [the rules](docs/usage/analyses.md#path-index).

- **A crossing through a task, a function or a clocking block of an interface is listed (#721).**
  `b.put(x)` drove nothing, and `b.get()`, `u.f()` of a module instance and `b.cb.d` read
  nothing, so a crossing through one was hidden without a warning. The caller now reads and drives
  the nets that the body names, in the same file or another one, through a port, a modport or an
  instance, also where one subroutine calls another. A process that waits for a clocking block
  (`always @(b.cb)`) is on the clock of that block; it had none. **More crossings are listed.** A call that is
  not followed (through several instances, upwards, or through a port of type `interface`) gives a
  warning, and so does an interface that is not in the build. No schema or IR version change. See
  [the rules](docs/usage/analyses.md#interface-calls).

- **An instance that a `bind` adds is in the module it is bound to (#578).** `bind top mon u
  (.c(cb), .d(a_q));` left `u` in the scope of the directive, so its connections led nowhere, and a
  crossing into or out of the bound module was hidden without a warning. `u` is now in `top`, as if it
  were written there: in the clock and reset summaries, `tree`, `lint` and the rest. The target is a
  module, an interface, a VHDL entity or a path (`bind top.i1 …`, `bind core : top.i1 …`), in any file.
  **More crossings are listed.** The graph has the body of a module once, so a directive for some
  of the instances of a module counts for all of them, with a warning; an unknown target gives one, too.
  An `update` of a design with a `bind` links it as a whole. No schema or IR version change.

- **A hierarchical name is no longer lost to a like-named declaration elsewhere (follow-up to #571
  and #572).** `p.q` of an instance, a generate block or an interface port `p` was taken for a
  variable `p` as soon as anything in the module was called `p`: a member of a struct, an
  argument or local of a function, a loop variable, a parameter of another block. The crossing was
  hidden without a warning. Now the innermost declaration that the reference sees decides, and
  `top.p.q` leads past those of the blocks around it. An index that begins with the name of the
  module itself is read, too, also of a target and with a select: `w[top.a_q]`, `w[top.a_q[0]]`,
  `mem[$root.top.a_q[0]].x`. So are `w[p.q[0]]`, and `.d(top.p.q[i])` on a port. **More crossings are listed.** No schema or IR
  version change.

- **`update` stores the present size of a file that is left out of the build (#593).** The row of a
  file that `exclude` or `max_file_size_kb` leaves out kept its old size when the file changed,
  so `files` differed from that of a fresh build. An `update` that has something to do now writes
  it; when only such a file changed, the database still counts as up to date. No schema or IR version change.

- **A crossing through an interface port is listed (#572).** `b.q` of a port `bif b`, `bif.m b` or
  `interface b` lost the `q`, and a connection `.b(bus)` said nothing about what is behind it, so
  a crossing between two modules on one interface was hidden without a warning. `b.q` now is a port
  of its own, connected to `bus.q` in each instance: as an operand, a target, a clock, a reset or
  the actual of a port, through a modport and its expressions (`.x(q)`), an array, and a port that
  is handed on. Each instance of an interface has nets of its own. **More crossings are listed**, and a
  synchronizer on `b.q` is recognised. An instance in an interface is now in the graph. A name that
  the interface does not have gives a warning. No schema or IR version change. See
  [the rules](docs/usage/analyses.md#interface-ports).

- **The VHDL library goes with its last file (#595).** After the last VHDL file of a design was
  removed, `update --no-bounded-link` kept the node `library:work`, and a stub of the file with a
  warning about a dangling edge. A fresh build has neither. No schema or IR version change.

- **Whoever forces a net is no longer listed as its reader (#571).** `a <= force d;` and
  `a <= release;` in VHDL, `force u.a = d;`, `release u.a;` and the `assign` and `deassign` of a process
  in SystemVerilog counted as reads of `a`, so a testbench that forces a register of another
  clock had a row for it. A force now writes its target and reads its value; a release does neither.
  **Such rows go; a crossing from a forced net to its readers can appear.** A VHDL-93 file with a
  signal or port called `force` or `release` gave syntax errors and is now read.

- **A crossing through an external name of VHDL is listed (#571).** `<<signal .tb.u.q :
  std_logic>>`, `<<signal u.q : ...>>`, `<<signal ^.u.q : ...>>` and `<<signal @work.pk.v : ...>>`,
  also by an alias, had no net, so a crossing through one was hidden without a warning. It now
  counts as a SystemVerilog hierarchical name does, as an operand, a target, a clock, a reset or the
  actual of a port, with the same rules for testbenches. **More crossings are listed.** A name
  that leads to no signal gives a warning. A process that waits for an edge of a net it names in another unit does not
  cross to its own clock. No schema or IR version change. See
  [the rules](docs/usage/analyses.md#external-names).

- **A crossing through a SystemVerilog hierarchical name is listed (#571).** `u.q`, `g.q` of a
  generate block, `top.a_q` from a unit below, `$root.top.u.q` and `b.q` of an interface
  that the unit holds had no net, so a crossing through one was hidden without a warning. Such a
  name is now read as a port, as an operand, a target, a clock, a reset or the actual of a
  port, with a net for each instance. **More crossings are listed**, also in testbenches that
  sample a net of the design in another clock. A testbench that looks at the first stage of
  a synchronizer does not break it: the entry names the testbench in `read_by_name`, and only
  a unit in `[build] top` counts as a reader. A name that leads to no net gives a warning. An
  `update` after an edit of a file with such a name, or of a unit that one leads through, links
  the whole design; other files are not parsed again. No schema or IR version change. See
  [the rules](docs/usage/analyses.md#hierarchical-names).
- **An element of an instance array or a generate loop is no longer reported as unresolved in
  `query power-domains` (#528).** `create_power_domain PD -elements {u1[0]}` found the array and still
  listed `u1[0]` under `unresolved_elements`; so did `{g[0].w}` and a path. An instance that two
  objects name (`{u1[0] u1[1]}`) is listed once. No schema or IR version change.
- **The names of tied nets and clock domains tell copies in generate blocks apart (#420).** With
  `g2.u/sel` and `g3.u/sel` tied, `static_nets` said `["top.u.sel"]` and `static_net_count` 1; now
  it says `["top.g2.u.sel", "top.g3.u.sel"]` and 2. The same goes for `static_derived`, the
  `domains` of `same_clock`, `driver_domain` / `reader_domain` and the domains of reset-domain
  crossings: a clock `div` of the copy `g1.u` reads `g1.u.div`, not `u.div`. Crossings from two such
  clocks, which one entry held where their names were alike, are two entries (`cdc_group_count`); the
  number of occurrences is the same. Three instances with
  one name on one source line (`` `ifdef `` alternatives) no longer share a label. What is tied,
  merged or waived is unchanged. No schema or IR version change.

- **A crossing through a variable of a package or of `$unit` is listed (#573).** `pk::v`,
  `v` after `import pk::*`, and a `v` declared outside of any module had no net, so a crossing through
  one was hidden, even with both flops in one module; so was one through `work.pk.v`
  in VHDL, and through a clock or a reset of a package. Each is now one net for the whole design, in the
  crossings of clocks and resets, `query drivers`, `search` and `tree`. **More crossings are
  listed**, and a design that shares its nets this way can get many. A package that is
  not in the build gives a warning, as its variables cannot be followed. An undeclared net counts as wide
  unless a connection or an `assign` makes it an implicit one-bit net, so two
  flops on a `v` that comes from such a package read `multi_bit_n_flop` and not `n_flop`.
  `{pk::K, a}` on a port is a copy of `a`, as `{K, a}` was. An `update` after an edit of a
  package with variables links the whole design; other files are not parsed again. New edge kind
  `refers_to`; no schema or IR version change. See
  [the rules and what is not followed](docs/usage/analyses.md).

- **A name in a generate block means the innermost net of that name around it (#476);
  false crossings are gone and hidden ones are listed.** A reference stood for every
  net of its name in the module. With `logic a_q;` in the module and in `begin : gg`,
  each flop that reads one was a reader of both, at 0.6; two flops `s1`, `s2` in one
  block were no synchronizer when another block had an `s1`. Now each reader has its
  own net at 1.0. A block's net with the name of a port (`gg.d` beside `d`) was read
  as the port: its crossings were listed for `d`, and a false path on `d` waived them.
  Clock nets of one name in two blocks were one clock, which hid each crossing between
  them. A net that an `` `ifdef `` branch of the block declares hides the outer one for
  the code of that branch, and does not count for the code of the other. For a reference
  outside the branches, or one before the declaration, both count, at 0.6. An instance
  there is analysed with the net of each compile, as if the branches connected them (#639).
  Two clocks were one on its port, which hid the crossings between them. The bits of a
  vector are told apart (#632, #661) for each of several with one name. A function or
  task reads and drives what it sees where it is declared, not where it is called. In
  a module with a syntax error, and for a name no block around the reference declares,
  all nets of the name count, as before. SV and VHDL. The first `update` by this
  version rebuilds the database (#526). No schema or IR version change.

- **A call of a package's task or function in another file drives its `output` arguments
  (#576).** It did only if a clocked process could inline the task. With a `return`, a call
  or a `#1;` in the body, also in a skipped `` `ifdef `` branch, with an expression as
  argument, from `always_comb`, or for a `function void`, the driven net had no launching
  register, and its crossings were missing, with no warning. Every call by an imported name
  or as `pkg::t(...)` now drives and reads what it would with the package in the same file.
  A name that several packages imported with `*`, or two tasks at file scope, declare is
  each of them, at 0.6. Code of a skipped `` `ifdef `` branch no longer keeps a task from
  being inlined, so a synchronizer in a task with a `return` or `$display` under
  `` `ifdef DBG `` is `n_flop/2`. See [analyses](docs/usage/analyses.md). More crossings
  can be listed. The first `update` by this version rebuilds the database (#526). No schema
  or IR version change.

- **A task or function that both branches of an `` `ifdef `` declare hides no crossing
  (#575).** Without defines, a call meant the first declaration in the text, also when it
  was that of the skipped branch, and at file scope or in another file's package none at
  all, so what the call drives and reads was missing, with no warning. A call now means the
  declaration that a compile without defines has, and those of the other branches as well,
  whose reads and writes are at 0.6 like other code of a skipped branch. The order of the
  branches in the text makes no difference. The same holds for a package that is imported
  or declared in a branch, and for a name that the module declares in one branch and a
  package in the other. A crossing that only the skipped declaration has was listed at 1.0
  if that one stood first, and is at 0.6 now. A net that a task passes on to an `inout`
  argument of another task counts as read by the caller. See [build
  inputs](docs/usage/build-inputs.md). More crossings can be listed. The first `update` by
  this version rebuilds the database (#526). No schema or IR version change.

- **A crossing counts the bits that its reader takes (#632); false crossings are gone.**
  With `v[0]` written on `ca` and `v[1]` on `cb`, each reader of one bit was listed as a
  crossing from the other clock, in the CDC and in the RDC view. The bits are now followed
  through constant and `parameter` indexes, ranges, struct members, ports, instance arrays
  and generate loops around an instance. A row goes only if no register of its launching
  clock writes a bit that is read: a run-time index, a union, or a bit whose writer the graph
  does not know keeps it. The row that stays names a register that writes the bit. Not
  covered yet: VHDL, bit by bit through `assign v = {b, a};`, and a process in a generate
  loop (#664). See [analyses](docs/usage/analyses.md#vector-bits). The first `update` by this
  version rebuilds the database (#526). No schema or IR version change.

- **The remainder of a negative constant has the sign of the first operand** (`-3 % 2` is -1),
  as in SystemVerilog, where a parameter or a loop bound is evaluated.

- **The bits of a clock vector are clocks of their own (#661); hidden crossings are
  listed.** `ck[0]` and `ck[1]` on clock pins were one domain, so a crossing between them
  was missing, with no warning. Each bit is now followed to its source, through ports, part
  selects, concatenations, instance arrays and generate loops, in SystemVerilog and VHDL.
  Bits of one source stay one clock, as does a gated clock per bit (`gck[i] = clk & en[i]`).
  An SDC object or `[cdc] same_clock` member on one bit means that bit. Where the bit is not
  known (`posedge ck[sel]`), the net stays one clock, and a build warning and
  `undecided_clock_bits` say so. `` `ifdef `` branches that connect different bits of one net
  to a clock port are analysed one by one, too (#639). See
  [analyses](docs/usage/analyses.md#clock-vector-bits). The first `update` by this version
  rebuilds the database (#526). No schema or IR version change.

- **An SDC object on one iteration of a generate loop, or one element of an instance array,
  no longer ends the build with a `KeyError`.** It happened where the module that holds the
  loop or array is analysed per instance, too, as it is used on two clock pairs, and the
  crossing lies inside it: `set_false_path -from [get_cells {a/g[0].u/q_reg}]`, also with
  `-to`, `-through` and `set_case_analysis`.

- **A macro name in a string literal is no use of the macro (#485); code behind the
  string is no longer lost.** `` $display("see `URL"); q <= a_q; `` was expanded inside
  the string. With `` `define URL "http://..." `` the quote ended the string and the
  `//` made a comment of the assignment: a parse error, and the crossing to `q` was not
  listed. The string now stays as written (IEEE 1800 §22.5.1), without a `USES_MACRO`
  edge, and `update` does not read the file again when that macro changes. Strings in
  macro quotes (`` `" ``) and `` `include `` paths are expanded as before. The first
  `update` by this version rebuilds the database (#526). No schema or IR version change.

- **Two signals that `` `ifdef `` branches connect to one port are no longer one net
  (#640); false crossings are gone.** With `` `ifdef X .d(b_q), `else .d(a_q), `endif ``,
  a flop that reads `a_q` elsewhere was listed as a reader of `b_q`'s clock at 1.0, and a
  row could name the register of the skipped branch. The branches of all ports are now
  analysed as those of clocks (#639): the compile without defines has its own signal
  only, and a crossing that needs `X` is listed at 0.6 at most with `only_with`. This
  hides no crossing: past the limit of analyses every branch is still analysed, alone
  or with those of other ports. A false path on one of the signals hid the crossing of the other,
  too; it no longer does. See [build inputs](docs/usage/build-inputs.md). The first
  `update` by this version rebuilds the database (#526). No schema or IR version change.

- **Three or more same-named VHDL, C/C++ or SLN declarations on one line are nodes of
  their own (#489); a hidden crossing is listed.** Unlabelled VHDL processes and
  concurrent assignments are named after their line, so the third and all later ones on
  a line were one node with the second one, which had the clocks and drives of all of
  them. With several clocks it was skipped in the CDC report. The third C prototype, C++
  overload or SLN action was lost, too. Their ids now end in `@<line>:<column>`, as in
  SystemVerilog (#435); all other ids stay. The first `update` by this version rebuilds
  the database (#526). No schema or IR version change.

- **`s++`, `s--` and a streaming target write their operand (#660); hidden crossings are
  listed.** A register that only `s++;`, `++s;`, `s--;` or `{<<{s}} <= x;` writes had no driver,
  so the crossings it launches were missing, with no warning. They are writes now, `++` and `--`
  also reads: of a member (`s.a++`), an element (`v[k]++`), in a condition or on a right-hand side
  (`q <= s++`), in a task or function, in `{<<8{a, b}} = x` and `assign {<<{s}} = x`. The
  variable that a `for` loop starts and steps is still no register. More crossings and lint
  findings can be listed. No schema or IR version change.

- **A module whose clock or asynchronous reset depends on an `` `ifdef `` branch is
  analysed on each of them (#639); hidden crossings are listed.** With
  `` `ifdef X .c(ca), `else .c(cb), `endif ``, only the crossings on `cb` were listed,
  with no warning. Those that need `X` are now listed too, by `query cdc` and `query
  rdc`, marked `[ifdef: with X]` (`only_with` in the payload) and at confidence 0.6 at
  most. The clocks do not become one domain, also where no `` `else `` stands. At
  most 8 choices beside the compile without defines are analysed; past that the
  build warns with the instances and the defines. A clock that an `` `ifdef `` changes
  outside of the connections of an instance (`assign`, `always`, a macro) is still not
  followed. See [build inputs](docs/usage/build-inputs.md). The first `update` by this
  version rebuilds the database (#526). No schema or IR version change.

- **A register that is also an asynchronous reset launches data, too (#641).** Once any flop
  used `rst_q` as its asynchronous reset, a crossing of `rst_q` behind an `assign` or
  `always_comb` (`assign c = rst_q & e;`) was missing. A reset net now hands the domains it has
  on into logic, but not into another reset net. Half of the rule of #213 changes with that; the
  limit on what a reset net takes in stays, so reset trees stay out of the report. A
  `set_false_path -from` another register behind the same logic no longer waives such a
  crossing. More crossings can be listed. No schema or IR version change.

- **A false path deep in the hierarchy no longer hides the crossing of another instance (#662).**
  With `set_false_path -from [get_cells p]` and `p2`, both of a module `mid` with a `wrap` in it,
  the crossing below another instance of `wrap`, `top.u`, was neither listed nor waived, without
  a warning. The same went for a `set_case_analysis` with such a path, and for a module that is
  analysed per instance for its clocks. Such a crossing is listed now, in a row without an
  instance if no path names it. If a module in there had two clocks tied together in one of its
  instances (`.ca(cb), .cb(cb)`), one such path or clock even emptied the whole list of
  crossings. More crossings can be listed. No schema or IR version change.

- **A module on a reset in one instance and on data in another hides no crossing (#651).** With
  `bf u1(.i(r_q), .o(rst_n)); bf u2(.i(x), .o(w));` the nets `rst_n` and `w` were one net, which
  counted as a reset, so a crossing that reached `w` through logic was missing, without a
  warning. Such a module is now analysed per instance, as one on two clocks is. Past the limit
  of that analysis (4096 instance paths) the net counts as data: the crossing is listed, with
  rows that may not be real. More crossings can be listed. No schema or IR version change.

- **A `set_case_analysis` or `[cdc] static` tie holds for the instances on the tied net only (#657).**
  With `bf u1(.i(a)); bf u2(.i(b));`, a tie on `a` hid the crossing of `b` through `u2`, too, and a
  tie on the select of one multiplexer picked the operand of every other one. Only
  `static_suppressed_count` told of it. The module is now analysed per instance. A tie on an input pin
  (`[get_pins v/en]`) no longer ties the net in front of the pin, so another instance on that net
  keeps its crossings, in the reset-domain report, too. `[cdc] static = ["u1/i"]` now names one
  instance, as `[get_nets u1/i]` does. Where the instances cannot be told apart (more than 4096
  paths), the tie does not hold and a warning says so. More crossings can be listed. No schema or
  IR version change.

- **A module on a clock in one instance and on data in another hides no crossing (#658).** With
  `bf u1(.i(clk), .o(k)); bf u2(.i(a_q & e), .o(v[0]));`, where the instance on data has an
  expression or a part of a net on each port, its ports counted as clock nets, and a crossing
  from `a_q` through `v[0]` was missing, without a warning; so was one into a reset domain. Such
  a module is now analysed per instance, as one with plain nets there is. Past the limit of that
  analysis (4096 instance paths) `cdc_analysis` says `degraded`. More crossings can be listed. No
  schema or IR version change.

- **A synchronizer cell used rightly in one place no longer hides a wrong use in another
  (#656).** `sync2 u1(.d(a_q)); sync2 u2(.d(b_q & e));` was one `n_flop` entry, for either use.
  Each use is now judged by what drives the cell and what follows it: `u2` is
  `logic_before_sync`, and a one-flop cell without a second flop behind it `no_synchronizer`.
  A first flop that feeds two instances of one cell is `logic_in_chain`, as with two cells, and a
  buffer cell that carries data of two clocks makes no crossing between them where there is none.
  The equal safe uses are one entry that names their instances and, in the new keys `sources`
  and `source_count`, the nets they cross on. Past 4096 instance paths the entry has the strictest
  verdict. `cdc_suspect_count` counts each use, so it can grow, and more crossings can be
  unsynchronized. No schema or IR version change.

- **A VHDL process with a classic clock edge has a clock (#646).** `if clk'event and clk = '1'
  then`, `not clk'stable`, `wait until clk'event and clk = '1'` and `wait until clk = '1'` clock
  a process like `rising_edge(clk)`, with the code that reads the edge of a concurrent
  assignment. Such a register was taken for logic, and every crossing into, out of or through it
  was missing. An event on data behind the clock edge is no clock. A process that tests an event
  but has no clear clock is named in the build warning of #631, whose text now covers both
  languages. More crossings can be listed. No schema or IR version change.

- **A bit that only gates another clock no longer makes a crossing wide (#625).** One bit of a
  register through two flops was `multi_bit_n_flop` when a second bit of it enabled a clock gate,
  whichever clock that was. It is an `n_flop` when the graph shows that the gated clock is not
  the capturing one and that neither is made of the other. A gate of the capturing clock, of one
  divided, inverted, muxed or generated from it, or of a clock that is not known counts as before.
  No crossing is added or gone; with asynchronous clock groups in the SDC, such a crossing is now
  waived like any synchronized one. No schema or IR version change.

- **A flop with an asynchronous control of any form has a clock (#631).** `always_ff @(posedge
  clk or negedge en_q) if (!en_q || x) q <= 0; else q <= a_q;` got no clock, and everything it
  captured was missing from `query cdc` and the reset-domain crossings, when the control had no
  reset-like name and was not tested as a plain `if (!en_q)`. What names and plain tests tell
  stays; after them the one edge that the body does not read is the clock, also when its name looks
  like a reset's. If that names no clock, the build warns with the processes' places. More
  crossings can be listed. No schema or IR version change.

- **Three VHDL forms no longer hide their crossings (#624).** A signal or port with a name
  the standard libraries use (`error`, `read`, `write`, `line`, `input`, `output`, `note`) is
  read and driven like any other, where the design declares it; a use of the library's own
  object still makes no net. `ieee.std_logic_1164.rising_edge(clk)` is a clock edge in a
  process. The target of `with sel select m <= ...` is driven, and so are those of an
  aggregate (`(a, b) <= ...`) and of a selected or conditional assignment inside a process.
  More crossings can be listed. No schema or IR version change.

- **A register that writes its hold out is no longer a two-stage synchronizer (#621).**
  `if (en) q <= a_q; else q <= q;` was listed as `n_flop` with 2 stages: a single flop
  passed as synchronized. The hold now reads as if it were not written, also at the top of
  the process, in a `case`, through nets that only copy the register (`assign n = q;`,
  `n = q;` in an `always_comb`) and for some bits of a bus (`s <= {s[1], a_q}`).
  Such a flop is `no_synchronizer`. Shift registers (`s <= {s[0], a_q}`) and two real
  flops stay `n_flop`; `stages` no longer counts a hold. On the validation SoC nothing
  changes. No schema or IR version change.

- **The run-time index of an `assign` target no longer hides its crossing (#623).** In
  `assign w[i] = e;` the register behind `i` decides which bit changes, but it was not
  read, so its crossing was missing with no warning; the same statement in an
  `always_comb` listed it. It is now read as logic, also in `w[i+:1]`, in a
  concatenation and at the output of a gate primitive, and so is an index in front of
  a member (`sa[i].a`), on either side and on a port. Constants, parameters, genvars
  and names from an imported package are not read there. More crossings can be listed;
  on the validation SoC nothing changes. No schema or IR version change.

- **A bit of a register used as a reset no longer hides its crossing (#622).**
  `always_ff @(posedge cb or negedge r_q[0]) if (!r_q[0]) ...`, with `r_q` clocked by
  `ca`, looked like a process with two clocks and was skipped (`cdc_analysis: "partial"`),
  and `.rst_n(r_q[0])` was not linked to the port at all, with no warning. Both are now
  read like a one-bit reset, in the CDC and in the RDC view; so are `r_q[i]` and `s.a`.
  A reset synchronizer built as a vector (`s <= {s[0], 1'b1}`, used as `s[1]`) is
  recognized. A bit on a port no longer counts as a process where a reset or clock-network
  net takes a clock domain through one process at most. More crossings are listed: 10 on
  the validation SoC, all from a register of a timing harness wired to the reset pins.
  No schema or IR version change.

- **A struct member in parentheses no longer hides its crossing (#620).** `q <=
  (s.a);`, `(s.a & d)`, `if ((s.a))`, `assign n = (s.a);`, `v[s.a]`, `'{s.a, d}` and
  members called like a built-in method (`pkt.last`) read nothing, because the grammar
  parses them as method calls, so the crossing of `s` was missing with no warning. They
  now read `s` like `s.a` does elsewhere, and `.d((s.a))` on a port is judged like
  `.d(s.a)` instead of as logic. A real method call (`v.or()`, `state.next()`) reads its
  object, as logic. More crossings can be listed; on the validation SoC nothing changes.
  No schema or IR version change.

- **The note that a false path waives only through a sub-module's port stays
  while one launching register needs it (#585).** `set_false_path -to
  [get_ports x]` that waives a crossing at the port `x` of a sub-module is
  a `sdc_port_waiver` entry (#294). With two launching registers and a second
  false path on one of them, the entry could be gone, though the other
  register was still waived by the wrong port only. No crossing is listed
  or waived differently. No schema or IR version change.

- **A false path on an instance or net of one top no longer waives the
  crossings of another (#584). Crossings can come back.** With `dst u (.d(x_q))`
  in `top1` and `dst v (.d(y_q))` in `top2`, neither instantiated,
  `set_false_path -through [get_nets x_q]` waived the crossing of `top2` as well,
  without a warning. So did `-from [get_cells x_q_reg]`, `-to [get_cells u]`,
  `-to [get_pins u/d]` and a port, and a testbench beside the chip was enough.
  `dst` is now analysed per instance for such an object. A name both tops have
  still stands for each top's own. Past the limit of that analysis the false
  path waives nothing, with a warning. No schema or IR version change.

- **A `get_ports` false path waives the crossings of its own port only (#583).
  Crossings can come back.** With `dst u (.d(x_o))` and `dst v (.d(y_o))`,
  `set_false_path -to [get_ports x_o]` waived the crossing of `y_o` as well,
  without a warning, and so did `-from`, `-to` and `-through [get_ports x_i]` on a
  chip in a testbench: `dst` was analysed once, which makes the two nets one.
  #516 fixed this for cells, pins and nets. Now the instances are analysed
  apart for ports, too, but only where a crossing may run through what the port is
  joined with, so other designs take no longer. Past the limit of that analysis
  the false path waives nothing and is a `sdc_undecided_false_path` entry, with a
  warning. The same holds beside a bit of a bus (`.d(b_o[1])`) or an expression
  (`.d(~y)`), for nets as for ports. A `get_ports` name that a module inside the
  design has, too, still names that port, but not where the analysis
  tells the instances of that module apart, now in more designs. No schema or IR
  version change.

- **An SDC path finds an instance that has a `/` in its own name (#529).** A
  flattening tool keeps a path as a name: `leaf \m/u1[0] (...)`. `{m/u1[0]}` named
  that instance, but nothing in it was found: `{m/u1[0]/q_reg}`,
  `[get_pins {m/u1[0]/q_reg/D}]` and `[get_nets {m/u1[0]/a_q}]` matched no net,
  and without an index (`\m/u1 `) not even `{m/u1}` did. All of them work now, for
  `set_false_path`, clocks and `set_case_analysis`, and with a `\/` as Tcl
  escapes it. **More crossings can be waived**, those the SDC names. A real
  hierarchy of the same path goes first, and stays as it was; a path that fits two
  such instances names neither, and the warning lists how to write each. An
  `update` of an older database reads such SDC files again, once. No schema or IR
  version change.

- **A flattened SDC name may keep the brackets of an index (#530).** For the
  element `u1[0]` of `m`, `m_u1_0_` was read, but `{m_u1[0]}`, the form of tools
  that keep the brackets, matched no net. So did `{m_u1[0]_q_reg}`,
  `{m_u1[0]/a_q}`, `{m_g[0]_u}` and globs like `{m_u*[0]}`. Both spellings now
  name the same element, for `set_false_path`, clocks and `set_case_analysis`,
  in SV and VHDL. **More crossings can be waived**, those the SDC names. And
  one waiver goes: where `m` has a register `s` and an instance array `s_reg`,
  `{m_s_reg[0]}` waived the crossings of `s` without a word; now it names the
  instance `s_reg[0]`, as `{m/s_reg[0]}` and `m_s_reg_0_` do. `{m_u1[0]}` never
  names an instance `m_u10`. An `update` of an older database reads such SDC
  files again, once. No schema or IR version change.

- **`-source` on the clock pin of a register names its clock (#533).**
  `create_generated_clock -divide_by 2 -source [get_pins div_reg/CK] [get_pins
  div_reg/Q]`, the form that FPGA and ASIC tools write, matched no net, so the
  clock had no master: `-include_generated_clocks` did not add it, and a
  divide-by-1 clock stayed a domain of its own. The pin (`C`, `CK`, `CP`, `CLK`)
  is now read as the net that clocks the register, in the copy its path names;
  with several candidates it names none, and the warning stays. **Crossings
  between the two clocks can now be declared asynchronous or drop out as the same
  clock**, as with `-source [get_ports ca]`. `create_clock [get_pins div_reg/CK]`
  is refused as before. A `-source` that matches no net is now always said, as a
  warning and a `sdc_clock_source` entry of `unmatched_names`. An `update` of an
  older database reads such SDC files again, once. No schema or IR version change.

- **An SDC command with an object query that is not read no longer covers more than
  it says (#609). Crossings can come back.** A query the parser does not know
  (`all_inputs`, `get_registers`, a proc, a misspelt name) or that names nothing
  (`[get_ports {}]`) was dropped with its option, so `set_false_path -from
  [all_inputs] -to [get_clocks B]` declared every crossing into `B` asynchronous.
  Alone, it did nothing, without a word. Such a `set_false_path`,
  `set_case_analysis`, `create_clock` or `set_clock_groups` is not read now, and
  the file warns with the query and the lines. A `set_clock_groups` keeps its other
  groups if two are left, a generated clock is read without its `-source`, each with a
  warning, and `-from [all_clocks]` beside another option reads as before. No
  schema or IR version change.

- **An SDC clock that is defined on no net is said (#532).** `create_clock` and
  `create_generated_clock` warned only when no net has the name of their object.
  Nothing was said when the object fits several copies (`[get_nets p/div]` with
  `p/div` and `x/p/div`), asks for a port and only an internal net has the name
  (`[get_ports div]`), or has no query (`create_clock ... div`, also when `div`
  is a port), though what other commands say of the clock had no effect then.
  Each is now a `sdc_clock` entry of `unmatched_names` with `reason` and
  `copies`, last, and a warning with what to write. A path that fits several
  copies which are analysed as one still defines the clock on each; that is a new
  `sdc_clock_copies` entry. No crossing is newly waived or listed. An `update` of
  an older database brings its summary up to date, once. No schema or IR version
  change.

- **A clock named in braces or quotes can be named by other commands (#531).**
  `create_clock -name {clk_b}` was stored with its braces, `"clk_b"` with its
  quotes and `b\[0\]` with its backslashes, so no `get_clocks` found it.
  `set_clock_groups -asynchronous -group a -group clk_b` had no effect, without
  a word, and `set_false_path` said that it names no clock. The name is now the
  one Tcl gives it, for `create_clock`, `create_generated_clock`,
  `-master_clock`, `get_clocks "clk_b"`, `-group` lists (`{a {b[0]}}`) and UPF
  power domains. Crossings that the SDC declares safe or asynchronous are now
  treated so. A `-group` object that names no clock, or is a pattern (`{clk_*}`,
  which a group does not read), is a new `set_clock_groups` entry of
  `unmatched_names`, with a warning and a `query cdc` note. An `update` of
  an older database parses the files with such a name again, once. No schema or
  IR version change.

- **User-defined primitives are followed (#629); hidden crossings are listed.** A
  net driven by an instance of a `primitive` had no driver, so a crossing through a
  mux of a cell library, or into a flop that is a primitive, was not listed, with no
  warning. The table is now read for what it does: each instance is a gate, a
  flop or a latch as the same code by hand would be, also where the primitive is
  declared in another file, and in `merge`. A table with one input that copies or
  inverts is a buffer or an inverter; every other table without a state is logic of
  all its inputs. If the clock of a table with a state cannot be told, its output is
  followed as logic of all its inputs, and the build warns with the name of the
  primitive; it also warns when a primitive is not declared alike everywhere. An
  instance without a name is an INSTANCE too, named `<primitive>@<line>`, and a
  black box if no file declares it. See [analyses](docs/usage/analyses.md). The first
  `update` by this version rebuilds the database (#526). No schema or IR version
  change.

- **A positional connection that stands for one of another `` `ifdef `` branch binds to
  the same port (#579); hidden crossings are listed.** In `` cap u (cb, `ifdef X a_q,
  `else b_q, `endif q); `` without defines, `a_q` was bound to no port, and its
  crossing was not listed, with no warning. It now binds to its port in the compile
  that reads its branch, at 0.6, as it does by name; also in the place of a blank,
  for parameter overrides, for an instance or module that is in a skipped branch
  itself, and when the branches share the comma behind the `` `endif ``. That last form
  was a syntax error, so the skipped branch was dropped. See
  [build inputs](docs/usage/build-inputs.md).
- **Two clocks on one port of an instance, one per `` `ifdef `` branch, are no longer one
  clock (#579).** `` `ifdef X .c(ca), `else .c(cb), `endif `` made `ca` and `cb` one
  domain, which hid every crossing between them. Each is a
  clock of its own now (see #639). Resets in `rdc` likewise. The first `update` by
  this version rebuilds the database (#526). No schema or IR version change.

- **An attribute in a positional connection list is no part of the connection
  (#577); hidden crossings are listed.** `cap u (clk_b, (* keep *) a_q, q);` bound
  the port to `(* keep *) a_q`, which also read a net `keep`: the crossing was
  `unknown` at 0.6, and not listed if the attribute alone stood in a skipped
  `` `ifdef `` branch. With nothing behind the attribute (`cap u ((* keep *) ,
  clk_b, a_q, q);`) the list was a syntax error, the connections behind it moved,
  and the crossing was not listed. The list is now read as without the
  attributes, with a blank where nothing is left. The first `update` by this
  version rebuilds the database (#526). No schema or IR version change.

- **An instance whose first positional connection is a bit select is an instance
  (#569); hidden crossings are listed.** `cap u (q[2], clk);` made no instance
  when it stood behind a declaration, an `always` or an `assign`: the grammar
  reads it as one of a user-defined primitive. So no crossing into `cap` was
  listed, `tree` and `query instances-of` left the instance out, and `lint` called
  `cap` dead, with no warning. The same held for `v[i]`, `{v[1]}`, `s.b[1]`,
  `cap #(1) u (...)`, instance arrays and lists of instances, and for an attribute
  in front of the instance wherever it stands. An instance of a primitive that
  the same file declares, one without a name and one with a drive strength stay
  primitives; one of a primitive in another file is now a black box, as it is
  with a plain net first. The first `update` by this version rebuilds the database
  (#526). No schema or IR version change.

- **`` `undefineall `` is read (#538); hidden crossings are listed.** The macros
  stayed defined behind it, so the wrong side of a later `` `ifdef `` was read,
  and a crossing in the other side was missing, with no warning. It now undefines
  every macro that the sources define, in earlier files too. The macros of the
  command line stay (`-D`, `+define+`, configuration), with their own text if
  a source had redefined one. The first `update` by this version rebuilds the
  database (#526). No schema or IR version change.

- **An inverter in front of or inside a synchronizer no longer counts as glitch
  logic (#606).** `assign n = ~a_q;` in front of two flops was
  `logic_before_sync`, and `m <= ~a_q;` in the first one `logic_in_chain`. An
  inverter has one input and cannot glitch, so both are now what they are without
  it: `n_flop` for one bit, `multi_bit_n_flop` for a bus, `no_synchronizer`
  where there is none. This holds for `~x`, `!x` of one bit, `not` primitives,
  modules that only invert, `.d(~a_q)`, and `not a_q` in concurrent VHDL
  registers. `~a_q & b_q`, `~|v` and `!v` of a bus stay logic. Reset
  synchronizers, handshakes, gray codes, clock gates and aliases read an
  inverted net as before, so no row is added or gone. The first `update` by this
  version rebuilds the database (#526). No schema or IR version change.

- **A synchronizer behind a VHDL `d => q(1)` is recognized (#574).** With #520 the
  crossing through such a port map is listed, but always as `unknown`. The linker
  now records that a static part of a declared net is copied, so two flops behind
  `d => q(1)` are `n_flop`. Different bits through a synchronizer each, a slice
  (`q(2 downto 1)`) and `q(i)` in a `for ... generate` are `multi_bit_n_flop`.
  A run-time index or a `constant` as index stays `unknown`. The first `update` by
  this version rebuilds the database (#526). No schema or IR version change.

- **An expression on a port no longer ends the path (#520); hidden crossings
  are listed.** `cap u (.d(~a_q));` carried nothing from `a_q` into the instance,
  so the crossing was missing from `query cdc`, and with `.rn(!r_q)` the reset
  crossing from `query rdc` too, with no warning. Any expression is now followed
  like the same expression in an `assign` in front of the instance, and judged
  the same: `{a_q}` can be synchronized inside the instance, `a_q & en`
  is `logic_before_sync`. It holds for inputs, outputs (`.q({x, y})`), positional
  connections, struct and record members, run-time selects (`.d(v[i])`, until now
  documented as not followed) and VHDL port maps (`d => not a_q`, `unknown`).
  Expressions on a clock port still join no domains. More crossings are listed: on the
  validation SoC 463 -> 502 with the SDC and 1199 -> 1246 without. An `update` of an
  older database parses the files with such a connection again, once (`expression
  on a port not recorded`). No schema or IR version change.

- **`build` and `update` match wildcard `get_cells` names faster (#600).** A
  name such as `*ex1a_ex1b_reg_q*` may be a flattened netlist name, so the
  linker compares it with the flattened name of every instance chain of the
  design. It built those names again for each such name; it now builds them
  once per link, and matches a name that stands in several SDC files once. An
  `update` after a comment-only edit of a real SoC with four such names went
  from 8.5–9.5 s to 2.9–3.5 s. The results are the same.

- **`detect-changes --closure` lists every file that `update` parses again (#536).**
  It followed the stored includes and macro uses of a changed file only. A file that
  tests a macro which is no longer defined, one that includes a header which was
  missing and exists now, or one that calls a changed package task was not listed. It
  now runs the steps of `update` up to the link, without a write, and gives the same
  reasons. When the next `update` would rebuild everything, a note on stderr (`rebuild`
  in `--json`) says why. With `--git`, `--svn`, `--p4` or `--vcs` it lists the stored
  dependents, now also of an added file, and notes that the list may be incomplete.
  Exit codes, and the output without `--closure`, are unchanged.

- **A database in WAL mode on a file system without WAL gives a clear message, and
  `update` rebuilds it (#525).** Copied to, or mounted from, some network file
  systems, a database that `build` wrote elsewhere cannot be read by SQLite.
  `update` stopped with `OperationalError: unable to open database file` and `query`
  with a Python traceback. `update` now does a full rebuild and says `the database
  cannot be read here: ...`; the commands and MCP tools that only read say the same
  and name `hdl-kgraph build`. A locked or damaged database is still an
  error, not a rebuild.

- **`update` follows a parameter override into an instance array (#540); `query cdc`
  names the net `build` names.** With `leaf #(.W(K)) u [3:0] (.d(a_q));` in `mid`,
  the value of `K` decides whether `a_q` is split over the elements. When another
  file's `mid #(.K(1)) m` became `.K(2)`, `update` kept the reading of the array as
  it was. It now resolves the connections of such arrays again, also when the
  override is handed on over several levels, when the default it is written with
  changes, and when an instance comes or goes. Other edits resolve no more
  references than before. No schema or IR version change.

- **`update` follows an edited filelist (#581).** After a filelist listed the same
  files in another order, `update` kept the links of the old one, so what depends on
  the compile order could differ from a `build`: the unit that owns a header, and
  the `order` of the filelist's edges. It now links all files again; only files
  that read another macro then are parsed again. The filelist's own rows were never
  updated either: its edges to added or dropped files, its `+incdir+` and options,
  and its content hash, so every later `update` found it changed again and did not
  report that the database is up to date. No schema or IR version change.

- **A header that several files include in a module of the same name is analysed in
  each of these modules (#512); it no longer hides a crossing.** An ASIC and an
  FPGA version of a block, or testbenches that share a body, define one module name
  each and may include one header in it. Its processes and instances were stored
  once and read in the module of the last file, so a crossing in an earlier one was
  not listed, with no warning, and `lint` reported its nets as undriven or unread. A
  false path on a pin of a black box in the header waived the crossing of the first
  module instead of the last one's. Now each module has its own copy of what the
  header declares; its node ids end with the module's file
  (`cap.svh::process:top.always@1@in:rtl/a.sv`). All other ids stay as they are.
  `build` and `update` warn when files define one module name and share a header in
  it, since a compile takes only one of them. When an edit starts or ends such a
  sharing, `update` parses the other file again (`another module top includes
  cap.svh too`). No schema or IR version change.

- **A VHDL register written as a concurrent assignment is clocked (#519); hidden
  crossings are listed.** `q <= a_q when rising_edge(clk_b);` was stored as
  combinational logic, so no crossing from or into `q` was found and its clock
  could be missing from the domains, with no warning. It is now a register on
  that clock, as are the forms with `clk_b'event and clk_b = '1'`, with an
  asynchronous reset in front (`'0' when rst = '1' else ...`, also in the RDC
  view) and `guarded` in a block with a clock edge. Two in a row are recognized
  as a synchronizer; logic, loads without the edge and a register that
  holds its value are not. An `update` of an older database parses the VHDL files
  with a concurrent assignment again, once (`clock of a concurrent assignment
  not recorded`). No schema or IR version change.

- **`detect-changes` lists a removed header once (#534).** A header that a filelist
  names and a file includes was listed as changed (`M`) and as removed (`D`) when
  it was gone; now it is `D` only. The missed crossing of #534, when such a header
  is created after the build, is fixed by #543 below: the files that include it are
  re-parsed (`include 'body.svh' now resolvable`).

- **A query says when the last `update` did not finish (#524).** `update` commits
  the new graph, then recomputes the summaries. Cut off in between (out of memory,
  Ctrl-C), it leaves the clock, CDC and RDC summaries of the older design, and
  `query cdc` answered "no CDC suspects found" from them without a word. Every
  command that reads the database, and `detect-changes`, now prints `warning: an
  update of this database did not finish or is still running, so this answer may be
  out of date; ...` on stderr. A JSON object (`--json`, `tools`, MCP answers) also
  gets the text as its last key, `database_warning`; `mental_model` lists it in
  `trust.warnings` too. Exit codes, JSON lists and answers from a good database
  stay as they are.

- **`update` rebuilds once after the tool was upgraded, also when no file
  changed (#526).** It said "up to date" and kept the older version's graph and
  summaries, so a crossing that a fix in the new version lists stayed hidden until
  some file was edited; and then only the summaries and the edited files were new.
  The database now records the version and a digest of the installed sources, and
  the first `update` by another tool says `full rebuild: the tool changed (2.6.0 ->
  2.7.0)`. A database without the record, from any earlier version, is rebuilt
  once. In a checkout of the tool, every change of its sources counts. `watch`
  does this when it starts; `detect-changes` adds a note on stderr and, with
  `--json`, the key `tool_changed`, and keeps its exit code. One new `meta` key,
  `tool_fingerprint`; no schema change.

- **A half false path through a net is judged by the crossings past logic
  (#523).** With `assign m = ~a_q; ... q <= m;`, `set_false_path -setup
  -through [get_nets a_q]` and `-hold -from [get_clocks a] -to [get_cells
  q_reg]` waive the crossing together, but the first line was still a
  `sdc_half_false_path` entry with the warning that it waives no crossing. It
  is not said any more. In turn, such a half is said when a crossing past logic
  that it matches stays listed, also if the one on its own net is waived: that
  one had no note. No crossing is newly waived or listed. An `update` of an
  older database computes the summaries again, once. No schema or IR version
  change.

- **A false path to an inout pin waives the crossing behind it, and a pin
  before a reset is said (#522); some crossings are newly waived.** `set_false_path
  -to [get_pins u/d]` waived nothing, silently, when `d` is an `inout` and
  logic of `u` lies between it and the flop. It now reads as an input pin
  does, for the paths that enter `u` by the pin and end in a flop of `u`. A
  `-from` inout pin before logic still waives nothing there, and neither does
  a `-to` / `-from` pin whose path ends in a flop's asynchronous reset (CDC and
  RDC). Both are now said: a `sdc_pin_feed_through` entry with `reason:
  "inout"` or `"reset"`, a build warning and a `query cdc` / `query rdc` note.
  `-through` the pin waives them, as before. An `update` of an older database
  with a `get_pins` false path computes the summaries again, once. No schema
  or IR version change.

- **`update` follows an included header that is no source file (#543); it no
  longer hides a crossing.** A header with another suffix (`` `include
  "body.inc" ``), one in a `+incdir+` directory that no filelist names, and one
  that an `exclude` pattern matches had no recorded hash: after an edit
  `update` said "up to date", and `query cdc` gave the old result, for example
  a synchronizer that is gone. Every file now records what its includes
  resolved to and the hash of what was read, and `update` and `detect-changes`
  check both. That also covers a missing header that is created, one that is
  removed, and one that now comes first in the search, also when the include
  names it by a macro (`` `include `HDR ``, #535). `detect-changes` lists
  the header, `watch` reacts to it. An older database has the files with an
  include parsed again once (`included files not recorded`). Also fixed: with a
  macro named `fallback` in an `` `ifdef `` every `update` failed with
  `KeyError: 'fallback'`. No schema or IR version change.

- **A false path to or from a pin that a path only passes is said (#518).**
  `set_false_path -to [get_pins u/d]` waives nothing on a path that enters `u`
  at `d`, leaves it again and ends in a flop of the parent, and neither does
  `-from [get_pins u/q]` where no flop of `u` launches the path. That is as
  intended and stays, but nothing said so. Such a line is now a
  `sdc_pin_feed_through` entry of `unmatched_names` (`file`, `line`, `role`,
  and `listed`, the nets of the crossings that stay listed), a build warning
  and a `query cdc` / `query rdc` note; `-through` the pin waives such a
  crossing. No crossing is newly waived or listed. An `update` of an older
  database with a `get_pins` false path computes the summaries again, once.
  No schema or IR version change.

- **A `` `define `` in a skipped `` `ifdef `` branch no longer changes the macro for
  later code (#511); hidden crossings are listed.** Without defines, the last
  `` `define `` or `` `undef `` read gave a macro its text, whichever branch it was
  in. After `` `ifdef FPGA `define CAP_CLK clk_a `endif `` every flop on
  `` `CAP_CLK `` was read on `clk_a` instead of `clk_b`, at full confidence, and
  **its crossing was not listed**, with no warning. A use now has the text a
  compile without defines gives it, which is what a build with an unrelated `-D`
  reads. Inside the skipped branch its own text holds, and a macro that only
  skipped branches define keeps its text. A problem in shared code that only the
  `FPGA` build has now takes `-D FPGA` to be seen. A skipped branch that gives a
  macro a text that does not parse no longer causes a fallback and its warning.
  The SoC's graph is identical. An `update` of an older database built without
  defines rebuilds it once if a skipped branch sets a macro (`macro_reading` is
  now `plain-text`). No schema or IR version change.

- **Arguments of a skipped `` `ifdef `` branch no longer shift a task or function
  call (#510); hidden crossings are listed.** Without defines, `input logic dbg`
  in such a branch took a place in the argument list. `load(d, v, a_q)` then gave
  `a_q` to `dbg`, so nothing drove `a_q` and **its crossing into another clock was
  not listed**. An argument without a direction behind it (`q1`) became an input
  with the same result, by name too. Arguments now bind and inherit as the ports
  of an instance do (#487, #488): what a compile without defines binds is
  unaffected by the skipped branches, and those of a skipped branch are matched
  apart. This holds for tasks and functions of the module, of the file and of
  packages, also in another file. A synchronizer written as a task with such an
  argument is now recognized (`n_flop/2`, was `logic_in_chain`). The SoC has no
  such argument, and its graph is identical. An `update` of an older database
  built without defines that holds a subroutine and tests a macro rebuilds it once
  (new meta key `subroutine_arguments`). No schema or IR version change.

- **One constant element of a register crosses as one bit (#548).** `assign w =
  q[1];` through two flops was judged by the width of `q`, so a proper
  synchronizer of one bit read `multi_bit_n_flop`, unsynchronized, for a packed
  vector as for an unpacked array. It is now `n_flop`, written with a number or a
  constant (`q[K]`), read directly, through an `assign` or through ports. All
  reads of the register that can reach the capture clock count together: a second
  element, a slice, a variable index, an enable or a reset taken from it leaves
  the crossing wide. So does whatever the graph cannot decide: an element that is
  itself a vector, a type name that is not known to be one plain vector, a
  parameter whose value differs or is not known, a black box or a `bind` on the
  net, another declaration in a skipped `` `ifdef `` branch. The graph has no edge
  for a hierarchical reference (`u.q[2]`, `bus.q[2]`, `$root.top.q[2]`, a VHDL
  external name), so such a name anywhere in the design leaves the nets it can
  mean wide; so do an `initial` block, a `let`, a clocking block or a modport
  expression that reads the register. On the SoC only the four
  crossings of #509 change back (`soc_top.pmu_cpu_iso_en` under four tops), so
  every count is the one from before #509 (`unsynchronized_count` 312 and 212
  with `-D SYNTHESIS`). With this, a queue or dynamic array (`logic q [$]`)
  counts as multi-bit; it had been read as one element. A VHDL process records
  no register transfers, so its crossings read `unknown` as before. The first
  `update` of a database that has a process reading a multi-bit net rebuilds it
  once (`cdc_reading` is now `elements`). No schema or IR version change.

- **`update` no longer fails with `KeyError: 'kind'` when an undeclared net's
  port goes (#495).** With `leaf u(.a(n));` and no `n` in the parent, an edit
  that took `leaf`'s port `a` away, or `leaf` itself, or its file, ended with a
  traceback, on both link paths. The graph was written, with an edge to a
  missing node, and `query cdc` gave the summary of before the edit, which can
  **hide a crossing**, until the next command rebuilt. The other way round,
  a port that came, left out the edge from the module to the net. Now the
  module's edge comes and goes with the net, also where files define modules of
  one name and share it. Should an edge point at a missing node all the same,
  the write is rolled back and the update rebuilds. The next `update` of an
  older database without such an edge parses the file again, once (`module of an
  undeclared net not recorded`). No schema or IR change; the SoC's graph is
  identical.


- **An SDC path that fits instances of two different modules names nothing
  (#521); hidden crossings are listed.** With `leaf p` in `top` and `other p`
  in `top.w`, `set_false_path -to [get_cells {p/q_reg}]` waived the crossings
  of both, with no warning; with both `p` of one module it matched no net, as
  documented. It now matches no net in both cases, with the warning, for
  registers, pins, nets and black-box pins, in the `/`, `:` and flattened forms,
  and for a clock defined on such an object. A path that only one instance fits
  (`w/p/q_reg`), a glob in an instance step (`{*/p/q_reg}`) and
  `set_case_analysis` read as before. An `update` of an older database with
  such objects computes the summaries again, once. No schema or IR version
  change.

- **`query subsystems` gives the same answer on every run (#557).** Several files
  can define a module of the same name and include the same header in it. An
  instance written in that header belongs to each of those modules, but its
  relations went to only one of them, which could be another one on the next
  `build` or `update`; and the SQL version of the summary (bounded `update`)
  listed the instance under one of them only. Each module now has its subsystem
  and its relations, in both. Of same-named instances of one top (the arms of an
  `` `ifdef ``, or one in a header and one beside it) the first by id now keeps
  the plain `top/instance`; before, it was the first one read, so `update` could
  name another one than `build`, and swap their relations. An older database is
  corrected when its summaries are next computed. No schema or IR version change.

- **A false path on one instance's net no longer waives the crossing of another
  instance of the same module (#516); hidden crossings are listed.** Two
  instances on the same clocks (`dst u (.d(x))`, `dst v (.d(y))`) were analysed
  once, and their ports merged `x` and `y`. `-through [get_nets x]`, `-from
  [get_cells x_q_reg]`, `-from [get_pins s1/q]` or `-through [get_pins u/d]`
  waived both crossings, with no warning. The modules that merge the named net
  are now analysed per instance path (#180), so exactly the named instance's
  crossing is waived; `-from [get_cells s2]`, which did nothing, waives its own.
  Past the expansion limit the false path is undecided and both stay listed.
  `get_ports` objects keep their reading. An `update` of an older database with
  a false path on an object computes the summaries again, once. No schema or IR
  version change.

- **A false path from one of several launching registers no longer waives the
  whole crossing (#517); hidden crossings are listed.** Registers of one clock
  that reach a capturing process through common logic (`assign m = a1_q ^
  a2_q;`) are one crossing, named after the nearest of them. `-from [get_cells
  a1_q_reg]`, `-through [get_nets a1_q]` or `-from [get_cells u1]` waived it
  when they named that register, though `a2_q`'s path is still timed, and did
  nothing, silently, when they named another one. Now the crossing is waived
  only when every register that reaches it is, by one command or several. Else
  it stays listed under a register that is timed, and its entry ends with the
  new `waived_launchers`, the processes of the waived ones (at most 5,
  `waived_launcher_count` past that), which `query cdc` prints. The wrong note
  that no crossing passes through `-through [get_cells u2]` is gone when a
  register in `u2` launches one with others. The CDC entry of a reset net now
  agrees with the RDC view, which kept the launchers apart. Counts of designs
  without such a line do not change. An `update` of an older database with a
  false path on an object computes the summaries again, once (new value of the
  meta key `cdc_reading`). No schema or IR version change.

- **A false path on a pin of an instance waives only the paths that pass that
  pin (#515); hidden crossings are listed.** `-through [get_pins u/d]` was read
  as the net on the pin, so it also waived the crossing into another copy `v`
  on that net and the one through logic of the parent, with no warning; so did
  `-to` / `-from` such a pin when the crossing is on the pin's own net. Now an
  input pin names the paths that go on into `u`, an output pin those that come
  out of it (not a capture inside `u` beside the pin), alone and with other
  options, in CDC and RDC alike; a path straight through `u` passes both. A
  crossing only some of whose paths pass the pin, or that the graph cannot
  place (a module analysed once for an instance in `u` and one outside), stays
  listed with the `sdc_undecided_false_path` note. A `-to` output or `-from`
  input pin is read the same way on its net and is still noted, with new words:
  "it is read as a point on the path, waiving only the crossings on its net
  that pass it". To waive every load of a net, name the net: `get_nets a_q` and
  `get_nets u/d` read as before, as do black-box and register pins. An `update`
  of an older database with such an object computes the summaries again, once,
  also with no file changed (new value of the meta key `cdc_reading`). No
  schema or IR version change.

- **`update` rates a reference to an undeclared net as `build` does (#496).**
  After an edit of a module's file, even a comment, the dataflow between an
  instance of it and an undeclared net (`ff u(.d(n));` with no `n` in the
  parent, or `.*`) went from confidence 0.6 to 0.8, on both link paths, and so
  did a crossing on that net and `min_confidence` of its clock domains: a
  stored net looked like a declaration. The crossing was listed all the same.
  Such a reference now stays ambiguous (0.6). The next `update` of an older
  database parses the files whose references are rated too high again, once
  (`confidence of an undeclared net too high`). `build` gives what it gave. No
  schema or IR change; the SoC's graph is identical.

- **A signal declared by a type name alone keeps its type (#514); unsafe
  crossings no longer pass as synchronized.** The grammar reads `byte_t q;` as
  a net declaration with the type's name in front, and the SIGNAL got no
  `type_text` and `is_net: true`. So eight bits through a two-flop synchronizer
  were reported as `n_flop/2`, **synchronized**, where `logic [7:0] q` is
  `multi_bit_n_flop`. This hit every form that gives only a name: a typedef of
  a vector, struct or enum, local or imported, with or without an initial
  value. The name is now stored as `type_text`, and `is_net` is left out, as
  the text alone does not tell a variable's type from a user's nettype. The
  typedef is not looked up: a named type counts as wide, as `p::bit_t q;` did
  before, so a one-bit type through a synchronizer is a false alarm, on the
  safe side. On the SoC 65 signals (64 with `-D SYNTHESIS`) get their type and
  no crossing changes. An `update` of an older database that holds such a
  signal rebuilds it once (`port_declarations` is now `named-types`). No schema
  or IR version change.

- **`update` resolves a header that like-named modules share in the module
  `build` does (#497).** When two files define a module of the same name and
  both include a header in it, the header's processes and instances are stored
  once, and `build` resolves their names in the module compiled last. `update`
  could take another file's: after a comment in `a.sv`, or in a module the
  header instantiates, **a crossing in the last module was no longer listed**,
  and one that `build` does not list could appear. The default path was
  affected, and `--no-bounded-link` with three or more such files. Both now go
  by compile order. Three more cases are fixed with it: on the default path, a
  net that the header itself declares was not found in the last module; with
  `--no-bounded-link`, the summaries lost a crossing between two such headers;
  and the SDC pin of a black-box array in such a header was sized by one module
  in memory and by another in SQL, so the default `update` could waive another
  crossing than `build`. Files with such a header that an older version stored
  are parsed again by the next `update`, once (`shared header's module not
  recorded`). `build` still reads the header in one module only. No schema or
  IR change; the SoC's graph is identical.

- **An unpacked array counts as multi-bit (#509); unsafe crossings no longer
  pass as synchronized.** The multi-bit check read the packed range only, so
  `reg q [7:0]` or `logic q [8]` through a two-flop synchronizer was reported
  as `n_flop/2`, **synchronized**, where `reg [7:0] q` is `multi_bit_n_flop`,
  unsynchronized. Now unpacked dimensions of more than one element count, on
  ports (ANSI and not) and signals, in the module and through the port of a
  synchronizer module; an unknown size (`[N]`) counts as many, as in a packed
  range. `[0:0]` and `[1]` are one element. FIFO memories do not depend on
  this check and read as before. One constant element (`assign w = q[1];`)
  is judged on its own (#548, above). An older database that holds such an
  array is rebuilt by its next `update`, also with no file changed (new meta key
  `cdc_reading`). No schema or IR version change.

- **A blank positional connection keeps its place (#508); hidden crossings are
  listed.** `cap u_cap(, clk_b, a_q, q);` leaves the first port open (IEEE 1800
  §23.3.2.1). The blank was dropped, so each signal behind it bound to the port
  before its own (`en`=`clk_b`, `clk`=`a_q`, `d`=`q`), and the crossing into the
  instance was **missing from the CDC view**, with and without defines. A blank
  between two connections (`(clk_b, , a_q, q)`) gave no sign of it; a leading
  one counted as a parse error, and behind it a one-letter name or a digit
  (`(, x, , q)`) was lost altogether. A blank is now a connection with an empty
  expression, as `.en()` is: the others bind to their own ports, lint reports
  `open-port` for the blank's port instead of `unconnected-port` for the last
  one, and a leading blank is no parse error. In a build without defines a
  blank counts when that compile reads it, whatever a skipped `` `ifdef ``
  branch has in its place (#487). A comma too many at the end of a list still
  binds to nothing. Connections by name are unchanged. `update` rebuilds an
  older database once if it holds positional connections (the meta key
  `positional_bindings` has a new value); no schema or IR version change. The
  SoC's graph is identical (it connects nothing by position).

- **Quartus's `entity:instance` anywhere in an SDC path no longer reads as two
  instances where the design has both (#513); such a false path or tie stops
  hiding another instance's crossing.** `{leaf:p:q_reg}` is Quartus's name of
  the register `q` of the instance `p` of the module `leaf`. Beside an
  instance *called* `leaf` that holds a `p`, it named that `p`'s register, with
  no warning, in every form: `{leaf:p:a_q}`, the instance `{leaf:p}`,
  `{m:leaf:p:q_reg}`, `{leaf:p|q_reg}` with a declared separator, a black-box
  pin, `set_case_analysis` and clocks. Such an object now matches no net, with
  the usual warning, as #478 made it for the last step (`leaf:s_reg`). Write
  `leaf/p/q_reg` for the one and `p/q_reg` for the other. An instance `p` of
  `leaf` outside the scope the path names blocks nothing. No schema or IR
  change.
- **`s_reg_0_` names the element `s_reg[0]` of an instance array, no longer
  the register `s` beside it (#475); such a false path or tie stops hiding
  the register's crossing.** Where a register name is also an instance's, the
  instance wins (#316), and `{s_reg[0]}` follows that beside `leaf s_reg
  [1:0]` (#328). Its Design Compiler spelling did not: `[get_cells s_reg_0_]`
  and `[get_pins s_reg_0_/D]` waived the flop `s`, with no warning, and the
  element stayed listed. The first now waives `s_reg[0]`, as `w_0_` does for
  an array `w`; the second matches no net, with the usual warning, as
  `{s_reg[0]/D}` does. The same holds in `-from`, in two dimensions
  (`s_reg_1__0_`), under a path (`m/s_reg_0_`), for `set_case_analysis` and
  for a clock. An index past the array's bounds, or an array in a generate
  block, still leaves the name to the register. No schema or IR change.
- **A glob in the last name of an SDC path, or a second parent module, no
  longer makes an ambiguous path name every copy (#477); such a false path
  stops hiding crossings of an instance it does not tell apart.** With an
  instance `u` under both `x` and `y`, `u/a_q` and `{u/a_*}` do not say which
  `u` is meant, so they match no net. A path in Quartus's `:` form or a
  flattened name did not follow that rule when the net, register or pin was a
  glob (`{u:a_*}`, `{x:u:*_reg}`, `{u_a_*_reg}`, `{u_a_*}`), nor, with a `u`
  in two different modules, for any name (`{u:a_q}`, `u_a_q_reg`): it waived
  both copies, with no warning. Such an object now matches no net, with the
  usual warning, as does a clock on it and a pin of a black-box cell
  (`{u:u_bb:*}`). A glob in the instance path (`{*:u:a_q}`, `{u*:a_q}`,
  `{[uv]:a_q}`), `{u[*]/a_q}` and `{u:*:a_q}` still name every copy. The
  graph gains an optional `leaf_glob` attr on the CONSTRAINS edges; no schema
  or IR change.
- **A flattened name in an SDC object follows the case rule of its design
  (#479); in SystemVerilog such a false path or tie stops hiding crossings
  of an instance it does not name.** The reader of flattened names ignored
  case, though SystemVerilog names are case-sensitive: with SV instances `M`
  and `U`, `m_u/a_q`, `m_u_a_q_reg` and `[get_cells m_u]` waived (or tied)
  `M/U`, with no warning, and so did unflattened paths (`m/u/a_q`,
  `[get_cells u]`), as a path that matches nothing is tried as a flattened
  one. Such an object now matches no net, with the usual warning. In VHDL,
  where names are not case-sensitive, `M_U/A_Q`, `M_U_A_Q_reg` and
  `[get_cells M_U]` matched no net; they now name `m/u`, as `M/U/A_Q` does.
  In a path that crosses languages each instance and generate label is read
  by its own, globs (`{M_*_L}`) included. The readings an ambiguity warning
  lists keep the case of the object. No schema or IR change.
- **`update` follows a header that only the text used instead of the
  both-branches one includes (#484).** When a file's both-branches text does
  not parse, a text with some conditionals resolved is used (#408), and it can
  include another header, for example through `` `include `CFG_HDR `` when a
  skipped branch redefines `CFG_HDR`. That was recorded nowhere: after an edit
  to the header, `update` failed with `KeyError: 'kind'`, and in a design with
  a VHDL file (or `bounded_link=False`) it kept the old content, so **a
  crossing whose synchronizer was removed stayed `n_flop`** and the next
  `update` said up to date. `build` was right. The header now has an `INCLUDES`
  edge from the file, so `impact` names it, and a missing one is a stub and a
  warning. Headers that only a tried and rejected text includes are followed by
  `update` too. Such a header is still parsed on its own, so later files see
  the same macros. Files that an older version stored are parsed again by the
  next `update`, once (`fallback includes not recorded`).
  Two more cases that need no conditional are fixed with it: a header listed
  in a filelist between two files that include it, when the first drops the
  include (`KeyError: 'kind'`), and a missing header that is created and is
  included by another header, whose includers `update` did not parse again. No
  schema or IR change; the SoC's graph is identical.

- **`update` follows the macros of a file that calls another file's package
  task (#483).** A file whose clocked process calls such a task (#284) is
  parsed a second time, with the task's body, and was then stored without the
  macros it tests and expands. When an earlier file started or stopped
  defining one, or changed it, `update` did not parse the caller again and the
  next one said up to date: a crossing in an `` `ifdef `` branch that
  `` `define BYPASS `` turned on stayed **missing from the CDC view**. `build`
  was right. The record is now kept, so `update` parses the caller again
  (`` `BYPASS now defined ``) and equals a build. Files that an older version
  stored without it are parsed again by the next `update`, once, even when no
  file changed (`macro state not recorded`). No schema or IR change; the SoC's
  graph is identical.

- **An index in an SDC path step is no longer read as a glob character
  class (#474); such a false path or tie stops hiding unrelated
  crossings.** `[get_cells {u1[0]}]` also matched the text `u10`, so for an
  array that is not in the build, or an index past its end, `{u1[0]}`,
  `{u1[0]/q_reg}`, `[get_pins {u1[0]/q_reg/D}]`, `{m/u1[0]/q_reg}`, a
  flattened `{m_u1[0]/a_q}` and `set_case_analysis 0 [get_pins
  {u1[0]/sel_reg/Q}]` waived (or tied) the instance `u10`, with no warning;
  the bare `{u1[0]}` did so even beside a real array `u1`, whose element
  stayed listed. A `create_clock` on `{u1[0]/div_reg/Q}` backed the clock of
  every `div`. Now `[N]`, `[*]` and `[N:M]` after a name are an index in
  every step, as #298 made them in a leaf: the object names the element, or
  matches no net, with the usual warning. **This reverses one reading**:
  `{u[12]}` and `{u[12]/q_reg}` named `u1` and `u2`, and name element 12 of
  `u`; write `{u[1-2]}`. `{u1[0]*}` no longer matches `u10` either. Other
  classes (`{u[ab]}`, `{u[1-3]}`, `{u[12]*}`, `{gen_blk_[01]__u}`) read as
  before. An SV escaped name that holds the brackets (`\u1[0] `,
  `\g[0].u `) is now named by them (`{u1[0]}`, `{g[0].u/q_reg}`); before,
  no object with an index reached it. The `[cdc] static` / `same_clock`
  paths and the UPF `-elements` check read an index the same way. No schema
  or IR change.

- **`update` no longer loses most of the graph where SQLite cannot enable WAL
  (#494).** SQLite refuses WAL on a file system without shared memory, as some
  network file systems are. There a default `update` replaced the whole
  database with the part it had linked again: the nodes, edges and crossings
  of every other file were gone, without a warning, and each later `update`
  brought some files back and dropped the others. Now it rebuilds and says so
  (`full rebuild: the database is not in WAL mode and cannot be updated in
  place`), as it does when the database is removed or replaced while `update`
  runs. The store refuses to save a partial graph as a database. With WAL
  nothing changes. The next `update` that finds a change repairs a database
  that lost files this way. One written by an unreleased version, whose lost
  files have all been deleted since, needs one `build`. No schema or IR
  change.

- **A macro that only a skipped `` `ifdef `` branch defines no longer counts
  as defined in a build without defines (#493); this lists crossings that were
  missed.** With `` `ifdef FAST `` / `` `define NO_BODY `` / `` `endif ``, the
  code behind a later `` `ifndef NO_BODY `` was dropped without a warning, in
  the same file and in every later one, though a compile without defines reads
  it. A file guard whose macro a skipped branch set took the whole file with
  it, and `lint` called the signals of the dropped code undriven or unread.
  Now such a test, of the name or of an expression with it, keeps both sides:
  the one a compile without defines reads at full confidence, the other at
  0.6. A `` `define `` in selected code still settles it, and include guards
  and `` `ifndef W `` / `` `define W 8 `` defaults read as before. An
  `` `undef `` in a skipped branch no longer turns the choice around either: a
  later `` `ifdef `` of the macro selects its own side. A use of a macro finds
  the same text as before, and builds with defines are unchanged. `update`
  parses a file again when a macro it tests moves between a skipped branch and
  selected code; a database built without defines before this change is rebuilt
  once.

- **An instance connected by position binds as in the compile when a port or
  a connection is in an `` `ifdef `` (#487); hidden crossings are listed.**
  With no defines, a port that only a skipped branch declares took a place in
  the list. With `` `ifdef SCAN input logic scan_en, `endif `` in front of
  `clk, d, q`, `cap u_cap(clk_b, a_q, q);` bound `scan_en`=`clk_b`,
  `clk`=`a_q` and `d`=`q`, all at 1.0. The crossing into the instance was
  **missing from the CDC view**, with nothing said, and lint reported `q` as
  undriven and unconnected. A conditional in the connection list
  (`` `ifdef SIM clk_a, `else clk_b, `endif ``) shifted the others the same
  way. Now the n-th unconditional connection binds to the n-th unconditional
  port. A conditional connection binds, at 0.6, to a conditional port at the
  same place between the unconditional ones, or to none (an edge to the
  module, as for a connection too many). An instance with more connections
  than a compile without defines has ports keeps the conditional ports it
  needs. Positional parameters (`#(8)`) follow the same rules, and a
  conditional one is now a 0.6 edge. The rules, and the cases that stay a
  guess, are in
  [build-inputs](docs/usage/build-inputs.md#both-branches-mode). The stored
  `index` of a port is unchanged, as are connections by name, `.*`, builds
  with defines, VHDL, and lists without conditionals. No schema or IR version
  change. A database built from an unreleased commit before this one is rebuilt
  once by `update` if it may hold such a binding; the SoC's graph is identical
  (it connects nothing by position).

- **An ANSI port continues no port of another `` `ifdef `` branch (#488);
  this can list crossings an earlier build missed.** With no defines every
  branch is parsed, and a port without a direction took that of the port
  before it, even of one in a branch a compile without defines skips. With
  `` input logic a, `ifdef DBG output logic dbg, `endif b `` the input `b` read
  as an output, and lint said it is never driven. The other way round an
  output read as an input: where the instance connects it to a bit of a
  vector (`.q(v[0])`), the vector counted as never driven and the **crossing
  on it was not listed**. Such a port now continues the port before it in the
  compile that reads it: behind a conditional, the last port of the selected
  branch; in a skipped branch, one of the same branch or else the port before
  the conditional, never one of another branch of the chain; for nested
  conditionals, several branches on one line and headers too, and for its type
  (#482) as well. Two conditionals on the same macro count as one. A list that
  starts in a skipped branch and gives no direction behind it reads as with
  the macro, as before. Ports with a direction of their own, port order and
  `index`, non-ANSI lists and builds with defines are unchanged. The next
  `update` of a database built before rebuilds it once, if it has a port that
  may read differently. No schema or IR change; the SoC's graph is identical.

- **An ANSI port that continues the one before it has its type (#482); this
  can list crossings an earlier build passed as synchronized.** In
  `output reg [7:0] y, q`, `q` kept the direction but got no type, so no
  width: an 8-bit crossing from `q` through a plain two-flop synchronizer
  read as `n_flop/2` instead of the unsafe `multi_bit_n_flop`, without a
  warning. A port that gives neither direction nor type now has both of the
  port before it, as the language defines (IEEE 1800 23.2.2.3): keyword, net
  type, signing, packed range, named type or interface, as if they were
  written out. So the `clk, rst` of `input clk, rst` read alike in
  `port-map`, an SDC register bit name (`q_reg_3_`) finds such a port's
  register, and an instance array slices the vector on such a port per
  element. A port with a direction or a type of its own starts afresh
  (`input [7:0] a, input b` and `input logic [7:0] a, logic b` keep `b` at one
  bit), unpacked dimensions stay with their name, and a `.name(expr)` port
  neither takes a type nor passes one on. Non-ANSI lists were right (#450). A
  database built before keeps the port without a type, so the next `update`
  rebuilds it once if it has a SystemVerilog/Verilog port without one, whether
  or not a file changed; until then, treat its `n_flop` crossings of such
  ports as unchecked. No schema or IR change; the SoC's graph is identical.

- **A `-to` input pin, or `-from` output pin, of a hierarchical instance
  waives the crossing past logic behind it (#429).** `set_false_path -to
  [get_pins u/d]` was read as the crossings on `u/d`'s own net (#391), so
  with any logic between the pin and the flop in `u`, even `assign t = d;`,
  it waived nothing and said nothing, alone and with other options, while
  `-through [get_pins u/d]` waived the crossing. So did `-from [get_pins
  u/q]` with logic between `u/q` and the capturing flop. Such a pin now
  follows the path past it as `-through` does, keeping its role: `-to`
  covers a crossing captured inside the instance, `-from` one launched
  there. **Designs with such constraints list fewer crossings.** It is
  judged by the pin, so it never waives more than `-through` on the same
  pin: a crossing that only shares the source net, another copy of the
  module, a crossing launched by the flop behind the pin, a path that only
  feeds through the instance and a crossing into a reset stay listed; where
  only some paths pass the pin, or a module analysed once hides which
  instance it is, the command is a `sdc_undecided_false_path` entry. An
  output pin in `-to` or an input pin in `-from` still waives nothing and
  keeps its `sdc_pin_direction` note.
- **A net whose instance path is folded into its name resolves (#417).** A
  flattened netlist writes the net `a_q` of `m/u` as `m_u_a_q`.
  `[get_nets m_u_a_q]`, `m/u_a_q` and `{m_u_a_*}` matched no net, while the
  register `m_u_a_q_reg` and the path `m_u/a_q` resolved, so a
  `set_false_path` waived nothing, a `set_case_analysis` tied nothing
  (`p1_sel`) and a `create_clock` or `-source` found no net (`p1_div`), each
  with a warning. Now the name is split at each `_` into an instance path and
  a net below it, for `get_nets` and `get_pins`, with array elements
  (`u_1__a_q`), generate scopes (`g_u_a_q`, `gen_blk_0__u_a_q`), globs,
  Quartus `:` (`{m:u_a_q}`, and a flattened path before it, `{m_u:a_q}`) and
  VHDL names in any case. One reading that holds the net resolves to that
  copy; several are ambiguous, with the warning and the `flattened` hint, and
  bind nothing. A real net, port or instance the name reaches as written
  wins, so every object that resolved before resolves as it did. No schema or
  IR change.

- **A register pin in an SDC object matches in any case (#437).** Only the
  upper-case names were read, so `set_false_path -to [get_pins u/q_reg/d]`,
  as Quartus writes it, matched no net and waived nothing (with a warning)
  where `u/q_reg/D` waived the crossing; so did `-from .../clk`,
  `-through .../q`, a reset pin `q_reg/clrn`, a glob `{u/q_reg/[dD]}`, and
  `set_case_analysis`, `create_clock` and `-source` on `sel_reg/q`. A pin
  name is a library's, not an HDL identifier: it is now read in any case in
  SV and VHDL, with every separator, element, glob and flattened path the
  upper-case pin takes, and the messages keep the spelling written
  (`name its output pin 'p1/sel_reg/q'`). Quartus's `ena` (as `CE`), `prn`
  and `aclr` (as `PRE` and `CLR`) are read too, in any case; its synchronous
  `sclr` is not. Every object that resolved before resolves as it did: a
  net, port or black-box pin really called `d` under an instance called
  `s_reg` keeps `u/s_reg/d`, also where a glob (`{u*/s_reg/d}`, `*_reg/d`)
  matches registers too; in SV, `u/s_reg/D` does not name that port. No
  schema or IR change.

- **A Quartus `:` register path of one instance step resolves (#412).**
  `{p1:a_q_reg}`, `{p1:a_q_reg:Q}`, `{p1:sel_reg/Q}` and `{p1:q_reg:D}`
  matched no net, while `{m:p1:a_q_reg}` and `p1/a_q_reg` resolved, so a
  `set_false_path`, `set_case_analysis`, `create_clock` or
  `create_generated_clock -source` naming a register one level down did
  nothing (with a warning). Such a path now names the register of `p1` alone,
  as its `/` form does, also with a glob (`{p*:a_q_reg}`), a `:` after a `/`
  path (`m/p1:a_q_reg`, `p1/q_reg:D`) and in VHDL. It keeps the rules of the
  other forms: an array or generate-scope instance is not named without its
  index or scope, a step that names no instance binds nothing, and a path
  that fits several copies of one design (`{u:*_reg}` with `m1/u` and `m2/u`)
  names none. Every object that resolved before resolves as it did: a glob
  that names an instance called as the cell (`{[uv]:s_reg}`) still names
  that instance only, and `{leaf:s_reg}`, Quartus's `entity:instance` name of
  an instance `s_reg` of the unit `leaf`, still names no register. No schema
  or IR change.

- **Quartus's `entity:instance` name is no register at any depth (#478).**
  Where `m` holds `leaf s_reg (...);` (an instance `s_reg` of the unit
  `leaf`) beside an instance called `leaf` with a flop `s`, `{leaf:s_reg}`
  matches no net (#412), but `set_false_path -to [get_cells
  {m:leaf:s_reg}]` and `[get_pins {m:leaf:s_reg:D}]` waived the flop's
  crossing, silently: the check covered a path of one or more plain `/`
  steps only. It now covers every register path with a `:` before its cell,
  so these match no net too, with the warning: several `:` steps, a generate
  scope (`g:leaf:s_reg`), an array or loop index, a flattened path
  (`w_m/leaf:s_reg`), a glob (`{m:le*:s_reg}`), a declared
  `set_hierarchy_separator`, an element of an instance array
  (`{leaf:s_reg[0]}`), a register folded into its instance's name
  (`m:leaf:u_s_reg`), a unit whose name is also a flattened path
  (`c_leaf:s_reg`, not `c/leaf`'s `s`), and VHDL in any case. A
  `get_nets` / `get_pins` name that would be read as flattened or folded
  (`{leaf:u_n}`, #417) is not either where it is such a name. Only an
  instance the path above `leaf:s_reg` may reach counts: with a flop `s` in
  `n/leaf` and no `s_reg` in `n`, `{n:leaf:s_reg}` still names the flop, and
  `{n/leaf:s_reg}`, which any `s_reg` of the design blocked, now does too. A
  path with a `/` before the cell (`m/leaf/s_reg`) has no such reading and is
  unchanged. No schema or IR change.

- **An instance in a generate block no longer hides a flop's register name
  (#415).** With a flop `s` in `top` and `if (1) begin : g leaf s_reg (...);
  end`, `set_false_path -to [get_cells s_reg]` and `[get_pins s_reg/D]`
  matched no net: any instance called `s_reg` won, though a plain name
  cannot name `g.s_reg` (#401), so the flop could not be named at all. Now
  only an instance the written name reaches wins: `s_reg` is `top`'s flop
  unless `s_reg` is an instance of a module's own scope, `u/s_reg` is `u`'s
  flop unless `u` itself holds an instance `s_reg` (one of an unrelated
  module hid it too), and `g.s_reg` / `g/s_reg` stay the instance. The same
  with a bit select beside an instance array (`{s_reg[0]}`), under a
  flattened or indexed path (`u_x_y/s_reg`, `{u[1]/s_reg}`), and for
  `set_case_analysis`, `create_clock` and a `create_generated_clock
  -source`, in SV and VHDL. A glob path names both kinds (`{[uv]/s_reg}`:
  `u`'s flop and `v`'s instance). **Two flattened spellings change:**
  `v_s_reg`, where `v` holds an instance `s_reg`, waived the flop `v/s` and
  now names the instance, as `v/s_reg` does (`g_s_reg` for `g.s_reg` matched
  nothing); and one that reads as an instance and as another register
  (`u_x/s_reg`, `u/x_s_reg`) now names neither, with the ambiguity warning.
  No schema or IR change.

- **An SDC glob that matches a real instance is still read as a flattened
  name (#418).** With `u_x/y_z` holding `n` and a real `u_x_y` that does
  not, `set_false_path -through [get_nets {u_x_*/n}]` matched no net and kept
  a CONSTRAINS edge by the bare name `n`: the glob was read as a real path
  only, though `{u_x_*_z/n}` resolved. Only the readings that hold the object
  count now (#397): the real instance paths first (all of them, and no
  flattened name besides, so a glob that worked names what it named), then
  the flattened names (through `via`; one that reads several ways is
  ambiguous, with the warning and the `flattened` hint), else none, with no
  edge. The same for register `get_cells` / `get_pins`, `set_case_analysis`,
  `create_clock`, a `create_generated_clock -source` and black-box pins
  (`{u_x_*/A}` for the cell `u_x/bb`), in SV and VHDL, for a glob in any step
  of the path (`{u_c*/u_x_*/n}`), and for a real instance in a generate block
  (`{*/u_h/n}` for `h.u_h`). An exact name keeps #351's rule: a real instance
  of that name decides. No schema or IR
  change.

- **An SDC path with a step that names no instance no longer constrains
  nets it does not name (#424).** `set_false_path -to [get_cells
  nosuch/q_reg]` (and `g/s_reg/q_reg` where the generate block `g` holds no
  `s_reg`, `[get_nets nosuch/a_q]`, `[get_pins nosuch/q_reg/D]`, a glob
  `{nosuch*/a_q}` that matches no instance) was warned about (`matches no
  net`) and waived nothing, but the graph still held a CONSTRAINS edge from
  it to every net named `q`. Such an object of a `set_false_path`, a
  `set_case_analysis`, a `create_clock` or a `create_generated_clock` now
  has no edge, as `[get_cells nosuch]` and a refused flattened name (#397)
  already had none. Warnings are as before, and so is a path whose steps all
  name an instance, a generate label or a flattened name. One result
  changes: a `create_clock [get_nets nosuch/div]`, which matches no net, no
  longer marks the clock `div` as backed by the SDC (#223), so its domain's
  `min_confidence` stays at 0.4 instead of 1.0. And a divide-by-1 generated
  clock on such an object warns `SDC clock 'g' object 'nosuch/div' matches
  no net` instead of naming its group (#250). No schema or IR change.

- **VHDL extended identifiers are case-sensitive (#436).** `\N\` and `\n\`
  are two names (IEEE 1076 §15.4.3), and pass 1 lowercased both. Two such
  signals of an architecture became one name, every reference bound both,
  and each seemed driven by both processes: a signal of one clock was
  listed as a crossing, and `set_false_path -through [get_nets {u_x/\n\}]`
  waived the crossing of `\N\`, silently. An SDC path matched an extended
  name in any case. Pass 1 now stores an extended identifier as written,
  backslashes included, wherever a VHDL name goes: signals, ports, records,
  entities, architectures, packages, components, configurations, generics
  and the labels of instances, processes and generate statements, with
  their references and maps. Basic identifiers are lowercased and match in
  any case as before. In an SDC path the extended step is exact and the
  basic steps beside it are not (`{U_X/\N_Ext\}` and `{u_x/\N_Ext\}` name
  the net, `{U_X/\N_EXT\}` matches no net and warns), for the objects of
  clocks, generated-clock sources, exceptions, case analysis, guards and
  black-box pins, for globs and flattened names, in pass 2 and in both
  builders of the analyses. `search`, `drivers`, `instances-of` and their
  MCP twins read a name the same way. Across languages a basic name still
  binds in any case; an extended one binds a Verilog module only when its
  escaped name is spelled the same. A `/` or `:` inside an extended name is
  still read as a separator in an SDC path (no net, with the warning). The
  first `update` of a database that holds an extended identifier is a full
  rebuild; no schema change.

- **The `-source` objects of a `create_generated_clock`, and both objects of
  a same-clock one, are read like a clock's own objects (#413); a plain
  `-source` path no longer hides the crossing of a cell in a generate
  block.** The master chain of `get_clocks -include_generated_clocks`
  (#311) and the same-clock groups (#250) compared the net's name and its
  instance names only. With one `u` in the module and another in generate
  block `g`, `create_generated_clock -source [get_nets u/div] -divide_by 1
  [get_ports cg2]` also merged `g.u`'s `div` with `cg2` and hid its CDC and
  RDC crossings, silently, as did an own object `u/div`; and `[get_pins
  p1/div_reg/Q]`, `p1_div_reg/Q`, `{p1:div}`, `{u[1]/div}`, `g.u/div`,
  `genblk1.u/div` matched no net. Now pass 2 binds the `-source` objects as
  it binds the clock's own (a CONSTRAINS edge with `role: "master_source"`),
  so all of these name their net, VHDL names in any case and black-box pins
  by generate scope included, and a group holds only the net copies its
  objects name. An object that fits several copies analysed apart (a bare
  `div`, or `u/div` with a `u` under two instances) used to merge every one
  of them; it now merges nothing, its crossings are listed, and it is
  warned about: name one by its instance path, or all by a glob
  (`*/u/div`). A path into a sub-instance written `p1.div` needs `[sdc]
  hierarchy_separator`, as for a clock's own objects. `sdc_same_clock`
  entries of `unmatched_names` gain the hints of the other sources
  (`flattened`, `indexed`, a register's output pin in the warning), and a
  `sdc_generated_clock` entry whose `-source` object has such a hint gains
  `object` plus `flattened` / `indexed`, last. `[cdc] same_clock` patterns
  read as before. No schema or IR change.

- **An SDC pin of a black-box cell follows the path rules of every other
  SDC object (#416); a plain name no longer waives the crossing of a cell
  in a generate block.** `[get_pins u_bb/A]`, on a cell whose module is
  not parsed, was looked up by the cell's name alone. With one `u_bb` in
  the module and another in generate block `g`, `set_false_path -through
  [get_pins u_bb/A]` waived the crossings of both, silently, and
  `set_case_analysis` and clocks reached both, while `g/u_bb/A` matched no
  net. Now `u_bb/A` names the module's own cell only (with none there, it
  matches no net and warns), and `g/u_bb/A`, `{g.u_bb/A}`, `g_u_bb/A`,
  `{g:u_bb:A}` and `genblk1.u_bb/A` name the scoped one; a loop or
  instance array needs an index or a glob (`{g[*].u_bb/A}`,
  `{u_arr[1]/A}`), else the warning shows the indexed form (#427); a cell
  inside a scoped copy is named through it (`{g1.u/pll/CO}`); and VHDL
  cells and pins match in any case (`U_BB/A` matched no net). This holds
  for false paths, case analysis, clocks, generated clocks and their
  `-source`, `[cdc] static` / `same_clock`, and RDC. A false path on a pin
  whose net the graph cannot tell apart (one iteration of the loop that
  declares it, or a name two scopes declare) is reported as undecided and
  its crossings stay listed; a plain `u_bb/A` whose net name two scopes
  declare waived both before. `set_case_analysis` with a glob that reaches
  one net through several instances now ties each of them, not one.

- **An edit of an included header no longer renames nodes of the file that
  includes it (#435).** The third and later same-named declaration on one
  source line (three alternatives of an instance in a one-line
  `` `ifdef A … `elsif B … `else … `endif ``) got an id that ended in a row of
  the *preprocessed* text: two comment lines more in the header made
  `top.u@4.7` a `top.u@4.9`. Its id now ends in the source column of the
  declaration, `top.u@4:86` (1-based, in characters). Text a macro stands for
  is at the column of the macro's use, so where one use declares several, a
  counter follows: `top.m@8:3`, `top.m@8:3#2`. The same goes for a header
  spliced more than twice. The first two ids (`top.u`, `top.u@4`) and every
  other id are unchanged. **Declarations that were lost are back:** a fourth
  one on the same output row (four `assign`s on one line, four uses of a
  macro) had the third one's id and was missing from the graph. In the other
  direction, two files that include one header now share the header's third
  declaration as they share its first two. No schema or IR change; the
  unreleased schema v11 (#446) already rebuilds every released database once.

- **A non-ANSI port that several `` `ifdef `` branches declare follows the
  branch a compile without defines selects (#444).** With no defines, the
  header kept the first copy of a repeated name: with `` `ifdef SYNTHESIS d,
  `else d, dbg, `endif `` the port `d`, which every compile has, was
  `conditional`, with the skipped line and a 0.6 `DECLARES`, and its
  `reg d;` stayed a SIGNAL beside it. The body took the last direction, so
  `` `ifndef BIDIR input logic d; `else inout wire d; `endif `` read `inout`.
  When the branches list the ports in another order, an instance connected by
  position bound the skipped order: clocks swapped, the output's net without a
  driver, and a crossing behind it **missing from the CDC view**. The header
  copy, port order, direction, type and attributes now all come from the
  selected branch, as #408 did for ANSI lists; the two share the code, which
  also drops *every* skipped copy of a port that three branches of an ANSI
  `` `elsif `` chain declare (one stayed as a second port). A port of a skipped
  branch only stays at 0.6; two plain copies, and skipped copies only, read as
  before. Builds with defines, and files without such conditionals, are
  unchanged. No schema or IR change; the SoC's graph is identical.

- **A skipped branch that opens or closes a design unit through a macro warns
  (#442).** With no defines, a branch a compile skips gets a warning when it
  opens or closes a design unit it does not close or open (#408), but the scan
  read the source text of its lines. `` `END_STUB `` for `endmodule` got no
  warning, and `` `CLOSE(module, top) `` for `endmodule : top` one that said
  the branch *opens* a module. The scan now reads the text the macro uses
  stand for: with arguments, through nested macros and token pasting, from a
  header, a macro's own conditional (#433) or the command line, as each macro
  is defined at the use. A macro that stands for a whole module is balanced,
  and a keyword that a macro drops, or in a string or a comment, does not
  count. The search for the conditionals that break a file (#440) starts from
  such a branch too, so a file may keep an alternative it lost: with the stub
  nested in another skipped branch, only the stub is resolved. Files whose
  skipped branches use no such macro, and builds with defines, are unchanged.
  No schema or IR change; the SoC's graph and warnings are identical.

- **Only the conditionals that break a file fall back to their selected
  branch (#440).** With no defines, a file whose both-branches text does not
  parse was parsed with *every* conditional resolved to the branch a compile
  without defines selects (#408). So one stub branch in a file also dropped
  the 0.6 alternatives of the conditionals that parse, changed the node ids
  of their selected copies (`u_alt@15` to `u_alt`), and left a module that
  only an alternative instantiates an orphan top; nothing said so. The build
  now looks for the conditionals that break the text, resolves only those
  (an `` `elsif `` chain as a whole, a nested one on its own; in headers and
  macro texts too), and keeps every branch of the others. The result is never
  worse than before: where resolving all of them helped, the new text has no
  more errors and every design unit and instance that one had. A file is
  parsed again at most 8 times (usually twice; once if it has one
  conditional, or if its errors are all in shared code); when that is not
  enough, a conditional may be resolved that need not be. The warning names
  exactly the conditionals resolved, now also in a file that then parses the
  design units and instances dropped with them (`...; dropped with the
  skipped branches: instance u at top.sv:10; ...`), and one whose skipped
  branch only defines a macro. A file where resolving every conditional adds
  an error can now fall back too. `update` also re-parses such a file when a
  macro that only the text it fell back to reads changes in an earlier file;
  before, it kept the old result. Files whose both-branches text parses, and
  builds with defines, are unchanged. No schema or IR change. On the SoC,
  `trng.sv` keeps its 0.6 `INSECURE` parameter (+1 node, +1 edge); every
  other result is identical.

- **A file with a real syntax error falls back to the selected branches too
  (#441).** With no defines, a file whose both-branches text does not parse
  is parsed from the branches a compile without defines selects (#408), but
  only if that text had no error at all. A stub branch that closes its
  module early next to a real syntax error elsewhere in the file kept both
  errors and lost the module's instances, and nothing said that a fallback
  was tried. The selected branches are now taken when they strictly improve
  on the both-branches text: fewer errors, each of them on a source line
  where the both-branches text has one too (in a header or a macro as well),
  and no design unit or instance of shared code lost. The errors that remain
  are reported as before, and the fallback warning gives their number, the
  first one, and the design units and instances that go with the skipped
  branches (`` ...; 1 error(s) remain: broken.sv:13: syntax error near
  `assign =`; ... ``). A rejected fallback keeps the both-branches result and
  now adds one warning that says why (`...; kept it, as the branches a compile
  without defines selects parse no better (a new error there: ...)`), also in
  a file whose only errors are in shared code. Files that parse, that hold no such
  conditional, or whose selected branches parse cleanly, and builds with
  defines, are unchanged. No schema or IR change; the SoC's graph is identical.

- **`` `ifdef ``, `` `ifndef `` and `` `elsif `` read an expression over macro
  names (#453).** IEEE 1800-2023 allows `` `ifdef (A && !B) ``, with `!`,
  `&&`, `||`, `->`, `<->` and parentheses. It was not read: `` `ifdef (…) ``
  and `` `elsif (…) `` were never taken, whatever was defined, so the graph
  got the `` `else `` branch (the `` `elsif `` with no warning), and
  `` `ifndef (…) `` left the expression in the text, which then did not parse.
  Now it is evaluated with the standard's precedence wherever a plain name
  works: behind code, in the text of a macro (arguments are substituted
  first), with comments in it, and over several lines. With no defines, both
  branches are kept unless the defined names settle it. `update` re-parses
  the file when any name in it is set or unset elsewhere. One that cannot be
  read counts as false, with a warning that names it, its line and what
  became of the branch, and none of it is taken for code. An `` `elsif ``
  with no condition at all now warns as `` `ifdef `` does. Conditionals on a
  plain name read as before. No schema or IR change.

- **Directives in the text of a macro are read where it is used (#433).** A
  macro whose text holds a conditional (`` `define PICK `ifdef A … `else …
  `endif ``) was expanded with the directives left in the text and never
  read: every branch was kept, at full confidence, with and without
  defines, and with no warning. A use is now read as if the macro's text
  stood in its place: the conditional is evaluated with the macros defined
  at the use, `-D A` keeps one branch, and both-branches mode marks the
  alternative conditional. The same goes for a `` `define ``, `` `undef `` or
  `` `include `` in the text, for texts of several lines, for conditionals
  reached through nested macros or arguments, and for one that the text
  leaves open for the source to close. `update` re-parses the file with the
  use when a name that only the macro's text tests is set or unset
  elsewhere, and the header order (#443) counts an `` `include `` in the text
  of a `` `define ``, which a use of the macro includes. Lines whose macros hold no directive read as
  before. No schema or IR change.

- **A macro named behind `//` no longer adds code (#433).** When its text had
  several lines, all but the first came out as live code. The comment now
  stays as written.

- **A `` `define ``, `` `undef `` or `` `include `` behind code on its line is
  read (#432).** Only a line that also held a conditional was read as code
  and directive segments (#422); on any other, a directive behind code,
  behind a `/* c */` comment or behind another directive was passed over
  with no warning. `` module top(...); `define USE_W `` left `USE_W`
  undefined, so a later `` `ifdef USE_W `` took its `` `else `` branch;
  `` module top(...); `undef USE_W `` left it defined; and `` module
  top(...); `include "body.svh" `` did not include the file, whose instances
  were missing (it was parsed alone instead). Each is now read where it
  stands, in both modes, a `` `define `` with its `\` continuations. Code
  behind an `` `undef `` or `` `include `` that starts its line, dropped
  before, is kept: a `;` in `` `include "ports.svh"; `` now reaches the
  parser, as it reaches a compiler. A directive word in an escaped
  identifier (`` \a`ifdef ``) is part of the name. Lines with no
  directive behind code and no code behind one read as before. No schema or
  IR change.

- **A directive inside a multi-line `/* */` comment is not read (#434).** A
  line that started with a directive was read whatever comment it stood in:
  a commented-out `` `ifdef `` opened a conditional that never closed (every
  later line of the file ambiguous, or with `-D` blank, `endmodule`
  included; the only sign was ``unterminated `ifdef at end of file``), and a
  commented-out `` `define ``, `` `undef `` or `` `include `` took effect.
  One comment state now runs through each file, in skipped branches too, and
  conditionals, macro definitions, includes, the header order (#443), the
  design-unit scan (#408) and the macros `update` tracks (#446) all follow
  it. Also: a directive right behind the `*/` of such a comment is read (it
  was passed to the parser unless a conditional); a comment opened behind a
  directive no longer leaves a stray `*/` for the parser; a comment between a
  directive and its argument, or in a `` `define `` parameter list, is
  skipped; `/*` in a string continued with a backslash or in an escaped
  identifier opens no comment. A macro named inside a `/* */` comment is no
  longer expanded and gets no `uses_macro` edge (one behind `//` still does).
  New warning: `FILE:LINE: unterminated /* comment at end of file`; a
  comment a header leaves open ends with the header. No schema or IR change
  of its own: the rebuild schema v11 (#446) asks for re-reads every file.

- **`update` keeps a header's nodes when the file that spliced them stops,
  or starts, including it (#446).** A node a header declares took the
  header as its owner, so `update` missed it when the including file
  changed: dropping an `` `include`` left the header's nodes in the graph
  (`top.u` still there), an include guard another file had blocked kept the
  header's nodes out of it, and adding an `` `include`` crashed (`KeyError:
  'kind'`) after writing the new hashes, so the next `update` reported the
  database up to date with a dangling edge. Each node and pass-1 edge now
  records the unit (the file preprocessed as a compile unit) that produced
  it, and both link paths and the scoped write select a re-parsed unit's
  rows by it; each unit records the macros it tested or expanded without
  defining them, and a later unit whose include guard or macro an edit
  turned on or off is re-parsed too (reported with the reason). The file
  hashes no longer count as current until the whole update finished: a
  database an update did not finish is rebuilt by the next one. Schema v11
  (`nodes.unit`, `edges.unit`, `file_irs.macro_deps`): a v10 database
  rebuilds once on its first `update`. `build` output is unchanged apart
  from the new `unit` column.

- **A non-ANSI port redeclared as a net or variable is one PORT, with its
  type and width (#450).** `output [7:0] q; reg [7:0] q;` (or `input d; wire
  d;`, `output y; logic y;`, or the `reg` first) made a PORT without a type
  and a SIGNAL beside it. `lint` reported every such port as an undriven and
  an unread signal, SDC `get_nets q` bound both nodes at 0.6, a register bit
  name (`get_cells q_reg_3_`) bound the SIGNAL and waived nothing, and an
  8-bit crossing through a 2-flop read as one bit wide and **passed as
  synchronized**. The redeclaration is now part of the PORT, which carries
  `type_text` (`reg [7:0]`, with the range or signing either declaration
  gives), `net_type`, `unpacked_dims` and `attributes`; `output reg [7:0] q;`
  and `output [7:0] q;` record their type too. Expect fewer signals in
  `status` and `search-nodes`, no `undriven-signal` / `unread-signal` on
  such ports, and new `UNSYNCHRONIZED (multi_bit_n_flop)` crossings, as with
  ANSI ports. A net of an inner scope (generate block, function, task) named
  like a port stays its own, and with no defines a redeclaration in a skipped
  `` `ifdef `` branch does not override the port's type. The first `update`
  of a database built before that has a port without a type rebuilds it once
  ("database predates typed non-ANSI ports").

- **A non-ANSI `output` body declaration with a variable type sets the
  port's direction (#447).** `output reg q;`, `output logic q;`,
  `output var logic q;`, `output integer q;` / `output int q;` (with a
  range, an initializer `= 1'b0`, an unpacked dimension, or several names)
  left the PORT's `direction` empty, while `output q; reg q;`, net-typed
  and `input` forms worked. Such a port now reads `output`, so the instance
  drives its actual (`query drivers`, hierarchical CDC/RDC and clock/reset
  tracing through it), an undriven one is linted (`output port 'y' is never
  driven`) and its actual no longer is, `port_map` / `tools port-map` show
  the direction, and a `set_false_path -from [get_ports q]` on it gets
  #342's `sdc_port_direction` note instead of waiving the crossing behind
  it silently. No schema or IR change.

- **In discovery order, a header is parsed in its includer, not standalone
  (#443).** With no filelist, files are compiled in sorted path order, and a
  header that sorted before its includer was preprocessed and parsed alone
  first. A guarded header (`` `ifndef BODY_SVH `define BODY_SVH … `endif ``)
  then set its guard in the shared macro table, so its includer's
  `` `include `` came out empty and its instances **disappeared with no
  error or warning**: renaming `zbody.svh` to `body.svh` removed `top.u`. A
  fragment header reported a parse error of its own (`ports.svh:2: missing
  ;`, `stub.svh:2: syntax error near endmodule`). Now the build scans the
  literal `` `include``s of the discovered SystemVerilog/Verilog files and
  moves every file another one includes after the files nobody includes, so
  it is spliced into its includer and skipped as `included`, whichever way
  it sorts. A header nobody includes still parses standalone; one included
  only from a branch the compile skips parses standalone after the rest.
  Filelist order is unchanged: there a header listed first is the
  simulator's own unit. `update` stores the moved files (`include_order`
  meta key) and re-parses a file that moves and the files using its macros;
  a database built before this change rebuilds once on its first `update`
  with changes when any file moves. See
  [build inputs](docs/usage/build-inputs.md#compile-order-and-headers).

- **An SDC path names an unnamed generate block by its IEEE 1800 §27.6
  name only (#419).** Any `genblk<n>` step matched any unnamed generate
  block, whatever its number: with an unnamed loop (`genblk1`) and two
  unnamed `if` blocks (`genblk2`, `genblk3`), `set_false_path -to [get_pins
  genblk2.u/q_reg/D]` waived all four copies, `genblk7.u/...` (no such
  block) waived them too with no warning, `{genblk3[0].u/...}` waived the
  loop's iteration 0, and `set_case_analysis 0 [get_nets genblk2.u/sel]`
  tied `genblk3.u`'s `sel` instead. Pass 2 now matches an unnamed block by
  the name #393 records (`implicit_blocks`, leading zeros included, so
  `genblk03` where the scope declares `genblk3`), like a label (globs
  too), in the plain, `/` and flattened forms, for `get_cells`,
  `get_pins`, `get_nets`, `-from` / `-to` / `-through`,
  `set_case_analysis` and `create_clock`; a name no block has gives the
  usual `matches no net` warning and `unmatched_names` entry. A file whose
  stored IR lacks the names (parsed before #393) matches no unnamed block
  and warns to rebuild. No schema or IR bump.

- **Both-branches text that does not parse falls back to the selected
  branches (#408).** With no defines, every branch of an `` `ifdef `` on an
  undefined name is kept; a stub branch that closes its module early
  (`` `ifdef TB_STUB endmodule `else ... endmodule `endif ``, on its own
  lines or one line), two alternative module headers, or port lists whose
  branches end differently made text no compiler sees: the build reported a
  parse error VCS and Xcelium do not, and lost what followed (the module
  ended at the stub's `endmodule`, without its instances). A file whose
  both-branches text has parse errors is now parsed from the text a compile
  without defines sees, when that text parses, with a build warning naming
  the conditionals and the first error avoided (`top.sv: both-branches text
  does not parse (...); parsed the branches a compile without defines
  selects instead (`ifdef TB_STUB at top.sv:4); ...`). Only the
  conditionals that break the text are resolved so (#440, above). The file's
  macro definitions, uses and includes stay the both-branches ones, so
  later files, `update`'s replay and its dependency closure are unchanged.
  A branch a compile skips that opens or closes a design unit it does not
  close or open (`module`, `interface`, `package`, `class`, ... and their
  `end` keywords) also gets a warning suggesting the compile's defines,
  with the conditional's name and line. A port that both branches of a
  port list declare is declared once (the skipped branch's copy gives way,
  and later ports keep their select-mode indices) instead of twice. Files
  whose both-branches text parses, and builds with defines, are unchanged.
  On the SoC, two files fall back (`trng.sv`, `boot_rom.sv`: an instance
  header and a parameter in both branches) and the no-define parse errors
  drop from 7 in 3 files to 4 in 1 (a C file).

- **SDC objects naming VHDL instances, nets, ports and registers match in
  any case (#423).** VHDL identifiers are case-insensitive and pass 1
  lowercases them, but an SDC path was matched as written, so
  `[get_nets U_X/Y_Z/N]`, spelled as in the VHDL source, matched no net
  (`matches no net; it waives nothing`) and only `u_x/y_z/n` worked; a
  generate label already matched in any case (#352), but not the instance
  step or the leaf next to it (`GEN_BLK(0)/U_S/n`). Now each step looked up
  in a VHDL unit (instance steps, the leaf net, pin or port, a register's
  `N_REG` / `N_reg` cell, globs) matches in any case, in pass 2 and in the
  analyses (one shared helper, `clocks.sdc_step_matches`), for
  `get_nets` / `get_pins` / `get_cells` / `get_ports` objects of
  `set_false_path`, `set_case_analysis`, `create_clock` and
  `create_generated_clock` (object and `-source`), and in an SDC guard
  (`if {[llength [get_ports -quiet CA]] > 0}`, #283). `U_X/y_z/n` no longer
  leaves an edge to the leaf that the analyses then dropped. SV and Verilog
  steps stay case-sensitive, also in a path that crosses languages.
  Black-box pins (#416) are unchanged. NetworkX and SQL agree; no schema
  or IR change.

- **A conditional directive that shares a line with code or another
  directive is read (#422).** The preprocessor read only one directive at
  the start of a line and blanked the line, and passed every directive
  after code through to the parser untouched. A whole
  `` `ifdef A sub w (); `else sub u (); `endif `` on its own line lost both
  branches and left the `` `ifdef `` open to the end of the file (with
  `-D B` every later line, `endmodule` included, was dropped; the only sign
  was `unterminated `ifdef at end of file`); after code, on a module header
  line, every branch was kept at full confidence with any defines, so
  `-D A` still had `u`. Each line holding a conditional after code, code
  after a conditional, or several directives is now read as segments in
  order (`` `ifdef `` / `` `ifndef `` / `` `elsif `` / `` `else `` /
  `` `endif ``, plus `` `undef ``, `` `include `` and `` `define ``, which
  takes the rest of the line), outside strings and comments. Kept code keeps
  its source line and column; in both-branches mode a line mixing selected
  and alternative code becomes one output line per run, so the selected
  side stays at full confidence. Lines with no such conditional are
  unchanged. Node ids of same-named alternatives on one line keep their
  `@<line>` suffix; a third one's extra suffix changes (#435, above).

- **A comment after a `` `define `` became part of the macro text (#409).**
  `` `define MODE `OTHER // note `` stored `// note` in the body, so every
  use swallowed the rest of its line: `localparam P = `MODE ;` lost its
  `;` and reported a syntax error that VCS and Xcelium do not. The
  preprocessor now drops `//` and `/* */` comments from a macro body
  (IEEE 1800 22.5.1), outside string literals, so `"http://..."` is kept.
  A MACRO node's `body` attribute no longer carries the comment; bodies
  without one are unchanged.

- **`set_case_analysis` / `create_clock` on a register's output pin matched
  no net (#403).** `set_case_analysis 0 [get_pins p1/sel_reg/Q]` (a
  quasi-static mode flop) and `create_clock [get_pins p1/div_reg/Q]` (a
  divider flop) warned "matches no net" in every design, flat,
  hierarchical or generate scope, because pass 2 read `<signal>_reg`
  names for `set_false_path` only (#316): the tie or clock did nothing,
  so the crossings it should remove stayed listed and the clock-based
  false paths on it waived nothing. Pass 2 now reads a register's output
  pin of a net-tying `set_case_analysis` (`Q`) and of a clock's own
  object (`create_clock` / `create_generated_clock`, `Q` or `QN`) as the
  net the flop drives, through the same register readings as a
  `-through` pin (plain, Vivado bit, flattened #373, generate scope #394
  / #401, array element and loop #387 / #388, custom hierarchy
  separator), so it ties or clocks exactly what the net form
  (`p1/sel`, `p1/div`) does: the same `clock_domains` payload and
  CLOCKED_BY promotion (#223, #402). An input pin (`D`, `CK`, a reset),
  `QN` for `set_case_analysis` and a `get_cells` cell still match no net
  (a constant there is not carried through the flop, a clock there reaches
  that one flop, and neither command takes a cell), and their warning now
  names the output pin to use. `set_false_path` register names are read
  as before. NetworkX and SQL; no schema change (the edges carry
  `query: "registers"`, as #316's do).

- **The `create_clock` CLOCKED_BY promotion (#223) read a clock object
  bound through an instance chain by its names (#402).** With `dleaf u
  [1:0]`, `create_clock [get_nets {u[1]/div}]` (or `{u:1:div}`)
  promoted `dleaf`'s module-level CLOCKED_BY edge on `div` to `1.0,
  sdc_create_clock`, and the `div` domain's `min_confidence` to 1.0,
  although `u[0]`'s copy was unconstrained; so did `g.u/div` beside an
  array `u` or an instance `v`, and `{u[*]/div}` beside a generate copy
  `g.u`. `g.u/div` plus `v/div` (every copy constrained) did not promote
  it. The promotion now carries each clock object's `via` / `selects`
  from its CONSTRAINS edge, splits the module by the object's instance
  ids and elements as the clock view does (#394, #349), and reads the
  object by its chain (`SdcObjects.roots(..., via, strict=True)`, #387):
  an edge is promoted only when every copy in the elaboration is
  constrained. An object naming one element of an array the analysis
  does not split (bounds unknown) backs no copy. Objects read by name
  are unchanged. On the issue's rows the clock payload outside `domains`
  (the CDC lists and counts) is unchanged. NetworkX and SQL
  (`sdc_backed_clocks_sql`); no schema change.

- **A plain SDC path `u/...` also named every instance `u` in a generate
  scope of the same parent (#401).** With `leaf u (...)` and `if (1)
  begin : g leaf u (...); end` in one module, `set_false_path -to
  [get_pins u/q_reg/D]` (also `[get_cells u/q_reg]`, `-from [get_pins
  u/a_q_reg/Q]`, `-through [get_nets u/a_q]`, `[get_cells u]`) waived
  `g.u`'s crossing as well, with no warning, and `set_case_analysis 0
  [get_nets u/sel]` / `create_clock [get_nets u/div]` reached both copies;
  with no `u` in the module's own scope (`g1.u` / `g2.u`, a loop
  `g[i].u`) they reached every generate copy, and with the copies on
  other clocks the path forms matched no net. Now an instance in a
  generate block or loop is named with its scope (`g.u`, `g/u`, `g_u`,
  `g[0].u`, #394), never by its name alone: the analyses' name reading
  of a path (`_SdcChains`, `case_analysis_ties`) skips such an instance
  (a new `Hierarchy.scoped` lookup, both builders), and pass 2 no longer
  binds a leaf name (`get_cells u`, globs too) to it. `u/...` names
  `top.u` alone, one level down (`m/u`), in VHDL and beside loops; with
  none it matches no net and is warned. A `get_cells` leaf name inside a
  generate block (`u_sync` under `gen_blk[i]`, #329) now matches no net
  too: name it `gen_blk[*]/u_sync`. Flattened names, `u[1]` / `u[*]` and
  the #394 forms are unchanged. NetworkX and SQL; no schema change.

- **An SDC path to a generate-scope instance next to a same-named instance
  array matched no net (#394).** With `leaf u [2:0] (...)` and `if (1)
  begin : g leaf u (...); end` in one module, `set_false_path -to
  [get_pins g.u/q_reg/D]` (also `g/u/q_reg/D`, the flattened
  `g_u/q_reg/D`, `[get_cells g.u]`, `[get_cells g.u/q_reg]`, `-through
  [get_nets g.u/a_q]`) warned `matches no net; it waives nothing` and
  `g.u` stayed listed; `{u[*]/q_reg/D}` matched no net too, and
  `set_case_analysis 0 [get_nets g.u/sel]` tied the select in every copy,
  hiding the array's crossings. Pass 2 bound the objects through `g.u`,
  but the per-instance expansion (#279) read the chain by its names, and
  `u` names the array as well, so the module was not expanded. It now
  also reads a bound object's chain by its instance ids (`SdcPaths.chains`,
  both builders), so each object names `g.u`'s copy alone, for false
  paths, case analysis and clocks, in the CDC and RDC views; nested
  scopes (`g.h.u`), `m/g.u`, `g1.u` / `g2.u` with no other instance and
  VHDL generate labels (#352) too. `u[1]`, a named loop's `g[0].u` and
  plain paths are unchanged. NetworkX and SQL; no schema change.

- **The `query cdc` / `query rdc` hint called a net, pin or register
  object's flattened readings "instance paths" (#396).** With `u_x/y_z`
  and `u_x_y/z` in the design, `set_false_path -through [get_nets
  u_x_y_z/n]` warned `reads as 2 flattened paths (u_x/y_z/n, u_x_y/z/n)`
  since #392, but the note said `reads as 2 flattened instance paths:
  u_x/y_z/n, u_x_y/z/n`. It now says `note: matches no net, so it waives
  nothing: u_x_y_z/n (set_false_path, c.sdc:3; reads as 2 flattened
  paths: u_x/y_z/n, u_x_y/z/n).`, as do `get_pins u_x_y_z/q_reg/D`,
  `get_pins u_x_y_z/q`, a register `get_cells u_x_y_z/n_reg`, a folded
  register (`u_x_y_z_q_reg`, `u_x_y_z_q_reg/D`), and the
  `set_case_analysis` and `create_clock` objects. The `unmatched_names`
  entry of such an object carries `flattened_instance: false`, after
  `flattened` / `flattened_count`; the constraint's (or clock's)
  `flat_ambiguous` attr stores its readings as `{"paths": [...],
  "instance": false}`. A `get_cells u_x_y_z` instance keeps `flattened
  instance paths`, its entry and attr unchanged, and a graph built
  before keeps the old wording until re-linked. NetworkX and SQL; no
  schema bump (an additive optional payload key).
- **A `get_nets` / `get_pins` / register object under a flattened
  instance prefix was refused as ambiguous when only one reading of the
  prefix holds it (#397).** The readings were counted by the instance
  prefix alone. With `u_x/y_z` holding `n` and `u_x_y/z` not,
  `set_false_path -through [get_nets u_x_y_z/n]` (and `get_pins
  u_x_y_z/n_reg/Q`, `get_cells u_x_y_z/n_reg`, `get_pins u_x_y_z/e`,
  `set_case_analysis`, `create_clock`, the glob `u_x_?_z/n`) warned
  `reads as 2 flattened paths` and waived nothing; it now names
  `u_x/y_z`'s object through that chain (`via`), with no warning, and
  waives (ties, clocks) only it. `u_x_y_z/nosuch` now gets the plain
  `matches no net`, with no `flattened` hint, and an object under several
  readings lists only those that hold it. An object refused this way no
  longer gets CONSTRAINS edges to every net of its bare leaf name (no
  analysis waived anything by them). The #351 real-name rule and objects
  under both readings are unchanged. NetworkX and SQL; no schema or
  payload change.
- **The flattened-ambiguity warning for a `get_nets` / `get_pins` /
  register object named the wrong query and only the instance prefix,
  and lost the `query cdc` hint (#392).** With `u_x/y_z` and `u_x_y/z` in
  the design, `set_false_path -through [get_nets u_x_y_z/n]` now warns
  `SDC get_nets name 'u_x_y_z/n' (c.sdc:3) reads as 2 flattened paths
  (u_x/y_z/n, u_x_y/z/n); it names none of them, so name one by its path`
  (before: `SDC get_cells name 'u_x_y_z' ... instance paths (u_x/y_z,
  u_x_y/z)`); `get_pins u_x_y_z/q_reg/D` says `get_pins`, a register
  `get_cells u_x_y_z/n_reg` quotes the register, and a folded register
  (`u_x_y_z_q_reg`, `u_x_y_z_q_reg/D`) now says "flattened paths" and its
  own query. The readings are recorded under the whole object, so the
  object's `unmatched_names` entry carries `flattened` and `query cdc` /
  `query rdc` print `reads as 2 flattened instance paths: ...` for it.
  `set_case_analysis` and `sdc_clock` (`create_clock`) entries now carry
  `flattened` the same way, `get_cells` instances included. The plain
  `get_cells u_x_y_z` warning is unchanged. `update` now also clears and
  re-sets a clock's `flat_ambiguous` attr, so it equals `build` for
  `create_clock` objects. NetworkX and SQL; no schema change (an
  additive optional payload key on two more sources).
- **A Vivado / SV-form `get_nets` path through an array element or a
  generate scope matched no net (#388).** `{u[1]/a_q}`, `{u[*]/a_q}`,
  `g[2].on.u/a_q`, `g[*].on.u/a_q` and the flattened `g_2__on_u/a_q` (and
  the same `get_pins` paths) now bind the net in the instantiated module
  through the instance chain, as the Quartus form `{u:1:a_q}` does (#387),
  and give exactly its result for `set_false_path`, `set_case_analysis`
  and clocks, in the CDC and RDC views: one element alone, or every
  element for `[*]`. Before, they matched no net, and `{u[1]/a_q}` next to
  an instance `u1` waived `u1` (a glob reading of `[1]`). Plain instance
  paths (`u1/a_q`) are unchanged; out-of-range indices and absent
  iterations still match no net. Also: a clock on one element's net
  (either form) is no longer reported as matching no net, and a `[*]`
  step (`u[*]/a_q`, `{u[*]/a_q_reg}`) names every element's copy when
  another object splits the array. NetworkX and SQL, `update` equals
  `build`; no schema change.
- **A Quartus-form `get_nets` on one array element or generate iteration
  waived every element (#387).** `set_false_path -through [get_nets
  {u:1:a_q}]` (or `-from` / `-to`) on `leaf u [2:0]` now waives `u[1]`'s
  crossing only, and `{g:2:on:u:a_q}` only `g[2].on.u`'s: every SDC net
  object that pass 2 binds through an instance chain with `selects` (a
  `set_false_path`, a net-tying `set_case_analysis` or a clock's object)
  splits the array or loop per element, as `get_cells` / `get_pins` did
  since #349, in the CDC and RDC views. Where the analysis cannot tell the
  element's net apart (past the element cap, unknown bounds, or a net
  every element shares), the false path is a `sdc_undecided_false_path`
  entry and the crossings stay listed, never the module net. A
  `set_case_analysis` on such a net ties only that element (and a Quartus
  path through a plain instance, `{p1:sel}`, only that instance), or ties
  nothing with a `set_case_analysis` entry; a clock on it names only that
  element's copy, or no net. `{u:*:a_q}`, out-of-range indices and the
  `get_cells` / `get_pins` forms are unchanged. NetworkX and SQL, `update`
  equals `build`; no schema change.

## [2.6.0] - 2026-12-22

### Added

- **Quartus `:` separator, `set_hierarchy_separator`, and `[sdc] hierarchy_separator` (#373).**
  `get_cells`, `get_pins`, and `get_nets` paths now read Quartus-style `:`
  hierarchy and loop/array indices (`gen_blk:0:u_sync`, `gen_blk:*:u_sync`,
  `u_top:u_sync`, `u_arr:1`, `u_top:u_sync:q_reg`, `u_top:u_sync:q_reg:D`),
  honour file-scoped `set_hierarchy_separator <char>` commands in SDC files
  (sequentially within each file, overriding any default), and accept a
  default `[sdc] hierarchy_separator` key in `hdl-kgraph.toml` (included in
  `options_hash` when non-default). Undeclared separators continue to match
  no net. NetworkX and SQL, `update` equals `build`.

- **Registers folded into flattened `get_cells` / `get_pins` names (#373).**
  Fully ungrouped register cell and pin names such as `u_top_u_sync_q_reg`,
  `gen_blk_0__u_sync_q_reg`, `gen_blk_*__u_sync_q_reg`, `u_arr_0__q_reg`,
  `u_g/g_on_u_h_q_reg`, and their Vivado `[0]` / Design Compiler `_0_` bit
  and `/D` pin forms now split into their instance path plus register signal
  when no real signal has the full stem name, resolving through the
  `REGISTER_QUERY` route with the same per-element (#349, #369), undecided,
  and ambiguity-hint (#372) rules. NetworkX and SQL, `update` equals `build`.

- **Globs inside flattened `get_cells` names (#373).** Flattened netlist
  names containing shell globs (`*`, `?`, `[..]`) such as
  `gen_blk_*__u_sync`, `{gen_blk_[01]__u_sync}`, `gen_blk_*__u_sync/q_reg`,
  `u_arr_*_`, and `u_top_*sync` now match the design's flattened instance
  spellings across `_<n>_` indices and `_` joins (capped at `MAX_CELL_PATHS`),
  waiving the full loop/array when all elements match or only the matched
  subset otherwise. A glob whose matched spelling reads as several distinct
  instance paths (e.g. `u_x_?_z` for `u_x/y_z` and `u_x_y/z`) stays unmatched
  with the ambiguity warning and `unmatched_names` `flattened` hint. NetworkX
  and SQL, `update` equals `build`.

- **Ambiguous flattened `get_cells` hints in `unmatched_names` and `query cdc` / `query rdc` (#372).**
  When a flattened `get_cells` name splits into several matching instance paths
  (`u_x_y_z` -> `u_x/y_z`, `u_x_y/z`), pass 2 now records the readings on the
  `TIMING_CONSTRAINT` node (`flat_ambiguous`, recomputed on `update` in both
  in-memory and bounded link modes). The matching `set_false_path` entry in
  `unmatched_names` carries `"flattened"` (capped at three readings, with
  `"flattened_count"` past three), and `query cdc` / `query rdc` print them on
  the note line (`u_x_y_z (set_false_path, c.sdc:3; reads as 2 flattened
  instance paths: u_x/y_z, u_x_y/z)`). Notes whose entries are all
  `set_false_path` now say `waives nothing` (or `ties, merges or waives
  nothing` when mixed with `set_case_analysis` / `[cdc]` entries). NetworkX and
  SQL, `update` equals `build`.

- **Per-element slicing of SystemVerilog instance-array port connections (#369).**
  When an SV instance array's port connects to a bare signal or port whose
  resolved width equals `element_count * formal_width` (IEEE 1800 §23.3.3.5,
  for both packed vectors and unpacked arrays), pass 2 now stamps the derived
  dataflow edge `select: "static"` so each element binds to its own slice as
  a directed link rather than aliasing all elements to one shared net.
  Per-element register and pin false paths such as
  `set_false_path -to [get_cells {u_arr[1]/q_reg}]`, `-from`, and `-through`
  are now decided instead of staying `sdc_undecided_false_path`. Equal-width
  broadcast connections (such as a 1-bit input or shared output) remain
  shared aliases and stay undecided for per-element net/pin/register objects.
  Pass 1 records optional `unpacked_dims` on SV `PORT`/`SIGNAL` nodes (no
  schema or IR codec bump). NetworkX and SQL, `update` equals `build`.

- **Parameter-resolved generate-loop and array bounds for SDC false paths (#370).**
  Pass 1 now records non-literal generate-loop bound expressions (`loop_exprs`)
  and SV `#(...)` / VHDL `generic map (...)` parameter overrides
  (`param_overrides`) as optional attrs on `INSTANCE` nodes (no schema or IR
  codec bump). Pass 2 evaluates constant integer expressions over parameters,
  localparams, generics and instantiation overrides so per-element false paths
  on parameter-bounded loops and parameter-sized instance arrays expand to
  their concrete elements and reject out-of-range indexes. Loops and arrays
  whose bounds still cannot be evaluated (unknown parameter or conflicting
  overrides) are no longer expanded into a synthetic `[others]` copy and stay
  undecided rather than waiving a phantom element.

- **Docs: SDC/XDC support at a glance, and what `update` re-evaluates.**
  `docs/usage/analyses.md` opens with a summary of the SDC/XDC commands
  and forms CDC and RDC read, the effect of each (suppress,
  `declared_async`, tie, same clock), and every `unmatched_names` source
  with its keys, linking to the detailed sections. `docs/usage/incremental.md`
  lists what an incremental `update` re-evaluates for SDC/XDC so that it
  equals `build`: guards that flip on HDL edits (#283, #295, #304),
  per-instance expansion (#279, #296), configured tops (#295), package
  tasks (#284), the CLOCKED_BY upgrade, generated-clock chains across SDC
  files (#311), register names (#316), the post-link half false path
  warning (#307) and undecided joint false paths (#314). The README's
  analyses bullet says CDC/RDC is SDC-aware, and `docs/usage/mcp.md` now
  says that `sdc_undecided_false_path` entries come last in the payload.
  No code change.

- **More synthesized register names in SDC false paths (#328).** Five
  forms #316 did not read matched no net, waived nothing and warned
  "matches no net". Now: a Design Compiler bit `get_cells a_q_reg_3_`
  (`mem_reg_1__2_`) names the register `a_q` when `a_q` is a vector; a
  glob stem `get_cells a_*_reg` / `*_reg` names every flop it matches
  (and, as before, the instances); `-to [get_pins q_reg/CE]` (`E`, `EN`)
  covers what `D` does, and `-to [get_pins q_reg/CLR]` (`R`, `RN`,
  `RST`, `RSTN`, `CLRN`, `CDN`, `PRE`, `PREN`, `S`, `SN`, `SDN`, `SET`)
  only the crossings into the flop's asynchronous reset (reset-domain
  crossings, and CDC nets its process resets on), the reverse of `D`;
  `-through [get_pins a_q_reg/Q]` (`QN`) is matched as the launch, as
  `-from` its `Q`; and `get_cells w_reg[0]` beside an instance `w_reg`
  that is not an instance array names the register `w` (an element of
  an array, index in range, still wins). A scalar's DC bit, a glob of no
  flop, a register cell or `D` pin in `-through`, and a reset or enable
  pin in `-from` still warn as before. Pass 1 records an SV instance
  array's dimensions as the INSTANCE `array` attr; no schema or IR codec
  bump (rebuild once to read old instance arrays). CDC and RDC, NetworkX
  and SQL, `update` equals `build`. No change on the SoC (no such form
  in its constraints).

- **SDC false paths may name a flop by its synthesized register name
  (#316).** `set_false_path -from [get_cells a_q_reg] -to [get_cells
  qb_reg]` and `-from [get_pins a_q_reg/C] -to [get_pins qb_reg/D]`, the
  Vivado / Design Compiler names of the flops `a_q` and `qb`, matched no
  net and waived nothing, with a "matches no net" warning. Now a
  `get_cells` or `get_pins` object of a `-from` / `-to` option whose cell
  is `<signal>_reg` (a bus bit `a_q_reg[3]` or `[*]` names the whole
  register; a hierarchical path `u0/a_q_reg` names `u0`'s copy only, as
  #262 / #279) names the net `<signal>`, when no instance has the cell's
  name (an exact match wins) and a clocked process drives it. Pins:
  `C` / `CK` / `CP` / `CLK` / `Q` / `QN` in `-from`, `D` in `-to`. A
  `-from` register is matched as the launch flop and a `-to` register
  as the capture flop with the #314 joint matcher, also when alone:
  `-to [get_cells qb_reg]` covers the crossings into `qb`, not those
  launched from it (unlike `-to [get_nets qb]`), and a `-to` `D` pin
  does not cover a crossing into the flop's asynchronous reset (RDC, or
  a CDC net the capturing process resets on). A name whose signal does
  not exist or is not a flop, another pin, or a register in `-through`
  still warns and is a `set_false_path` `unmatched_names` entry, as
  before. Pass 2 stores such an object's CONSTRAINS edge with `query:
  "registers"`; no schema bump, rebuild (or touch the SDC) to read it.
  CDC and RDC, NetworkX and SQL, `update` equals `build`. No change on
  the validation SoC, whose SDC and Nexys XDCs name no register this way.
- **`get_clocks -include_generated_clocks` adds the generated clocks
  (#311).** `set_clock_groups -asynchronous -group [get_clocks
  -include_generated_clocks clk_a] -group [get_clocks clk_b]`, the usual
  Vivado XDC idiom, read only `clk_a`: a crossing from a clock generated
  from it (`create_generated_clock -name cdiv -source [get_ports clk_a]
  ... [get_nets div_clk]`) to `clk_b` was not `declared_async`, and a
  synchronized one was not suppressed. Such an object now also names
  every clock whose generated-clock chain leads back to a named clock:
  the master is the clock `-master_clock` names, else every other clock
  on a net the `-source` objects resolve to, through chains and across
  SDC files, cycle-safe. This applies to clock groups, clock-to-clock
  `set_false_path` objects, the clock objects of a joint false path
  (#314) and of a one-sided clock false path (#315), and the CDC and RDC
  views alike. Pass 1
  records the flagged patterns (`include_generated_clocks`: per group
  of a `set_clock_groups`, `[role, pattern]` pairs of a `set_false_path`)
  and a generated clock's `master_clock`. Both are present only when
  given. While some object carries the flag, a generated clock whose
  master is not known (an unknown source or `-master_clock`, or a loop)
  adds nothing and is a `sdc_generated_clock` entry of `unmatched_names`
  (`file`, `line`, `reason`: `source` / `master_clock` / `chain`). Its
  warning reads `SDC generated clock 'cdiv4' (c.sdc:5): its -master_clock
  names no clock; get_clocks -include_generated_clocks does not add it`.
  The validation SoC and its Nexys Video XDCs use neither the flag nor a
  generated clock, so no payload changes there. NetworkX and SQL,
  `update` equals `build`; no schema change, no bump (rebuild to re-read
  SDC files).

- **SDC `foreach` loops over one object are existence guards (#304).**
  `foreach VAR [get_ports -quiet NAME] { BODY }` (also `get_cells`,
  `get_nets`, `get_pins` and guarded `get_clocks`; one literal name) was
  skipped with the "inside Tcl control flow not evaluated" warning. It
  is now read as the #283/#295 guard on that object, with `$VAR` bound to
  it. A list built by `lappend` in such loops, in an outer `foreach` over
  a literal list too, keeps one guarded chunk per loop: `[llength $list]
  > 0` (or `== 0`) is read over any number of chunks, and a timing
  exception's `-from` / `-through` / `-to` list, or the trailing object
  of a delay or `set_case_analysis`, over such a list is read once per
  chunk under its guard. Other uses of the list are now warned about as
  "argument not evaluated" rather than read as the list's known items.
  The guard attr format is #295's: no schema change, no bump. On the
  validation SoC's sky130 SDC, lines 100 and 129 (and 308, and the tck
  delays 115/116/125/126) are now read; `-from [get_ports scan_mode_i]`
  suppresses the four `dft_scan_mode` crossings, only through the
  `scan_mode_i` ports of `rv32i_cpu_top` and `soc_mbist`, which the #294
  `sdc_port_waiver` entry says.
- **A `get_ports` false path that waives only through a sub-module port
  is said (#294).** `set_false_path -to [get_ports x]` matching the
  top-level port `x` and a sub-module's port `x` still applies to both,
  but a crossing that only the sub-module match waives (no top-level
  match of the object, and no other SDC declaration, waives it) is now a
  `sdc_port_waiver` entry of `unmatched_names` (`file`, `line`,
  `declared_in`, `command`, `waived`, `waived_count`) with the warning
  `SDC set_false_path object 'x' (c.sdc:3): get_ports matches a
  top-level port and also a port of sub; only the sub-module match
  waives 1 crossing (x), not the top-level port (...)`, and a `query cdc`
  note. A sub-module port bound to a matched port of its parent (a
  testbench wrapper's `.x(x)` into the design top) counts as top-level.
  Suppression is unchanged. On the validation SoC with the sky130 SDC,
  `-from [get_ports rst_n_i]` is listed: its `dft_clk_switch.rst_n_i`
  match alone waives the `sw_rst_n` crossings. NetworkX and SQL,
  `update` equals `build`; no schema change, no bump.

- **SDC existence guards: absence, `else`, `||`, nets and pins (#295).**
  #283 read the commands under `if {[llength [get_ports -quiet NAME]] >
  0}`; these forms were still skipped with the "inside Tcl control flow
  not evaluated" warning, and are now read the same way, decided at
  analysis time:
  - an absence test (`== 0`, `< 1`, `<= 0`, `![llength ...]`): the guard
    object carries `negate: true`;
  - the `else` / `elseif` branches of a guarded `if`, under the negation
    of the conditions before them (`!(a && b)` is `{any: [[!a], [!b]]}`);
  - `get_nets -quiet PATH` / `get_pins -quiet PATH`: the net or pin by its
    leaf in a unit its instance path reaches from a top-level unit, or a
    black-box cell's bound port (#271);
  - `||` of existence tests: an `{any: [...]}` guard item;
  - `[llength $g] > N` where only `g`'s guarded `lappend` chunks decide
    it (at most 4 distinct guards): the combinations where it holds.

  A clock created in both branches of an `if` / `else` exists when either
  guard holds. A failed guard's `sdc_guard` entry names each object that
  fails it, with `query` `nets` / `pins` too and `negate: true` (last)
  for one that must be absent and exists: `SDC guard get_ports -quiet
  'jtck' (c.sdc:5) matches a top-level port; the SDC commands that need
  it absent are not read`. `-filter`, globs, unknown sides and guards of
  more than 16 objects stay unknown and keep the warning. The CLOCKED_BY
  `sdc_create_clock` promotion (#223) now decides the guards with the
  configured tops (`[build].top`), as the clock payload does; before, a
  clock guarded by a port of a configured top that a testbench
  instantiates promoted nothing. NetworkX and SQL, `update` equals
  `build`; no schema change, no bump. On the validation SoC every
  payload and CLOCKED_BY edge is unchanged: the sky130 SDC's 11 skipped
  commands are on `foreach [get_ports -quiet ...]` lists, not existence
  tests.

- **SDC objects expanding a module: guards, case analysis, clock evidence
  (#296).** Three follow-ups of #279's per-instance expansion:
  - An object under a failed #283 guard (`if {[llength [get_ports -quiet
    nosuch]] > 0} { create_clock ... [get_pins u0/u_mmcm/CLKOUT0] }`) no
    longer expands its module: the payload is the no-SDC one, plus the
    `sdc_guard` entry. Before, `btop` was listed in `instance_contexts`
    and the crossing counted twice.
  - A net-tying `set_case_analysis` object with an instance path now
    expands the module too, and ties only the copy it names:
    `set_case_analysis 0 [get_nets u0/sel]` on a module instantiated twice
    hides `u0`'s crossing and keeps `u1`'s listed (`instances`
    `["ctop.u1"]`). `static_nets` then names the copy (`ctop.u0.sel`).
    Before, the tie applied to the module net, so both were hidden. A tie
    on a module already expanded (#180) with an instance path also ties
    only the copies it names now. A glob naming every instance, a bare
    name and `[cdc] static` keep #222's rules.
  - The #223 CLOCKED_BY promotion (`sdc_create_clock`) reads the same
    expansion: a clock on `u0`'s net alone no longer promotes the
    module-level edge when `u1` is in the same elaboration; a clock on
    every instance still does.

  NetworkX and SQL, `update` equals `build`; no schema change, no bump.
  On the validation SoC every payload and edge is unchanged.

- **SDC commands under a port-existence guard are read (#283).** An SDC
  command inside `if {[llength [get_ports -quiet NAME]] > 0} { ... }` (or
  `get_cells -quiet`, `sizeof_collection`, `!= 0`, `>= 1`, `&&` of those,
  with a literal NAME) was skipped with the "inside Tcl control flow not
  evaluated" warning, since the SDC pass 1 does not know the design's
  ports. The condition is now kept symbolic: the commands under it are
  read with a `guard` attr (`[{query, name, line}]`), a clock created
  under it carries the guard to `[llength [get_clocks -quiet CLK]]` of
  that clock, and a `lappend` body keeps its `set_clock_groups` group
  with the guard (`group_guards`). The CDC / RDC analysis decides the
  guard once the top-level ports are known (a port of a configured top
  or of a unit nothing instantiates, as for #271's `sdc_port` note), so
  `update` equals `build` when only the HDL ports change. When it fails,
  nothing under it is read and a new `sdc_guard` entry of
  `unmatched_names` (`query`, `name`, `file`, `line` of the `if`) says
  so. Globs, non-literal names, absence tests, `||`, the `else` branch
  and other object queries stay unknown and keep the warning. On the
  validation SoC without an SDC every payload is byte-identical to
  main's; with the in-use sky130 SDC, its `tck` clock (on `tck_i`), its
  `async_domains` group and its guarded `set_case_analysis` /
  `set_false_path -to scan_out_o` are now read: 263 (no defines) and 163
  (`-D SYNTHESIS`) crossings between `tck` and `core_clk` / `cpu_clk`
  are now declared asynchronous (the synchronized ones suppressed, the
  unsynchronized ones listed `declared_async`). No schema bump (additive
  node attrs and payload entries): rebuild to read the guarded commands.

- **An SDC path naming one instance expands its module (#279).** When an
  SDC clock or `set_false_path` endpoint object names a net of a module by
  an instance path (`create_clock [get_pins u0/u_mmcm/CLKOUT0]`,
  `[get_nets u0/clk_out0]`) and that module would be analysed once for an
  instance the path names and one it does not (a module making its own
  clocks, instantiated twice), the module is now expanded per instance path
  with the #180 machinery. Each instance then gets its own constraint:
  with every instance constrained, the crossing is declared for both
  (`occurrence_count: 2`); with only `u0`, `u1`'s copy stays listed without
  the mark, with its instance named. Before, nothing was applied and
  nothing warned. The module is listed in `instance_contexts`. Clock and
  RDC views, both builders; no schema change, no bump. On the validation
  SoC every payload and edge is main's: no SDC or XDC object there has an
  instance path above its net.

- **CDC/RDC: a synchronizer in a package task of another file is
  recognized (#284).** #272 inlined only a task declared in the caller's
  file; `sync_pkg::sync2(a_q, s1, s2);`, or `sync2(...)` after `import
  sync_pkg::*` / `import sync_pkg::sync2`, with `sync_pkg` in its own file,
  stayed `logic_in_chain` (and the call's `ref` actuals were not even
  driven). Pass 1 now keeps the text of each package task whose body could
  be inlined (no timing control or call, only its formals touched, at most
  4 KiB) on its `TASK` node (`inline_source`), and a clocked process that
  looks up another file's package task records the names (`task_calls`).
  Once every file is parsed, the build parses those callers again with the
  tasks, and #272's rules apply unchanged: the fixture is `n_flop/2`, logic
  between the stages stays `logic_in_chain`, and a name two wildcard
  imports declare is not followed. `pkg::t()` with the package in the
  caller's own file is inlined too; `obj.t()` stays out. `update` re-parses
  the callers of a package task whose text changed (`calls package task
  <pkg.task>`), so it gives `build`'s result. No schema or IR-codec bump
  (run one `build` to pick it up everywhere). On the SoC corpus no package
  declares a task, so nothing changes there.

- **False-path and case-analysis `get_ports` objects checked (#281).** A
  `set_false_path` (`-from` / `-to` / `-through`) or net-tying
  `set_case_analysis` `get_ports` object that matches only sub-module
  ports (the #271 rule: no configured top, no unit nothing instantiates)
  is now a `sdc_port` entry of `unmatched_names`, with `declared_in`,
  `ambiguous` when it names no net, and `command` last, plus a build
  warning and a `query cdc` note. It is still applied, so suppression is
  unchanged. A `set_false_path` object that waives nothing (a typo, a
  wrong instance path, a black-box pin bound to an expression) is a new
  `set_false_path` entry with `file` / `line` and a warning. A
  `get_ports` pattern with a trailing bus bit select (`sw[*]`, `led[3]`)
  now names the bus port, as `get_pins` already did. Both builders; no
  schema change, no bump. On the validation SoC every payload is main's.
- **Case-analysis and false-path objects on black-box pins (#282).** A
  `set_case_analysis` object or a `set_false_path` `-from` / `-to` /
  `-through` object on a pin of a black-box cell (`[get_pins u_bb/Y]`
  on a module the corpus does not parse) names the net the instance
  binds to that port, as #271 does for clock objects (a plain identifier
  only, in the nearest enclosing scope): the case analysis ties it with
  no "matches no net" warning, and the false path suppresses the CDC and
  RDC crossings on it. A pin bound to an expression still names nothing
  and its `set_case_analysis` is still warned about. Resolved at
  analysis time in both the NetworkX and the SQL builders; no schema or
  payload change, no bump. On the validation SoC every payload is
  main's.

- **SDC objects resolved like a timing tool (#271, #269).** A pin of a
  black-box cell (`[get_pins u_mmcm/CLKOUT0]` on a vendor primitive the
  corpus does not parse) names the net bound to that port in the
  instance's connection list, so a clock defined there no longer "matches
  no net" and its `set_clock_groups` declares the crossing between the
  MMCM outputs safe; the #250 same-clock groups, CLOCKED_BY evidence and
  `[cdc] static` / `same_clock` patterns resolve it the same way. An SDC
  clock whose `get_ports` object matches only sub-module ports is said: a
  `sdc_port` entry of `unmatched_names` (`clock`, `file`, `line`,
  `declared_in`, `ambiguous: true` when it names no net) and a warning;
  it is still applied to a port of a module analysed once. An SDC clock's
  bare object also counts on a unit nothing instantiates, so a board
  wrapper's XDC next to a configured SoC `top` gets no false "matches no
  net"; a static / same-clock / SDC name that matches nets only outside
  the top-level units says where it is declared (`declared_in`, last)
  instead. A `set_false_path -from [get_ports d]` is documented as not
  reaching the crossing launched by the first flop. No schema bump. On
  the validation SoC every payload is main's, except that `top =
  ["soc_top"]` no longer warns about `nexys_video.xdc:13`.
- **Warnings that never reached the user (#264).** `watch` now prints the
  build warnings `update` prints (config warnings, names that match no
  net), each once while it stays the same. Every SDC clock's own objects
  are checked like the #250 ones: a `create_clock` on a port typo, or a
  `-divide_by 2` generated clock on a missing instance, is a `sdc_clock`
  entry of `unmatched_names` (with `clock`, `file`, `line`) and a
  `warning:` line, where it was silent. The SDC pass 1 evaluates simple
  Tcl `foreach` (over a braced list, a `[list ...]` or a variable) and
  `if` (literals, variables, `[llength ...]`), so `foreach x $pins {
  set_case_analysis 0 [get_pins $x] }` ties the net; constraint commands
  in control flow it cannot evaluate (a condition on an object query, a
  `while`, a `proc`) are counted and warned about once per file, with
  the preprocessor warnings. Multi-line braced commands are read whole.
  No schema bump. On the validation SoC every summary payload is
  byte-identical to main's in both modes; the one new warning is
  `fpga/nexys_video/nexys_video_cdc.xdc: 3 SDC constraint command(s)
  inside Tcl control flow not evaluated (line 46, 58, 85)`.
- **Names that match no net are reported (#254).** A `[cdc] static`
  pattern, a `[cdc] same_clock` member, an SDC `set_case_analysis` object
  or a `-source` / own object of a same-clock SDC generated clock (#250)
  that resolves to no net in the built graph used to be ignored without a
  word, so a typo or an RTL rename looked like a tie that hides nothing.
  `build` and `update` now print a `warning:` line for each (with
  `file:line` for SDC, the group for `same_clock`), `status --errors`
  repeats them, `query cdc` / `query rdc` print a one-line note, and the
  clock payload lists them last in `unmatched_name_count` /
  `unmatched_names` (at most 10), present only when some name is
  unmatched. A name declared only in an excluded file counts as
  unmatched. Configs and constraints whose names all match give the same
  output and payload as before; `update` after the fix (config only, or
  an `.sdc` edit) clears the warning. No schema bump. On the validation
  SoC the payload is byte-identical to main's in both modes; a scratch
  config with `static = ["dft_scan_mod"]` warns about it and changes
  nothing else.

- **Docs: a worked `[cdc] same_clock` example for a PLL stub (#251).**
  `docs/usage/analyses.md` walks through a PLL subsystem whose reference
  goes through a scan clock mux and whose stub passes it through, and
  groups the reference port, the scan-muxed reference (`ref_clk_o`) and the
  PLL output: `same_clock = [["clk_i", "u_pll_sub/ref_clk_o",
  "u_pll_sub/core_clk"]]`. It states that the declaration holds only for a
  stub build in functional mode, not for a real-PLL build or scan mode
  (tie the scan select with `[cdc] static` instead of grouping the scan
  clock). A test builds a fixture of that shape with the documented config
  as written. On the validation SoC, adding the reference hides 49 more
  crossings (1 146 to 1 097 suspects, 279 to 278 unsynchronized; 742 to
  709 and 187 to 186 with `-D SYNTHESIS`), all between
  `u_soc.pll_ref_clk` and `u_soc.core_clk` / `clk_i`, and 3 more
  reset-domain crossings (`rdc_count` 14 to 11). No code change.
- **SDC generated clocks that are their source read as `same_clock`
  (#250).** A `create_generated_clock` with `-divide_by 1` or
  `-multiply_by 1` (every ratio given 1, no `-invert`, `-edges`,
  `-edge_shift` or `-duty_cycle`), or with `-combinational`, now declares
  its own objects and its `-source` objects one clock, like a `[cdc]
  same_clock` group (#248): a design whose constraints already say so
  needs no extra config. The groups merge with the configured ones (union
  by shared clock), are reported after them in `same_clock` with `"source":
  "sdc"` (present only on those, so a configured-only payload is
  unchanged), and count in the existing `same_clock_suppressed_count` /
  `rdc_same_clock_suppressed_count`. Any other ratio, or a phase or edge
  change, stays its own domain. The SDC pass 1 now keeps a generated
  clock's `-source` objects (`sources`) and its waveform options
  (`invert`, `edges`, `edge_shift`, `duty_cycle`, `combinational`) as
  optional CLOCK attrs (no schema bump), and no longer takes an option's
  braced or bracketed value (`-source [get_ports clk]`, `-waveform {0 5}`)
  for the clock's own object when that object is not last. On the
  validation SoC the constraints in use have no such clock, and the
  payload is byte-identical to main's; a scratch copy constraining
  `u_pll_sub/core_clk` as a divide-by-1 clock of `clk_i` hides 31 of
  1 191 suspects (15 of 771 with `-D SYNTHESIS`).
- **`[cdc] same_clock`: declare clock nets one domain (#248).** A clock mux,
  a PLL output or a generate branch that passes a clock through stays a
  domain of its own, so in a build where it is the same net (the validation
  SoC's `PLL_IMPL = "STUB"` `core_clk`, which is `clk_i`) the registers on
  either side were reported as crossing. The config now lists groups of
  clock nets that are one clock, in the `[cdc] static` pattern syntax:
  `same_clock = [["clk_i", "clk_sys", "u_pll_sub/core_clk"]]`. Matching is
  per instance path (a path names only the copies of a per-instance net
  under it, so `u_pll_sub/core_clk` is not `u_cpu_pll_sub`'s). A crossing
  between two domains of one group is neither listed nor counted as a
  suspect; it is counted in `same_clock_suppressed_count` (so the counts add
  up to the undeclared run), and a reset-domain crossing between them in
  `rdc_same_clock_suppressed_count`; `same_clock` names the declared groups
  and the domains they matched. The keys are appended last and present only
  when non-empty; every other entry reads exactly as without the
  declaration, and SDC exceptions keep precedence. The groups are stored
  in a new `cdc_same_clock` meta row (no schema bump), and `update` applies
  a change without a re-parse or a full rebuild. On the validation SoC the
  declaration above hides 45 of 1 191 suspects (33 of 312 unsynchronized;
  29 of 771 and 25 of 212 with `-D SYNTHESIS`), all of them between
  `clk_i` / `clk_sys_i` and `u_soc.core_clk`, and 11 reset-domain crossings
  (`rdc_count` 15 to 14).
- **Case analysis evaluates muxes with a tied select (#236).** A `?:` mux
  whose select SDC `set_case_analysis` (or `[cdc] static`) ties used to
  pass both data inputs' domains on. The SV parser now records, per
  process, what a select tied to 0 or 1 does not pick (`select_drops`): the
  other operand of a `?:`, the `if`/`else if` arms and `case` items it does
  not take, the rest of an `&`/`&&` chain it makes 0 or an `||` chain it
  makes 1, and of an `and`/`nand`/`or`/`nor` primitive. Under the ties the
  CDC bridge and the RDC walk drop those reads, so
  `assign y = scan_mode ? scan_d : func_d;` with `scan_mode` tied to 0
  passes only `func_d`'s domain. What that hides is counted in
  `static_suppressed_count` / `rdc_static_suppressed_count`, and the counts
  still add up to the untied run. On the validation SoC the scan-mode tie
  alone now evaluates the DFT reset and clock muxes: 1 035 suspects instead
  of 1 175 (645 instead of 755 with `-D SYNTHESIS`), the `jtag_tap` share
  29 instead of 141 (13 instead of 101), and the RDC list 13 entries with
  109 hidden crossings. The synchronous-reset walk (#238) skips the same
  reads, and its "already in the CDC report" check mirrors the bridge with
  them, so each crossing is listed in one view. Without a tie the payload
  is unchanged. No schema or IR-codec bump.
- **RDC view: synchronous resets, multi-clock processes, SDC exceptions,
  instance paths (#238).** A synchronous reset (reset-named, read in a
  clocked process's condition) behind two or more combinational processes
  was reported by neither view since #226: the CDC report lets a reset take
  a launch domain through one process at most, and the RDC view covered
  asynchronous resets only. The RDC view now walks synchronous resets back
  like asynchronous ones and reports them as `sync_reset_no_synchronizer`,
  leaving to the CDC report every launch domain it already gives the reset
  (a register driving it directly or through one process), so each crossing
  is in exactly one view and the CDC counts do not move. A launcher or flop
  clocked by several domains (#212) is reported with `ambiguous: true` and
  counted (`rdc_ambiguous_count`) instead of skipped. `set_clock_groups
  -asynchronous` and `set_false_path` (clock to clock, directional, or on the
  reset net) suppress RDC entries as they do CDC ones, counted in
  `rdc_suppressed_count`; `set_clock_groups -logically_exclusive` /
  `-physically_exclusive` now suppress in both views (the SDC parser records
  `exclusive`). Entries name the instance paths of launchers analysed per
  instance (`launcher_instances`, first 3, `launcher_instance_count`), and
  `query rdc` prints the marks and counts. On the validation SoC (both
  modes) `rdc_count` goes 11 → 15: four `sync_reset_no_synchronizer`
  entries, the same launchers as the asynchronous entries (the board reset
  synchronizers in `clk_sys_i` / `clk_cpu_i`, the PLL lock registers, the
  TAP scan-mode register and the ECP5 harness behind `dft_rst_mux`) reaching
  the synchronously reset flops of `core_rst_n`, `cpu_core_rst_n` and
  `pll_subsystem.rst_n_regs` two processes away — including the
  `nexys_video_top.always@96` and `jtag_tap.always@380` crossings into
  `apb4_register_bank` that #226 had dropped. `cdc_suspect_count` and every
  other CDC key are unchanged, and so is the summary build time. No schema
  or IR-codec bump: the new keys are appended and present only when
  non-empty, and an older SDC IR blob simply lacks `exclusive`
  (conservatively, nothing more is suppressed).
- **`[cdc] static` config list for quasi-static nets (#237).** A design
  without SDC, or whose SDC lacks the DFT ties, no longer needs a `.sdc`
  file added to the corpus to get #222's case analysis: `hdl-kgraph.toml`
  takes `[cdc] static = ["u_dft_ctrl/scan_mode_o", ...]`. Each entry is
  exactly `set_case_analysis 0 [get_nets <entry>]` — the same candidates
  and the same hierarchical-path / glob / bare-name-on-a-top rules, merged
  with the SDC ties — so the `clock_domains` payload is byte-identical to
  the equivalent SDC line, config ties are reported in `static_nets`, and
  they stop the RDC walk (#225) too. `.` is accepted as the hierarchy
  separator. The list is stored with the build (`cdc_static` meta key), so
  the SQL fallback ties the same nets; `update` applies a change to it like
  an SDC edit (summaries recomputed, nothing re-parsed). On the validation
  SoC the config holding #222's functional-view ties gives the SDC run's
  payload byte for byte. No schema or IR-codec bump.
- **Reset-domain crossings, as their own view (#225).** Since #213 data
  crossings are followed through any depth of logic, but reset nets take a
  launch domain through one process at most: followed fully they made some
  1 800 extra CDC suspects on the validation SoC. Each asynchronous reset is
  now walked back through combinational logic of any depth to the registers
  launching it, and a reset launched in one clock domain that resets flops
  of another is reported unless those flops are a recognized reset
  synchronizer (two or more stages loading a constant with async assert:
  `q1 <= 1'b1; q2 <= q1;`, `rst_n_q <= {rst_n_q[0], 1'b1}`, a generate-loop
  `sync_q[g] <= sync_q[g-1]`). Reasons: `logic_after_sync`,
  `sync_in_other_domain`, `no_synchronizer`. The view aliases resets per
  instance like the reset tree (#201), pairs a launcher only with flops of
  its own top, and stops at nets an SDC `set_case_analysis` ties (#222).
  The `clock_domains` payload gains `rdc_count`, `rdc_flop_count`,
  `rdc_crossings` (one entry per reason and set of launching registers with
  the same reach, at most 20, round-robin over reasons when cut:
  `rdc_crossings_truncated` / `rdc_crossings_omitted`) and
  `rdc_static_suppressed_count`, each present only when non-empty and never
  counted in `cdc_suspect_count`; new `query rdc` CLI command. On the
  validation SoC: 11 entries (43 flops) — the PLL lock, the board reset
  synchronizers used in the PLL clocks, the TAP's scan-mode register behind
  the DFT reset muxes, and `bad_cdc`'s `soft_rst_q`; CDC counts unchanged.
  No schema or IR-codec bump.
- **SDC `set_case_analysis` ties quasi-static nets for CDC (#222).** A DFT
  scan-mode control launched by a TCK register and fanned out into
  functional logic made every net that logic feeds a crossing since #213,
  though it never toggles in mission mode. `set_case_analysis 0|1` (also
  `zero` / `one`; `rise` / `fall` tie nothing) on `get_ports`, `get_pins`,
  `get_nets` (newly resolved, for every SDC command, by the leaf name like
  `get_pins`) or a bare name now ties the nets it names: a tied net hands no
  domain on through combinational logic, like a reset net, while a flop
  reading the tied net itself stays a listed crossing. A hierarchical path
  keeps only the nets its instance names reach; an ambiguous bare name only
  those in a top-level unit (a configured `[build].top`, else an
  uninstantiated unit). Nothing is dropped silently: the `clock_domains`
  payload gains `static_net_count` / `static_nets` (the tied nets) and
  `static_suppressed_count` / `static_suppressed` (the crossings the ties
  hide, per instance path, and the nets they are on), each present only
  when non-empty, and `query cdc` prints a note. Hidden crossings go
  through #224's `refine_crossings` like the listed ones, so
  `cdc_suspect_count + cdc_suppressed_count + static_suppressed_count` is
  the untied count. On the validation SoC (`claude_verilog_test@4f243795`,
  main e60bc2b), tying `u_dft_ctrl/scan_mode_o` hides 16 occurrences in both
  modes; tying the scan-side TAP outputs as well (the design's own
  functional-view SDC ties `tap_serial`) leaves only the direct
  `dft_scan_mode` crossing and the TAP's `tdo_o` into the timing harness of
  the `jtag_tap` share: 1 191 / 312 → 1 063 / 184 suspects / unsynchronized
  with no defines (771 / 212 → 667 / 108 with `-D SYNTHESIS`), 128 / 104
  counted as suppressed. Without a constraint
  nothing changes. See `docs/usage/analyses.md` and
  `docs/scale/benchmarks.md`. No schema bump (see
  `docs/internals/schema-migrations.md`); rebuild to pick up the ties.

- **A cut CDC list keeps every kind of crossing (#217).** When there are
  more than 50 `cdc_suspects` entries, the listed ones were the first 50 by
  signal name, so one busy clock pair could push every crossing of another
  pair out. Within each listing tier (unsynchronized, synchronized,
  not-counted alternatives, #207) the entries are now picked round-robin over
  (clock pair, `why`) groups, groups under a configured `[build].top` first:
  while there are at most 50 groups, each has an entry listed. A cut list
  also gets `cdc_suspects_omitted` (`cdc_suppressed_omitted`), the
  unsynchronized entries left out per group:
  `{"soc_top.core_clk -> soc_top.cpu_clk: no_synchronizer": 12}`; `query cdc`
  prints it. Counts are unchanged, and a list that is not cut lists the same
  entries in the same order. Rebuild to refresh a stored summary.

- **Async FIFO read data is recognized (#218).** Data read out of a
  gray-pointer FIFO's memory is now classified `async_fifo`, from the memory
  rather than from the reader: the launching process writes the net only at
  an index from write-domain registers, every read is at an index from
  read-domain registers, and those index registers are the pointers (binary
  next to the gray one, or the gray one) that `gray` crossings carry each
  way. Logic after the read belongs to the read domain, so a registered
  `empty` flag or a reader that uses the data in logic no longer makes it
  unsynchronized (it was `handshake` only with a combinational `empty` and a
  plain copy). Binary or unsynchronized pointers and a read at a write-domain
  or unrelated index stay unsynchronized. That the reader respects `empty` is
  not checked. On `claude_verilog_test` this clears the 14
  `mbist_xing.rd_data_w` occurrences (`unsynchronized_count` 41 → 27 with
  `-D SYNTHESIS`); see `docs/scale/benchmarks.md`. No schema change: rebuild
  once for the new verdicts.

- **Unsynchronized CDC entries say why (#203).** An entry with
  `synchronizer: null` now carries the reason in `why`: `logic_before_sync`
  (logic or a mux between the launching register and the crossing, which can
  glitch; `via` names the process, e.g. `timer.assign@230`, the `assign`
  computing the net), `logic_in_chain` (the reader uses the net in logic, or
  a first-stage flop feeds logic or fans out), `no_synchronizer` (no second stage) or `unknown`
  (no register-transfer facts: an older IR, or VHDL). The same classifier
  decides it on the NetworkX and SQL paths; `unsynchronized_count` is
  unchanged. `query cdc` prints `UNSYNCHRONIZED(<reason>[: <process>])`. No
  schema change: rebuild once for the reasons.

- **Grouped CDC entries name the real clocks they connect (#196).** A crossing
  inside a shared module is reported with the module's own domain names
  (`cdc_gray_fifo` `wr_clk_i -> rd_clk_i`); each such scoped entry now also
  has `clock_pairs`, mapping each distinct clock pair its occurrences resolve
  to, named by declaration, to its occurrence count:
  `{"soc_top.cpu_gated_clk -> soc_top.core_clk": 12, ...}`, most frequent
  first, at most 4 (`clock_pairs_truncated: true` when more). A clock is named
  by its net in the module the top instantiates, so another top around the
  same design adds occurrences, not pairs. `query cdc` prints them on a
  `clocks:` line.

### Changed

- **`update` no longer falls back to a full re-link just because the design
  contains flow scripts or cocotb tests** (part of #90). Any parsed SDC/XDC,
  UPF, Tcl flow script, Perl generator, SLN scenario or cocotb test used to
  force a full (still parse-incremental) re-link on every update — and since
  almost every real tree carries at least one Tcl/SDC script, the incremental
  link rarely ran. Those units' refs are now re-resolved on every incremental
  update (they are few next to the HDL refs), a Perl generator's reversed
  `GENERATED_FROM` edge is re-emitted from the generated file's side, cocotb/SLN
  `TEST_COVERS` edges survive the out-of-core `TEST_COVERS` refresh, and the
  SDC `create_clock` CLOCKED_BY upgrade is recomputed design-wide after the link
  (previously upgraded srcs are re-resolved so a lost upgrade is dropped). On a
  2000-file corpus with an SDC/UPF/Tcl/Perl set, a one-file `update` goes from
  1.89 s to 1.00 s (8000 files: 9.5 s to 4.8 s, peak RSS 575 MB to 390 MB).
  VHDL, VHDL configurations and `--enrich` still fall back, with
  `incremental_link_skipped` naming the reason. The byte-identical gate now
  covers a flow-script corpus (edit matrix + fuzz, both link paths) and asserts
  the incremental path is taken.

- **`merge` with no tops re-targets a topped cocotb testbench to its
  filename DUT (#353).** When the merged tops are empty (for example
  `merge --config` with a config that sets no `top`) but a testbench's
  source was built with tops, the test kept that source's DUTs (a source
  built with `top = ["other"]` kept `test_en -> other`), while a build with
  no tops takes the DUT from the test file's name (`test_dut.py` ->
  `dut`). `merge` now re-targets such a testbench to its filename DUT
  through `retarget_duts`, so the merged `TEST_COVERS`, `READS` and
  `DRIVES` edges and the stored `file_irs` row equal the no-tops build's.
  This changes the merged edges in that case. A testbench whose source was
  built without tops keeps its stored IR byte for byte, and merges with
  tops (#341) are unchanged. No schema or IR codec change.

- **Asynchronous clock groups keep unsynchronized crossings listed
  (#276).** An SDC `set_clock_groups -asynchronous` (or `-exclusive`) or a
  clock-to-clock `set_false_path` now suppresses only the crossings it
  covers that have a recognized synchronizer. An unsynchronized one (the
  unsafe `multi_bit_n_flop` included) stays in `cdc_suspects` and in
  `cdc_suspect_count` / `unsynchronized_count`, with `declared_async: true`
  appended (present only when true; `query cdc` shows `[SDC: declared
  async]`); a reset-domain crossing between such clocks stays in
  `rdc_crossings`, marked the same way. A `set_false_path` on a net, port
  or pin still suppresses everything it covers. `[cdc] async_groups =
  "all"` restores the previous payload byte for byte; the mode is stored
  in the `cdc_async_groups` meta key, so the SQL fallback, `update` and
  `merge` (and `merge --config`) agree. On the validation SoC with its
  sky130 SDC, 15 · 11 entries (44 · 28 occurrences) return to the list,
  `ext_irq` and `timer_irq` among them. No schema bump.

- **A cut CDC list spreads over launch processes (#234).** The #217
  round-robin over (clock pair, `why`) groups let one wide launch process
  fill the 50 listed entries: a register seen under many tops is many clock
  pairs, and within one pair its crossings sort ahead of another
  launcher's by name. On the validation SoC with no defines `timer_irq`
  and `sw_rst_n` were counted but not listed. In the tier where the cap
  falls, each next entry is now the one whose launch process has been
  listed least, then whose (clock pair, `why`) group has been listed least,
  configured-top groups first on a tie; with one launch process this is the
  #217 order. Counts, the 50-entry cap, an uncut list and
  `cdc_suspects_omitted`'s format are unchanged. No schema bump; rebuild to
  refresh a stored summary.

- **Gate primitives, task outputs and subroutine bodies drive and read
  (#239).** A gate or switch primitive (`and u(x, a, b);`, `not`/`buf`,
  tri-state, MOS and pass switches; inside a generate loop or not) is now a
  combinational process of its own, `<type>@<line>`, driving its output
  terminals (every terminal but the last for `not`/`buf`) and reading the
  rest, with the assignment facts of the equivalent `assign` so #224's
  refinement keeps its crossings. A call to a task or function the module
  declares drives its `output`/`inout` actuals and reads its `input` ones,
  and what the callee's body reads or writes of the module's own signals is
  read or written by the calling process. Before, `x` driven by
  `and u(x, a, m);` or by `tk(a, x);` had no driver, and `x = f();` with
  `f` returning `a ^ 8'h5a` did not read `a`, so a crossing through them
  was not reported and `find-signal-drivers` / `--readers` returned
  nothing. The CDC and RDC views and the reset tree see the new edges (a
  reset through a `buf` primitive is one reset group). On the validation
  SoC (no gate primitives; one testbench memory model's functions read
  five more signals) every `clock_domains` count is unchanged. No schema
  or IR-codec bump: rebuild to pick the new edges up everywhere.

- **A handshake names its request's synchronizer, and a registered edge
  detect qualifies (#235).** A `handshake` verdict's `synchronizer` gains
  `via`, appended last and present only on that kind: the first-stage
  process of the synchronizer of the request that qualifies the capture,
  by declaration (`cdc_sync.always@114`); `query cdc` prints it as
  `sync=handshake@0.8 (via cdc_sync.always@114)`. The capture enable may
  now also be a register of the capture domain loaded straight from a
  single-bit synchronized request (`start_q <= req_m & ~req_d`, or a
  register loading constants under it), with one combinational net after
  it; a register loaded from logic of the request (a decode) or from a gray
  pointer (a registered FIFO `empty`) does not count. On the
  validation SoC nothing changes reason: the `apb_cdc_bridge` command and
  response were `handshake` already (#190), and the harness's APB inputs
  into the bridge's source face are captured under the raw, unsynchronized
  select, so they stay `no_synchronizer`. See `docs/scale/benchmarks.md`.
  No schema bump.

- **Bit-select port actuals reach their net (#224).** A port bound to one
  identifier with only constant or genvar selects (`.q_o(x[s])` in a generate
  loop, `x[3]`, `x[3:0]`, `x[i*W +: W]`) is now a directed link in the CDC
  analysis: data flows from the formal into `x` (or back, for an input), as
  through a plain assign. A generate loop of synchronizers writing `x[s]`
  drives `x`, which is then in the destination domain; a bus is
  synchronized only if all its bits' drivers are. A link is not an alias, so
  two ports bound to bits of one bus are not merged. Dynamic selects
  (`x[sel_q]`), VHDL `x(i)` and links onto clock or reset nets are not
  followed; the reset tree and `subsystems` are unchanged. Through a link a
  synchronizer's width is judged on the net it reads. Logic combining the
  read data of several recognized async FIFOs is now `async_fifo` too. A
  crossing is checked against the assignment facts before it is classified:
  one whose net no assignment chain links to a register of its launch domain
  (a net a combinational process assigns from other inputs than the ones
  carrying that domain) is dropped, and the launcher is the nearest register
  on such a chain. On `claude_verilog_test`,
  `interrupt_controller.irq_src_sync_q` is driven and in `core_clk`;
  `cdc_suspect_count` / `unsynchronized_count` go 799 / 233 → 1 191 / 312 (no
  defines) and 449 / 167 → 771 / 212 (`-D SYNTHESIS`), mostly the CPU AXI
  bridge's FIFO data now reaching the crossbar (`async_fifo`); the new
  unsynchronized ones are the ECP5 timing harness's input shift register
  reaching the SoC and the MBIST status bits decoded before their
  synchronizers; see `docs/scale/benchmarks.md`. The parser records
  `genvars` on CONNECTS refs; no schema change: rebuild once.

- **A clock gated from one source clock shares that source's domain
  (#216).** An ICG output (the module's `assign gclk = clk & en_latch;`,
  through its ports, per instance), `assign gclk = clk & en;`, `clk | ~en`,
  `~(~clk | en)` or `~clk`, transitively, is no longer a domain of its own:
  its processes join the source's domain and the entry's new `gated` list
  names it as `{clock, from, via}` (absent when empty). Structure only: every
  gate driving the net has exactly one clock term, all name the same source,
  the other terms are driven, and the net clocks something; a mux of two
  clocks, a divider, a PLL output, a body-less ICG cell and disagreeing
  generate arms stay separate. Crossings between a gated clock and its source
  are not reported or counted. On the validation SoC with no defines,
  `cdc_suspect_count` / `unsynchronized_count` go from 585 / 149 to 489 / 53
  and `domains` from 73 to 65 entries (the clock-domains bench row from 19 282
  to 17 293 tokens); with `-D SYNTHESIS` the counts are unchanged (245 / 41:
  no gated pair crossed there) and `domains` go from 70 to 67 (13 584 → 13 352
  tokens). Pass 1 records `gate_terms` on SV continuous assigns; no schema
  change: rebuild once for the facts. `query clock-domains` prints a `gated:`
  line per member.

- **Per-top copies of one clock are one `clock_domains` entry (#210).** A
  clock declared once per top (each testbench's own `tck_i` driving the SoC's
  `tck_i`) is now one `domains` entry whose `declarations` list keeps every
  copy's `qualified_name` / `file` / `line` (and a per-instance copy's
  `instance_count` / `instances`). Copies fold only on structural evidence:
  they clock exactly the same processes, reach exactly the same ports and
  nets of the expanded design through alias tracing, never coexist in one
  elaboration, and report the same name, aliases and counts. Same-named nets
  of unrelated testbenches, two coexisting gated clocks on one shared SRAM
  model, and a testbench wired to the SoC's other port stay separate. Every
  count is unchanged (`domain_instance_count` sums the declarations). On the
  validation SoC 21 entries fold into 7 in both modes (94 → 80 entries
  with no defines, 91 → 77 with `-D SYNTHESIS`); the clock-domains bench row goes from 20 779 to 20 328
  tokens with no defines (+6.2% → +8.3% vs grep) and from 13 995 to 13 545
  with `-D SYNTHESIS` (+36.8% → +38.9%), less than the ~1 160 / 1 230 a
  name-based fold was estimated to save, because most of that came from
  merging copies that are not the same clock. `query clock-domains` lists a
  folded entry's declarations; `review` and `mental_model` read it unfolded,
  so their output is unchanged. No schema change: readers accept both
  shapes; rebuild once for the folded payload.

- **Smaller `clock_domains` payload; the cap cuts the least useful entries
  first (#207).** Entries no longer spell out keys that hold their default:
  in `cdc_suspects` / `cdc_suppressed`, absent `scope` and `conditional`
  mean `null` and absent `declared_safe` means `false`; in `domains`, absent
  `collapsed` means `false`, absent `instance_count` / `instances` mean `0`
  / `[]`, and absent `aliases` means `[clock]`. The capped CDC list now
  orders the entries that count as unsynchronized first, then synchronized
  ones, then the `` `ifdef `` alternatives not counted because the selected
  branch synchronizes them, so the cap cuts those first; a cut list adds
  `cdc_suspects_truncated: true` (`cdc_suppressed_truncated` for the
  suppressed list), and `query cdc` says how many it lists. Every count is
  unchanged. On the validation SoC the clock-domains bench row goes from
  23 337 to 20 779 tokens with no defines (−5.3% → +6.2% vs grep) and from
  16 312 to 13 995 with `-D SYNTHESIS` (+26.4% → +36.8%). No schema change:
  readers accept both shapes; rebuild once for the smaller payload.

- **`clock_pairs` lists the configured design's pairs first (#204).** Pairs
  that occur under a configured `[build].top` now rank ahead of the rest, as
  `instances` already does, then by count. A testbench-only pair can no
  longer push a pair of the configured design out of the capped list (on the
  validation SoC, `soc_top.tck_i -> soc_top.cpu_core_clk` was dropped from
  `cdc_gray_fifo`'s `wr_gray_q` in favour of a `soc_mbist` testbench pair).
  With no configured top the order is unchanged.

- **Listed CDC instance paths cover distinct uses (#197).** `instances` used
  to be the first 4 paths alphabetically, which on a widely reused module
  could all sit under one parent of one top. Paths that differ only by the
  top above them are now one use, listed relative to the design
  (`soc_top.u_cpu_axi_cdc.u_w_fifo.u_wr_ptr_to_rd`, the instance's qualified
  name); the configured `[build].top` is preferred, then uses shared by
  several tops, then testbenches and harnesses; and the picks spread across
  distinct parents before listing siblings. A cut list is marked
  `instances_truncated: true`. `domains` and `instance_contexts` pick their
  paths the same way (their `instance_count` already says when the list is
  cut). The configured tops are recorded in the database's `top` meta key so
  a summary recomputed from the database matches the build's. The optional
  keys are present only when they say something, to keep the payload small.
- **Compact `clock_domains` output (#193).** A module analysed per instance
  path (#180) listed every crossing and every internal clock once per path,
  so one SoC under four tops was reported four times and the first 50 suspects
  covered 13 signals. The report is now grouped by site: each `cdc_suspects`
  entry is one distinct crossing with `occurrence_count` and the first few
  `instances` it occurs at, its domains named by its `scope` module's own
  clock nets (`cdc_gray_fifo` `wr_clk_i -> rd_clk_i`, whatever top-level clocks
  drive them; absolute names and `scope: null` outside per-instance modules);
  each `domains` entry is one clock-net declaration (`qualified_name`
  `soc_top.core_clk`) with its copies in `instance_count` / `instances`.
  Adding a top that instantiates the same design adds occurrences, not
  entries. Counts stay per occurrence (`cdc_suspect_count`,
  `unsynchronized_count`); `cdc_group_count`, `unsynchronized_group_count`
  and `domain_instance_count` are new, `cdc_site_count` is unchanged.
  `instance_contexts` now lists 4 paths per module (was 8; the count is
  exact). The per-entry `driver_instance` / `reader_instance` fields are
  replaced by `instances`.
- **`` `ifdef `` alternatives of a synchronized crossing are not counted as
  unsynchronized (#193).** With no defines both branches are kept; a crossing
  whose signal, driver or reader comes from the non-selected branch now carries
  `conditional: {"alternative": kind | null}`. When the selected branch
  synchronizes the same crossing (same driver and domains, and the same signal
  or the same reader), `alternative` names that synchronizer and the crossing
  is left out of `unsynchronized_count` (`conditional_excluded_count`). The
  evidence is the preprocessor's branch stamp, not a macro name; with explicit
  defines nothing changes. `query cdc`, `mental_model`, `analyze` and the
  `review` digest report the new counts.
- On the validation SoC (`claude_verilog_test@4f243795`, regime A, no
  defines): 182 → 88 domain entries, 610 suspects at 57 sites listed as 58
  entries (was 610), `unsynchronized_count` 407 → 175 (232 `` `ifdef ``
  alternatives left out), and the `bench context` clock-domains row
  25 987 → **21 123** graph tokens against a 22 160-token grep baseline
  (−17.3% → **+4.7%**). See `docs/scale/benchmarks.md`. No schema bump: the
  summary is recomputed by `build`, and a summary from an older build is read
  as before (see `docs/internals/schema-migrations.md`).

- **Bus-protocol resets are recognised by name (#226).** The reset name rule
  now allows the bus's letter in front of the token: `presetn`, `preset_n`,
  `prst_n` (APB), `hresetn`, `hrst_n` (AHB), next to the AXI `aresetn` /
  `s_axi_aresetn` it already matched. `p` and `h` need a polarity suffix, so
  `preset`, `preset_val` and `hreset` stay data, as do `rst_count`,
  `reset_value` and `rst_tck`. Names are the only evidence for a synchronous
  reset (`if (!presetn)` in `always_ff @(posedge pclk)`): such a process now
  gets its `RESETS` edge (0.4, `evidence: "name"`), `presetn` is no longer
  recorded as a data condition, and as a reset net it takes a clock domain
  through one combinational process at most (#213). VHDL shares the rule
  (name-evidence `RESETS` only). On `claude_verilog_test` only `presetn`
  newly matches (`apb4_register_bank`, reached from `pll_subsystem`'s scan
  reset mux `rst_n_regs`): 9 `rst_n_regs` `logic_in_chain` crossings go,
  `cdc_suspect_count` 720 → 711 and `unsynchronized_count` 154 → 145 with no
  defines, 378 → 369 and 96 → 87 with `-D SYNTHESIS`. No schema bump:
  rebuild to reclassify.

### Fixed

- **Nested `if`/`case`-generate blocks inside `for`-generate loops no longer
  create phantom element copies for absent iterations (#371).** Pass 1 records
  optional `loop_vars` and `loop_conds` attrs on SV and VHDL `INSTANCE` nodes
  inside a conditional generate inside a `for`-generate (no schema or IR codec
  bump). Pass 2 evaluates each enclosing `if` / `elsif` / `else` and `case`
  (`default` / `when others` / ranges) condition per loop iteration so
  per-element expansion emits copies only where every condition holds: naming
  the active iteration (`outer[0]/inner/u_sn`) waives it without leaving a
  phantom copy listed, naming an absent iteration (`outer[1]/inner/u_sn`)
  matches no net with a warning, and an unevaluable condition stays undecided.
  NetworkX and SQL, `update` equals `build`.

- **SDC register, pin and net paths into a module already expanded by #180
  from another parent now expand along their own parent (#367).**
  `sdc_expansion_roots` previously skipped every target net already owned by
  #180's `InstanceContexts`, so when a shared leaf (such as `sync`) was
  expanded under one parent (`other`) on two clocks while also instantiated
  under another parent (`mid`) on one clock, paths like
  `get_cells u_top/u_sync/q_reg`, `get_pins u_top/u_sync/q_reg/D`, and
  `get_pins u_top/u_sync/d` matched no net. `sdc_expansion_roots` now checks
  whether any root needed by the path is not yet fully expanded in `ctx` and
  merges those roots into the expansion. NetworkX and SQL, `update` equals
  `build`.

- **`get_cells {u_arr[*]}` and `{gen_blk[*].u_sync}` now expand shared
  modules per instance path (#366).** `cell_object_path` returned the raw
  pattern for an instance object with no `via` and no `part`, so a select
  naming every element (`{u_arr[*]}`) or a generate-scoped name
  (`{gen_blk[*].u_sync}`) never matched the instance name during #279
  expansion and stayed `sdc_undecided_false_path` when the module was also
  instantiated elsewhere. `cell_object_path` now returns the instance name
  path whenever the pattern is not a plain leaf name or leaf glob matching
  the target instance. NetworkX and SQL, `update` equals `build`.

- **A lone `set_false_path -to [get_ports <input>]` on a configured top that
  is also a sub-module now warns instead of waiving silently (#365).** When
  a configured `[build] top` is also instantiated by another unit (so its
  input port carries a crossing), a lone `-to [get_ports d]` keeps the
  #271 / #294 net reading and still waives the crossings on `d`'s net, but
  is no longer silent: the build emits a warning (`matches an input port of
  configured top <name>, which is also a sub-module; it is read as its net,
  waiving crossings on it`), records a `sdc_port_direction` entry in
  `unmatched_names` with `role: "to"`, `applied: true` and `declared_in`,
  and prints a dedicated note in `query cdc` / `query rdc`. Joint forms
  keep the #342 drop; configured tops that nothing instantiates are
  unaffected. CDC and RDC, NetworkX and SQL, `update` equals `build`.

- **A lone dropped `get_ports` match no longer drops a same-name `get_nets`
  object in the same `[list ...]` (#368).** When a single-option
  `set_false_path -from` or `-through` dropped a top-level output port
  (#347, #348), `drop_port_nets` subtracted that port's net from every
  match with the same `(role, pattern)`, including a `get_nets` object of
  the same name in `[list [get_ports qb] [get_nets qb]]`. The subtraction
  now applies only to `get_ports` matches, so non-port objects
  (`get_nets`, `get_pins`, registers) keep their own nets while the
  misdirected port match is still noted, matching the joint form (#348).
  CDC and RDC, NetworkX and SQL, `update` equals `build`.

- **A `set_false_path` object naming one element of an instance array or
  generate loop waives that element (#349).** Since #343 a `get_cells`
  path naming one element (`{u_arr[1]}`, `gen_blk[0].u_sync`, its VHDL
  form `gen_blk(0)` and flattened form `gen_blk_0__u_sync`, #351 / #352)
  resolved to the instance with `element: true`, but the analysis ran the
  instantiated module once for every element, so the command was
  `sdc_undecided_false_path` and waived nothing. Now pass 2 records the
  element each path names on the edge (`selects`: key, label and index
  ranges, one per instance of the chain), pass 1 records each generate
  loop's literal index range on the instances inside it (`loop_ranges`,
  SV and VHDL), and the analysis expands the array or loop per element,
  as #279 expands a module per instance path. An array of constant size
  or a loop with literal bounds gets one copy per element
  (`top.u_arr[0]`, `top.u_arr[1]`), so `-to [get_cells {u_arr[1]}]`
  waives element 1's crossing and leaves element 0's listed; a loop
  bounded by a parameter gets one copy per iteration named plus one for
  the others (`top.gen_p[others].u_sync`). `-through` an element, and a
  register name under one (`{gen_blk[0].u_sync/q_reg}`, #350) whose net
  is the element's own, are matched the same way. It stays undecided
  past 64 elements, when two indexes may name one element (loops of
  unknown bounds), past the per-instance expansion budget, and for a
  register name whose net the elements share (`.q(qa)` on an array).
  Changed rows: one element or iteration was undecided and is now
  waived alone (`tests/test_sdc_cell_paths.py`,
  `test_sdc_register_paths.py`, `test_vhdl_generate_cells.py`,
  `test_sdc_flattened_names.py`, and their update == build cases); an
  index past a loop's literal bounds (`gen_blk[2].u_sync` on two
  iterations) now matches no net, as one past an array does (it was
  undecided). `[*]` and leaf names are unchanged. NetworkX, stored and
  SQL alike; no schema bump (one optional instance attr, one optional
  edge attr).

- **A `set_false_path` `get_cells` name flattened by synthesis names its
  instance (#351).** Design Compiler and other flows that flatten the
  hierarchy fold an instance path into one name: `gen_blk[0].u_sync` is
  written `gen_blk_0__u_sync`, `u_top/u_sync` `u_top_u_sync` and
  `u_arr[1]` `u_arr_1_`. An SDC written against the netlist uses those
  names, alone or as the instance part of a register name
  (`gen_blk_0__u_sync/q_reg`), and they matched no net and waived nothing.
  Now, when no instance has the name and the #343 / #350 path reading
  finds nothing, pass 2 splits each plain step of the name into the
  instance names and generate labels of the design, joined by `_`, with
  `_<n>_` read as a loop or array index, and resolves the path those
  steps spell when exactly one such reading names an instance. The edge
  is the one the path form gets (`via`, `element`), so the verdicts
  match: `u_top_u_sync` and `gen_if_u_gi` waive their crossings,
  `gen_blk_0__u_sync` and `gen_blk_0__u_sync/q_reg` are undecided as
  `{gen_blk[0].u_sync}` is. A real instance of that name wins over the
  flattened reading. A name two readings match (`u_x_y_z` with both
  `u_x/y_z` and `u_x_y/z`) names neither: it still matches no net, and
  pass 2 warns `SDC get_cells name 'u_x_y_z' (c.sdc:3) reads as 2
  flattened instance paths (u_x/y_z, u_x_y/z); it names none of them, so
  name one by its path`. At most 256 readings are tried per name. Not
  read: globs inside a flattened step (`gen_blk_*__u_sync`) and a
  register folded into its instance's name (`u_sync_q_reg`). NetworkX,
  stored and SQL alike; no schema bump; no SoC payload changes.

- **A `set_false_path -through [get_ports X]` on an output port no longer
  waives the crossing launched by the flop behind `X` (#348).** A path
  through an output port ends there: no path between two flops passes
  through it (a timing tool times `qb_reg/Q -> y_reg/D` through the net,
  not the port object). #314's joint matcher read the port as its net, so
  `-through [get_ports qb] -to [get_pins y_reg/D]`, `-from [get_clocks b]
  -through [get_ports qb] -to [get_clocks a]` or a lone `-through
  [get_ports qb]` silently waived `qb -> y` in the CDC report (and
  `-through [get_ports r]` the reset crossing out of `r_reg` in the RDC
  view). Such a match now waives nothing and is said like #342's: a build
  warning (`SDC set_false_path -through object 'qb' (c.sdc:3) matches an
  output port, through which no path between two flops passes; as in a
  timing tool, that match waives nothing`), the `query cdc` / `query rdc`
  note line (now `a -from or -through output port or a -to input port`)
  and a `sdc_port_direction` entry with `role: "through"`. With other
  options any output port match is left out (as a joint `-from`, #342);
  alone, a top-level one and a sub-module port bound to it (as a lone
  `-from`, #347). Only the port match is left out now: a `get_nets` object
  of the same name in the option still waives, for `-from` too, where
  #342 dropped the whole pattern (`-from [list [get_ports qb] [get_nets
  qb]] -to [get_clocks a]` waives `qb -> y` again). Unchanged: `-through`
  nets and pins (`-through [get_nets qb]`, `-through [get_pins
  qb_reg/Q]`), and `-through` input and inout ports, read as their nets.
  Two rows of `tests/test_sdc_port_direction.py` that pinned the old
  reading (`through-port`, now `through-output-to-clock`, and
  `misdirected_port("through", "output")`) and the note text of
  `test_query_note` now expect the new one. No schema or IR codec change;
  no SoC payload changes (its SDC has no `-through` port).

- **`merge` re-targets cocotb testbenches to the merged tops (#341).** A
  cocotb test's DUT is fixed at parse time by the tops its source was built
  with (or by the filename when there were none), and `merge` reused that
  IR. So when the merged tops differed from a source's tops (blocks built
  with different tops, or `merge --config` tops), the test's
  `TEST_COVERS`, `READS` and `DRIVES` edges followed the source's tops, and
  the merged DB had fewer edges than a build with the merged tops. When
  the merged tops are not empty, `merge` now collapses the per-DUT copies
  of each cocotb ref and expands them over the merged tops
  (`parser/python.py` `retarget_duts`). The linked refs and the stored
  `file_irs` row then equal the build's. A merge with no tops was
  unchanged here (see #353 under Changed). No schema or IR codec change. The caveat is removed from
  `docs/usage/merge-design.md`.

- **A lone `set_false_path -from [get_ports X]` on a top-level output port
  no longer waives the crossings launched by the flop that drives `X`
  (#347).** #342 fixed this for false paths with several options; a
  single-option one still read the port as its net, so `-from [get_ports
  qb]` (or `-from qb`, `-fall_from [get_ports qb]`) silently waived
  `qb -> y` in the CDC report, and `-from [get_ports r]` the reset crossing
  out of `r_reg` in the RDC view. Now a `-from` match that is a top-level
  output port (of a configured `[build].top` or a unit nothing
  instantiates) names no net, nor does a sub-module port that carries it
  (bound to it by name, `sub u_b(.qb(qb))`, as #294 counts it), in any
  instance; no other match of the object names the net it shares with that
  port either. It is said like #342's: a build warning, a `query cdc` /
  `query rdc` note line and a `sdc_port_direction` entry (`role: "from"`);
  a half (`-setup -from [get_ports qb]`) is said once, by that entry.
  Unchanged: other sub-module matches keep the block-level net reading of
  #271 / #294 (with `side u_s(.qb(s))`, the crossings on `s` are still
  waived, and `sdc_port_waiver` says so), and a lone `-to [get_ports d]`
  on an input port is still read as its net and not said. Two rows of
  `tests/test_sdc_port_direction.py` that pinned the old single-option
  reading (`lone-from-output`, CDC and RDC) now expect the new one. No
  schema bump; no SoC payload changes.

- **A joint `set_false_path -from [get_ports X]` on an output port no longer
  waives the crossings launched by the flop that drives `X` (#342).** A
  `-from` output port is no path startpoint (and a `-to` input port no path
  endpoint): a timing tool warns and ignores it. Since #314, a false path
  with several options read a `-from` port's net as "the net the launching
  register drives", so `-from [get_ports qb] -to [get_clocks a]`, `-from qb
  -to [get_pins y_reg/D]` or `-from [get_ports r] -to [get_cells qb_reg]`
  suppressed the crossings out of `qb_reg` (or the reset crossing out of
  `r_reg`), with no warning, in the CDC report and the RDC view. Such a match
  is now left out of its option, like a `-to` port (#324); the other objects
  of the option still match. Each `-from` output port and `-to` input port
  of a joint false path is said: a build warning (`SDC set_false_path -from
  object 'qb' (c.sdc:3) matches an output port, which is no path
  startpoint; as in a timing tool, that match waives nothing`), a
  `query cdc` / `query rdc` note line, and a `sdc_port_direction` entry of
  `unmatched_names` (`file`, `line`, `role`), last in the source order.
  Unchanged: single-option false paths (the crossings on the port's net),
  inout ports, `-through` ports, `-from` input ports, `-to` output ports
  and `-from [get_pins qb_reg/Q]` / `get_cells qb_reg`. No schema bump;
  no SoC payload changes.

- **A `set_false_path` register name under an indexed or generate-scoped
  path names its flop (#350).** Register names (#316, #328) matched their
  instance path by instance names only, so `get_cells {u_arr[1]/q_reg}`,
  `{u_arr[*]/q_reg}`, `{gen_blk[0].u_sync/q_reg}`, `gen_if/u_gi/q_reg` and
  the pins (`{u_arr[*]/q_reg/D}`) matched no net and waived nothing. Now
  pass 2 resolves the instance part through the #343 path reading, binds
  the register's net in the module that instance instantiates, and
  records the instance chain (`via`, down to that instance) and a partial
  index (`element`) on the register edge. The analysis keeps the copy of
  the net the chain reaches (`SdcObjects.roots(..., via)`, and the #279
  expansion reads the chain's names). `[*]`, no index, or an if-generate
  block waives every element's flop. One index is undecided
  (`sdc_undecided_false_path`), as `{u_arr[1]}` is (#349 will tell the
  elements apart). Unchanged: plain paths (`u_top/u_sync/q_reg`), instance
  objects, and names that match nothing. NetworkX, stored and SQL alike;
  no schema bump (two optional edge attrs).

- **A `set_false_path` `get_cells` path or element names its instance
  (#343).** Since #329 an instance object stands for the flops under it,
  but pass 2 bound `get_cells` to an instance by its leaf name only.
  `get_cells u_top/u_sync`, `-hierarchical u_a/u_b/u_sync`, `{u_arr[0]}`,
  `{u_arr[*]}`, `u_arr[1]/u_sync` and generate-loop cells
  (`gen_blk[0].u_sync`, `gen_blk[0]/u_sync`) were said to match no net,
  and waived nothing. Now pass 2 reads the path. Each step is checked:
  the parent instances by the module they instantiate, the generate
  blocks from a new SV `INSTANCE` attr `generate`, and array and loop
  indexes. The edge records the parent instances (`via`) and whether an
  index names only some elements (`element`). The path names only the
  copy it reaches, so with `mid` instantiated as `u_top` and `u_a/u_b`,
  `-to [get_cells u_top/u_sync]` waives only `u_top`'s crossing
  (expanded per instance, #279). `[*]` or no index names every element
  or iteration. One index (`u_arr[0]`, `gen_blk[1].u_sync`) is
  undecided (`sdc_undecided_false_path`), because the analysis does not
  tell the elements apart. A path to an instance with no flop is said as
  in #329, and one that matches nothing still matches no net. An
  element of a combinational instance array beside a register name
  (`v_reg[1]`, #328) is now said as an instance with no flop. NetworkX,
  stored and SQL alike; no schema bump.

- **A `get_cells` path through a VHDL generate statement names its
  instance (#352).** #343 read SV generate blocks into a `get_cells`
  path, but VHDL instances recorded none, so `{gen_blk[*]/u_sync}` on a
  VHDL design was said to match no net and waived nothing. The VHDL
  parser now records the `INSTANCE` attr `generate` in the SV shape: the
  labels of the enclosing `for` / `if` / `case ... generate` and `block`
  statements, outermost first, `[]` on a `for ... generate`. Pass 2
  matches VHDL labels in any case and also reads a VHDL loop index
  written as `gen_blk(0)` / `gen_blk(*)`. `{gen_blk[*]/u_sync}`,
  `g_if/u_si` and `{outer[*]/inner/u_sn}` now waive their crossings;
  `{gen_blk[0]/u_sync}` is undecided, as in SV. A VHDL path that skips a
  generate label (`u_mid/u_sync`) now matches no net, as in SV. NetworkX,
  stored and SQL alike; no schema bump.

- **`set_false_path -through [get_cells U]` covers the paths through the
  instance's pins (#340).** Since #329 a `-through` instance object was
  always a `sdc_undecided_false_path` entry and waived nothing, even on a
  crossing whose only path runs through the instance. It is now read as
  timing tools read a hierarchical cell given to `-through`. A crossing
  passes through it when one end is under the instance and the other is
  not (launched by a flop under it, or captured, data or reset, by one),
  or, between two flops outside it, when every combinational path from
  the launching register to the crossing net (the #327 walk) takes a step
  of a process under it: `-through [get_cells u_buf]` now waives what
  `-through [get_pins u_buf/po]` and `-through [get_nets x]` waive. Only
  some paths, or paths that cannot be followed, stay undecided; a
  crossing between two flops under the instance, or on a net that only
  feeds it, is not matched. With other options it is one option of the
  joint match. An instance no crossing (CDC or RDC) passes through is a
  `set_false_path` entry with `query: "cells"` and a new `role:
  "through"` (warning `... names an instance no crossing passes through;
  it waives nothing`, `query cdc` note `an instance no crossing passes
  through`). A `-setup` / `-hold` half of a `-through` instance is now
  said as a half false path (it was silent). The undecided warning reads
  "a -through net or instance is on only some of the combinational paths
  ..., or an instance object stands for flops it cannot tell from those
  of other instances". Element objects (`{u_arr[0]}`) stay undecided.
  NetworkX, stored and SQL alike; no schema bump; no SoC payload changes.

- **`query cdc` / `query rdc` notes for SDC guards and generated clocks
  (#330).** An `sdc_guard` or `sdc_generated_clock` entry of
  `unmatched_names` was printed on the generic `note: matches no net, so
  it ties or merges nothing:` line, which is true of neither. A guard
  object that does not exist now has its own line (`note: SDC guard object
  does not exist, so the commands under it are not read: nope (get_ports,
  c.sdc:5).`), as does one an absence test needs absent that exists, and
  a generated clock whose master is not known says why, with the build
  warning's reason (`note: generated clock's master is not known, so
  -include_generated_clocks does not add it: cdiv (c.sdc:3; its -source
  objects carry no clock).`). `docs/usage/analyses.md` no longer calls the
  `sdc_half_false_path`, `sdc_undecided_false_path`, `sdc_clock`,
  `sdc_port_waiver` and `set_false_path` entries "last in the source
  order" (only `sdc_generated_clock` is): they point to the source table,
  and a docs test keeps the phrase on the last source. CLI text only: the
  payload, NetworkX/SQL parity and `update` are unchanged.

- **A `set_false_path` `get_cells` object naming a hierarchical instance
  stands for the flops under it (#329).** Pass 2 bound `get_cells u_sync`
  to the instance, but the analysis matched only nets and clocks, so
  `set_false_path -to [get_cells u_sync]` (and `-from [get_clocks a] -to
  [get_cells u_sync]`) waived nothing and said nothing. Now `-to` an
  instance waives the crossings whose capturing flop is under it (its
  data or its reset, so RDC too), `-from` those whose launching flop is,
  and with other options it is one option of the joint match (#314). A
  module analysed once for an instance named and one not is expanded per
  instance (#279), so only the named one's crossings go. `-through` an
  instance is a `sdc_undecided_false_path` entry. An instance with no flop
  under it is a `set_false_path` entry with `query: "cells"` and the
  warning `SDC set_false_path object 'u_comb' (c.sdc:3) names an instance
  with no flop; it waives nothing`. The undecided-false-path warning and
  `query cdc` note name instance objects among their reasons. `get_cells
  u_nope`, a glob matching nothing and register names (`u_sync/q_reg`,
  #316) are unchanged. NetworkX, stored and SQL alike; no schema bump.

- **A `set_false_path -through` net between the launching flop and the
  crossing net matches the crossing (#327).** Since #314, a `-through`
  net was matched only against the crossing net and the net the launching
  register drives, so with `assign m1 = ~a_q; assign m2 = m1 ^ d;` and
  `m2` captured on another clock, `-from [get_clocks a] -through
  [get_nets m1] -to [get_clocks b]` and a lone `-through [get_nets m1]`
  waived nothing and said nothing: the crossing stayed listed as if the
  constraint had not been written. The crossing's combinational paths
  (the nets continuous assigns and combinational `always` blocks read into
  what they drive, from the launching register's nets to the crossing
  net) are now followed: a `-through` option matches when every path
  passes through its nets, and when only some do (a reconvergent path),
  or the walk stops at its bound (4 096 read edges per crossing, taken
  only when some false path names a `-through` net), the crossing stays
  listed and the command is a `sdc_undecided_false_path` entry, with the
  warning. A lone `-through` on the launching register's net now covers
  the crossings past it too. A net that feeds the logic from outside, or
  is on no path, still matches nothing; `-through` on the crossing net is
  unchanged. CDC and RDC (a reset tree), NetworkX, stored and SQL alike.
  The undecided warning and `query cdc` note now read "set_false_path
  command(s) the graph cannot match to a crossing", with the `-through`
  reason added, since a lone `-through` can be undecided too. No schema
  bump; no SoC payload changes.

- **A joint `set_false_path -to [get_ports X]` no longer waives the
  crossing into the flop that drives `X` (#324).** Since #314, a false path
  with several options read a `-to` port's net as "a net the capturing
  register drives", so `-from [get_clocks a] -to [get_ports qb]` (a common
  output I/O exception), `-from [get_cells a_q_reg] -to [get_ports qb]`
  and `-through [get_nets a_q] -to [get_ports qb]` suppressed the
  unsynchronized crossing into `qb_reg`, with no warning, in the CDC report
  and the RDC view. A port is a path endpoint of its own: in a joint false
  path a `-to` `get_ports` object (or bare name) now matches no crossing.
  Unchanged: a single-option `-to [get_ports x]` (every crossing on `x`'s
  net), `-to [get_pins qb_reg/D]` / `-to [get_cells qb_reg]` (#316), `-to
  [get_nets qb]` (#314's reading), `-from` input ports and `-from [get_pins
  qb_reg/Q]`. NetworkX, stored and SQL alike; no SoC payload changes.

- **A `-include_generated_clocks` object in a clock group a failed guard
  turns off no longer counts (#325).** `set_clock_groups -group [get_clocks
  -include_generated_clocks ca]` whose group is under a guard that does not
  hold (#283) is not read, but the flag still counted as present: the
  generated-clock chains were resolved and an unknown one gave an
  `SDC generated clock` warning and an `sdc_generated_clock` entry of
  `unmatched_names` about a flag nothing read. The flag now counts only on
  the objects that are read: the active groups of an active
  `set_clock_groups`, or an active command (`clocks.includes_generated`,
  shared by both builders), in the CDC report and the RDC view, NetworkX,
  stored and SQL alike. A flagged group whose guard holds, or that is read
  beside one turned off, behaves as before. An HDL edit that flips the
  guard is re-evaluated by `update`.

- **An abbreviated query option no longer drops the SDC command (#326).**
  Vivado, DC/PrimeTime and OpenSTA take any unique prefix of an option,
  but since #309 a `get_*` flag not spelled out in full made the query
  unknown: `set_clock_groups -asynchronous -group [get_clocks -include
  ca] -group [get_clocks cb]` was dropped whole ("object query option not
  modelled (-include ...)"), and its crossings lost `declared_async`. A
  flag that is a unique prefix of one of the query's options now reads as
  that option (`-include`, `-include_gen` → `-include_generated_clocks`,
  `-q` → `-quiet`, `-hi` → `-hierarchical`), in object lists and in
  existence guards alike. Prefixes are judged against every option the
  tools document for that query, so an ambiguous one (`get_nets -h`:
  `-hierarchical` or `-hsc`), one naming an option not modelled (`-reg`)
  or one of no option still drops the command with the same warning,
  naming the flag as written. Pass 1 only: no schema bump; rebuild (or
  touch the SDC) to re-read it. NetworkX and SQL, `update` equals
  `build`. No change on the validation SoC, whose constraint files spell
  every query option out.

- **`merge` links with the configured tops (#331).** `merge` linked the
  combined IRs without the `[build] top` modules (from the sources or
  `merge --config`), which it worked out only afterwards for the
  summaries. A `create_clock` under an SDC guard that holds only for a
  configured top (`if {[llength [get_ports -quiet tck]] > 0}`, #283 /
  #295) was then not read at link time: its CLOCKED_BY edges stayed at
  the 0.4 heuristic instead of `sdc_create_clock` / 1.0, and the stored
  `clock_domains` payload (`min_confidence`, `query clock-domains`'s
  `[~0.4]`) differed from a `build` with the same tops. `merge` now
  combines the settings first and passes their tops to the link, so the
  merged database equals the build again; its warnings keep their order.
  A merge with no tops is unchanged. `docs/usage/merge-design.md` says
  so, and that a cocotb testbench's DUT still follows its source's tops.

- **`unmatched_names` keeps its source order with undecided false paths
  (#322).** The `sdc_undecided_false_path` entries (#314), found while the
  crossings are matched, were appended after every other entry, so a
  build with both an undecided joint false path and an untraceable
  generated clock (#311) listed `sdc_generated_clock` first. They now take
  their place in the source order, after `sdc_half_false_path` and before
  `sdc_generated_clock`, in the CDC report and the RDC view, NetworkX,
  stored and SQL alike; the order within each source is unchanged.
  `docs/usage/mcp.md` and `docs/usage/analyses.md` no longer describe the
  old order.

- **A clock `set_false_path` with only `-from` or only `-to` clocks is
  read (#315).** `set_false_path -from [get_clocks a]` (every path `a`
  launches) and `set_false_path -to [get_clocks b]` (every path `b`
  captures) paired no clocks and were silently ignored: their crossings
  stayed listed with no `declared_async` and no warning. They are now
  clock-level declarations like `-from [get_clocks a] -to [get_clocks *]`
  (#276), in their direction only: the missing side is every active SDC
  clock, a synchronized crossing they cover is suppressed and an
  unsynchronized one stays listed with `declared_async: true`, in the CDC
  and RDC lists alike. A clock beside a port in the one option (`-from
  [list [get_clocks a] [get_ports p]]`) is no longer dropped either. The
  setup/hold, rise/fall and one-edge rules (#280, #297, #305) and the
  #307 half warning apply as to the two-sided form, so `-from
  [get_clocks a] -setup` alone is now said (`sdc_half_false_path`). A
  command that names the other side with anything else (a `-through`, a
  `-to` cell) is not one-sided and reads as before. NetworkX and SQL,
  `update` equals `build`; no schema or payload change. No change on the
  validation SoC, whose SDC has no one-sided clock false path.
- **A `set_false_path` with several endpoint options waives only what
  matches them all (#314).** `-from A -through N -to B` was read as "any
  object matches": a net named in any option was waived for every
  crossing on it, whatever the other options said, hiding real crossings
  with no warning. Now a crossing is waived when its launch (clock, or
  the net its launching register drives) matches `-from`, its net every
  `-through` option (objects of one option are alternatives; repeated
  `-through` options must all match, kept apart by pass 1 in a new
  `through_groups` attr) and its capture (clock, or a net its capturing
  register drives) matches `-to`; absent options match anything. A false
  path naming a net in one option only, or only clocks, is read as
  before; one mixing clocks and a net is no longer also a clock-level
  declaration. Setup/hold, rise/fall and one-edge halves (#280, #297,
  #305) combine per crossing. A combination the graph cannot decide (a
  `-to` net that is one of several nets the capturing process drives)
  leaves the crossing listed and adds a `sdc_undecided_false_path`
  `unmatched_names` entry and a build warning. CDC and RDC alike;
  NetworkX and SQL, `update` equals `build`; no schema bump. No change
  on the validation SoC, whose multi-option false paths are `-hold` only.
  The #307 half warning judges such a half by the crossings it matches,
  so one completed in another SDC file is not said.
- **SDC: the split false path warning sees covers completed in another
  SDC file or by another name for the same net (#307).** Since #305 the
  builders combine `-setup`/`-hold`, `-rise`/`-fall` and one-edge false
  paths by resolved net root (or clock-root pair) across every SDC file,
  but the warning combined them in pass 1, per file and by object name,
  so a `-rise` in `a.sdc` and a `-fall` in `b.sdc`, or a `-rise -through
  [get_nets a_q]` and a `-fall -through [get_pins u_sub/x]` on the same
  net, waived the crossings and were still said to waive none. The
  warning is now said after linking, from the same `clocks.EdgeCover`
  both builders waive through (`clocks.half_false_path`,
  `clocks.uncovered_false_paths`): each half no other false path
  completes is a `sdc_half_false_path` entry of `unmatched_names`
  (`name`: its objects, `file`, `line`), appended last in the source
  order, with the #305 warning text, one line per SDC file, and a `query
  cdc` note. Pass 1 no longer warns. A half under a failing guard (#283)
  is not said, nor one whose objects name no net or clock pair. NetworkX
  and SQL, `update` equals `build` (editing one SDC file can now change
  another's warning). No schema or IR-codec change, no bump; a database
  built before keeps the old pass-1 warning in its per-file warnings
  until the SDC file is parsed again. On the validation SoC with the
  sky130 SDC the lone `-hold` on line 316 is still said, now as a build
  warning rather than a per-file one, and counted in
  `unmatched_name_count`.

- **SDC object query flags are not object names (#309).** `[get_nets
  -quiet a_q]` gave the objects `-quiet` and `a_q`, so each such query
  stored `-quiet` on its constraint, listed it in `unmatched_names` and
  warned `SDC set_false_path object '-quiet' (c.sdc:3) matches no net;
  it waives nothing` (an unnamed `create_clock [get_ports -quiet clk]`
  was even named `-quiet`). The query's `-quiet`, `-verbose`,
  `-hierarchical` / `-hier`, `-nocase` and `-include_generated_clocks`
  (modelled since #311) are now dropped where it is
  parsed, so clock objects and sources, false-path, case-analysis,
  delay, multicycle and clock-group objects, `clock_objects` and the
  one-edge `rise_*` / `fall_*` lists all see the plain names. Any other
  flag (`-filter`, `-regexp`, `-of_objects`, ...) changes what matches in a way not
  modelled: the command is not read, with one warning per file (`c.sdc:
  2 SDC command(s) with an object query option not modelled (-filter,
  -of_objects; line 5, 6); they constrain nothing`), instead of reading
  the flag's value as a name. On the validation SoC no payload changes;
  the two Nexys Video `set_max_delay -from/-to [get_clocks -of_objects
  ...]` bounds (which no analysis reads) are no longer stored with the
  objects `-of_objects` and `[get_pins ...]`, and are warned about.
  NetworkX and SQL, `update` equals `build`; no schema change, no bump
  (rebuild to re-read SDC files).

- **SDC: a false path split into `-setup`/`-hold` or `-rise`/`-fall`
  commands waives like one plain command (#305).** Since #280 a
  `set_false_path` with only one of `-setup` / `-hold` (or `-rise` /
  `-fall`) waives nothing alone, but two such commands that together
  cover both halves were each read alone, so they waived nothing either.
  Commands on the same objects (net roots, or the same clock pair for a
  clock-to-clock declaration) now combine: their checks, transitions and
  one-edge objects (#297) together must cover every combination
  (`clocks.EdgeCover`, whose `EdgePattern` gains the check and transition
  dimensions; `clocks.false_path_halves`). CDC, the clock-level
  `declared_async` verdict, RDC and black-box pin objects (#282) alike,
  in both builders; `-setup -rise` with `-hold -fall` still leaves two
  combinations timed and waives nothing. The #280/#297 warning now names
  only the commands the file's false paths leave uncovered (by object
  name), and reads `... the other check, transition or edge is still
  timed, so they waive no crossing (false paths on the same objects that
  together cover both do)`. No payload key, schema or IR-codec change, no
  bump: rebuild once (or touch the SDC). The validation SoC's sky130 SDC
  has `-hold`-only false paths with no `-setup` counterpart, so its
  payloads are unchanged.

- **SDC object names: character classes and undefined clocks (#298).** A
  `get_ports` pattern drops a trailing bracket only when it is a bus bit
  select (`[3]`, `[*]`, `[7:0]`, repeated); any other bracket is a glob
  character class, so `[get_ports {x[ab]}]` matches `xa` / `xb` instead
  of being read as the port `x` (#281 dropped every trailing bracket).
  `get_pins` / `get_nets` leaves, black-box pin leaves and `[cdc] static`
  patterns follow the same rule (they used to cut at the first `[`). A
  `set_false_path` `get_clocks` object that names no clock is still a
  `set_false_path` entry of `unmatched_names`, now with `query: "clocks"`
  (last, present only then), and its warning says it `names no clock`
  instead of `matches no net`. Pass 1 records a false path's `get_clocks`
  patterns in a new `clock_objects` attr, present only when given; an
  older IR blob lacks it and words the miss as before. Both builders; no
  schema or IR-codec bump. On the validation SoC every payload and every
  CONSTRAINS edge is main's.

- **SDC: a one-edge `set_false_path` object waives nothing alone (#297).**
  `-rise_to` / `-fall_to` / `-rise_from` / `-fall_from` objects were read
  as full endpoint false paths, though each covers one edge, and
  `-rise_through` / `-fall_through` objects were not read at all. An
  object named only by the `-rise_*` options of one role (or only by the
  `-fall_*` ones) now covers one edge: a crossing is waived only when the
  false paths covering it together cover both edges (a plain option, or
  a `-rise_to` and a `-fall_to` on the same object, in one command or
  two; a one-edge object of another role restricts the whole command).
  A clock named that way is no clock-level declaration, so it marks no
  crossing `declared_async` unless both edges are declared. CDC and RDC
  alike (`clocks.EdgeCover`, shared by both builders), black-box pin
  objects (#282) included. Pass 1 lists one-edge objects under
  `rise_<role>` / `fall_<role>` attrs (present only then), and the #280
  warning now also names such commands: `N set_false_path command(s)
  with only one of -setup/-hold or -rise/-fall, or with an object named
  only by -rise_* or only by -fall_* options (line L); the other check or
  edge is still timed, so they waive no crossing (a -rise_* and a -fall_*
  false path on the same object together do)`. Additive attrs, no
  payload change, no bump: rebuild once (or touch the SDC). Neither the
  sky130 SDC nor the Nexys Video XDCs of the validation SoC use these
  options: every payload is unchanged.

- **SDC: `set_false_path -hold` / `-setup` alone waives nothing (#280).**
  A false path with only one of `-setup` / `-hold` still has the other
  check timed, so it is no waiver; it was read as a full false path. It
  now neither suppresses a crossing (`-hold -through [get_nets a_q]`)
  nor marks one `declared_async` (`-hold -from [get_clocks a] -to
  [get_clocks b]`), in the CDC report and the RDC view. The same holds
  for only one of `-rise` / `-fall` (one data transition). Both flags of
  a pair together are a full false path, as before. Pass 1 stores the
  half on the TIMING_CONSTRAINT (`check: "setup" | "hold"`,
  `transition: "rise" | "fall"`, present only then) and warns once per
  file: `N set_false_path command(s) with only one of -setup/-hold or
  -rise/-fall (line L); the other check is still timed, so they waive no
  crossing`. Additive attrs, no payload change, no bump: rebuild once
  (or touch the SDC) for the new reading. On the validation SoC with the
  sky130 SDC (`set_false_path -hold -from [get_ports clk_i] -to
  [all_outputs]`) the 22 clock-net roots that line put among the
  false-path roots leave them, but no crossing's data net is a clock, so
  every payload is unchanged; the SDC gets the new warning.

- **Bounded `update`: a package and a unit importing it edited together
  (#284).** The unit's IMPORTS ref was taken as an affected *clean* ref of
  the changed package, so the bounded re-link added the unit's DECLARES
  edges from the database on top of its fresh ones: the database then held
  each of them twice, unlike `build`. Refs of re-parsed units are no longer
  counted as affected.

- **SDC: a `{*}` that expands to nothing is never the bare form (#278).**
  After #270, `set_clock_groups -asynchronous {*}$g` read as the bare form
  ("all clocks asynchronous") whenever the SDC pass 1 believed `$g` empty,
  including when a command it does not follow had filled it (`append`,
  `eval lappend g ...`, `source`, `lassign`, `regexp`, a proc that
  `upvar`s it, `lappend ::g`, an `lappend` nested in another command or
  in an `if` condition). Crossings the SDC never declared were marked
  `[SDC: declared async]` and synchronized ones suppressed, with no
  warning. A `set_clock_groups` with a `{*}` argument that names no
  `-group` is now not read, with the `argument not evaluated` warning,
  even for a list that really is empty: this reverses #270/#275's "`{*}`
  of a list known to be empty keeps Tcl's meaning" for that command. The
  literal bare `set_clock_groups -asynchronous` keeps its meaning. A
  variable that a command pass 1 does not follow may write (one it names
  as a bare word or as `::name`, one a `[...]` substitution or an `if`
  condition may write, any after `source`) is forgotten, so a stale
  non-empty value is not used either. No schema bump. On the validation
  SoC, with and without the in-use sky130 SDC, every stored
  `clock_domains` payload is byte-identical to main's in both modes.

- **`review` recomputes the clock report with the build's settings (#285).**
  On a database without the stored `clock_domains` summary (older or
  hand-edited), `review` recomputed the clock/CDC counts from the graph with
  default settings, so it could count crossings the `[cdc]` config hides
  (`static`, `same_clock`, `async_groups = "all"`). It now reads `[build].top` and the `[cdc]` settings from the
  database's meta, as the SQL fallback the MCP `clock_domains` tool uses
  already did, and its counts equal those of the stored summary. The unused
  graph-side MCP helper `_clock_domains_impl` is removed. No schema bump.

- **SDC: `{*}` and `[list ...]` arguments are evaluated (#270).**
  `set_clock_groups -asynchronous {*}$groups` read as the bare form ("all
  clocks asynchronous") and hid every crossing, with no warning; `-group
  [list $g]` named no clock. The SDC pass 1 now expands `{*}$var`,
  `{*}[list ...]` and `{*}{...}`, evaluates a `[list ...]` argument, and
  keeps an object query (`lappend g -group [get_clocks $c]`) as a list
  element. A `{*}` or `[list ...]` it cannot evaluate, or an unknown
  `$var` in an object argument (`-from`, `-to`, `-through`, `-group`,
  `set_false_path` / `set_case_analysis` objects), means the command is
  not read at all, and the file warns `N SDC constraint command(s) with
  an argument not evaluated`. The bare `set_clock_groups -asynchronous`
  keeps its meaning. `[llength [get_clocks -quiet NAME]]` is known for a
  clock the same file created, and an `lappend` under a condition pass 1
  cannot evaluate is kept as an optional part of its list:
  `set_clock_groups` splicing such a list declares only the groups that
  are sure (a subset of the SDC's pairs) and warns about the rest. No
  schema bump. On the validation SoC without the ASIC SDCs every payload
  is byte-identical to main's. With the in-use
  `pnr/sky130/soc/constraints/sky130_soc.sdc` added, its `core_clk` /
  `cpu_clk` groups are now read (`tck` is created and grouped only when
  its port exists, so it is left out and warned about):
  `cdc_suspect_count` goes from 1 163 to 515 (no defines) and 755 to 311
  (`-D SYNTHESIS`), every newly hidden crossing between those two clocks.

- **CDC/RDC: a synchronizer written inside a task is recognized (#272).**
  A clocked process calling `task sync2(); m1 <= a; m2 <= m1; endtask` (or
  the reverse blocking order `m2 = m1; m1 = a;`) was always reported as
  `logic_in_chain`, since a task call's outputs were taken as logic of
  everything the task reads. The SystemVerilog parser now walks a call
  from an edge-sensitive process to a task declared in the same file (the
  module, a package or `$unit`) as if the body were written at the call,
  each formal renamed to the net bound to it, with #261's statement-order
  rules, so both are `n_flop/2`, and a reset synchronizer in a task is no
  RDC. One blocking stage in a task (`m1 = a; m2 = m1;`, or `cp()` setting
  `m1 = a` before `m2 <= m1`) stays `logic_in_chain`, as does a function
  call. A call is inlined only where the renaming is exact (bare-net
  arguments, no default, inputs never assigned, outputs only with `=` and
  never read, no aliasing, locals that carry no value); a body with a
  timing control, `wait`, `return` / `disable`, an event trigger or a call
  of its own (so recursion), a task from another file and any call from a
  combinational process keep the conservative facts. Only the values of
  the `PROCESS` attrs `assigns`, `cond_reads` and `blocking` change; no
  schema or IR-codec bump (re-parse to pick it up). Shared by the NetworkX
  and SQL builders. On the validation SoC no task is inlined (its five
  tasks are testbench tasks with timing controls, value-carrying locals or
  function calls), so the payload is byte-identical to main's (1 191
  suspects, 312 unsynchronized, 15 RDC; 771, 212 and 15 with `-D
  SYNTHESIS`).

- **CDC: an SDC exception in one instance no longer hides every
  instance's crossing (#262).** A `set_false_path` endpoint on a net of a
  module analysed per instance path (#180), such as `-from [get_pins
  u0/src_q]`, marked the net's copies in every instance declared safe,
  including instances on other clocks. Clocks defined on a pin had the
  same reach, so a `set_clock_groups` or clock-to-clock `set_false_path`
  naming them covered every instance. Each SDC object now reaches only
  the copies its instance path names (`clocks.SdcObjects`, shared by the
  NetworkX and SQL builders and the RDC view). An object that names no
  copy, or one of several in one elaboration without saying which,
  declares nothing, so the crossing stays listed. Top-level nets and
  modules instantiated once keep their verdicts. No schema or payload
  change. The validation SoC is unchanged without constraints. With its
  sky130 SDC added, main declared all but 4 suspects safe, and the branch
  lists 219 / 127 (no defines / `-D SYNTHESIS`). Main took `get_ports
  clk_i` to name `clk_i` port copies of `cdc_sync`, `cdc_reset_sync` and
  `mem_collar`, and the SDC's untranslated `set_clock_groups` reads as
  "all clocks asynchronous", which hid almost every crossing. Every newly
  listed suspect is also listed without the SDC (see
  docs/scale/benchmarks.md).

- **CDC/RDC: blocking assignments in a clocked process are no longer
  counted as synchronizer stages (#261).** `m1 = a; m2 <= m1;` (or `m2 =
  m1;`) in one edge-sensitive process is one flop, since `m2` samples `a`
  directly, but was reported as `n_flop/2`, hiding a real crossing; a reset
  synchronizer `s1 = 1; s2 = s1;` hid a reset-domain crossing the same way,
  and a request synchronized like that qualified its data as a
  `handshake`. The SystemVerilog parser now resolves the reads of an
  edge-sensitive process in statement order: a read after a blocking
  assignment to the net uses that assignment's sources (`m2 copy [a]`), a
  read before it (`m2 = m1; m1 = a;`) still sees the register, and where
  the order is not certain (only some `if`/`case` branches assign, a part
  select, a loop) the read takes both, so the stage is not counted. A
  register a blocking assignment sets and nothing reads (no process, no
  port) is no branch of the chain, so `m1 = a; m2 = m1;` followed by `q
  <= m2` is `n_flop/2`. Nonblocking synchronizers and the reverse
  blocking order keep their verdicts; combinational processes keep their
  facts. New `PROCESS` attr `blocking` (present only when non-empty); no
  schema or IR-codec bump (re-parse to pick it up). VHDL processes record
  no transfer facts, so their variables are unaffected. Shared by the
  NetworkX and SQL builders. On the validation SoC only one testbench
  process changes facts and the payload is byte-identical to main's (1 191
  suspects, 312 unsynchronized, 15 RDC; 771, 212 and 15 with `-D
  SYNTHESIS`).

- **`merge` keeps the `[build] top`, `[cdc] static` and `[cdc] same_clock`
  settings (#263).** It used to compute the merged summaries without them
  and write none of the `top` / `cdc_static` / `cdc_same_clock` meta keys,
  so crossings a block's `same_clock` group or `static` tie hid came back
  in the merged database (the `same_clock_pll` example: 1 suspect and 5
  suppressed after `build`, 6 suspects after `merge`), and the SQL fallback
  could not recover them. `merge` now reads the settings from each source,
  combines them (the union of the `static` patterns, of the `same_clock`
  groups and of the tops, with a `warning:` when the sources name different
  tops), computes the summaries with them and stores them in the merged
  meta. The new `merge --config FILE` takes the three from a config file
  instead. `merge` also prints the #254 warnings for names that match no
  net, like `build`. A merge of sources built without these settings is
  unchanged. No schema bump. See `docs/usage/merge-design.md`.

- **CDC: named synchronizer flops in one `always_ff` with logic on the
  second stage (#253).** `m1 <= req_q; m2 <= m1; m3 <= m2;` in one process,
  with the capture enable an edge detect of the second stage (`en = m2 &
  ~m3`, `m2 ^ m3`, `m2` alone, or a register loaded from one), reported the
  request as `logic_in_chain` and the data captured under the enable as
  `no_synchronizer`: the stage walk required every register before the
  last in the process to feed only the next one. Only a register before
  the second stage must now; a later register that feeds logic or another
  process ends a complete synchronizer there, as it already did when the
  next stage had a process of its own or the stages were a shift vector.
  The request is `n_flop/2` (`n_flop/3` with the edge detect on the third
  stage) and the data a `handshake`. Logic on the first stage, or an
  enable read from the raw request, is still unsynchronized. Shared by the
  NetworkX and SQL builders. On the validation SoC every crossing keeps its
  verdict (1 191 suspects, 312 unsynchronized; 771 and 212 with `-D
  SYNTHESIS`), and the payload is byte-identical to main's.
- **RDC: a reset synchronizer renamed by a plain `assign` (#252).** With
  `assign rst_n = s2;` after the last stage (or `assign rst_no = s2;` onto
  a synchronizer module's output port), both names are one net whose
  drivers include the assign, so the stage check, which wants only the
  reset flops to drive a stage, dropped the last stage and reported the
  crossing as `no_synchronizer`. A plain rename folded into the net is no
  longer counted as a second driver, as long as each name it copies is
  driven by the flops, directly or through other renames. A real second
  driver, a rename of an input port onto the net, or a single stage is
  still reported. On the validation SoC the payload is byte-identical to
  main's, with and without `-D SYNTHESIS`.
- **`watch` could miss an edit made during its initial sync.** `run_watch`
  started the filesystem observer only after the initial `update` had run
  and reported, so a file saved in that window produced no event and the
  graph stayed stale until the next edit. The observer now starts first;
  such an edit costs one more update. This was also the cause of an
  intermittent CI failure in `test_watch_loop_real_observer_smoke`.
- **Bounded incremental update with an empty dirty set (#243).** The
  memory-bounded re-link selected the prior "dirty" nodes with
  `file IN (...)`, and for an empty set fell back to `file IN ('')`, which
  matches every fileless node: the unresolved stubs. The stub merge then
  dropped them all while clean files' `USES_MACRO` / instance edges still
  pointed at them, so the database held edges to missing nodes. No release
  reached that path (an update with no file change returns `up_to_date`, and
  a `[cdc] static` change recomputes the summaries straight from the
  database since #237), but any future refresh without a file edit would
  have. An empty dirty set now selects no node, and
  `changed_target_names_bounded` returns no changed definition for it. A
  new update == build test forces the path on five fixtures.

### Added

- **CDC synchronizer recognition (#190).** Every CDC suspect is classified
  instead of dropped: `synchronizer: {kind, stages, confidence, evidence}` or
  `null`, with kinds `n_flop` (2+ back-to-back registers in the destination
  domain, each feeding only the next), `gray` (a multi-bit crossing into an
  n-flop whose source is loaded from `b ^ (b >> 1)`), `handshake` (data copied
  under a control another crossing synchronized) and `multi_bit_n_flop` (a bus
  synchronized bit by bit — counted as unsynchronized). The clock summary gains
  `unsynchronized_count` next to `cdc_suspect_count`, and unsynchronized
  crossings are listed first. Structural confidence is the minimum of the
  edges it rests on; `ASYNC_REG`-style attributes and `*sync*`/`*meta*` names
  are hints capped at 0.6, used only when the structure is inconclusive.
  Shared by the NetworkX and SQL paths (byte-identical) and the incremental
  update. `mental_model` reports `clocks.unsynchronized_count` and warns on it,
  `query cdc` labels each crossing, `analyze` prints the count. The SV parser
  now records per-process register-transfer facts (`attrs["assigns"]`,
  `attrs["cond_reads"]`) and declaration attributes (`attrs["attributes"]`).
  On the validation SoC 59 of the 155 suspects are recognized (11 `n_flop`,
  18 `gray`, 30 `handshake`); see `docs/scale/benchmarks.md`. No schema bump:
  a summary or IR from an older build only lacks the classification, which
  reads as unsynchronized (conservative): the next `update` refreshes the
  summary, and a file re-parsed by it gains the parser facts; run `build` once
  to classify crossings in files an `update` does not touch.

- **Subsystems — the design's "organize" layer (#171).** A deterministic,
  hierarchy-derived report of the design's subsystems: each direct child
  instance of a top-level unit (`top/instance`), with the unit it instantiates
  and its sub-tree size (`unit_count`, `instance_count`, `depth`), plus the
  relations between sibling subsystems — `connected` (a shared data net in the
  parent), `shared_clock` / `shared_reset` (bound to the same clock/reset net)
  and `shared_protocol` (both speak the same #170 protocol family) — each with
  a `weight` and a confidence (min over the edges an evidence comes from, max
  over a relation's evidence; a `.*` binding is capped at 0.8). Served by the
  new `subsystems` MCP tool (paged), `hdl-kgraph tools subsystems`,
  `hdl-kgraph query subsystems` (text or `--json`), and a condensed
  `subsystems` section in `mental_model` / `hdl-kgraph mental-model`.
  Persisted as a whole-design summary (no new node/edge kinds, no schema bump)
  with a bounded SQL fallback; byte-identical between `build` and `update`.
- **Protocol recognition — `PROTOCOL` nodes, `SPEAKS_PROTOCOL` edges and a
  `protocols` report (#170).** Deterministic, name-family recognition of the
  bus or handshake a port group speaks: `axi`/`axi-lite`, `apb`, `ahb` and
  `valid-ready` (AXI-Stream included), grouped by prefix and role so a module
  with two AXI ports yields two groups. Role (`master`/`slave`/`source`/`sink`)
  comes from port directions; confidence is 0.4 for a partial match, 0.6 for
  the complete required-signal set and 0.8 when a declared SV `modport`
  confirms the grouping. SV `modport`s are now extracted as `MODPORT` nodes
  (`attrs["ports"]` with directions). Served by the new `protocols` MCP tool,
  `hdl-kgraph tools protocols`, `hdl-kgraph query protocols`, and a condensed
  `protocols` section in `mental_model`; persisted as a whole-design summary
  with a bounded SQL fallback. **Schema v10**: the new nodes live in the
  pass-1 IR, so an older database is rebuilt on the next `update` (no in-place
  migration step).
- **`mental_model` — a one-call, agent-sized overview of the design (#168,
  #169).** New MCP tool, `hdl-kgraph tools mental-model` mirror (byte-identical
  JSON) and `hdl-kgraph mental-model` command (text summary, `--json`, or
  `-o FILE`). It returns a `trust` header first — edge counts per confidence
  tier, unresolved stubs, and plain-language warnings (degraded CDC analysis,
  collapsed reset groups, parse errors, syntactic-only build) — then file and
  graph shape, top-level units ranked by direct instances, a compact hierarchy
  under the main top, condensed clock/reset/UVM/power summaries, and suggested
  next calls. Built only from bounded reads and streaming `GROUP BY`s, never
  `SqliteStore.load()`; every list is capped. On a 28k-node / 47 MB generated
  design it returns ~11.5 KB in ~0.5 s at 94 MiB peak RSS. `hdl-kgraph setup`
  now points assistants at it first, and `docs/usage/mcp.md` frames the graph
  as the design's mental model. `power_domains` is now listed in the MCP docs
  and the instruction block.

### Fixed

- **SDC clock evidence no longer crosses a shared formal (#223).** An SDC
  `create_clock` upgraded every CLOCKED_BY edge whose clock shared a
  module-level alias-root with the constrained net, so a formal shared by
  several instances carried the constraint to unrelated clocks: a pad buffer
  stub (`assign O = I`) on both the clock pin and a data pin, or a
  synchronizer whose `d_i` carries data in one instance and a clock-like net
  in another. The constraint is now resolved per instance path, in the
  aliasing the clock domains use (#180): an edge is upgraded when its clock
  is the constrained net in every instance path under the constraint's top
  (a block testbench driving the module on its own clock does not count
  against it), and a collapse left unresolved backs nothing. On
  `claude_verilog_test` this drops 1 of 5 promotions with no defines
  (`cdc_sync`'s simulation-only delay flop, which also runs on clocks the
  board clock does not reach), so 19 domains' `min_confidence` reads 0.6
  instead of 0.8; CDC counts are unchanged (see `docs/scale/benchmarks.md`).
  No schema change: rebuild to refresh stored edges.
- **Crossings into a clock-gate enable are reported at any depth (#227).**
  The #213 clock network held every net reaching a clock pin through logic,
  a gate's enable and its fan-in included, and capped each at one
  combinational process: a net launched two or more processes before an ICG
  enable was not reported even where an ordinary flop read it as data
  (`query cdc`: `no CDC suspects found`). The network now holds only the
  nets that carry the clock: the #216 `gate_terms` facts tell a gate's clock
  term (a clock, a net gated from one, or else a net a clock reaches through
  logic) from its other terms, and the enables (one clock term) and AND-OR
  clock-mux selects (several) and their fan-in take domains at any depth.
  Gated clocks, clock muxes' inputs, PLL pass-throughs and `?:` mux selects
  (which no fact tells from the data inputs) keep the cap, so nothing rides a
  clock: no `pll_clk_w` crossing returns, and a gated clock stays in its
  source's domain. What the cap still cuts is counted in a new
  `clock_capped_count` (present only when above 0), and `query cdc` prints a
  note instead of `no CDC suspects found`. On the validation SoC
  (`claude_verilog_test@4f243795`) suspects rise 720 → 808 with no defines
  (378 → 458 with `-D SYNTHESIS`), all launched by the `jtag_tap` scan-mode
  register (`tck_i -> cpu_core_clk`, `tck_i -> scan_clk_i`, e.g.
  `soc_top.cpu_iso_clamp`); none is lost; `clock_capped_count` is 32 in both
  modes, all `pll_clk_w` read by the RNM PLL model. The `bench context`
  clock-domains row is 17 340 / 16 624 graph tokens (was 17 197 / 16 084)
  against 22 160 for grep. See `docs/scale/benchmarks.md`. No schema bump
  (see `docs/internals/schema-migrations.md`); rebuild for the new crossings.

- **CDC crossings behind two or more combinational processes are reported
  (#213).** Launch domains used to cross one combinational process only, so
  `assign masked = src_q & mask; assign irq = |masked;` hid a crossing that
  `assign irq = |(src_q & mask);` reported. They now propagate through any
  number of combinational processes to a fixpoint (loops terminate; the
  result does not depend on edge order, and NetworkX and SQL agree): both
  forms report `irq` with `why: logic_before_sync`, `via` the `assign`
  driving it. The launching register (`driver_id`) is the strongest path's,
  then the shallowest, then the smaller id. A clocked process — one clocked
  by several domains included, which used to pass its inputs' domains on as
  if it were logic — and a reset net pass no domain on; a reset net still
  takes one through at most one combinational process, as before, so the
  reset tree does not spread its synchronizers' domains. So does a net of the
  clock network (reaching a clock pin through gates, muxes or a PLL
  pass-through), so a clock is not reported as data.
- On the validation SoC (`claude_verilog_test@4f243795`), `soc_top.ext_irq`
  (three processes deep) is now reported `core_clk -> cpu_core_clk`,
  `logic_before_sync` via `interrupt_controller.assign@158`, like `timer_irq`.
  With #216 (gated clocks), #217 (listing by clock pair and reason) and #218
  (async FIFO read data) in, suspects rise 489 → 720 with no defines (245 →
  378 with `-D SYNTHESIS`) and none is lost; 112 / 64 of the new ones are
  `async_fifo` read data, and `ext_irq`, `timer_irq`, `soft_rst_q`,
  `sw_rst_n` and `dft_scan_mode` are all listed. The `bench context`
  clock-domains row is 17 197 / 16 084 graph tokens (no defines / `-D
  SYNTHESIS`; was 17 315 / 13 374) against 22 160 for grep. See `docs/scale/benchmarks.md`. No schema bump:
  the payload's shape is unchanged; rebuild for the new crossings.

- **Resets named like `rst_tck_n` are no longer clocks, and skipped
  processes are reported (#212).** In a multi-edge `always`, the terms the
  outermost `if` / `else if` chain tests (`if (!x)`, `if (~x)`, `if (x)`,
  `if (x == 1'b0)`) are now the asynchronous resets and the untested term is
  the clock, whatever the names (`RESETS` `evidence: "reset_test"`); the
  reset name rule, the fallback, also accepts a word before a polarity
  suffix (`rst_tck_n`, `rst_a_n`, `rst_core_n`, `rst_sys_n_i`; `rst_count`
  and `reset_value` stay data). Before, such a reset became a second clock:
  the process was skipped as multi-clock, the reset headed a clock domain,
  and reads of it were exempt as reading a clock — while the payload said
  `cdc_analysis: "complete"`. A process that really has two clocks is still
  skipped, but the payload now says `"partial"` and adds
  `ambiguous_process_count` and `ambiguous_processes` (first 5, `{process,
  clocks}`), present only then; `query cdc` and `mental_model` warn. On the
  validation SoC with `-D SYNTHESIS`: 6 false domains gone,
  `cdc_suspect_count` 231 → 245, `unsynchronized_count` 28 → 41,
  `dft_ctrl.sw_rst_n` back to 8 occurrences, and the `bad_cdc` self-test
  reports its 3 crossings. No schema change: rebuild once to reclassify.

- **Reset groups are resolved per instance and follow reset copies (#201).**
  `query reset-tree` still aliased reset nets by name, so a module bound to
  different resets in different instances merged them: on the validation SoC
  one `collapsed` group held the core and CPU-domain resets and both sides of
  the CDC FIFOs' and bridges' resets. Resets now go through the clocks'
  resolution (#176/#180/#198) with the `RESETS` targets as roots: per-instance
  expansion, the per-top check (a testbench tying two reset ports no longer
  merges the real top's resets), and whole-net `assign rst_o = rst_i;` copies
  on reset paths, skipping `if`/`case` generate code and `` `ifdef ``
  alternatives as clocks do. A reset declared inside a module analysed per
  instance is listed once per declaration with `instance_count` and up to 4
  `instances` (new keys, also in the `mental_model` resets section);
  `process_ids` stay real node ids. On the SoC (`-D SYNTHESIS`) the one
  collapsed group becomes 59 uncollapsed groups (13 before), e.g. `core_rst_n`
  and `cpu_core_rst_n` apart and each FIFO side with its domain's reset.
  `subsystems` classifies shared nets by the same resolved clock and reset
  views: the name-level aliasing had merged resets and data pins into clock
  roots (an input-buffer cell on both a clock and a reset pad), so
  `shared_reset` was never reported on the SoC; it now has 19 relations,
  `shared_clock` 51 (54) and `connected` 58 (56). No schema change.

- **A clock copied by a plain `assign` is one clock domain (#198).**
  `clock_domains` followed clocks through port connections but not through a
  continuous assign, so `assign ref_clk_o = ref_clk_w;` split one clock into
  two domains and reported every signal between them as an unsynchronized
  crossing (8 false entries on the validation SoC). A whole-net copy — bare
  identifiers on both sides, no operator, select, concatenation or condition —
  now aliases its two nets when either is on a clock path. Data copies are not
  followed. A copy inside an `if`/`case` generate branch, or in an `` `ifdef ``
  alternative kept by both-branches mode, is not followed either, nor is one
  in a module that is only ever instantiated in such code (instances there are
  now stamped `cond_generate`): generate conditions are not elaborated, and a
  stub PLL's passthrough must not merge a PLL output with its reference. A copy through an implicit net caps
  its domain's `min_confidence` at 0.6. SDC `create_clock` now also reaches
  flops clocked through such a copy. No schema bump; run one full `build` to
  pick the copies up in files `update` does not re-parse.

- **A testbench tying two clock ports together no longer merges the real
  top's clocks (#180).** When a testbench drives a DUT's two clock formals
  from its one clock while the real top drives them from two asynchronous
  clocks, each formal alone binds distinct nets only under different tops, so
  the multi-top check dropped both sites. The un-expanded aliasing still
  chained the top's two clocks through the testbench net into one domain,
  reported `complete` with the crossing missing. The check now judges the
  whole merged alias root, and such a site is resolved per instance.

- **`serve --mcp` answers the MCP handshake sooner and no longer dies before
  it (#181).** The live A/B lost 2 of 16 sessions to an MCP server that never
  showed as connected. Before the handshake `serve` used to: open the
  database for a schema check (on a locked database that waited out the 5 s
  busy timeout and then exited with a traceback); exit outright when `--db`
  did not exist yet; import networkx and the whole build pipeline through the
  CLI group; and let fastmcp render its banner, which runs a **blocking PyPI
  update check** (2 s timeout plus DNS) whenever its 12-hour cache is cold —
  on every spawn where PyPI is unreachable. Now the database is first touched
  by a tool call (a missing/locked/incompatible database is a clear tool error
  — "not found", "busy … retry shortly", the schema message — while the server
  keeps running; a missing `--db` is a stderr warning), CLI subcommands load
  lazily, the MCP server module defers networkx and the graph stack to the
  first call, fastmcp's banner and update check are off (unless
  `FASTMCP_SHOW_SERVER_BANNER`/`FASTMCP_CHECK_FOR_UPDATES` are set), and
  anything printed while the server is built goes to stderr, never into the
  stdio JSON-RPC stream. Measured locally (handshake p50): 0.95 s → 0.84 s sequential,
  2.15 s → 1.83 s eight at a time, 3.0 s → 0.85 s with PyPI unreachable; a
  locked database at startup went from a crash to a normal handshake
  (docs/scale/benchmarks.md). The live A/B failure did not reproduce locally. Tier-3 `bench agent`
  now records the server status Claude Code reported (`pending` vs `failed`)
  in a rejected run's note and in the per-run JSON.
- **CDC through a module instantiated on more than one clock is recovered
  (#180).** #176 made the collapse visible (`cdc_analysis: "degraded"`); the
  syntactic tier now resolves it. The modules owning a collapse-site port —
  and the sub-hierarchy inside them, and nothing else — are expanded once per
  instance path, so each instance aliases to its own actuals and the
  crossings inside it are reported. On `tests/fixtures/multi_instance_clock.sv`
  the swapped-clock FIFO pair now reports two domains and both crossings
  (`async_axi_fifo.u_fwd`: `s_clk_i → m_clk_i`, `async_axi_fifo.u_rev`:
  `m_clk_i → s_clk_i`) and is `complete`; on the validation SoC the report
  goes from `degraded` (1 suspect) to `complete` (155 suspects at 52 sites,
  incl. every `cdc_gray_fifo` inside `async_axi_fifo`). A formal that binds
  different nets only under *different top-level units* (one DUT, several
  testbenches) is no longer counted as a collapse, since no elaboration holds
  two of them. What the expansion cannot resolve (a recursive instantiation,
  or more than 4096 paths / 16 levels for one module) stays `degraded`.
  Payload additions, nothing renamed: suspects gain `driver_instance` /
  `reader_instance`; the report gains `instance_contexts` (module,
  `instance_count`, first 8 paths) and `cdc_site_count` (distinct sites; a
  crossing in a module used N times is listed N times). A domain rooted inside
  an expanded module is qualified by its instance path, and a domain fed by
  per-instance copies lists its resolved net first in `aliases`. A copy's
  confidence is capped by its path's port bindings. `query cdc` prints the
  instance; `query clock-domains` lists the per-instance modules. No schema
  bump: a summary stored by an older build is conservatively stale (it can
  only say `degraded` where this one resolves) until the next build/update.
  Reset groups are not expanded and keep their `collapsed` flag.
- **CDC combinational bridge is order-independent.** The one-step bridge read
  a map it was also writing, so whether a two-deep combinational path crossed
  depended on edge iteration order — which the NetworkX and out-of-core SQL
  paths do not share. Harmless while #176 collapsed real designs into one
  domain; with #180 it made the two paths disagree on the validation SoC. The
  bridge now reads the registered domains only (the documented single step),
  ties between equally confident drivers go to the smaller id, repeated reads
  of one net by one process are one crossing, and the domain and suspect
  orders are total.

- **Incremental `update` left an orphaned stub port behind.** When a stub
  module's stub port lost its last binding while the stub module itself stayed
  instantiated, stub GC kept the port alive through its stub parent, so the
  incremental graph differed from a full build. GC now keeps a stub's DECLARES
  parent, never its children. Found by the new flow-script fuzz (#90).

- **Multi-instance clock aliasing reported zero CDC suspects instead of
  admitting it could not tell.** A module has one node per formal port, shared
  by every instance of it, so instantiating it twice with different actuals
  unioned those actuals with each other through the shared formal. Two
  asynchronous clocks became one domain — and once they are one domain nothing
  "crosses" between them, so `clock_domains` returned `cdc_suspect_count: 0` on
  exactly the structure the analysis exists to find, indistinguishably from a
  clean design. On the validation SoC a single domain swallowed every clock in
  the design and the report showed no crossings at all.

  Separating the nets needs per-instance identity (elaboration) and is not
  attempted here; the collapse is now **detected and reported** rather than
  silent. A formal port is a collapse site when it binds two or more distinct
  actuals, its alias-root is a clock-domain root, and those actuals are not
  also joined by *single-actual* alias edges — a formal bound to one net
  aggregated nothing and is therefore trustworthy corroboration. (A cut-vertex
  test does not work: swapped bindings make the two formals and two actuals a
  4-cycle, so neither formal disconnects the actuals when removed.)

  The `clock_domains` payload gains `cdc_analysis` (`"complete"`/`"degraded"`),
  a per-domain `collapsed` flag, and `alias_collapses` naming each offending
  port and the nets it merged; `reset_tree` groups gain the same `collapsed`
  flag. `cdc_suspect_count` keeps its type — every suspect found is still real,
  so it is a lower bound rather than wrong — and the MCP tool contract now
  states that `cdc_analysis` is read first. On the validation SoC this turns
  one silently wrong answer into ten named collapse sites. `query cdc` no
  longer prints "no CDC suspects found" on a degraded design.

  Aliasing also now resolves *every* candidate formal for an instance whose
  module name has two definitions, rather than the first: the NetworkX and SQL
  paths disagreed there, which a new parity fixture pins.

  **Schema 8 → 9, migrated in place** (no rebuild): a v8 clock summary predates
  these fields, and a reader defaulting the missing status would report a
  collapsed design as complete. The migration drops the stale summary row so
  the reader recomputes it out-of-core.

## [2.5.0] - 2026-08-08

### Fixed

- **Resets with a port suffix were classified as clocks.** The reset-name
  pattern anchored `$` immediately after the optional polarity, so `rst_n`
  matched but `rst_n_i` did not — and `_i`/`_o` port suffixes are a common
  convention. With no term in `@(posedge clk_i or negedge rst_n_i)` recognised
  as a reset, both terms fell through to the ambiguous-sensitivity branch and
  were emitted as low-confidence `CLOCKED_BY`. The process then had two clock
  domains, `graph.clocks` skipped it as ambiguous, and it joined no domain at
  all. On the validation SoC that corrupted 34 of 130 `CLOCKED_BY` edges (26%),
  silently dropped 17 processes, and listed reset nets among the clock domains.
  The affected processes were precisely the CDC logic — the `apb_cdc_bridge`
  master/slave sides and the `cdc_gray_fifo` write/read sides — so the failure
  landed exactly where clock crossings live.

  The pattern now accepts trailing polarity and qualifier segments
  (`rst_n_i`, `rst_ni`, `wr_rst_n_i`, `m_rst_sync_n`, `areset_n`, `clear_i`).
  Those segments are a **whitelist**, not `.*`, so the #76 rejections
  (`rst_count`, `reset_value`, `clear_count`) still hold. The SystemVerilog and
  VHDL backends held identical private copies; they now share one
  `parser.base.RESET_NAME_RE` and a test pins that they cannot drift apart.

  After the fix on the same design: ambiguous-sensitivity edges 34 → **0**,
  multi-domain processes 17 → **0**, reset nets among the clock domains 5 →
  **none**, `RESETS` edges 83 → 110, and the largest domain's minimum
  confidence 0.4 → 0.6.

- Documented a **known CDC false negative** that this fix does *not* address
  (`graph/clocks.py`): because aliasing is name-level, a module has one node
  per formal port shared by all its instances, so instantiating it twice with
  swapped clocks unions those clocks into one domain. A dual-clock FIFO wired
  `.wr_clk_i(a)/.rd_clk_i(b)` in one instance and swapped in another therefore
  reports zero crossings. Separating them needs per-instance net identity, i.e.
  elaboration.

### Changed

- `clock_domains` now reports **where each domain's clock net is declared**
  (`qualified_name`, `file`, `line`). Domains are keyed by alias-root but were
  reported by name alone, so a design with several unrelated nets called `clk`
  — a standalone module, an uninstantiated testbench — produced several entries
  all headed `"clk"` with nothing to tell them apart. On the validation SoC that
  turned four indistinguishable rows into `pll_rnm.out_clk_o`,
  `rv32i_control.clk`, `rv32i_axi_arbiter.clk`, and `example_counter.clk`.
  Additive: existing keys are unchanged.

### Added

- `hdl-kgraph bench` command group: measures the savings claim `setup` seeds
  into every assistant's instruction file, against the user's own design.
  - `bench context` prices each design question twice — the graph's JSON
    envelope versus the grep output plus the files a no-graph agent would have
    to read — and reports median *and* aggregate savings, per-question rows,
    latency, and the read-everything token ceiling. Questions are derived from
    the graph deterministically, so it runs on any design and two runs give
    identical numbers. The baseline is deliberately constrained and
    self-documenting: it searches only the files the graph indexed, caps its
    reads (`--baseline-max-files`, flagged when the cap binds), prints every
    command it ran, reports the questions where grep is *cheaper*, and excludes
    any row whose graph answer was empty from the headline. `--fail-under`
    exits 1 on a missed target for CI gating; `--tokenizer tiktoken` (new
    optional `bench` extra) replaces the default `chars/4` estimator with exact
    counts.
  - `bench fidelity` compares graph and grep answers against hand-authored
    ground truth over a bundled suite covering a macro-hidden instantiation, a
    comment/string false positive, a VHDL case-insensitive name, and one case
    grep answers correctly. `--suite PATH` runs your own cases.
  - `bench agent` runs an opt-in live Claude Code A/B (one MCP server versus
    none) and reports the CLI's own token usage and wall clock. Isolates both
    arms identically, and asserts per run that they genuinely differed: the
    graph arm must have *called* a graph tool (a connected server proves the
    plumbing, not the usage) and the control arm must have called none. Both
    checks are load-bearing — `--permission-mode dontAsk` auto-denies an
    unlisted MCP tool, so without an explicit allow rule the graph arm silently
    falls back to grep and the comparison is a nullity dressed up as a result.
    Documents that no seed or temperature control exists — the output is a
    spread, not a measurement.
  - Measured live on the validation SoC over 32 runs: median **51.6% faster
    wall clock** and 46.8% fewer tokens, against tier 1's offline 97.7%. Two of
    the four tasks *lose* — `port-map` by 30% and the whole-design
    `clock-domains` question by 45% — so the docs report the win as
    question-shaped rather than uniform. The offline figure is documented as an
    **upper bound, not a prediction**. Also records a ~12% transient MCP
    server-startup failure rate observed under repeated back-to-back spawns;
    those runs are excluded by the usage assertion rather than counted.
  - The exact task list behind the recorded live numbers ships as
    [docs/examples/agent-tasks.txt](docs/examples/agent-tasks.txt), so the A/B
    is reproducible from the repository rather than from a path in `/tmp`. The
    file documents its own selection bias: every task is a scattered-answer
    question, with no `port-map`-style question, which is the shape tier 1
    shows grep winning.
  - See [docs/scale/benchmarks.md](docs/scale/benchmarks.md).
- `SqliteStore.load_file_metas()`: the stored per-file records without
  hydrating the graph, so a caller needing only the source inventory does not
  pay for a whole-graph `load()`.

- **SLN scenario scanning (M10 — final wedge).** `.sln` Cadence Perspec System
  Level Notation (the `e`/Specman dialect: `<' … '>`, `extend <unit>`,
  `action <name>`, `>sub_action` invocations, `.field == value` constraints) is
  parsed by a best-effort line/regex scan. Each `action` → an `ACTION` node;
  every `>`-invocation is recorded on `attrs["invokes"]` and resolved two ways in
  pass 2 (skip-don't-stub): a new **`INVOKES`** edge to a same-file action
  (composition), and a `TEST_COVERS` edge to a design module/instance the name
  matches (the scenario→DUT coverage signal). `extend` units and constraints are
  kept in attrs. `.sln` is content-sniffed against the
  `Microsoft Visual Studio Solution File` header so VS solutions are skipped
  (`visual_studio_solution`). Adds the `INVOKES` `EdgeKind` (additive — `edges.kind`
  is a TEXT column, so no `SCHEMA_VERSION` bump / migration). **This completes the
  M10 EDA-flow-language track** (SDC/XDC, UPF, Tcl flow, Perl, SLN). See
  docs/internals/extraction.md.

- **Perl codegen-lineage scanning (M10 — fourth wedge).** `.pl`/`.pm` scripts
  are scanned by a line/regex pass (scope is legacy codegen, not Perl
  semantics): a parenthesized `open(...)` of an HDL path becomes a
  `REFERENCES_FILE` edge with `attrs["mode"]` = `read`/`write` (3-arg and 2-arg
  forms handled, trailing `or die` ignored, interpolated `"$dir/x.v"` paths
  skipped). A script with a Verilog body (`module`…`endmodule`) is flagged a
  generator, and every HDL file it writes gets a `GENERATED_FROM` edge **from the
  generated file back to the script**. Resolution reuses the flow-script file
  binding (real `FILE` node when in the build, else a non-shadowing
  `unresolved:file:` stub), so `_resolve_file_ref` now also handles the reversed
  `GENERATED_FROM` direction. Schema unchanged (`REFERENCES_FILE`,
  `GENERATED_FROM`, and the `PERL` language already existed). SLN remains a
  fail-loud stub — the last M10 wedge. See docs/internals/extraction.md.
- **Tcl flow-script scanning (M10 — third wedge).** `.tcl` flow scripts are
  parsed by the shared Tcl-subset scanner (no evaluation; only literal `set`
  substitution): the file-reading commands `read_verilog`/`read_systemverilog`/
  `read_vhdl`/`read_sdc`/`read_xdc`/`read_upf`/`analyze`/`add_files`/`source`
  become `REFERENCES_FILE` edges to the file each names, with `attrs["mode"]`
  recording the kind (`read`/`analyze`/`add`/`source`). A path argument is told
  from a flag value heuristically (directory separator or recognized HDL/script
  suffix). Paths are resolved relative to the script and normalized to the
  build-root keyspace; pass 2 binds an in-build reference to its real `FILE`
  node and an out-of-tree/missing one to an `unresolved:file:` stub (a distinct
  id, so it never shadows a real `FILE` node or raises a dangling-endpoint
  warning). Like the other Tcl wedges, `update` re-links a flow-bearing design
  fully. Schema unchanged (`REFERENCES_FILE` and the `TCL` language already
  existed). Perl and SLN remain fail-loud stubs. See docs/internals/extraction.md.
- **UPF power-intent parsing (M10 — second wedge).** `.upf` files are parsed by
  the same hand-written Tcl-subset scanner as SDC (now sharing one base parser):
  `create_power_domain` → `POWER_DOMAIN` nodes (`language=tcl`), its `-elements`
  → `CONSTRAINS` edges to the named instances (reusing the SDC `cells` query, so
  exact unique match 1.0 / glob 0.8 / ambiguous 0.6; the `.` design-root element
  is recorded but not edged), and `-supply` plus the `set_isolation`/
  `set_retention`/`set_level_shifter` strategies (matched to their `-domain`)
  folded into the domain's `attrs`. A new **power-domain report** (`power_domains`
  query / MCP tool, persisted summary with an out-of-core SQL fallback, and an
  `analyze` digest line) lists each domain with its resolved element instances and
  whether it is isolated. `.upf` is discovered and, like SDC, forces a full
  `update` re-link. Schema unchanged (`POWER_DOMAIN`, `CONSTRAINS`, and the `TCL`
  language already existed). Tcl flow scripts, Perl, and SLN remain fail-loud
  stubs. See docs/internals/extraction.md and docs/usage/analyses.md.
- **SDC/XDC timing-constraint parsing (M10 — first wedge, [#25]).** `.sdc`/`.xdc`
  files are parsed by a hand-written Tcl-subset scanner (no Tcl evaluation; only
  literal `set` variable substitution): `create_clock`/`create_generated_clock`
  → `CLOCK` nodes (virtual and generated clocks supported, `language=tcl`);
  `set_false_path`/`set_multicycle_path`/`set_input_delay`/`set_output_delay`/
  `set_clock_groups` → `TIMING_CONSTRAINT` nodes. `get_ports`/`get_pins`/
  `get_cells`/`get_clocks` object queries resolve to design nodes via
  `CONSTRAINS` edges (exact match 1.0, glob 0.8 unique / 0.6 ambiguous; an
  object the design lacks is skipped, not stubbed). M5 synergy: `create_clock`
  is authoritative clock evidence — it upgrades the 0.4 `CLOCKED_BY` name
  heuristic to 1.0 (`attrs["evidence"]="sdc_create_clock"`); `set_clock_groups
  -asynchronous` and `set_false_path` mark the CDC suspects they cover as
  `declared_safe`, which the `clock_domains`/`cdc` report partitions out of the
  active suspect list (reported as `cdc_suppressed_count`). Because resolution is
  cross-file and the clock upgrade is design-wide, `update` re-links an
  SDC-bearing design fully (still parse-incremental, like cocotb/VHDL). Schema
  unchanged (`CLOCK`/`TIMING_CONSTRAINT`, `CONSTRAINS`, and the `TCL` language
  already existed). UPF, Tcl flow scripts, Perl, and SLN remain fail-loud stubs.
  See docs/internals/extraction.md.

### Fixed

- **Absolute file-ref paths now resolve (#164).** Tcl-flow (`read_verilog`/
  `analyze`/`source`/…) and Perl (`open(...)`) references written as an
  **absolute** path that points inside the analyzed tree previously always
  degraded to an `unresolved:file:` stub, since `FILE` nodes live in a
  build-root-relative keyspace. The pass-2 linker now threads the build root and
  canonicalizes an in-tree absolute target onto that keyspace before lookup, so
  it binds to the real `FILE` node. Out-of-tree absolutes (and
  `$var`-interpolated paths) are unchanged — still unresolved.
## [2.4.0] - 2026-06-23

### Added

- **cocotb testbench scanning (M8 — Python boundary).** `.py` files that mention
  `cocotb` (discovery content-sniffs for it, so ordinary Python stays out of the
  graph) are parsed with `tree-sitter-python`: each `@cocotb.test` function
  becomes a `FUNCTION` node (`language=python`) linked to the DUT it exercises —
  a `TEST_COVERS` edge to the DUT module (0.4) and `READS`/`DRIVES` edges (0.6)
  for each `dut.<signal>` access (`dut.sig.value = …` / `setimmediatevalue` are
  `DRIVES`, other reads are `READS`), resolved against the DUT module's
  ports/signals. The DUT is heuristic — the configured `[build].top` module(s)
  when set, else a filename guess (`test_fifo.py` → `fifo`). Because the DUT link
  is cross-file, `update` re-links a cocotb design fully (still parse-incremental,
  like VHDL). New core dependency: `tree-sitter-python`. Schema unchanged
  (`TEST_COVERS`/`READS`/`DRIVES` and the `PYTHON` language already existed).

## [2.3.0] - 2026-06-23

### Added

- **DPI-C linking (M8 — C/C++ boundary).** `.c`/`.h` (tree-sitter-c) and
  `.cpp`/`.cc`/`.cxx`/`.hpp`/`.hh`/`.hxx` (tree-sitter-cpp) sources are now
  discovered and parsed into `FUNCTION` nodes, and SystemVerilog
  `import "DPI-C"`/`export "DPI-C"` declarations are linked to their foreign
  function definitions via `FOREIGN_BINDS` edges — matched by linkage name (the
  `c_name = function …` alias when present), filtered to C/C++ candidates, at
  the usual confidence tier (0.8 for a unique cross-file match; an unresolved
  name degrades to a stub). C/C++ bypass the SV preprocessor; bare-name matching
  is the contract (no C++ mangling, no C preprocessor). The graph schema is
  unchanged (`FOREIGN_BINDS` and the `C`/`CPP` languages already existed), so no
  migration or re-parse is forced. See `docs/internals/extraction.md`. New core
  dependencies: `tree-sitter-c`, `tree-sitter-cpp`.

## [2.2.0] - 2026-06-22

### Fixed

- **`query modules` and `reset-tree` no longer full-load the graph** — the last two `query`
  subcommands still calling `SqliteStore.load()`. They now answer through the bounded `GraphQuery`
  path, so (like the rest of the `query` surface since 2.0/2.1) their cost tracks the answer, not the
  design size — no more O(design) RAM on large netlists. With this, **no `query` command full-loads
  the graph**.

### Added

- `GraphQuery.modules()` (every MODULE/ENTITY + instantiation count, bounded) and
  `GraphQuery.reset_tree()`, backed by a new out-of-core `storage/summaries.py:reset_summary_sql`
  that mirrors `clock_summary_sql` (the same net-alias union-find over SQLite), byte-identical to the
  `graph/clocks.py:reset_tree` oracle.

### Changed

- `query reset-tree` labels each reset net by **name** (+ aliases) rather than the root's
  `qualified_name`, matching the bounded `clock-domains` report (2.0.0); the reset processes' qualified
  names are still shown (resolved with a bounded lookup). `--json` is unchanged.
- `query modules` orders same-named units deterministically by `(name, file, line)` (previously
  name-only, tie-broken by load order) — only affects the rare case of a shared unit name (e.g. a VHDL
  entity and an SV module both named `leaf`).

## [2.1.0] - 2026-06-21

### Fixed

- **`query instances-of` / `drivers` / `unresolved` no longer full-load the graph.** These CLI
  commands still called `SqliteStore.load()`, so on a large design they materialised the whole
  `MultiDiGraph` — e.g. on a 22 GB / 2.6 M-node netlist, `query drivers` and `query unresolved` hit
  ~15 GB RSS, ~16 M block reads, and 4–7 minutes (often OOM). They now answer through the bounded
  `GraphQuery` path (the same one the MCP tools and the v2.0 report commands use), hydrating only the
  queried nodes and their relevant edges — output is **byte-identical** (parity-tested), with latency
  tracking the answer size, not the design size. This completes the M12.5 routing for the
  single-target `query` commands; `modules` and `reset-tree` are the remaining full-load commands
  (separate follow-up).

### Added

- `GraphQuery.instances_of()`, `signal_drivers()`, and `unresolved_stubs()` — bounded, full-list
  (unpaginated) variants of the existing report methods, consumed by the CLI; the paginated MCP
  methods (`who_instantiates` / `find_signal_drivers`) now delegate to them.

## [2.0.0] - 2026-06-21

**v2.0 — the out-of-core, bounded-RAM architecture, delivered without a Rust core.**

The v2.0 goal (issue #128) was to break the in-memory-graph RAM ceiling so 10–100 GB designs stay
usable — originally envisioned as a bespoke PyO3 Rust core. Profiling and spikes (M11/M12) showed an
off-the-shelf out-of-core layer clears the wall, so v2 instead landed **incrementally, behind the
existing Python `storage` seam**, as backward-compatible releases 1.8 → 1.15: bounded index-backed
reads (`GraphQuery`), out-of-core whole-design summaries (M12.5: 1.9/1.10), and the memory-bounded
incremental linker — bounded re-link as the default (1.12/1.13), selective IR decode (1.14), and
out-of-core TEST_COVERS re-derivation (1.15). Reads, summaries, linker re-resolution, IR decode, and
TEST_COVERS are now all bounded by the dirty closure / structural subgraph; a 100 GB design loads via
the out-of-core path. **The Rust core (M13) is deferred — off the critical path for the RAM goal.**
This release marks v2 delivered; the one breaking change below is what tips the version to 2.0.0.

### Changed (breaking)

- The CLI whole-design report commands now answer from the **bounded out-of-core path**
  (`GraphQuery`), never `SqliteStore.load()` — completing the M12.5 routing (the MCP tools already
  did). As a result their output aligns with the bounded summary payload the MCP server serves:
  - **`query clock-domains --json`** now emits the summary payload
    `{"domains": [...], "cdc_suspect_count": N, "cdc_suspects": [...]}` (each domain carries
    `clock`/`aliases`/`process_count`/`signal_count`/`min_confidence`) **instead of** the previous
    list of full `ClockDomain` objects with their O(design) `process_ids`/`signal_ids` arrays. The
    text report labels each domain by its **clock net name** (+ aliases), not the node's
    `qualified_name`.
  - **`query cdc`** is now bounded to the **top-50** suspects (matching the persisted summary); its
    text output preserves `read by <qualified_name>` via a bounded id→name lookup.
  - **`query uvm`** is unchanged (byte-identical text and `--json`).
  `reset-tree` and the single-target queries (`instances-of`/`modules`/`drivers`/`unresolved`) are
  unchanged.

## [1.15.0] - 2026-06-21

### Fixed

- **TEST_COVERS edges on incremental `update`** (#119). TEST_COVERS is a cross-file relation — a
  `tb_*` top / `uvm_test` class covers DUT modules anywhere in the design — so the src-scoped delta
  write could not keep it consistent: the bounded (default) re-link never re-derived it (dropping a
  tb-top's coverage edges on edit), and the in-memory path derived it in-graph but the scoped write
  silently dropped the edges whose src lay outside the dirty closure. Both paths now re-derive the
  whole TEST_COVERS set **out-of-core** after the scoped write (`storage.summaries.test_covers_sql`
  hydrates only the structural subgraph — MODULE/ENTITY/INSTANCE/CLASS nodes + DECLARES/
  INSTANTIATES/EXTENDS edges, never the dataflow bulk — and runs the *same* `derive_test_covers`),
  then reconcile it (`SqliteStore.replace_test_covers`). UVM/testbench designs stay bounded and the
  result is **byte-identical** to a full `build`. Pure-SV designs (no `tb_*`/`uvm_test`) are
  unaffected. The equivalence + fuzz suite now includes UVM edit shapes under both link paths.

## [1.14.0] - 2026-06-21

### Changed

- **Selective IR decode** on the bounded (default) `update` path (#119) clears the last
  O(design)-RAM step. `update` no longer decodes *every* clean unit's stored IR: clean units are
  replayed from the small `macro_events` column only (the compile-order prerequisite for dirty
  re-parses), and just the dirty units plus the *affected* clean units the bounded linker
  re-resolves have their full IR blob decoded. The resident IR set is now O(dirty closure), not
  O(design), so the whole `update` pipeline — reads, summaries, linker re-resolution, and IR
  decode — is bounded without a Rust core. The result stays **byte-identical** to a full `build`
  (the equivalence + fuzz suite runs over both link paths). Bind/configuration directives still
  need every unit's IR, so that case transparently retries with the full-decode path;
  `--no-bounded-link`, VHDL, and enrich keep the previous full-decode flow. See
  [docs/scale/scalability.md](docs/scale/scalability.md).

## [1.13.0] - 2026-06-20

### Changed

- The memory-bounded incremental re-link (#119) is now the **default** for `hdl-kgraph update`:
  an incremental `update` re-resolves the dirty closure straight from SQLite instead of loading
  the whole prior graph, removing the last O(design)-RAM step from the common `update` path. The
  result is byte-identical to a full `build` (the equivalence + fuzz suite runs over both paths).
  Pass `--no-bounded-link` to fall back to the previous in-memory re-link. VHDL / binds / enrich
  still fall back to a full re-link regardless. (Introduced opt-in as `--bounded-link` in 1.12.0.)

### Added

- `hdl-kgraph update --bounded-link` (opt-in, experimental) re-links incrementally **without
  loading the whole prior graph** (#119). It re-resolves the dirty closure straight from SQLite —
  the unchanged resolution engine fed by lazy `idx_nodes_kind_name`/`idx_edges_*` lookups, with a
  bounded stub-GC over only the stub neighbourhood — and writes the same scoped delta. The default
  `update` path is unchanged; the result is **byte-identical** to a full `build`, now pinned by
  `tests/test_incremental_equivalence.py` parametrized over **both** link paths (including the
  randomized fuzz). This removes the last O(design)-RAM step from `update` on the opt-in path; a
  later release will flip it to the default. See [docs/scale/scalability.md](docs/scale/scalability.md).

## [1.11.0] - 2026-06-20

### Added

- `hdl-kgraph bench-link [--json] [--sample N]` reports **incremental-link locality** — how many
  pass-2 references a single-file edit re-resolves vs a full re-link, as a content-free
  distribution (`reresolved_refs` and `locality_ratio` p50/p90/max). Computed from a built
  `graph.db` alone (the persisted `ref_index` + include/macro dependency graph), so it runs
  post-install with no source tree; a low ratio quantifies how much a memory-bounded incremental
  linker (#119) would save on a given design. The byte-identical correctness of an actual bounded
  re-link is validated separately by the M13 spike (`scripts/spike_m13_link.py`,
  [docs/project/v2/m13_link_spike.md](docs/project/v2/m13_link_spike.md)).

## [1.10.0] - 2026-06-20

### Changed

- UVM-topology reports are now served **out-of-core** when the persisted whole-design
  summary is absent — the companion change to 1.9.0's clock/CDC fallback. Previously a
  database with no `uvm_topology` summary fell back to loading the **entire** graph into
  memory to recompute it. `GraphQuery.uvm_topology()` now hydrates only the bounded class
  subgraph (CLASS nodes + EXTENDS/TEST_COVERS edges) and runs the same analysis on it
  (`storage/summaries.py`), with results byte-identical to the NetworkX path. Both
  whole-design summaries (clock/CDC and UVM) are now bounded.

## [1.9.0] - 2026-06-20

### Changed

- Clock-domain / CDC reports are now served **out-of-core** when the persisted whole-design
  summary is absent. Previously a database with no `clock_domains` summary (one migrated from
  a pre-v8 schema, or any build that did not persist it) fell back to loading the **entire**
  graph into memory to recompute the report — the O(design)-RAM wall. The `GraphQuery` reader
  now computes it directly from SQLite instead (`storage/summaries.py`), with results
  byte-identical to the NetworkX path. UVM topology keeps the full-load fallback for now.

## [1.8.0] - 2026-06-20

### Added

- `hdl-kgraph review [--json] [--metrics]` emits a **content-free review digest** of a
  built graph — counts, ratios, distributions, and build timings, with **no identifiers**
  (no module/clock/signal names, file paths, or expression text). It's designed to be
  snapshotted out of an isolated/air-gapped environment (where the source and `graph.db`
  cannot leave) and **diffed across builds** to review parse health, link quality, design
  shape, and performance. The digest consolidates the `meta`/`files` tables, node/edge-kind
  histograms, unresolved-stub ratio, edge-confidence distribution, and the persisted
  clock/CDC/UVM summaries as counts; `--metrics` adds fan-in/hub/community metrics (values
  only). See [docs/usage/review.md](docs/usage/review.md).
- `build`/`update` now persist content-free build telemetry (`build_stats`: per-phase
  timings + the `enriched` flag) into the `meta` table, so `review` can report `timings_s`
  from a static database. Databases built before this release simply report `timings_s:
  null` (no migration needed — `meta` is key/value).

## [1.7.0] - 2026-06-19

### Added

- `hdl-kgraph merge DB1 DB2 ... --db OUT` assembles several independently-built
  block databases into one SoC-level graph (IP-block assembly). It unions the
  per-file IRs across the sources and re-links once, so the result is
  byte-identical to a monolithic `build` of the same files under the same
  `--root` (Mode A). All sources must share the build root; FILELIST and VHDL
  `library` adapter nodes are reconstructed faithfully from each source graph.
  `--on-conflict error|first|last` controls overlapping files that differ.
  Enriched source databases are refused (enrich the merged design as a
  whole-design step instead), and a merged database falls back to a full
  rebuild on `update`. See [docs/usage/merge-design.md](docs/usage/merge-design.md).
- **Subtree caching** workflow on top of `merge`: keep each block's database as
  a cached artifact, rebuild only the block that changed, and re-merge — the
  unchanged blocks' cached per-file IRs are reused instead of being re-parsed,
  so the only parse cost paid is for the changed block while the pass-2 link is
  paid once. `merge` now reports its link/total wall-clock, and
  `scripts/bench_merge.py` measures the re-parse-only-the-changed-block payoff
  (see [docs/scale/benchmarks.md](docs/scale/benchmarks.md) and
  [docs/usage/merge-design.md](docs/usage/merge-design.md)).

## [1.6.0] - 2026-06-19

### Removed

- The 1.5.0 instance-body deduplication in `build --enrich` (and its
  `walk_bodies` timing line) is removed: measured on two real designs it never
  fired. slang canonicalizes identical instance bodies in C++, but pyslang
  returns a fresh wrapper object per `.body` access, so identity-based dedup
  finds no shared bodies (`walk_instances == unique bodies`, 1.0x, on both a
  small CPU block and a multi-million-instance SoC). Outputs were always
  identical; the change was simply inert, so it is reverted to keep the walk
  honest. The pass-3 profiling (`slang/walk_*`, `walk_instances`) from 1.4.0 is
  retained. See [docs/scale/benchmarks.md](docs/scale/benchmarks.md).

## [1.5.0] - 2026-06-19

### Changed

- Enrichment (`build --enrich`) skips re-descending into instance bodies it has
  already walked. slang canonicalizes identical instance bodies (same module +
  parameters share one body), but the pass-3 elaborated-tree walk previously
  re-walked every duplicate — the dominant build cost on unroll-heavy designs
  (a wide instance array walked the same body once per element). The walk now
  descends into each unique body once and records the rest at their parent
  level; output is unchanged (the `children` map is keyed by definition and
  folded by max, and parameterized specializations keep distinct bodies). The
  `--timings` breakdown gains a `walk_bodies` line (unique bodies + dedup
  factor). See [docs/scale/benchmarks.md](docs/scale/benchmarks.md).

## [1.4.0] - 2026-06-19

### Added

- `build --enrich --timings` now splits the dominant `slang/walk_tree` phase
  into `slang/walk_members` (forcing slang's lazy member elaboration) and
  `slang/walk_hierpath` (reconstructing each instance's `hierarchicalPath`), and
  reports `walk_instances` — the count of elaborated instances visited with the
  derived per-instance cost. This pinpoints whether the elaborated-tree walk is
  super-linear (rising cost per instance) and which term to optimize. Measured
  with bare `perf_counter` accumulators so the per-node instrumentation does not
  distort the hot loop. See [docs/scale/benchmarks.md](docs/scale/benchmarks.md).

## [1.3.0] - 2026-06-18

### Added

- `build --enrich --timings` now breaks the `enrich (pass 3)` line into its
  internal phases (slang parse / `getRoot` elaboration / elaborated-tree walk /
  summarize / graph delta-apply), so it is clear which part of elaboration
  dominates. Collected by a near-free `perf_counter` profiler on the real code
  path (`hdl_kgraph.enrich._profile`). See [docs/scale/benchmarks.md](docs/scale/benchmarks.md).
- [docs/usage/merge-design.md](docs/usage/merge-design.md): design proposal for a
  `hdl-kgraph merge` command (IP-block assembly + subtree caching), scoped from
  the `--timings` evidence — merge the per-file IRs and re-link once, with
  enrichment kept as a post-merge whole-design step.

## [1.2.0] - 2026-06-17

### Added

- `build`/`update`/`watch` gain `--allow-outside-root`: an opt-in flag that
  honors filelist source/`-v`/`-y`/`-f` and `+incdir+` tokens resolving outside
  the build root instead of dropping them. The default keeps the #68
  containment (out-of-tree tokens dropped with a warning); use the flag only
  with filelists you trust.
- `build --timings`: prints a per-phase wall-clock breakdown (discover, parse
  [pass 0+1], link [pass 2], enrich, persist) plus a parallelizable-vs-serial
  summary. A capacity-planning aid for deciding whether a distributed build +
  database merge would pay off — the discover+parse work is per-partition
  parallelizable, while the pass-2 link is paid once over the combined graph.
  See [docs/scale/benchmarks.md](docs/scale/benchmarks.md).

## [Released - pypi]

## [1.1.0] - 2026-06-16

### Added

- `hdl-kgraph tools` command group: the nine MCP tools (`find-module`,
  `hierarchy`, `who-instantiates`, `port-map`, `impact`, `clock-domains`,
  `find-signal-drivers`, `uvm-topology`, `search-nodes`) as plain commands that
  print the same JSON envelope to stdout. For environments where MCP cannot be
  configured: an agent can shell out instead. Uses the bounded, index-backed
  reader (not a full-graph load), so it stays fast on large designs, and needs
  only the base install — no `[mcp]` extra. See [docs/usage/mcp.md](docs/usage/mcp.md).
- `hdl-kgraph setup` now also seeds each detected assistant's instruction file
  (`CLAUDE.md`, `AGENTS.md`, `GEMINI.md`, a Cursor/Windsurf rule, or
  `.github/copilot-instructions.md`) with notes on querying the graph — telling
  the assistant to prefer the graph over grepping raw RTL and documenting both
  the MCP tools and the `hdl-kgraph tools` CLI fallback. The notes live in a
  managed `<!-- hdl-kgraph:start -->`…`<!-- hdl-kgraph:end -->` block (rewritten
  in place, surrounding content preserved); `--no-instructions` skips it.

## [1.0.1] - 2026-06-16

### Changed

- Documentation updated for the v1 release: the README status, `CONTRIBUTING`,
  and the changelog versioning note now describe the project as stable rather
  than alpha, and the roadmap no longer pins v1.0 to the deferred M8
  C/C++/Python boundary work.
- PyPI `Development Status` classifier moved from `3 - Alpha` to
  `5 - Production/Stable`.

## [1.0.0] - 2026-06-15

First stable release. v1.0 is a stability/API-freeze baseline on top of the
0.16.1 surface — no new features land in this version; it marks milestones
M1–M7 as delivered with a stable CLI and graph schema.

### Delivered (M1–M7)

- **Extraction.** SystemVerilog/Verilog and VHDL parsing (tree-sitter,
  `ERROR`-tolerant) with mixed-language pass-2 linking; design hierarchy, port
  connectivity, parameters, packages, class/UVM inheritance, and the
  clock/reset/CDC dataflow graph, each cross-file edge carrying a confidence
  score.
- **Real-world build inputs.** `.f` filelists, the SV preprocessor
  (defines, includes, `` `ifdef `` branch selection), VHDL library mapping, and
  `hdl-kgraph.toml` config, with per-file diagnostics.
- **Incremental rebuilds.** `update`/`watch` re-parse and re-link only the
  changed files and their dependents; `detect-changes`/`impact` answer "what
  changed and what does it affect?" in CI.
- **Analyses & visualization.** Clock domains, reset trees, CDC suspects,
  signal drivers/readers, UVM topology, graph lint, fan-in/out and hub/bridge
  metrics, plus a self-contained interactive HTML visualization.
- **MCP server.** `setup`/`serve` expose read-only, paginated tools so AI
  assistants can query the design.
- **Semantic enrichment.** Opt-in `build --enrich` overlays the pyslang and
  GHDL frontends for elaborated precision, with a discrepancy report.

### Stability

- Scalability hardening for 10–100+ GB designs: bounded, index-backed reads,
  precomputed whole-design summaries, and dirty-closure-scoped incremental
  writes.
- Stable public CLI with a unified exit-code / empty-result contract, and a
  versioned SQLite schema with a migration ladder (no forced full re-parse on
  a schema bump).

## [0.16.1] - 2026-06-15

### Fixed

- `serve --http` now parses IPv6 `[host]:port` addresses (e.g. `[::1]:8123`)
  instead of mangling them, and rejects out-of-range ports (only `1`–`65535`).
- `setup --db <path>` validates the database exists before writing assistant
  configs, matching `serve`, so a typo no longer points assistants at a missing
  database. (Both were pre-existing issues surfaced while reviewing the CLI split.)

## [0.16.0] - 2026-06-15

### Changed

- Split the 1.8k-LOC `cli/main.py` god module into focused submodules
  (`cli/_options.py`, `cli/_common.py`, `cli/build.py`, `cli/query.py`,
  `cli/analyze.py`, `cli/serve.py`); `cli/main.py` is now a ~70-line assembler
  that registers the commands. Entry points and the `main`/`_ProgressRenderer`
  import paths are unchanged. No behavior change — completes #70 ([#70]).

## [0.15.0] - 2026-06-15

### Changed

- Move the graph traversals that were inlined in CLI command handlers into
  `graph.analysis` (`resolve_unit`, `instantiation_count`, `node_kind_histogram`,
  `edge_kind_histogram`) and share one JSON/pagination renderer (`cli.render`)
  between the CLI and the MCP server, so neither the `status`/`modules`/`tree`
  commands nor the MCP tools re-implement graph logic or serialization. No
  behavior change ([#70]).
  *(First step of #70; the per-command file split of `cli/main.py` remains.)*

## [0.14.0] - 2026-06-15

### Changed

- Extract a shared `_WalkerBase` for the SystemVerilog and VHDL tree-sitter
  parsers (node-text/child helpers, the dispatch-driven `visit`, and parse-error
  counting), so cross-cutting traversal fixes are made once instead of twice.
  The ERROR-node policy is now an explicit, documented `ERROR_POLICY` per
  language (`skip` for SV, `descend` for VHDL) rather than two independently
  drifting `visit` implementations ([#72]).

## [0.13.1] - 2026-06-15

### Added

- Tests for previously-unexercised degradation paths: a corrupt stored IR row
  falling back to a fresh parse, an internal parser-walker exception being
  caught, non-UTF-8 sources tolerated via `errors="replace"`, and pass-1
  `FileIR`/`UnresolvedRef` pickling (the cross-process worker contract) ([#75]).
- Branch coverage (`[tool.coverage.run] branch = true`) so resilience/fallback
  branches count toward the gate instead of being half-covered by a line touch,
  and the CI test leg installs the `layout` extra (numpy/scipy) so those viz
  branches run instead of silently skipping ([#75]).

### Fixed

- Harden the VHDL-enrichment test skip-guard: `find_spec("pyGHDL.libghdl")`
  raises `ModuleNotFoundError` when the binary is present but the bindings are
  not (e.g. a distro `ghdl` package), so guard it instead of letting collection
  fail ([#75]).

## [0.13.0] - 2026-06-15

### Added

- Parsers now validate the loaded tree-sitter grammar at construction
  (`validate_grammar` / `GrammarMismatchError`): if the grammar is missing a
  node type the SystemVerilog/VHDL walker dispatches on, hdl-kgraph fails loudly
  with an actionable message instead of silently under-extracting after an
  upstream grammar rename ([#71]).

### Fixed

- Keep `parse_error_count` honest for the SystemVerilog parameter, typedef,
  instantiation, and package-import subtrees: these handlers consume their
  subtree without re-dispatching, so syntax errors inside them were previously
  uncounted ([#71]).

## [0.12.0] - 2026-06-15

### Changed

- Unify the CLI exit-code contract so scripts and CI can rely on it (`git
  diff --exit-code` style): `0` success — including an empty report; `1` a
  documented negative result (`detect-changes` found changes, or a name lookup
  matched nothing); `2` any error. Application/usage errors now exit `2`
  (previously `1`). The policy is documented in `hdl-kgraph --help` ([#73]).

### Fixed

- `query drivers --json` now exits `1` (not `0`) when the signal matches
  nothing, matching its text mode and `query instances-of` ([#73]).
- `build`/`update` convert an unexpected pipeline failure into a clean exit-`2`
  error instead of leaking a raw traceback, and `update` no longer trips a bare
  `assert` when it produces no build report ([#73]).

## [0.11.0] - 2026-06-15

### Added

- SQLite schema migration ladder: `update`/`watch` now upgrade an older database
  in place when a registered, additive, IR-compatible step exists (e.g. the
  `v7 → v8` summaries table) instead of forcing a full re-parse; transitions with
  no registered path — or a change to the persisted IR encoding, now versioned
  explicitly via `ir_codec.IR_CODEC_VERSION` — still fall back to a rebuild. Read
  commands stay read-only. Policy documented in `docs/internals/schema-migrations.md` ([#74]).



### Changed

- Clarify the v1 scope: re-frame M8–M10 as an exploratory / community-contribution
  track (one wedge at a time, SDC/XDC first) and defer the M8 API/schema freeze
  until the migration ladder ([#74]) and the unified CLI exit-code contract
  ([#73]) land and the surface proves stable on real designs ([#81]).

## [0.10.1] - 2026-06-15

### Changed

- Bound the incremental linker to the dirty closure for large designs: scope the
  incremental delta write to the changed set and hydrate `find_signal_drivers`
  edges per module instead of across the whole graph ([#108]).

### Fixed

- Correct `` `include `` handling in the incremental parse path.

## [0.9.0] - 2026-06-15

### Added

- Precompute whole-design summaries and add a read-latency benchmark.
- Optional bearer-token authentication for the MCP HTTP transport ([#69]).

### Changed

- Serve MCP queries from bounded subgraphs instead of loading the full graph.
- Auto-resolve `` `include `` directives against discovered source directories,
  and confine filelist and `` `include `` path resolution to the build root
  ([#68]).

### Security

- Pin and verify the integrity of the vendored `d3.v7.min.js`, and mark the
  bundle as binary so Windows checkouts preserve its hash ([#78]).

## [0.8.2] - 2026-06-15

Maintenance release — version bump only, no functional changes.

## [0.8.1] - 2026-06-15

### Added

- `visualize`: highlight a searched node's neighbors and relationship lines.
- `visualize`: `--kinds` / `--exclude-kinds` node-category filters.

### Changed

- SystemVerilog incremental pass-2 linking foundation: mutate the prior graph in
  place instead of rebuild-and-splice ([#64]).
- Isolate parser-worker failures and add incremental-link scoping telemetry
  ([#65]).

### Fixed

- Incremental-link include-splicing edge duplication and `node_file` context
  ([#64]).
- Anchor reset/clock name regexes ([#76]) and harden unsupported-suffix routing
  ([#77]).

## [0.7.5] - 2026-06-14

### Added

- `ref_index` substrate for incremental linking ([#64]).
- Incremental-equals-full byte-identity gate: edit matrix and fuzz tests ([#64]).

### Changed

- Move `pyslang` / `pyVHDLModel` to an optional `enrich` extra ([#67]).
- Incremental update persistence writes only the changed rows ([#63]).

### Fixed

- Constrain the `visualize` graph view to the `--top` subtree ([#59]).

### Security

- Guard the VCS ref/revision against argument injection ([#66]).

## [0.7.4] - 2026-06-14

### Added

- `enriched` report command summarizing the `--enrich` delta.

## [0.7.2] - 2026-06-14

### Added

- Semantic enrichment via native frontends: pyslang for SystemVerilog and a
  GHDL backend for VHDL (M7).

### Changed

- Parse function-call size casts such as `` $clog2(N)'(v) ``.

### Fixed

- `visualize`: static-tier crash from a zoom reference used before declaration;
  stop fitting the graph on tab reveal; keep the canvas off the hierarchy tab.

## [0.6.5] - 2026-06-13

### Added

- `visualize`: collapsed community view with drill-down, two-level
  `--collapse --full` aggregation, and search-driven auto-expand
  (viz-scalability P3).
- `visualize`: precomputed-layout tier with a canvas renderer (P1–P2) and an
  export escape hatch — GraphML / GEXF / JSON (P5).
- Perforce and SVN support in `detect-changes`.
- Lint waivers via `[[lint.waivers]]`.

### Changed

- `visualize`: gzip-compress large inline payloads, with an inline-payload size
  guard and `--force-inline` override (P4).

## [0.6.4] - 2026-06-13

### Added

- Issue, feature-request, and pull-request templates.

### Changed

- Parallelize pass-1 parsing over a process pool.
- `detect-changes`: diff hashes without rehydrating the full graph.
- `metrics`: sample betweenness centrality above a node-count threshold.

### Fixed

- Linker: consistent confidence for multi-match scoped signals and
  both-branches duplicates.

## [0.6.3] - 2026-06-13

### Added

- Show build progress by default with a live per-file counter.
- List exact parse errors with `file:line` locations instead of just counts.

### Changed

- CLI polish: `--json` coverage, `detect-changes` exit codes, and
  serve / visualize / watch fixes.
- Upper-bound the tree-sitter dependencies, exercise the `[watch]` extra in CI,
  and gate PyPI publishing on the test suite.

---

Releases before `0.6.3` predate this changelog; their history lives in the git
log.

[Unreleased]: https://github.com/hdl-tools/hdl-kgraph/compare/v2.6.0...HEAD
[2.6.0]: https://github.com/hdl-tools/hdl-kgraph/compare/v2.5.0...v2.6.0
[2.5.0]: https://github.com/hdl-tools/hdl-kgraph/compare/v2.4.0...v2.5.0
[2.4.0]: https://github.com/hdl-tools/hdl-kgraph/compare/v2.3.0...v2.4.0
[2.3.0]: https://github.com/hdl-tools/hdl-kgraph/compare/v2.2.0...v2.3.0
[2.2.0]: https://github.com/hdl-tools/hdl-kgraph/compare/v2.0.0...v2.2.0
[2.0.0]: https://github.com/hdl-tools/hdl-kgraph/compare/v1.7.0...v2.0.0
[1.7.0]: https://github.com/hdl-tools/hdl-kgraph/compare/v1.5.0...v1.7.0
[1.6.0]: https://github.com/hdl-tools/hdl-kgraph/compare/v1.5.0...v1.6.0
[1.5.0]: https://github.com/hdl-tools/hdl-kgraph/compare/v1.4.0...v1.5.0
[1.4.0]: https://github.com/hdl-tools/hdl-kgraph/compare/v1.3.0...v1.4.0
[1.3.0]: https://github.com/hdl-tools/hdl-kgraph/compare/v1.2.0...v1.3.0
[1.2.0]: https://github.com/hdl-tools/hdl-kgraph/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/hdl-tools/hdl-kgraph/compare/v1.0.1...v1.1.0
[1.0.1]: https://github.com/hdl-tools/hdl-kgraph/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/hdl-tools/hdl-kgraph/compare/v0.16.1...v1.0.0
[0.16.1]: https://github.com/hdl-tools/hdl-kgraph/compare/v0.16.0...v0.16.1
[0.16.0]: https://github.com/hdl-tools/hdl-kgraph/compare/v0.15.0...v0.16.0
[0.15.0]: https://github.com/hdl-tools/hdl-kgraph/compare/v0.14.0...v0.15.0
[0.14.0]: https://github.com/hdl-tools/hdl-kgraph/compare/v0.13.1...v0.14.0
[0.13.1]: https://github.com/hdl-tools/hdl-kgraph/compare/v0.13.0...v0.13.1
[0.13.0]: https://github.com/hdl-tools/hdl-kgraph/compare/v0.12.0...v0.13.0
[0.12.0]: https://github.com/hdl-tools/hdl-kgraph/compare/v0.11.0...v0.12.0
[0.11.0]: https://github.com/hdl-tools/hdl-kgraph/compare/v0.10.2...v0.11.0
[0.10.2]: https://github.com/hdl-tools/hdl-kgraph/compare/v0.10.1...v0.10.2
[0.10.1]: https://github.com/hdl-tools/hdl-kgraph/compare/v0.9.0...v0.10.1
[0.9.0]: https://github.com/hdl-tools/hdl-kgraph/compare/v0.8.2...v0.9.0
[0.8.2]: https://github.com/hdl-tools/hdl-kgraph/compare/v0.8.1...v0.8.2
[0.8.1]: https://github.com/hdl-tools/hdl-kgraph/compare/v0.7.5...v0.8.1
[0.7.5]: https://github.com/hdl-tools/hdl-kgraph/compare/v0.7.4...v0.7.5
[0.7.4]: https://github.com/hdl-tools/hdl-kgraph/compare/v0.7.2...v0.7.4
[0.7.2]: https://github.com/hdl-tools/hdl-kgraph/compare/v0.6.5...v0.7.2
[0.6.5]: https://github.com/hdl-tools/hdl-kgraph/compare/v0.6.4...v0.6.5
[0.6.4]: https://github.com/hdl-tools/hdl-kgraph/compare/v0.6.3...v0.6.4
[0.6.3]: https://github.com/hdl-tools/hdl-kgraph/releases/tag/v0.6.3

[#59]: https://github.com/hdl-tools/hdl-kgraph/pull/59
[#63]: https://github.com/hdl-tools/hdl-kgraph/pull/63
[#64]: https://github.com/hdl-tools/hdl-kgraph/pull/64
[#65]: https://github.com/hdl-tools/hdl-kgraph/pull/65
[#66]: https://github.com/hdl-tools/hdl-kgraph/pull/66
[#67]: https://github.com/hdl-tools/hdl-kgraph/pull/67
[#68]: https://github.com/hdl-tools/hdl-kgraph/pull/68
[#69]: https://github.com/hdl-tools/hdl-kgraph/pull/69
[#76]: https://github.com/hdl-tools/hdl-kgraph/pull/76
[#77]: https://github.com/hdl-tools/hdl-kgraph/pull/77
[#70]: https://github.com/hdl-tools/hdl-kgraph/issues/70
[#71]: https://github.com/hdl-tools/hdl-kgraph/issues/71
[#72]: https://github.com/hdl-tools/hdl-kgraph/issues/72
[#73]: https://github.com/hdl-tools/hdl-kgraph/issues/73
[#74]: https://github.com/hdl-tools/hdl-kgraph/issues/74
[#75]: https://github.com/hdl-tools/hdl-kgraph/issues/75
[#78]: https://github.com/hdl-tools/hdl-kgraph/pull/78
[#81]: https://github.com/hdl-tools/hdl-kgraph/issues/81
[#25]: https://github.com/hdl-tools/hdl-kgraph/issues/25
[#108]: https://github.com/hdl-tools/hdl-kgraph/pull/108
