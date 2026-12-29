"""#819: a clock mux whose select ``set_case_analysis`` ties passes the clock it
picks, so a crossing between that clock and the mux output is not reported.

Before #819 the mux output was a clock domain of its own: with ``scan_mode`` tied to
0, ``gclk = scan_mode ? scan_clk : ~clk`` is ``~clk``, yet ``q1`` was listed as an
unsynchronized ``clk -> gclk`` crossing.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_SDC = (
    "create_clock -name C -period 10 [get_ports clk]\n"
    "create_clock -name S -period 20 [get_ports scan_clk]\n"
)


def _summary(tmp_path: Path, fixtures_dir: Path, sdc: str | None = None) -> dict:
    src = fixtures_dir / "cdc_tied_clock_mux"
    (tmp_path / "top.sv").write_text((src / "top.sv").read_text())
    (tmp_path / "top.sdc").write_text(sdc if sdc is not None else (src / "top.sdc").read_text())
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.clock_summary(graph)
    with sqlite3.connect(db) as conn:
        assert clock_summary_sql(conn) == oracle  # NetworkX == SQL
    return oracle


def _rows(payload: dict) -> list[tuple[str, str, str]]:
    return sorted(
        (s["signal_name"], s["driver_domain"], s["reader_domain"]) for s in payload["cdc_suspects"]
    )


def _gated(payload: dict) -> dict[str, list[tuple[str, str]]]:
    return {
        d["clock"]: sorted((g["clock"], g["from"]) for g in d.get("gated") or [])
        for d in payload["domains"]
    }


def test_a_tied_select_passes_the_clock_it_picks(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _summary(tmp_path, fixtures_dir)
    # gclk is ~clk under scan_mode = 0, and so is u_a's mux; u_b's select is not tied.
    assert _rows(payload) == [("q1", "clk", "u_b.co")]
    assert payload["unsynchronized_count"] == 1
    assert _gated(payload)["clk"] == [("clk_n", "clk"), ("co", "clk"), ("gclk", "clk_n")]


def test_an_untied_select_keeps_the_mux_a_domain(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _summary(tmp_path, fixtures_dir, _SDC)
    # One cmux for both instances (nothing tells them apart): q1 is its port d.
    assert _rows(payload) == [("d", "c0", "co"), ("d", "c0", "gclk")]
    assert not any(_gated(payload).values())  # clk_n clocks nothing but gclk


def test_a_mux_that_picks_no_clock_stays_a_domain(tmp_path: Path, fixtures_dir: Path) -> None:
    """Tied to 1 the muxes pick scan_clk, which clocks nothing itself: not known as
    a clock (#216), so the mux outputs stay domains and the crossings are listed."""
    payload = _summary(tmp_path, fixtures_dir, _SDC + "set_case_analysis 1 [get_ports scan_mode]\n")
    assert _rows(payload) == [
        ("q1", "clk", "gclk"),
        ("q1", "clk", "u_a.co"),
        ("q1", "clk", "u_b.co"),
    ]
    assert not any(_gated(payload).values())


def test_a_select_tied_to_both_values_keeps_the_mux(tmp_path: Path, fixtures_dir: Path) -> None:
    sdc = (
        _SDC
        + "set_case_analysis 0 [get_ports scan_mode]\nset_case_analysis 1 [get_ports scan_mode]\n"
    )
    payload = _summary(tmp_path, fixtures_dir, sdc)
    assert _rows(payload) == [
        ("q1", "clk", "gclk"),
        ("q1", "clk", "u_a.co"),
        ("q1", "clk", "u_b.co"),
    ]


def _mux_terms(text: str) -> list[list[str]]:
    ir = SystemVerilogParser().parse(Path("m.sv"), text)
    return [fact for n in ir.nodes for fact in n.attrs.get("mux_terms", [])]


@pytest.mark.parametrize(
    ("assign", "expected"),
    [
        ("assign y = s ? a : b;", [["y", "s", "1", "a", "b"]]),
        ("assign y = !s ? a : b;", [["y", "s", "0", "a", "b"]]),
        ("assign y = (s == 1'b0) ? a : b;", [["y", "s", "0", "a", "b"]]),
        ("wire y2 = s ? a : b;", [["y2", "s", "1", "a", "b"]]),
        # Not a mux of two nets: a literal or an expression operand, a nested mux.
        ("assign y = s ? a : 1'b0;", []),
        ("assign y = s ? a & b : b;", []),
        ("assign y = s ? a : t ? b : c;", []),
        ("assign y = s[0] ? a : b;", []),
    ],
)
def test_the_parser_records_a_mux_of_two_nets(assign: str, expected: list[list[str]]) -> None:
    text = f"module m(input s, t, a, b, c, output y);\n  {assign}\nendmodule\n"
    assert _mux_terms(text) == expected
