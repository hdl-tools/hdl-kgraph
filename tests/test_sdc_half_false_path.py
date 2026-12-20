"""``set_false_path -setup`` / ``-hold`` (and ``-rise`` / ``-fall``) alone (#280).

A false path that names only one timing check leaves the other one timed, so
it is no waiver: it neither suppresses a crossing nor declares its clocks
asynchronous (``declared_async``, #276), in the CDC report and the RDC view.
Both flags of a pair together make a full false path, as before. Each such
command is counted in one warning per file, so the user sees it was read.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.parser.tcl import SdcParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_half_false_path"
_CLOCKS = (
    "create_clock -name ca -period 10.0 [get_ports clk_a]\n"
    "create_clock -name cb -period 7.0 [get_ports clk_b]\n"
)


def _built(tmp_path: Path, files: dict[str, str]) -> dict[str, Any]:
    """The clock payload of *files*, checked NetworkX == stored == SQL."""
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    run_build(tmp_path, options=BuildOptions())
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload


def _hfp(tmp_path: Path, fixtures_dir: Path, sdc: str) -> dict[str, Any]:
    return _built(tmp_path, {"hfp.sv": (fixtures_dir / _DIR / "hfp.sv").read_text(), "c.sdc": sdc})


def _listed(payload: dict[str, Any]) -> dict[str, bool]:
    """signal -> ``declared_async`` of the listed CDC suspects."""
    return {e["signal_name"]: e.get("declared_async", False) for e in payload["cdc_suspects"]}


@pytest.mark.parametrize(
    ("line", "listed"),
    [
        ("", {"a_q": False, "b_q": False, "c_q": False}),
        ("set_false_path -through [get_nets a_q]\n", {"b_q": False, "c_q": False}),
        # The issue's rows: a hold-only false path waives nothing...
        (
            "set_false_path -hold -through [get_nets a_q]\n",
            {"a_q": False, "b_q": False, "c_q": False},
        ),
        ("set_false_path -setup -to [get_nets a_q]\n", {"a_q": False, "b_q": False, "c_q": False}),
        # ...nor declares the clocks asynchronous.
        (
            "set_false_path -hold -from [get_clocks ca] -to [get_clocks cb]\n",
            {"a_q": False, "b_q": False, "c_q": False},
        ),
        (
            "set_false_path -from [get_clocks ca] -to [get_clocks cb]\n",
            {"a_q": True, "b_q": True, "c_q": True},
        ),
        # One transition only: the other is still timed.
        (
            "set_false_path -fall -through [get_nets a_q]\n",
            {"a_q": False, "b_q": False, "c_q": False},
        ),
        # Both flags of a pair: a full false path.
        ("set_false_path -hold -setup -through [get_nets a_q]\n", {"b_q": False, "c_q": False}),
        ("set_false_path -rise -fall -through [get_nets a_q]\n", {"b_q": False, "c_q": False}),
        # A -rise_from object alone covers one edge only (#297).
        (
            "set_false_path -rise_from [get_nets a_q]\n",
            {"a_q": False, "b_q": False, "c_q": False},
        ),
    ],
    ids=[
        "none",
        "through",
        "hold-through",
        "setup-to",
        "hold-clocks",
        "clocks",
        "fall-through",
        "setup-hold",
        "rise-fall",
        "rise-from",
    ],
)
def test_half_false_paths_waive_nothing(
    tmp_path: Path, fixtures_dir: Path, line: str, listed: dict[str, bool]
) -> None:
    assert _listed(_hfp(tmp_path, fixtures_dir, _CLOCKS + line)) == listed


def test_fixture_half_and_full(tmp_path: Path, fixtures_dir: Path) -> None:
    half = _hfp(tmp_path / "half", fixtures_dir, (fixtures_dir / _DIR / "half.sdc").read_text())
    assert _listed(half) == {"a_q": False, "b_q": False, "c_q": False}
    assert "cdc_suppressed_count" not in half or half["cdc_suppressed_count"] == 0
    full = _hfp(tmp_path / "full", fixtures_dir, (fixtures_dir / _DIR / "full.sdc").read_text())
    assert _listed(full) == {"c_q": True}
    assert full["cdc_suppressed_count"] == 2


def test_parser_stores_the_half_and_warns_once() -> None:
    ir = SdcParser().parse(
        Path("c.sdc"),
        "set_false_path -hold -from [get_ports clk_i] -to [all_outputs]\n"
        "set_false_path -setup -through [get_nets a]\n"
        "set_false_path -setup -hold -through [get_nets b]\n"
        "set_false_path -rise -through [get_nets c]\n"
        "set_false_path -through [get_nets d]\n"
        "set_multicycle_path 2 -setup -to [get_nets e]\n",
    )
    halves = [
        (n.attrs.get("check"), n.attrs.get("transition"))
        for n in ir.nodes
        if n.attrs.get("set_type") == "false_path"
    ]
    assert halves == [("hold", None), ("setup", None), (None, None), (None, "rise"), (None, None)]
    full = next(
        n
        for n in ir.nodes
        if n.attrs.get("set_type") == "false_path" and "b" in n.attrs.get("through", [])
    )
    assert "check" not in full.attrs  # a full false path stores what it did
    multicycle = next(n for n in ir.nodes if n.attrs.get("set_type") == "multicycle_path")
    assert "check" not in multicycle.attrs
    assert ir.warnings == [
        "c.sdc: 3 set_false_path command(s) with only one of -setup/-hold or -rise/-fall, "
        "or with an object named only by -rise_* or only by -fall_* options (line 1, 2, 4); "
        "the other check, transition or edge is still timed, so they waive no crossing "
        "(false paths on the same objects that together cover both do)"
    ]


def test_full_false_paths_do_not_warn() -> None:
    ir = SdcParser().parse(
        Path("c.sdc"),
        "set_false_path -through [get_nets d]\nset_false_path -hold -setup -to [get_nets e]\n",
    )
    assert ir.warnings == []


def test_waiving_false_path() -> None:
    assert clocks.waiving_false_path({"set_type": "false_path"})
    assert not clocks.waiving_false_path({"set_type": "false_path", "check": "hold"})
    assert not clocks.waiving_false_path({"set_type": "false_path", "transition": "fall"})
    assert not clocks.waiving_false_path({"set_type": "multicycle_path"})


def test_rdc_hold_only_clock_false_path(tmp_path: Path, fixtures_dir: Path) -> None:
    """A hold-only clock-to-clock false path does not mark the clk_c -> clk_d
    reset-domain crossing ``declared_async``; the clock groups still do."""
    files = {
        name: (fixtures_dir / src).read_text()
        for name, src in (("sdc_top.sv", "rdc_sync/sdc_top.sv"), ("c.sdc", f"{_DIR}/rdc_half.sdc"))
    }
    payload = _built(tmp_path, files)
    plain, marked = payload["rdc_crossings"]
    assert "declared_async" not in plain
    assert plain["reset_domains"] == ["clk_c", "clk_d", "clk_f"]
    assert marked["declared_async"] is True
    assert marked["reset_domains"] == ["clk_b"]


_RESET = """
module t(input logic clk_a, clk_b, req, m1, input logic [7:0] d, output logic [7:0] q);
  logic soft_q, w1, core_rst_n;
  always_ff @(posedge clk_a) soft_q <= req;
  assign w1 = soft_q & m1;
  assign core_rst_n = w1 & req;
  always_ff @(posedge clk_b) if (!core_rst_n) q <= 0; else q <= d;
endmodule
"""


def test_rdc_hold_only_reset_false_path(tmp_path: Path) -> None:
    """A hold-only false path on the reset net suppresses no RDC crossing."""
    waived = _built(
        tmp_path / "w", {"t.sv": _RESET, "t.sdc": "set_false_path -to [get_nets core_rst_n]\n"}
    )
    assert "rdc_crossings" not in waived
    assert waived["rdc_suppressed_count"] == 1
    half = _built(
        tmp_path / "h",
        {"t.sv": _RESET, "t.sdc": "set_false_path -hold -to [get_nets core_rst_n]\n"},
    )
    assert len(half["rdc_crossings"]) == 1
    assert "rdc_suppressed_count" not in half
