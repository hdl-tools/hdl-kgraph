# Build inputs and configuration

`hdl-kgraph build` works on a bare directory tree, but real designs are
driven by filelists, defines, and include directories. All of these are
first-class build inputs, and all of them can come from the command line or
from a config file (CLI flags win).

## Command-line flags

```bash
hdl-kgraph build ./rtl                                # everything under ./rtl
hdl-kgraph build -f sim/tb.f                          # vendor-style filelist
hdl-kgraph build -D SYNTHESIS -D WIDTH=8 -I include   # defines + incdirs
hdl-kgraph build --lib work=./src/vhdl                # VHDL library mapping
hdl-kgraph build --exclude 'vendor/*' --max-file-size 2048
```

- `-f/--filelist` (repeatable) compiles the sources listed in a `.f`/`.vc`
  filelist; the positional `SOURCE` then only sets the build root.
- `-D/--define NAME[=VALUE]` (repeatable) sets a preprocessor define;
  CLI defines override config and filelist defines.
- `-I/--incdir` (repeatable) adds a `` `include `` search directory; it is
  searched before the auto-discovered directories described below.
- `--no-auto-incdir` turns off automatic `` `include `` directory discovery
  (see [Auto-discovered include directories](#auto-discovered-include-directories)).
- `--lib NAME=PATH` (repeatable) maps a VHDL library name to a source
  directory (default library is `work`).
- `--exclude GLOB` (repeatable) and `--max-file-size KB` keep generated
  netlists and vendored IP out of the graph.
- A directory `.hdl-kgraph/`, `.git/`, `.hg/` or `.svn/` below the build root is never searched
  for sources (#758). To read a file there, name it in a filelist or in a `sources` glob
  (`".hdl-kgraph/keep/*.sv"`).

## Auto-discovered include directories

A `` `include "defs.svh" `` resolves against, in order:

1. the directory of the file that contains the `` `include ``,
2. every `-I`/`incdirs`/`+incdir+` directory you configured, then
3. **every directory that holds a discovered source file** — added
   automatically so a header or define file resolves no matter where in the
   scanned tree it lives.

Step 3 is on by default; this is why `` `include "abc.sv" `` works without any
`-I` even when `abc.sv` sits in a separate `include/` or `defines/` directory.
Explicit `-I` directories are still searched first, so they remain the precise
control when the same header basename exists in more than one place (the first
match in sorted order wins otherwise). Auto-discovery never reaches outside the
build root (see #68).

Disable it with `--no-auto-incdir` (CLI) or `auto_incdirs = false` (config) to
require explicit include directories only. `build -v` prints the effective
search path — including the count of auto-discovered directories — and a hint
whenever an `` `include `` still cannot be resolved.

## Filelists

Filelists support `+incdir+`/`+define+`, nested `-f`, `-y`/`-v` library
dirs, and `$VAR` environment-variable expansion — the dialect simulators
accept. Files are compiled *in filelist order*, threading one macro table
through all files the way simulators carry `+define+` and earlier-file
defines forward.

## Compile order and headers

With a filelist, its order is the compile's: a file listed before the file
that `` `include``s it is compiled as a unit of its own first, exactly as a
simulator does (an include guard it sets then empties the later
`` `include ``).

Without a filelist (sources discovered under the root, or `sources` globs),
files are compiled in sorted path order, and a header is parsed in its
includer, not as a unit of its own (#443). Before pass 0, the build scans
the literal `` `include "…" `` / `` `include <…> `` directives of the
discovered SystemVerilog/Verilog files (wherever they stand on a line, also
in the text of a `` `define ``, but outside comments and strings; in every
branch of a conditional; `` `include `MACRO `` is not scanned) and
resolves them with the same search as above. Every discovered file that
another one includes (`.svh`, `.vh`, `.sv`, `.v` alike; not a C `.h`,
which is parsed as C) is moved after the files nobody includes, keeping
their sorted order. Its includer then splices it and the header is
skipped as `included`. Before, a header that sorted before its includer
(`body.svh` before `top.sv`, but not `zbody.svh`) was preprocessed alone
first: a guarded header defined its guard, so its includer's
`` `include `` came out empty and its instances disappeared with no
warning, and a fragment header (a port list, a stub's `endmodule`)
reported a parse error of its own.

A header that no file includes still parses standalone where it sorts. A
header included only from a branch the compile skips (with `-D`) is not
spliced, and parses standalone after the other files. A header included
from several files is spliced into the first one in compile order.
`update` keeps the same order: it stores the moved files and re-parses a
file that moves (an `` `include `` added, removed or renamed) and the files
that use its macros.

## Directives that share a line with code

A directive need not start its line (IEEE 1800 §22), and is read wherever
it stands, with or without defines: conditionals (#422), `` `define ``,
`` `undef `` and `` `include `` (#432), and [`` `undefineall ``](#undefineall). The line is read as code and
directive segments in order, so code is expanded with the macros in force
where it stands and keeps its source line and column:

- `` module top(...); `define USE_W `` defines `USE_W` for what follows. The
  macro text is the rest of the line and its `\` continuations.
- `` x = `W; `undef W y = `W; ``: only the first `` `W `` is expanded.
- `` module top(...); `include "body.svh" sub v (...); ``: the code before the
  `` `include ``, then the header, then the code behind it. IEEE 1800 §22.4
  allows only a comment there; the code is kept rather than dropped, also
  behind an `` `include `` or `` `undef `` that starts its line. So in
  `` `include "body.svh"; `` the `;` is code, as it is for a compiler.
- Several directives may share a line, except behind a `` `define ``, whose
  text they are.

A directive word behind `//`, in a `/* */` comment, in a string literal or in
an escaped identifier (`` \a`undef ``) is not a directive.

## Directives in the text of a macro

A macro's text may hold directives, and they are read **where the macro is
used**, as if its text stood there in place of the use (#433):

```systemverilog
`define PICK `ifdef A sub w (); `else sub u (); `endif
module top;
  `PICK      // -D A: w. -D B: u. No defines: u, and w at 0.6.
endmodule
```

- **The macro table is the one at the use**, not at the `` `define ``: a
  `` `define A `` between the two makes the use above take `w`, and `update`
  re-parses the file with the use when an earlier file starts or stops
  defining `A`. Names passed as arguments (`` `ifdef T `` with `T` a
  parameter), macros used inside a branch, and macros that only reach a
  conditional through another macro work the same.
- **Everything reads from the line of the use**, also a text continued over
  several lines with `\`.
- **A conditional may be left open or closed by the text**: after
  `` `define WHEN(T) `ifdef T ``, `` `WHEN(A) `` goes on into the source lines
  up to their `` `else `` / `` `endif ``. One that is never closed gets the
  usual `` unterminated `ifdef at end of file ``. A macro named in a branch
  that is skipped is not expanded, so an `` `endif `` in it does not end the
  skipping (Verilator, Icarus and slang agree); both-branches mode keeps the
  branch, and does read it.
- **`` `define `` and `` `undef `` act at the use.** The text of such a
  `` `define `` ends at the end of its line: one of the macro's own lines, or
  else the source line, so with `` `define SET `define X 1 `` the code behind
  `` `SET `` on its line becomes part of `X`, as in Verilator and slang. Put
  such a use on a line of its own.
- **`` `include `` splices the file at the use**, searched from the
  directory of the file with the use, and recorded as included by it.
- **`` `undefineall ``** acts at the use too.
- **Limits**: a macro is not expanded inside its own text, and at 64 nested
  macros the text is left as it is, with a warning.

A macro named in a comment or a string literal never has its directives
read. One named behind `//` whose text has several lines is left there as
written; before, all but the first of those lines came out as code.

## `undefineall

`` `undefineall `` (IEEE 1800 §22.5.3) undefines every macro that the sources
define up to there, in this file and in the ones before it in compile order,
as an `` `undef `` of each would (#538). Later files see none of them either.

The macros of the command line stay: those of `-D`, of `+define+` in a filelist
and of the configuration. Tools differ here. One that a source redefines has the
command line's text again behind the directive; one that a source undefined
with `` `undef `` stays undefined.

`` `resetall `` undefines no macro.

## Conditions: a name or an expression

`` `ifdef ``, `` `ifndef `` and `` `elsif `` take a macro name, or IEEE
1800-2023 §22.6's expression over macro names in parentheses (#453):

```systemverilog
`ifdef (USE_FIFO && !(SIM || FPGA))
  fifo u_fifo (.*);
`elsif (ASIC -> HAS_SRAM)
  sram_wrap u_ram (.*);
`endif
```

- **Operators**, tightest first: `!`, `&&`, `||`, then `->` (implies) and
  `<->` (both or neither), which associate to the right. A name is true when
  it is defined; its value does not matter (`-D A=0` defines `A`).
- **It may stand wherever a plain name may**: at the start of a line, behind
  code, in the text of a macro. It may hold comments and run over several
  lines. It ends with the `)` that closes it, and what follows on that line
  is code. One that a macro's text opens must close on the line of the use.
- **Macro arguments are substituted first**, as text: with
  `` `define PICK(X, Y) `ifdef (X && Y) ``, `` `PICK(A, B || C) `` tests
  `(A && B || C)`, that is `(A && B) || C`; write `` `PICK(A, (B || C)) `` for
  the other reading. A macro *used* in an expression (`` (`M && B) ``) is not
  expanded: the expression cannot be read.
- **With no defines** (see [Both-branches mode](#both-branches-mode)) an
  undefined name is open, a defined one is not. An expression that the
  defined names settle picks one branch, as a defined plain name does: once
  the source defines `A`, `(A || B)` is true and `(!A)` false whatever `B` is.
  Any other keeps the branches like an undefined name: the one with all open
  names undefined at full confidence, the others at 0.6. An `` `elsif ``
  that is settled as false is not kept. Each open name counts
  on its own wherever it stands: `(B || !B)` is open.
- **`update` tracks every name in it**, also one the others decide without:
  if an earlier file starts or stops defining `B`, a file with
  `` `ifdef (A && B) `` is re-parsed, whether or not `A` is defined.
- **One that cannot be read counts as false and warns**, `` `elsif `` too:
  `` top.sv:4: `ifdef (A && ): cannot read the condition (expected a macro
  name before ')'); it counts as false, so the `ifdef branch is skipped ``
  (with no defines: `is kept only as an alternative`). None of it is taken for
  code. One with no closing `)` ends with the line up to which it could be
  read. An expression without parentheses (`` `ifdef !A ``) warns the same
  way; in `` `ifdef A && B `` the condition is `A`, and the rest is code, as
  for a compiler.

## Directives in comments

Commented-out code stays out (#434). Inside a `/* */` comment, on whichever
line it was opened, no directive is read (conditionals, `` `define ``,
`` `undef ``, `` `include ``) and a macro name is no use of the macro. A
directive right behind the `*/` that ends such a comment is read. A `/*`
behind `//`, in a string literal or in an escaped identifier opens nothing.

- **Comments are found before conditionals are evaluated**, as IEEE 1800
  §22.6 asks of skipped text too: a `/*` in a branch that is skipped hides
  the `` `else `` / `` `endif `` behind it up to the `*/`.
- **A `` `define `` ends at the end of its line** (or of its last `\`
  continuation), also when a comment opened on that line goes on: the text
  behind the `*/` is code, not part of the macro.
- **A comment ends with its file.** If a header leaves one open, the
  includer goes on as code after the `` `include ``. The build names the line
  that opened it, in a header or in a source file:
  `open.svh:2: unterminated /* comment at end of file`.

## Macro names in strings

`` `NAME `` in a string literal is text, not a use of the macro (IEEE 1800
§22.5.1, #485): `` $display("see `URL") `` stays as written, whatever `URL` is,
also in the text of another macro and in a string that a `\` continues on the
next line. In macro quotes (`` `"x is `N`" `` in a macro's text) arguments and
macros are substituted. The path of an `` `include `` is the exception:
`` `include "`DIR/defs.svh" `` is expanded, though the standard does not ask for
it, as the header would be missing otherwise.

## Both-branches mode

When no defines are given at all, conditionals on undefined names emit
*both* branches: the side a define-less compile would select at full
confidence, the alternative at 0.6. This keeps `` `ifndef `` include guards
and default-`` `define `` fallbacks at full confidence while still seeing
code hidden behind feature flags.

A macro that is defined only in branches such a compile skips counts as
undefined when it is tested later (#493), in the same file or a later one, as a
name or in an expression:

```systemverilog
`ifdef FAST
`define NO_BODY
`endif
`ifndef NO_BODY   // read at full confidence: without defines, NO_BODY is not set
...
`else             // kept at 0.6: a build with FAST reads this side
...
`endif
```

- A `` `define `` in code that every compile reads settles the test, before
  or after the skipped one: only the side it selects is kept.
- Up to the end of the skipped branch that defines it, the macro is defined, so
  an include guard in there works as usual. A guarded header that a skipped
  branch includes first is read again where selected code includes it.
- An `` `undef `` in a skipped branch works the same way round: a later
  `` `ifdef `` selects its own side, and keeps the other at 0.6. So does an
  `` `undefineall ``, for every macro.

**A macro that another compile may not have is open, too (#755).** A compile without defines
reads this `` `define ``, but one with `SYNTHESIS` does not:

```systemverilog
`ifndef SYNTHESIS
`define USE_MODEL
`endif
`ifdef USE_MODEL  // read at full confidence
...
`else             // kept at 0.6: a build with SYNTHESIS reads this side
...
`endif
```

Only the first side is kept where every compile has the macro:

- behind its default (`` `ifndef W `define W 8 `endif ``), and behind a conditional whose
  branches all define it, up to an `` `else ``;
- behind an include guard without an `` `else ``, for all macros of the header. A guard macro
  given on the command line does not count;
- in the branch that defines it, and later in a branch of the same condition
  (`` `ifndef SYNTHESIS `` again), unless a source changed that condition's macro;
- if it was defined before, and the branch only gives it another text.

An `` `undef `` that another compile may not read leaves the test open as well. A build with
defines has one side of each conditional, so none of this concerns it.

**A use of a macro has the text a compile without defines gives it (#511).** A
`` `define `` or `` `undef `` in a branch such a compile skips does not change what
later code reads, in the same file or a later one:

```systemverilog
`define CAP_CLK clk_b
`ifdef FPGA
`define CAP_CLK clk_a             // holds up to the `endif
`endif
always_ff @(posedge `CAP_CLK) ... // clk_b
```

- Up to the end of the skipped branch that sets the macro, a use has that
  branch's text, or none behind its `` `undef ``.
- A macro that only skipped branches define keeps its text, the last one read:
  there is no other to choose from.
- So a problem that only the FPGA build has in shared code is found by building
  with `-D FPGA`.
- <a id="clock-macros"></a>**If such a macro picks a clock, a warning says so.** The
  crossings that only the other build has are not listed, as in the example above:

  ```text
  warning: 1 clock(s) are picked by a macro that has another text in another build:
  top.sv:5 (`CAP_CLK: clk_b here, clk_a with FPGA). The crossings that only the other
  build has are not listed; build with its defines (-D) to see them
  ```

  `build`, `update`, `query cdc`, `query rdc` and `query clock-domains` print it. It names
  the clock of a process, and a connection or an assignment that leads to a clock pin,
  also through other modules, gates and buffers, and one bit of a clock vector
  (`` ck[`IDX] ``). A macro for data, for `posedge`, for a reset or for a flop with
  another kind of reset gives none. Not looked at: a line that has a directive beside
  the code, and a macro that names the module of an instance.
- An index, range, width or parameter override that is written with such a macro
  (`` w[`IDX] ``, `` #(.I(`IDX)) ``) counts as unknown when clock crossings are told apart
  [bit by bit](analyses.md#vector-bits), so all bits are listed (#664). It does so wherever two
  compiles can have two texts of the macro, also if it is the branch read here that overrides an
  earlier text (`` `define IDX 0 ``, then `` `define IDX 1 `` under `` `ifndef FPGA ``, #771). Where
  all have the same, the macro is certain: in the branch that sets it, in a later branch of the
  same condition, and behind a `` `define `` that every compile reads. A macro that names a
  whole net (`` q <= `SRC; ``) keeps the text of a compile without defines.

A conditional may [share a line with
code](#directives-that-share-a-line-with-code) or with other directives
(#422): `` module top(...); `ifdef A sub w (); `else sub u
(); `endif `` is read as code and directive segments in order, in this mode
and with defines alike. Each kept segment keeps its source line and column,
so the selected `u` stays at full confidence next to the alternative `w`.
Directive text inside a string or a comment is not read (see
[Directives in comments](#directives-in-comments)). A `` `define `` takes the
rest of its line as its macro text, so a `` `endif `` after it on the same
line is part of the macro, not the end of the conditional. A conditional in
the text of a macro is evaluated at each use of the macro (see [Directives in
the text of a macro](#directives-in-the-text-of-a-macro)).

Keeping both branches can make text a compiler never sees (#408). A stub
branch that closes its module early, two alternative module headers, or
argument lists whose branches end differently put two `endmodule`s, two
headers or two lists side by side, which does not parse (port lists do,
[below](#ifdef-lists)); before, the build
reported a parse error a simulator does not, and lost what followed (a
module ended at the stub's `endmodule`). Two things now happen:

- **A warning names the branch.** When a branch a compile without defines
  skips opens or closes a design unit it does not close or open
  (`module` / `interface` / `package` / `program` / `checker` /
  `primitive` / `class` / `config` and their `end` keywords, outside
  comments and strings; `virtual interface`, `typedef class` and
  `extern module` open nothing), the build says so, with the conditional
  and its line:
  `` top.sv:4: `ifdef TB_STUB: both-branches mode keeps the `ifdef branch,
  which a compile without defines skips, and it closes a design unit it
  does not open (`endmodule` without `module`); pass the compile's defines
  (-D NAME or +define+NAME) to pick one branch ``. Whole units inside one
  branch (a module per alternative) are balanced and do not warn. A macro use
  counts as the text it stands for (#442), wherever the macro is defined:
  `` `END_STUB `` closes a module if it stands for `endmodule`, and a macro
  that stands for a whole module is balanced.
- **The conditionals that break the text fall back to select mode.** When
  the both-branches text of a file has parse errors, the build looks for the
  conditionals that cause them and reads those as a compile without defines
  does, keeping only the selected branch (#408). The other conditionals of
  the file keep every branch, with their 0.6 alternatives (#440). A warning
  names the conditionals read that way, the first error avoided, and the
  design units and instances that went with their skipped branches:
  `` top.sv: both-branches text does not parse (2 error(s): top.sv:12:
  syntax error near `u`); parsed the branches a compile without defines
  selects instead (`ifdef RING at top.sv:9); dropped with the skipped
  branches: instance u at top.sv:10; pass the compile's defines (-D NAME or
  +define+NAME) to choose the branches ``. Three conditionals and three
  dropped names are listed, then a count. The signals of a skipped branch are
  named, too, as their crossings may be missing (#737). A dropped name is one the
  both-branches text showed: what the parser lost there is not listed, nor
  is a design unit that the selected branch declares too. If the resulting
  text does not parse either, it has to be better (next).

A statement, process or connection with branches inside is first written once
per branch (#737); only what that does not make valid gets here.

The conditionals are found by trying (#440). The file is first parsed with
every conditional resolved to its selected branch, which shows the errors a
choice of branches can avoid. Then only the conditionals of the first kind of
warning are resolved, or those at or just before an avoidable error; and of
the ones that turn out to be enough, each that is not needed gets its branches
back. Where the text with every conditional resolved improves on the
both-branches one, the result is at least as good: no more errors, and every
design unit and instance that text has.

- An `` `ifdef `` / `` `elsif `` / `` `else `` chain is resolved as a whole. A
  nested conditional is resolved on its own, so the branch around it can stay.
- A conditional in a header, or in the text of a macro, is resolved wherever
  that line is read: at each `` `include `` of the header, and for a macro on
  the line that uses it.
- Of two conditionals that break the text only together, one is resolved.
- A conditional whose skipped branch only defines a macro counts too, when a
  use of the macro does not parse.
- A file is read again **at most 8 times**, whatever its size (a file with one
  conditional once, one with a single broken conditional usually twice). When
  that is not enough, a conditional may be resolved that need not be: a file
  with many broken conditionals, or a missing `end` reported far behind the
  conditional that causes it. A file whose both-branches text parses is not
  read again, and one whose errors are all in shared code once.

A file can also have a syntax error of its own, which neither text parses
(#441). A text with resolved conditionals then replaces the both-branches text
only if it strictly improves on it:

- it has fewer errors;
- each error left is on a source line where the both-branches text has one
  too, so none is new. Lines are compared, not messages: a header's line for
  text an `` `include `` brings in, the line of the use for a macro's text.
  An error of the both-branches text counts for every line the parser
  skipped there;
- every source line of shared code (outside the skipped branches) still
  declares as many design units and instances, so a parser that recovers
  differently from the error left does not lose any.

The errors left stay in the file's parse errors (`build -v`, `status
--errors`), and the warning gives their number and the first one, before the
names that were dropped:
`` ...; parsed the branches a compile without defines selects instead
(`ifdef TB_STUB at top.sv:4); 1 error(s) remain: top.sv:13: syntax error
near `assign =`; dropped with the skipped branches: instance s at top.sv:5;
pass the compile's defines ... ``.

Otherwise the both-branches result and its errors stay, and the warning says
what was wrong with the other text: `` top.sv: both-branches text does not
parse (3 error(s): top.sv:9: syntax error near `endmodule`); kept it, as the
branches a compile without defines selects parse no better (REASON) ``.
REASON is the number of errors when it is not smaller (`1 error(s) there`:
usually the error is in shared code, and no choice of branches avoids it),
`a new error there: ...`, or `it loses instance w at top.sv:19`; it is about
the text with every conditional resolved. A file whose only errors are in
shared code gets this warning too. If resolving every conditional adds an
error (a skipped branch defines a macro that shared code uses), some of them
may still be resolved.

<a id="unread-statements"></a>**A statement that the parser cannot read is not in the graph
(#774).** The nets that it writes have no driver there, so the crossings over them are missing.
The build names them, also in valid code that the grammar does not know:

    top.sv: a statement with a syntax error is not read, so crossings over these nets may be
    missing: y, q (top.sv:8), a at .i (top.sv:12)

`a at .i` is a net in a connection that was not read. `query cdc`, `query rdc`, `query
clock-domains` and `status --errors` repeat the warning, and `query cdc` does not say `no CDC
suspects found` then. A syntax error that takes nothing out of the graph (`y <= a & ;`) gives no
such warning. Where a `;` or an `end` is missing, two statements can be read as one; the warning
does not find every net of these. It covers SystemVerilog and Verilog, not VHDL.

Conditionals are resolved for one file (with its `` `include ``d headers
spliced in), the unit the preprocessor and the parser work on. Only the parsed
text changes: the file's macro definitions and macro uses stay the
both-branches ones, so later files see the same macro table, and its includes
stay too, so `update` re-parses the file when a header in a skipped branch
changes. Files whose both-branches text parses are unchanged, and so is every
build with defines.

The text used instead can include a header that the both-branches text does
not, such as `` `include `CFG_HDR `` when a skipped branch redefines `CFG_HDR`
(#484). Those includes are added to the file's: they have an `INCLUDES` edge
(`impact` finds the file from the header) and, when the header is missing, a
stub and the usual warning. Such a header is also still parsed on its own,
unlike other included headers, because later files see the macros it defines. A
header that only a text tried and *not* used includes has no edge, but `update`
re-parses the file when it changes, as the choice of text may change with it.

A port list whose branches both declare a port (`` `ifdef SYNTHESIS input
logic d, `else input logic d, input logic dbg, `endif ``) parses, but used to
declare `d` twice, the second copy one index later and every later port
shifted. The copy from the skipped branch now gives way to the other, and
the ports keep the indices a compile without defines gives them, also when
the branches list the ports in another order and when more than two branches
of an `` `elsif `` chain declare one. Two copies from skipped branches (a
chain with no selected copy) stay, as do two copies outside conditionals.

The same holds for a non-ANSI port (#444), of which one copy is always kept:

- **The header.** A name in the port lists of several branches
  (`` `ifdef SYNTHESIS d, `else d, dbg, `endif ``) is the selected branch's
  port, at full confidence. Without a selected copy the first one stays, at
  0.6.
- **The body.** Direction, type, range, dimensions and attributes come from
  the declarations a compile without defines reads, wherever the skipped ones
  stand: with `` `ifndef BIDIR input logic d; `else inout wire d; `endif ``,
  `d` is an `input logic`. A branch may write `output q; reg q;` where another
  writes `output reg q;`. Declarations in skipped branches count only when
  there are no others.

An ANSI port that leaves out its direction, or direction and type, continues
the port before it in the compile that reads it (#488), not simply the one
above it in the text. In

```systemverilog
module m (
  input logic a,
`ifdef DBG
  output logic dbg,
  dbg2,
`endif
  b
);
```

`dbg2` is an `output logic` and `b`, like `a`, an `input logic`. Behind an
`` `ifdef … `else … `endif `` the last port of the selected branch counts, and
in a skipped branch that starts without a direction the port before the
conditional. Conditions are compared as written, so two conditionals on `DBG`
go together, but not one on `(!DBG)` with the `` `else `` of one on `DBG`.

A port of an interface (`bus_if.m b`, `bus_if b`) has no direction and continues none (#542), nor
does a name behind it (`bus_if.m a, b`). `bus_if b` alone reads like a port of a `typedef`, which does
continue the direction: it is of an interface if the build has an interface of that name.

A port that only a skipped branch lists stays `conditional` at 0.6. It takes an
`index`, so the ports behind it have a higher one than a compile without defines
gives them. `index` is only the order of the list: an instance connected by
position does not bind by it alone.

**Connections by position (#487).** A connection list may have conditionals too.
Ports and connections are *conditional* when a compile without defines skips
the branch they stand in, and are matched like this:

1. The n-th unconditional connection binds to the n-th unconditional port, as in
   the compile.
2. A conditional connection binds, at 0.6, to its port in the compile that reads its
   branch (and defines no more than that takes), if the connections that both
   compiles have stay on their ports (#579).
3. Else it binds to a conditional port at the same place, at 0.6: one behind as
   many unconditional ports as there are unconditional connections before it.
   Several at one place are matched in order. If there is none, rule 2 holds all the
   same, provided that its compile has a port for each connection.
4. One that no rule gives a port binds to none, and so does one that repeats an
   unconditional connection on the same port. As with one connection too many,
   `port-map` and the graph show an edge to the module itself.

```systemverilog
module cap(                      cap u_cap(
`ifdef SCAN                      `ifdef SCAN
  input logic scan_en,             scan,       // scan_en, at 0.6
`endif                           `endif
  input logic clk,                 clk_b,      // clk, with or without the
  input logic d, ...);             a_q, ...);  // conditional on either side
```

`a_q` stands for `b_q` here, and binds to `d` as well, at 0.6. The branches may also
share the comma behind the `` `endif ``:

```systemverilog
cap u_cap(clk_b,
`ifdef X
  a_q                            // d, at 0.6: this crossing is listed too
`else
  b_q                            // d
`endif
  , q);
```

<a id="ifdef-parameters"></a>**Parameter overrides (#539).** An override of a skipped branch is at 0.6, by name
(`.W(4)`) as by position, and gives the parameter no value: that comes from the override
that a compile without defines reads, or else from the default. Only a parameter that
is itself declared in a skipped branch takes it. Whether the bit that a synchronizer module
picks by a parameter (`s <= d[K]`) is one bit (`n_flop`) is judged by that value, too.
**Which bits a unit reads or writes is judged by the values of all branches (#760)**, and by the
default if a compile may give no override. So a crossing that only the compile with the define has is
listed. Where such a value picks an element by a hierarchical name (`u[K].r`), or sets the range of an
instance array or generate loop that an SDC object names, it counts as not known.

<a id="ifdef-lists"></a>The same holds for the last connection of the list, whatever it ends with, and for branches
that write their connections differently (#735): one by name, one with `.*`, one by position.
Each connection has the port it has in the compile that reads it. The ports and the
parameters in the header of a module, interface or program, and parameter overrides
(`#(...)`), may have such branches, too:

```systemverilog
cap u_cap(
`ifdef X
  .c(ca), .*                     // this crossing is listed, `only_with` X
`else
  cb, b_q, q
`endif
  );
```

In other lists, such as the arguments of a function or its header, each branch needs a comma of
its own. Without one the file does not parse with all branches, and the build warns that
it read this list as a compile without defines does.

<a id="ifdef-clocks"></a>
**Branches that connect another net (#639, #640).** Two clocks on one port must not
become one net: that would hide every crossing between them. Nor must two signals:
a flop that reads one would get the crossings of the other. So the clock and reset
analysis runs once for the compile without defines, and once more for each other
choice of nets that the branches allow:

```systemverilog
cap u_cap(
`ifdef X
  .c(ca),                        // with X: a crossing cb -> ca
`else
  .c(cb),                        // without X: none
`endif
  .d(b_q), .q(q));
```

A net that branches drive differently is such a choice, too, if a clock or a reset comes
over it (#689): `assign k = ca;` in one branch and `assign k = cb;` in the other, also with
clock gates, dividers, declarations (`wire k = ca;`), gate primitives and instances, on
bits of a vector, and with copies, gates or buffers behind the net. Branches that all give
it the same clock are none: a clock gate that is written once for each library, as an
`assign` or as an instance, costs no further analysis.

`query cdc` and `query rdc` list what the compile without defines has, and what only
the others have, marked `[ifdef: with X]` (`only_with` in JSON) and at 0.6 at most.
A crossing that several of them have is listed once, with the fewest defines. If only some
instances of a module have it without defines, the entry of the other compile names those
that have it there only (#687). The
clock domains are those of the compile without defines. An SDC false path or clock
group is read in each choice, so it waives there what it waives in that compile. The
notes about SDC objects, the crossings and processes that are not analysed
(`clock_capped_count`, `ambiguous_processes`) and `cdc_analysis` cover all choices.

Each other compile costs about as much time as the clock summary of the design. At
most 8 are analysed. With more, or with more than 6 conditions,
the build warns, and names the instances or nets and the defines that are left out:

```text
`ifdef branches change the clock or reset of top.u_cap: the crossings with M8; M9 are
not analysed; build with -D to list them
```

Ports that carry no clock or reset count last. If their choices do not all fit into
the limit, no branch is left out, but not every combination is analysed: the skipped
branches are taken one by one, up to the limit; those still left share at most 3
analyses, each with one branch of every port. A path that needs the branches of two
ports, one after the other, or of a clock and a signal, gets analyses in which these
ports have all their branches at once. What only the shared analyses list is marked
`[ifdef: with a choice of X, Y, Z]`. Some of it may be in no real compile, and it names
one of the registers. Where a port has several branches at once, a `set_false_path`,
`set_case_analysis` or `[cdc] static` on one of its signals does not count, as it says
nothing of the others: such a row can stay listed although its own path is declared
safe. What is listed without a mark is of the compile without defines only, however
many branches there are.

A `.*` counts as a branch, too, where a port is connected by name in some compiles only: with
`` `ifdef X .c(ca), `endif .* ``, `c` is on `ca` with X, and on the `c` of the parent without (#720).

A name in a connection can mean another net in each compile, too: with
`` `ifdef X wire ck; ... `endif `` in a generate block, `.c(ck)` in that block is the inner
`ck` with X, and the outer one without. That is one more choice of nets, as if the branches
connected two nets (#476).

**Branches inside a statement (#737).** A branch need not hold whole statements. These are
read as if each branch held the whole statement, process or connection:

- a part of an expression: `` q <= `ifdef X a `else d `endif ; ``, the same in an `assign` or the
  value of a declared net, and in a condition: `` if (`ifdef X a `else en `endif) ``;
- the event of a process: `` always_ff @(posedge `ifdef X ca `else cb `endif) ``;
- the inside of a connection: `` .c(`ifdef X ca `else cb `endif) ``;
- the only statement of a process without `begin` and `end`: `always_comb`, then
  `` `ifdef X b = a; `else b = d; `endif ``;
- what stands in front of the ports of an instance (#763): its module, parameters, name or range,
  with or without the first ports: `` `ifdef X fast u ( `else slow u ( `endif .c(ck), .d(a)); ``.

`` `ifndef ``, `` `elsif ``, nested conditionals and several in one statement work the same way, up
to 8 choices of a statement whose text does not parse with all of them. A crossing over a net of an
`assign` or a connection has the mark (`only_with`); one over what only a skipped branch of a
process reads, or over its clock, is listed at 0.6 without it, as between `begin` and `end`.
The instances of #763 are listed as where each branch holds the whole instance: with no mark.

A branch may test the macro of a branch around it again, for example through a header that is
included there. The part that no compile reads (the inner `` `else `` of `` `ifdef X `ifdef X a
`else b `endif `endif ``) is left out of a statement. Whole statements in it, beside others, are
read like those of any branch. Behind an `` `undef X `` in the branch, the inner `` `else `` is the
part that a compile reads.

**A crossing that no compile has is not listed (#737).** If one flop is in the `` `ifdef X ``
branch and the other in the `` `else ``, no compile has both, whether the branch holds the clock of
the event or the whole process. The crossing is left out if that holds for every register that
launches it, and so is a reset crossing (`query rdc`). If a source of the build defines or
undefines `X` or has an `` `undefineall ``, or an included header is not found, `X` may be another in
each file. Then only two flops of one module exclude each other, and only if no file does that
behind a test of `X` (#755); other crossings stay. The branches of a net between the two flops, or
inside one of the processes, do not count, nor does which macro a source defines under which: with
`` `ifndef X `define Y `endif ``, a crossing between a branch of `X` and one of `Y` stays. So some
crossings that no compile has are listed, at 0.6.

**What is not followed.** In these places only the code that the compile without defines has is
read, for clocks as for data:

- what stands in front of the ports of an instance, if that is directly behind the label of a
  `case` generate item or a loop or `if` without `begin`, is a `bind`, or is of a gate (`and`, `or`);
- the range of a declaration, and part of the header of a design unit or subroutine;
- a statement with more than 8 choices.

The build then warns that the text with both branches does not parse. The warning names the signals
and clocks in the skipped branch, for each conditional, but no constants: `` crossings over signals
of the skipped branches are not listed: ca (`ifdef X at top.sv:7) ``. Pass the define (`-D`)
for these crossings.

Without a warning, the `` `else `` of an `` `ifdef Y `` is not read either if every compile has
[Y defined](#both-branches-mode) by a source. Nor does the analysis follow a clock that branches
change through the `` `define `` of its name or through two declarations of one module. Nothing says what a cell without contents
does with its clocks (a stub with ports only, or a cell that is not declared). Between it and
the other branches there is a choice only if none of their clocks goes into it. If another
file declares the cell with contents, these tell which clocks come through. Pass the define
(`-D`) for the crossings of all these.

Four cases need more than that:

- **More unconditional connections than unconditional ports.** A compile without
  defines rejects such an instance, so the design needs a define the build was
  not given. As many conditional ports as are missing then count as
  unconditional, the first ones first. If the list has more conditional ports
  than that, this is a guess: pass the define.
- **More conditional connections at a place than conditional ports.** Those that
  repeat an unconditional connection of the list (`` `ifdef SCAN clk, scan_clk,
  `else clk, `endif ``) bind to none first: `clk` is one port, however many
  branches declare it.
- **The whole instance, or the whole module, is in a skipped branch.** Its
  connections, or ports, count as unconditional here, except those that a
  second conditional inside it skips, in a compile that reads the branch.
- **A skipped branch moves the connections behind it.** Where they go in its compile
  is not in the graph: they keep the ports of a compile without defines.

**Blanks (#508).** A blank leaves its port open: `cap u_cap(, clk_b, a_q, q);`
is `cap u_cap(.en(), .clk(clk_b), .d(a_q), .q(q));`. It is a connection like
the others in the rules above, with an empty expression, and lint reports the
port as `open-port`. A blank that a compile without defines reads is
unconditional, whatever a skipped branch has in its place. A comma too many at
the end of the list (`cap u_cap(clk_b, a_q, q, );`) leaves a blank with no port,
which binds to none and moves no other connection.

**Attributes (#577).** `(* keep *)` in front of a connection is no part of its
expression, and one with nothing behind it (`cap u_cap(clk_b, (* keep *) , q);`)
stands at a blank. The attributes of connections are not in the graph.

Positional parameters (`#(8, 4)`) follow the same rules, but cannot be blank. Connections by name and
`.*`, and builds with defines, do not depend on any of this.

**Arguments of tasks and functions (#510).** A call binds its arguments by these
rules too, and an argument without a direction continues the one before it as an
ANSI port does, except that the first is an `input`:

```systemverilog
task automatic load(             load(d, valid, a_q);
  input logic x,                   // x
  output logic v,                  // v
`ifdef DBG
  input logic dbg,                 // no place of its own without defines
`endif
  q);                              // q, an output as v is: a_q is driven
```

A conditional argument of the call that finds no conditional one to bind to
stands for an unconditional one: `load(` `` `ifdef DBG 1'b0, `else d, `endif ``
`valid, a_q)` gives `x` twice. What either drives counts as driven. An argument
given by name goes to the one its branch declares. This holds for subroutines of
the module, the file and packages, also of another file (#284).

<a id="ifdef-subroutines"></a>
**Tasks and functions that several branches declare (#575).** A call means each of
them:

```systemverilog
`ifdef FPGA
  task load(input logic i, output logic o);  o = i;  endtask
`else
  task load(output logic o, input logic i);  o = i;  endtask
`endif
  always_ff @(posedge ca) load(m, d);        // drives m, reads d;
                                             // at 0.6: drives d, reads m
```

- What the declaration of a compile without defines reads and writes counts in full,
  wherever it stands in the text. A call inside an `` `ifdef `` means the one that the
  same compile has.
- What only the others do is at 0.6, as other code of a skipped branch. So is a crossing
  that needs it; it does not say which define. A declaration that the branch of the call
  rules out does not count.
- If the only declaration is in a skipped branch, the code needs its define, and the
  declaration counts in full.
- The branch may also be around the package, its `import`, or a declaration in the module
  that hides that of a package.
- Whether a crossing is synchronized is judged on the code of all declarations, as for
  `` `ifdef `` branches inside a process: a stage that only one of them has counts, and
  logic that only one of them has can disqualify the synchronizer of the other.
- Of two declarations in a module that no `` `ifdef `` tells apart the first counts. Of two
  in the file, or in packages that are both imported with `*`, each counts at 0.6 (#576).

## `hdl-kgraph.toml`

Repeatable inputs can live in an `hdl-kgraph.toml` at the build root
(found automatically from `SOURCE` upward; CLI flags win):

```toml
[build]
filelists = ["sim/tb.f"]
defines   = ["SYNTHESIS", "WIDTH=8"]
incdirs   = ["include"]        # searched before auto-discovered source dirs
auto_incdirs = true            # default; false = explicit incdirs only
exclude   = ["vendor/*"]
top       = ["soc_top"]  # intended tops; lint's dead-module exempts them

[vhdl.libraries]
work = "src/vhdl"        # or: hdl-kgraph build --lib work=./src/vhdl

[cdc]                    # mode nets, tied like SDC set_case_analysis 0
static = ["u_dft_ctrl/scan_mode_o"]   # get_nets patterns (see analyses.md);
# a net in a generate block is named with it: "u/gg.a_en", "lp[*].en" (#476)
# clock nets that are one domain in this build (a PLL stub, a tied clock mux);
# groups of the same patterns (see analyses.md); an SDC divide-by-1 or
# -combinational create_generated_clock adds its own group (#250). This one
# is right for a PLL stub in functional mode only, not for a real-PLL build
# or scan mode (analyses.md, #251)
same_clock = [["clk_i", "u_pll_sub/ref_clk_o", "u_pll_sub/core_clk"]]
# a static or same_clock name (or an SDC set_case_analysis object) that
# matches no net is a build warning, never silently ignored (#254)
# what SDC set_clock_groups and clock-to-clock set_false_path suppress (#276):
# "synchronized" (default) only the crossings with a recognized synchronizer,
# the unsynchronized ones stay listed with declared_async: true; "all" every
# one, as before #276. A set_false_path on a net or pin suppresses either way
async_groups = "synchronized"
# registers that are stable while another clock reads them (a configuration
# register written rarely): the same patterns as static, but nothing is tied;
# their own unsynchronized crossings are listed with quasi_static: true and not
# counted as unsynchronized (#827)
quasi_static = ["u_regs/cfg_mode_q"]
# library clock cells with no body that pass a clock from one pin to another
# (an ICG, a clock buffer): the output pin's net joins the input pin's clock
# domain; cell is a glob on the module name, the pins connect by name (#819)
clock_cells = [{ cell = "ICG_*", clock_in = "CK", clock_out = "Q" }]

[rdc]
# reset pairs: asserting the first always asserts the second, so a data path
# from a flop under the first to one of the same clock under the second is no
# reset-domain crossing; the same patterns as [cdc] same_clock (#823)
implies = [["rst_a_n", "rst_b_n"]]

[sdc]                    # default SDC hierarchy separator (default "/", #373)
hierarchy_separator = "/"

[[lint.waivers]]         # acknowledge a known lint finding (see analyses.md)
check  = "open-port"
name   = "soc_top.u_dbg"
reason = "debug port, tied off"
```

Use `--config PATH` to point at a specific file or `--no-config` to ignore
any config.

## Diagnostics: is the graph trustworthy?

Files with syntax errors still yield partial results; the build reports the
parse-error count. To judge whether the graph is trustworthy on real RTL,
`build`/`update`/`watch` take `-v/--verbose`: pipeline stages as they run,
per-file parse-error counts, and the full preprocessor warnings (unresolved
`` `include``s with the search path, malformed `` `define``s, ...). The same
diagnostics are persisted with the build, so

```bash
hdl-kgraph status --errors
```

lists them per file after the fact — including files that were skipped,
with reasons. It also repeats the build warnings for `[cdc] static` /
`same_clock` names and SDC `set_case_analysis` objects that match no net
(#254, see [analyses](analyses.md)); those lines are text only, not in
`--json`.
