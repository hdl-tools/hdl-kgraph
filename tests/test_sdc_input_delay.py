"""#822: ``set_input_delay -clock`` puts a primary input in that clock's domain.

Before #822 the constraint was stored but not read by CDC, so an input port had
no domain and a crossing from it into another clock was not reported at all.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.graph.clocks import clock_word_name, input_delay_launchers
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql


def _summary(tmp_path: Path, fixtures_dir: Path, sdc: str | None = None) -> dict:
    src = fixtures_dir / "sdc_input_delay"
    (tmp_path / "top.sv").write_text((src / "top.sv").read_text())
    (tmp_path / "top.sdc").write_text(sdc if sdc is not None else (src / "top.sdc").read_text())
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.clock_summary(graph)
    with sqlite3.connect(db) as conn:
        assert clock_summary_sql(conn) == oracle  # NetworkX == SQL
    return oracle


def _rows(payload: dict) -> list[tuple[str, str, str, str]]:
    return sorted(
        (
            s["signal_name"],
            s["driver_domain"],
            s["reader_domain"],
            (s["synchronizer"] or {}).get("kind", "") if s.get("synchronizer") else "",
        )
        for s in payload["cdc_suspects"]
    )


def test_an_input_is_launched_in_its_input_delay_clock(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _summary(tmp_path, fixtures_dir)
    assert _rows(payload) == [
        ("din_b", "clkb", "clka", ""),  # unsynchronized
        ("din_q", "clkb", "clka", ""),  # -clock [get_clocks CB]
        ("sin_b", "clkb", "clka", "n_flop"),  # through a 2-flop synchronizer
    ]
    assert payload["unsynchronized_count"] == 2
    launchers = {s["signal_name"]: s["driver_id"] for s in payload["cdc_suspects"]}
    assert launchers["din_b"] == "top.sdc::timing_constraint:input_delay@2"


def test_the_same_clock_and_an_unknown_clock_add_nothing(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """``ob <= din_b`` on clkb is no crossing; ``-clock NOPE`` names no clock,
    so ``din_x`` has no domain, as before; an output port is not launched."""
    names = {s["signal_name"] for s in _summary(tmp_path, fixtures_dir)["cdc_suspects"]}
    assert "din_x" not in names
    assert "ob" not in names


def test_without_input_delay_nothing_is_found(tmp_path: Path, fixtures_dir: Path) -> None:
    """The boundary: the same design with only the clocks, as on main."""
    sdc = (
        "create_clock -name CA -period 10 [get_ports clka]\n"
        "create_clock -name CB -period 7 [get_ports clkb]\n"
    )
    assert _summary(tmp_path, fixtures_dir, sdc)["cdc_suspects"] == []


def test_input_delay_in_the_reading_clock_is_no_crossing(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    sdc = (
        "create_clock -name CA -period 10 [get_ports clka]\n"
        "create_clock -name CB -period 7 [get_ports clkb]\n"
        "set_input_delay 1 -clock CA [get_ports {din_b sin_b}]\n"
    )
    rows = _rows(_summary(tmp_path, fixtures_dir, sdc))
    # din_b is also read by clkb's `ob`: that read now crosses CA -> clkb.
    assert rows == [("din_b", "clka", "clkb", "")]


@pytest.mark.parametrize(
    ("word", "name"),
    [
        ("CB", "CB"),
        ("{CB}", "CB"),
        ('"CB"', "CB"),
        ("[get_clocks CB]", "CB"),
        ("[get_clocks -quiet CB]", "CB"),
        ("[get_clocks {CB}]", "CB"),
        ("C*", ""),
        ("[get_clocks {CA CB}]", ""),
        ("[all_clocks]", ""),
        ("", ""),
    ],
)
def test_clock_word_name(word: str, name: str) -> None:
    assert clock_word_name(word) == name


def test_input_delay_launchers_reads_inputs_on_plain_clock_nets() -> None:
    refs = [
        ("CB", "p:clkb", "ports", "clkb", ()),
        ("CV", "p:u/clk", "pins", "u/clk", ("i:u",)),  # through an instance chain
    ]
    directions = {"p:din": "input", "p:out": "output"}
    clocked, drives = input_delay_launchers(
        [("tc1", "CB", "p:din"), ("tc1", "CB", "p:out"), ("tc2", "CV", "p:din")],
        refs,
        directions,
    )
    assert clocked == [("tc1", "p:clkb", 1.0)]
    assert drives == [("tc1", "p:din", 1.0)]
