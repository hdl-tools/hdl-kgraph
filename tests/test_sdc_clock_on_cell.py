"""An SDC clock on a cell, or with a cell as its ``-source`` (#411).

A clock is defined on ports, pins and nets. ``create_clock [get_cells
p1/div_reg]`` defined none and said nothing, so the exceptions of that clock did
nothing either. Now the build says so, with the pin to write. NetworkX == stored
== SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_CLOCKS = """create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
"""
_WAIVE = "\nset_false_path -from [get_clocks z] -to [get_clocks b]\n"
_CREATE = "create_clock -name z -period 3 "
_GENERATE = "create_generated_clock -name z -source [get_ports ca] -divide_by 2 "
_ON = "a clock is defined on pins and ports, not a "
_FROM = "a generated clock names pins and ports, not a "


def _payload(root: Path) -> dict[str, Any]:
    db = default_db_path(root)
    payload = summary.clock_summary(SqliteStore(db).load()[0])
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload


def _design(root: Path, fixtures_dir: Path, command: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / "sdc_clock_on_cell" / "top.sv", root / "top.sv")
    (root / "c.sdc").write_text(_CLOCKS + command + _WAIVE)


def _build(root: Path, fixtures_dir: Path, command: str) -> tuple[dict[str, Any], list[str]]:
    _design(root, fixtures_dir, command)
    report = run_build(root)
    return _payload(root), [w for w in report.warnings if "c.sdc" in w]


def _waived(payload: dict[str, Any]) -> list[tuple[str, list[str]]]:
    return [(r["signal_name"], r["instances"]) for r in payload.get("cdc_suppressed", ())]


def _entry(name: str, query: str = "cells", source: str = "sdc_clock") -> dict[str, Any]:
    entry = {"source": source, "name": name, "clock": "z", "file": "c.sdc", "line": 3}
    return {**entry, "query": query}


@pytest.mark.parametrize("command", [_CREATE, _GENERATE])
@pytest.mark.parametrize(
    ("cell", "hint"),
    [
        ("p1/div_reg", "cell: name the register's output pin 'p1/div_reg/Q'"),
        ("p1/nosuch_reg", "cell: name the register's output pin 'p1/nosuch_reg/Q'"),
        ("div_reg", "cell: name the register's output pin 'div_reg/Q'"),
        ("p1/div", "cell"),
        ("p1", "cell"),
        ("p*", "cell"),
    ],
)
def test_a_clock_on_a_cell_is_reported(
    tmp_path: Path, fixtures_dir: Path, command: str, cell: str, hint: str
) -> None:
    payload, warnings = _build(tmp_path, fixtures_dir, f"{command}[get_cells {cell}]")
    assert payload["unmatched_names"] == [_entry(cell)]
    assert warnings == [f"SDC clock 'z' object '{cell}' (c.sdc:3) matches no net; {_ON}{hint}"]
    assert not _waived(payload)
    graph = SqliteStore(default_db_path(tmp_path)).load()[0]
    assert not [
        v
        for _u, v, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CONSTRAINS and graph.nodes[v]["kind"] is NodeKind.INSTANCE
    ]


def test_the_pin_that_the_warning_names_defines_the_clock(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    payload, warnings = _build(tmp_path, fixtures_dir, f"{_CREATE}[get_pins p1/div_reg/Q]")
    assert not warnings
    assert "unmatched_names" not in payload
    assert _waived(payload) == [("a_q", ["ctop.p1"])]


def test_a_cell_in_a_generate_block(tmp_path: Path, fixtures_dir: Path) -> None:
    """The warning gives the name of the pin with the block, which works."""
    payload, (warning,) = _build(tmp_path / "a", fixtures_dir, f"{_CREATE}[get_cells p1/gdiv_reg]")
    (row,) = payload["unmatched_names"]
    assert row["in_block"] == ["cleaf.gg.gdiv"]
    assert row["in_block_names"] == ["p1/gg.gdiv_reg/Q"]
    assert warning.endswith(
        f"{_ON}cell; cleaf.gg.gdiv is declared in a generate block, which a name without "
        "the block does not reach: write p1/gg.gdiv_reg/Q"
    )
    pin = row["in_block_names"][0]
    payload, warnings = _build(tmp_path / "b", fixtures_dir, f"{_CREATE}[get_pins {pin}]")
    assert not warnings
    assert _waived(payload) == [("b_q", ["ctop.p1"])]
    payload, (warning,) = _build(
        tmp_path / "c", fixtures_dir, f"{_CREATE}[get_cells p1/gg.gdiv_reg]"
    )
    assert warning.endswith(f"{_ON}cell: name the register's output pin 'p1/gg.gdiv_reg/Q'")


def test_the_nets_beside_a_cell_still_get_the_clock(tmp_path: Path, fixtures_dir: Path) -> None:
    objects = "[list [get_cells p1/div_reg] [get_pins p2/div_reg/Q]]"
    payload, (warning,) = _build(tmp_path, fixtures_dir, _CREATE + objects)
    assert "object 'p1/div_reg'" in warning
    assert _waived(payload) == [("a_q", ["ctop.p2"])]


@pytest.mark.parametrize("ratio", ["-divide_by 1", "-divide_by 2"])
@pytest.mark.parametrize(
    ("cell", "hint"),
    [
        (
            "p1/div_reg",
            "cell: name the register's clock pin 'p1/div_reg/C' for the clock it divides, or its"
            " output pin 'p1/div_reg/Q' for a clock it drives",
        ),
        ("p1", "cell"),
        (
            "p1/gdiv_reg",
            "cell; cleaf.gg.gdiv is declared in a generate block, which a name without the block"
            " does not reach: write p1/gg.gdiv_reg/C",
        ),
    ],
)
def test_a_cell_as_the_source_is_reported(
    tmp_path: Path, fixtures_dir: Path, ratio: str, cell: str, hint: str
) -> None:
    command = f"create_generated_clock -name z -source [get_cells {cell}] {ratio} "
    payload, warnings = _build(tmp_path, fixtures_dir, f"{command}[get_pins p1/div_reg/Q]")
    (row,) = payload["unmatched_names"]
    if "gdiv" in cell:
        assert (row.pop("in_block"), row.pop("in_block_names")) == (
            ["cleaf.gg.gdiv"],
            ["p1/gg.gdiv_reg/C"],
        )
    assert row == _entry(cell, source="sdc_clock_source")
    assert warnings == [
        f"SDC generated clock 'z' -source object '{cell}' (c.sdc:3) matches no net; {_FROM}{hint}"
    ]


@pytest.mark.parametrize("pin", ["p1/div_reg/C", "p1/gg.gdiv_reg/C"])
def test_the_clock_pin_that_the_warning_names_is_a_source(
    tmp_path: Path, fixtures_dir: Path, pin: str
) -> None:
    """``z`` is then generated from ``a`` (#533). From its own output it has no master."""
    out = "[get_pins p1/div_reg/Q]"
    command = f"create_generated_clock -name z -divide_by 2 {out} -source "

    def waived(at: str, source: str) -> list[tuple[str, list[str]]]:
        root = tmp_path / at
        _design(root, fixtures_dir, "")
        groups = "-group [get_clocks -include_generated_clocks a] -group b"
        (root / "c.sdc").write_text(
            f"{_CLOCKS}{command}{source}\nset_clock_groups -asynchronous {groups}\n"
        )
        assert not [w for w in run_build(root).warnings if "matches no" in w]
        return _waived(_payload(root))

    assert waived("a", f"[get_pins {pin}]") == [("a_q", ["ctop.p1"])]
    assert waived("b", "[get_ports ca]") == [("a_q", ["ctop.p1"])]
    assert waived("c", out) == []


def test_a_clock_in_place_of_a_net_is_reported(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings = _build(tmp_path / "a", fixtures_dir, f"{_CREATE}[get_clocks a]")
    assert payload["unmatched_names"] == [_entry("a", "clocks")]
    assert warnings == [f"SDC clock 'z' object 'a' (c.sdc:3) matches no net; {_ON}clock"]
    command = "create_generated_clock -name z -source [get_clocks a] -divide_by 2 "
    payload, _w = _build(tmp_path / "b", fixtures_dir, f"{command}[get_pins p1/div_reg/Q]")
    assert payload["unmatched_names"] == [_entry("a", "clocks", "sdc_clock_source")]


def test_a_clock_under_a_failed_condition_is_not_reported(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    guard = "if {[llength [get_ports -quiet nosuch]] > 0} { " + _CREATE
    payload, _w = _build(tmp_path, fixtures_dir, guard + "[get_cells p1/div_reg] }")
    assert [row["source"] for row in payload["unmatched_names"]] == ["set_false_path", "sdc_guard"]


def test_the_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    shutil.copytree(fixtures_dir / "sdc_clock_on_cell", tmp_path / "r")
    run_build(tmp_path / "r")
    payload = _payload(tmp_path / "r")
    assert [(r["source"], r["clock"], r["name"]) for r in payload["unmatched_names"]] == [
        ("sdc_clock", "z", "p1/div_reg"),
        ("sdc_clock", "g", "p1/gdiv_reg"),
        ("sdc_clock_source", "g", "p1"),
    ]


@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("c.sdc", "get_cells p1/div_reg", "get_pins p1/div_reg/Q"),
        ("c.sdc", "p1/div_reg", "p1"),
        ("top.sv", "div", "dv"),
        ("top.sv", "begin : gg", "begin : hh"),
    ],
)
def test_update_equals_build(
    tmp_path: Path, fixtures_dir: Path, name: str, old: str, new: str
) -> None:
    command = f"{_CREATE}[list [get_cells p1/div_reg] [get_cells p1/gdiv_reg]]"
    for at in ("r", "f"):
        _design(tmp_path / at, fixtures_dir, command)
    run_build(tmp_path / "r")
    for at in ("r", "f"):
        path = tmp_path / at / name
        path.write_text(path.read_text().replace(old, new))
    run_update(tmp_path / "r")
    run_build(tmp_path / "f")
    assert _payload(tmp_path / "r") == _payload(tmp_path / "f")
