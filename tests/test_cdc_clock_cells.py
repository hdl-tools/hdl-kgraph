"""#819: ``[cdc] clock_cells`` declares library clock cells with no body.

An ICG instance of a cell with no model (``ICG_CELL u (.CK(clk), ..., .Q(gclk))``)
made ``gclk`` a clock domain of its own, so a ``clk`` flop read by a ``gclk``
flop was listed as a crossing. #216 joins a gate only on structure, never on a
name; the declaration says which pin passes the clock to which.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

ICG = ("ICG_*", "CK", "Q")


@pytest.fixture
def built(tmp_path: Path, fixtures_dir: Path) -> Path:
    src = fixtures_dir / "cdc_clock_cells" / "top.sv"
    (tmp_path / "top.sv").write_text(src.read_text())
    run_build(tmp_path)
    return default_db_path(tmp_path)


def _payload(db: Path, cells: list[clocks.ClockCell]) -> dict[str, Any]:
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.clock_summary(graph, clock_cells=cells)
    with sqlite3.connect(db) as conn:
        assert clock_summary_sql(conn, clock_cells=cells) == oracle  # NetworkX == SQL
    return oracle


def _rows(payload: dict[str, Any]) -> list[tuple[str, str]]:
    return sorted((s["driver_domain"], s["reader_domain"]) for s in payload["cdc_suspects"])


def _gated(payload: dict[str, Any]) -> dict[str, list[tuple[str, str]]]:
    return {
        d["clock"]: [(x["clock"], x["via"]) for x in d.get("gated", [])] for d in payload["domains"]
    }


def test_without_the_declaration_every_cell_output_is_a_domain(built: Path) -> None:
    payload = _payload(built, [])
    assert _rows(payload) == [("c", "gclk"), ("c", "hclk"), ("c", "k"), ("c", "oclk")]
    assert all(not gated for gated in _gated(payload).values())


def test_a_declared_cell_passes_its_input_clock(built: Path) -> None:
    payload = _payload(built, [ICG])
    # u_icg and u_gen (in a generate block) join clk; u_pos binds its pins by
    # position to a cell with no body, and OTHER_CELL is not declared.
    assert _rows(payload) == [("c", "k"), ("c", "oclk")]
    gated = _gated(payload)
    assert gated["clk"] == [("gclk", "top.u_icg"), ("hclk", "top.u_gen")]
    assert gated["k"] == [] and gated["oclk"] == []
    assert not [u for u in payload.get("unmatched_names", []) if u["source"] == "clock_cells"]


def test_a_pattern_that_passes_no_clock_warns(built: Path) -> None:
    payload = _payload(built, [("ICG_*", "CK", "Z"), ("NOPE_*", "A", "Z")])
    assert _rows(payload) == [("c", "gclk"), ("c", "hclk"), ("c", "k"), ("c", "oclk")]
    assert [u for u in payload["unmatched_names"] if u["source"] == "clock_cells"] == [
        {
            "source": "clock_cells",
            "name": "ICG_*",
            "clock_in": "CK",
            "clock_out": "Z",
            "instances": 3,
        },
        {
            "source": "clock_cells",
            "name": "NOPE_*",
            "clock_in": "A",
            "clock_out": "Z",
            "instances": 0,
        },
    ]
    assert [line for line in clocks.unmatched_lines(payload) if "clock_cells" in line] == [
        "[cdc] clock_cells cell 'ICG_*' matches 3 instance(s), none with CK and Z each "
        "connected by name to one net; it passes no clock",
        "[cdc] clock_cells cell 'NOPE_*' matches no instance; it passes no clock",
    ]


@pytest.mark.parametrize(
    ("cell", "pattern", "matches"),
    [
        ("ICG_CELL", "ICG_*", True),
        ("work.icg_x", "icg_*", True),
        ("MY_ICG", "ICG_*", False),
        ("icg_cell", "ICG_*", False),  # case matters, as in SystemVerilog
    ],
)
def test_cell_matches(cell: str, pattern: str, matches: bool) -> None:
    assert clocks.cell_matches(cell, pattern) is matches


def test_cell_gates_needs_one_net_on_each_pin() -> None:
    pins: list[clocks.CellPin] = [
        ("u1", "ICG", "", "", 1.0),
        ("u1", "ICG", "CK", "clk", 1.0),
        ("u1", "ICG", "Q", "g1", 0.9),
        ("u2", "ICG", "", "", 1.0),
        ("u2", "ICG", "CK", "clk", 1.0),
        ("u2", "ICG", "Q", "", 1.0),  # an expression actual
        ("u3", "ICG", "", "", 1.0),
        ("u3", "ICG", "CK", "x", 1.0),
        ("u3", "ICG", "Q", "x", 1.0),  # in and out one net
    ]
    gates, misses = clocks.cell_gates([("ICG", "CK", "Q"), ("ICG", "CK", "E")], pins)
    assert gates == (("u1", "g1", ("clk",), 0.9),)
    assert misses == [(1, 3)]
