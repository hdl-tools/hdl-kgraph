"""The nets of a statement that the parser cannot read are named (#774)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.parser.dropped_statements import NOTE
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.query import GraphQuery
from hdl_kgraph.storage.sqlite_store import SqliteStore

_DESIGN = """module sub (input logic i, output logic o);
  assign o = i;
endmodule
module top (input logic ca, cb, d, output logic q);
  logic a, b, y;
  logic [1:0] v;
  always_ff @(posedge ca) begin a <= d; b <= d; end
  {}
  always_ff @(posedge cb) q <= y;
endmodule
"""


def _build(root: Path, statement: str) -> list[str]:
    """What the warning names, behind its fixed text."""
    (root / "top.sv").write_text(_DESIGN.format(statement))
    run_build(root)
    return _named(root)


def _named(root: Path) -> list[str]:
    warnings = SqliteStore(default_db_path(root)).load_file_warnings().get("top.sv", [])
    return [w.partition(NOTE)[2] for w in warnings if NOTE in w]


@pytest.mark.parametrize(
    ("statement", "named"),
    [
        # The error goes on into the next process, whose net is lost, too.
        ("assign y = ({v[1], a} == );", "y, q (top.sv:8)"),
        ("assign {y, v[0]} = {a, d, };", "y, v, q (top.sv:8)"),
        ("always_comb y = a", "y, q (top.sv:8)"),
        ("always_comb begin y = a; v = {a,; end", "v (top.sv:8)"),
        ("assign y = a; assign v = {a, a} };", "v (top.sv:8)"),
        ("assign y = a b;", "b (top.sv:8)"),
        # An instance: the connection that is missing.
        ("sub u (.i(a) .o(y));", "a at .i (top.sv:8)"),
        ("sub u (a y);", "y at u (top.sv:8)"),
        # A process without its clock.
        ("always_ff @(posedge ca y <= a;", "y, a (top.sv:8)"),
    ],
)
def test_the_nets_of_a_dropped_statement(tmp_path: Path, statement: str, named: str) -> None:
    assert _build(tmp_path, statement) == [named]
    for command in (["query", "cdc"], ["query", "rdc"], ["query", "clock-domains"]):
        shown = CliRunner().invoke(main, [*command, "--db", str(default_db_path(tmp_path))])
        assert shown.exit_code == 0
        assert f"warning: top.sv: {NOTE}{named}" in shown.output
        assert "no CDC suspects found" not in shown.output
    payload = GraphQuery(default_db_path(tmp_path)).clock_domains()
    assert payload["unread_statements"] == [f"top.sv: {NOTE}{named}"]
    assert payload["unread_statement_count"] == 1


@pytest.mark.parametrize(
    "statement",
    [
        "assign y = (a & );",
        "assign y = (a | b));",
        "sub u (.i(a), .o(y);",
        "sub u (.i(a), .o(y))",
        "always_ff @(posedge ca) y <= a & ;",
        "always_ff @(posedge ca) if (a) y <= d; else else y <= b;",
        "sub u (.i(a), .o(y));",
        "logic [1: w; assign y = a;",
        # No net at all.
        "assign y = a; assign = ;",
        "assign y = a; initial begin if (end) else; end",
    ],
)
def test_a_statement_that_was_read_is_not_named(tmp_path: Path, statement: str) -> None:
    assert _build(tmp_path, statement) == []
    payload = GraphQuery(default_db_path(tmp_path)).clock_domains()
    assert {row["signal_name"] for row in payload["cdc_suspects"]} & {"y", "o"}
    assert "unread_statements" not in payload


def test_update_equals_build(tmp_path: Path) -> None:
    good, bad = "assign y = a;", "assign y = ({v[1], a} == );"
    assert _build(tmp_path, good) == []
    for statement, named in ((bad, ["y, q (top.sv:8)"]), (good, [])):
        (tmp_path / "top.sv").write_text(_DESIGN.format(statement))
        run_update(tmp_path)
        assert _named(tmp_path) == named
        updated = GraphQuery(default_db_path(tmp_path)).clock_domains()
        run_build(tmp_path)
        built = GraphQuery(default_db_path(tmp_path)).clock_domains()
        assert json.dumps(updated) == json.dumps(built)


def test_an_update_of_another_file_keeps_the_warning(tmp_path: Path) -> None:
    (tmp_path / "other.sv").write_text("module other; endmodule\n")
    named = _build(tmp_path, "assign y = ({v[1], a} == );")
    (tmp_path / "other.sv").write_text("module other2; endmodule\n")
    run_update(tmp_path)
    assert _named(tmp_path) == named == ["y, q (top.sv:8)"]


def test_the_list_is_short(tmp_path: Path) -> None:
    nets = ", ".join(f"n{i}" for i in range(5))
    named = _build(tmp_path, f"logic {nets}; assign {{{nets}}} = {{a, }};")
    assert named == ["n0, n1, n2 and 2 more (top.sv:8)"]
