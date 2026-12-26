"""The warning for a clock that a macro picks, if another build has another text of it.

A use of a macro stands for the text of a compile without defines (#511), so a crossing
that only another build has is not listed. The build and the queries of crossings say so.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.parser.clock_macros import describe
from hdl_kgraph.pipeline import BuildOptions, default_db_path, run_build, run_update
from hdl_kgraph.storage.query import GraphQuery

_CELLS = """module rd(input ck, rst, d, output logic q);
  always_ff @(posedge ck or negedge rst) if (!rst) q <= 0; else q <= d;
endmodule
module mid(input c, d, output q); rd r(c, 1'b1, d, q); endmodule
module icg(input ck, en, output gck); assign gck = ck & en; endmodule
"""
_TOP = """module top(input ca, cb, rst, r2, i, output logic o);
  logic a; wire [1:0] ck; wire w, k; assign ck = {ca, cb};
  always_ff @(posedge ca) a <= i;
"""
_READ = "always_ff @(posedge w) o <= a;"


def _macro(here: str, fpga: str) -> str:
    return f"`define M {here}\n`ifdef FPGA\n`define M {fpga}\n`endif\n"


def _found(root: Path, options: BuildOptions | None = None) -> list[tuple[str, str, str, str]]:
    report = run_build(root, options=options)
    assert not report.parse_error_count
    payload = GraphQuery(default_db_path(root)).clock_domains()
    found = payload.get("macro_clocks", [])
    assert payload.get("macro_clock_count", 0) == len(found)
    warned = [w for w in report.warnings if "picked by a macro" in w]
    assert warned == ([describe(found, len(found))] if found else [])
    return [(e["macro"], e["clock"], e["other"], e["compiles"]) for e in found]


def _design(root: Path, macros: str, body: str) -> None:
    (root / "top.sv").write_text(f"{macros}{_CELLS}{_TOP}  {body}\nendmodule\n")


_CLOCKS = _macro("cb", "ca")
_CB_CA = [("M", "cb", "ca", "with FPGA")]


@pytest.mark.parametrize(
    "body",
    [
        "always_ff @(posedge `M) o <= a;",
        "always_ff @(posedge `M or negedge rst) if (!rst) o <= 0; else o <= a;",
        "for (genvar g = 0; g < 2; g++) begin : l logic y; always_ff @(posedge `M) y <= a; end",
        "rd u(.ck(`M), .rst(rst), .d(a), .q(o));",
        "rd u(`M, rst, a, o);",
        "rd u(\n  .ck(\n    `M\n  ),\n  .rst(rst), .d(a), .q(o));",
        "mid u(.c(`M), .d(a), .q(o));",
        f"icg g(`M, rst, w); {_READ}",
        f"icg h(`M, rst, k); icg g(k, rst, w); {_READ}",
        f"assign w = `M; {_READ}",
        f"assign w = i ? `M : ck[0]; {_READ}",
        f"buf g(w, `M); {_READ}",
        "logic x; always_comb x = `M; always_ff @(posedge x) o <= a;",
        "`ifdef X\n  always_ff @(posedge `M) o <= a;\n`endif",
        # The graph has cb here, the text of a compile without defines (#511).
        "`ifdef FPGA\n  always_ff @(posedge `M) o <= a;\n`endif",
    ],
)
def test_a_macro_names_the_clock(tmp_path: Path, body: str) -> None:
    _design(tmp_path, _CLOCKS, body)
    assert _found(tmp_path) == _CB_CA


@pytest.mark.parametrize(
    ("macros", "body", "expected"),
    [
        (
            _macro("0", "1"),
            "always_ff @(posedge ck[`M]) o <= a;",
            ("M", "ck[0]", "ck[1]", "with FPGA"),
        ),
        (
            _macro("0", "1"),
            "rd u(.ck(ck[`M]), .rst(rst), .d(a), .q(o));",
            ("M", "ck[0]", "ck[1]", "with FPGA"),
        ),
        (
            _macro("1'b0", "ca"),
            "rd u(.ck(`M), .rst(rst), .d(a), .q(o));",
            ("M", "1'b0", "ca", "with FPGA"),
        ),
        (
            _macro("@(posedge cb)", "@(posedge ca)"),
            "always_ff `M o <= a;",
            ("M", "cb", "ca", "with FPGA"),
        ),
        (
            "`ifndef ASIC\n`define M cb\n`else\n`define M ca\n`endif\n",
            "always_ff @(posedge `M) o <= a;",
            ("M", "cb", "ca", "with ASIC"),
        ),
        (
            "`define N cb\n`ifdef FPGA\n`define N ca\n`endif\n`define M `N\n",
            "always_ff @(posedge `M) o <= a;",
            ("N", "cb", "ca", "with FPGA"),
        ),
        (
            "`ifdef FPGA\n`define M(q, d) \\\n  always_ff @(posedge ca) \\\n    q <= d;\n`else\n"
            "`define M(q, d) always_ff @(posedge cb) q <= d;\n`endif\n",
            "`M(o, a)",
            ("M", "cb", "ca", "with FPGA"),
        ),
    ],
)
def test_other_texts_of_a_macro(
    tmp_path: Path, macros: str, body: str, expected: tuple[str, str, str, str]
) -> None:
    _design(tmp_path, macros, body)
    assert _found(tmp_path) == [expected]


@pytest.mark.parametrize(
    ("macros", "body"),
    [
        (_macro("posedge", "negedge"), "always_ff @(`M cb) o <= a;"),
        (
            _macro("rst", "r2"),
            "always_ff @(posedge cb or negedge `M) if (!`M) o <= 0; else o <= a;",
        ),
        (_macro("a", "i"), "always_ff @(posedge cb) o <= `M;"),
        (_macro("a", "i"), "rd u(.ck(cb), .rst(rst), .d(`M), .q(o));"),
        (_macro("rst", "r2"), "rd u(.ck(cb), .rst(`M), .d(a), .q(o));"),
        (_macro("a", "i"), "assign w = `M; always_ff @(posedge cb) o <= w;"),
        # One cell for data, another of its kind for a clock.
        (
            _macro("a", "i"),
            "icg g(`M, rst, w); icg h(cb, rst, k); always_ff @(posedge k) o <= w;",
        ),
        # One flop with a synchronous and with an asynchronous reset.
        (
            "`ifdef FPGA\n`define M(q, d) always_ff @(posedge cb) if (!rst) q <= 0; else q <= d;\n"
            "`else\n`define M(q, d) always_ff @(posedge cb or negedge rst) if (!rst) q <= 0;"
            " else q <= d;\n`endif\n",
            "`M(o, a)",
        ),
        (_macro("cb", "cb"), "always_ff @(posedge `M) o <= a;"),
        ("`ifndef M\n`define M cb\n`endif\n", "always_ff @(posedge `M) o <= a;"),
        (_CLOCKS, "`ifndef FPGA\n  always_ff @(posedge `M) o <= a;\n`endif"),
        (_CLOCKS, "always_ff @(posedge cb /* `M */) o <= a; // `M"),
    ],
)
def test_no_other_clock(tmp_path: Path, macros: str, body: str) -> None:
    _design(tmp_path, macros, body)
    assert _found(tmp_path) == []


def test_each_build_with_another_text(tmp_path: Path) -> None:
    macros = "`ifdef A\n`define M ca\n`elsif B\n`define M ck\n`else\n`define M cb\n`endif\n"
    _design(tmp_path, macros, "always_ff @(posedge `M) o <= a;")
    assert _found(tmp_path) == [
        ("M", "cb", "ca", "with A"),
        ("M", "cb", "ck", "without A and with B"),
    ]


def test_a_build_with_defines_reads_one_text(tmp_path: Path) -> None:
    _design(tmp_path, _CLOCKS, "always_ff @(posedge `M) o <= a;")
    assert _found(tmp_path, BuildOptions(defines={"FPGA": ""})) == []


def test_the_text_that_no_reading_of_both_branches_gives(tmp_path: Path) -> None:
    """The branches do not parse side by side, so the file is read without FPGA's."""
    body = "always_ff @(posedge `M)\n`ifdef FPGA\n  begin\n`else\n  begin\n`endif\n  o <= a; end"
    _design(tmp_path, _CLOCKS, body)
    assert _found(tmp_path) == _CB_CA


def test_update_after_a_change_of_the_header(tmp_path: Path) -> None:
    _design(tmp_path, '`include "clocks.svh"\n', "always_ff @(posedge `M) o <= a;")
    for macros, expected in [
        (_macro("cb", "cb"), []),
        (_CLOCKS, _CB_CA),
        (_macro("cb", "ck"), [("M", "cb", "ck", "with FPGA")]),
        ("`define M cb\n", []),
    ]:
        (tmp_path / "clocks.svh").write_text(macros)
        if default_db_path(tmp_path).exists():
            report = run_update(tmp_path)
            payload = GraphQuery(default_db_path(tmp_path)).clock_domains()
            updated = payload.get("macro_clocks", [])
            assert [
                (e["macro"], e["clock"], e["other"], e["compiles"]) for e in updated
            ] == expected
            assert any("picked by a macro" in w for w in report.build.warnings) == bool(expected)
        assert _found(tmp_path) == expected


def test_the_queries_repeat_the_warning(tmp_path: Path) -> None:
    lines = "\n".join(f"  logic y{n}; always_ff @(posedge `M) y{n} <= a;" for n in range(7))
    _design(tmp_path, _CLOCKS, lines)
    run_build(tmp_path)
    db = str(default_db_path(tmp_path))
    for name in ("cdc", "rdc", "clock-domains"):
        result = CliRunner().invoke(main, ["query", name, "--db", db])
        assert result.exit_code == 0, result.output
        assert "warning: 7 clock(s) are picked by a macro" in result.output
        assert "(`M: cb here, ca with FPGA)" in result.output
        assert ", 2 more." in result.output
