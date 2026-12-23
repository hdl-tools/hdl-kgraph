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

## Both-branches mode

When no defines are given at all, conditionals on undefined names emit
*both* branches: the side a define-less compile would select at full
confidence, the alternative at 0.6. This keeps `` `ifndef `` include guards
and default-`` `define `` fallbacks at full confidence while still seeing
code hidden behind feature flags.

One kind of alternative is not emitted: a branch whose design-unit
keywords (`module`/`endmodule`, `interface`, `program`, `package`,
`primitive`, `config`, `checker`) do not balance inside it. A stub that
ends the module early, or a second `module` header for the same body,
would otherwise give the unit two of something only one compile ever sees,
and it would stop parsing. The build warns for each one:

```
top.v:11: `ifdef TB_STUB branch not emitted in both-branches mode: its `endmodule` has no match inside the branch; pass the compile's defines (-D) to choose a branch
```

The branch's `` `define ``s and `` `include ``s still count. To read the
design the way your simulator compiles it, pass the same defines
(`-D`/`+define+`); that turns both-branches mode off.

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

[cdc]                    # quasi-static nets, tied like SDC set_case_analysis
static = ["u_dft_ctrl/scan_mode_o"]   # get_nets patterns (see analyses.md)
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
