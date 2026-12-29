"""#824: each CDC entry names its source and destination registers, and
``query cdc --by-destination`` groups the crossings by destination register.

``tests/fixtures/cdc_registers/top.sv``: two registers through logic into one,
one process loading two registers from two sources, a blocking temporary, a
source register in another module, and six source registers through one gate.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql


@pytest.fixture
def root(tmp_path: Path, fixtures_dir: Path) -> Path:
    src = fixtures_dir / "cdc_registers" / "top.sv"
    (tmp_path / "top.sv").write_text(src.read_text())
    run_build(tmp_path)
    return tmp_path


def _payload(root: Path) -> dict[str, Any]:
    db = default_db_path(root)
    stored = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    graph, _f, _m = SqliteStore(db).load()
    assert summary.clock_summary(graph) == stored
    with sqlite3.connect(db) as conn:
        assert clock_summary_sql(conn) == stored  # NetworkX == SQL
    return stored


def _registers(payload: dict[str, Any]) -> list[tuple[Any, ...]]:
    return [
        (
            s["signal_name"],
            s.get("source_registers"),
            s.get("source_register_count"),
            s.get("destination_registers"),
        )
        for s in payload["cdc_suspects"]
    ]


def test_each_entry_names_its_registers(root: Path) -> None:
    assert _registers(_payload(root)) == [
        ("a1", ["top.a1"], None, ["top.e"]),  # e, not t: per assignment
        ("a1", ["top.a1"], None, ["top.u"]),  # u, through the temporary
        ("a2", ["top.a2"], None, ["top.t"]),
        ("mix", ["top.a1", "top.a2"], None, ["top.q"]),  # both, through logic
        ("q", ["src_reg.q"], None, ["top.w"]),  # in the module that has it
        ("wide", ["top.b0", "top.b1", "top.b2", "top.b3", "top.b4"], 6, ["top.wide_q"]),
    ]


def test_the_keys_come_last(root: Path) -> None:
    entry = next(s for s in _payload(root)["cdc_suspects"] if s["signal_name"] == "wide")
    assert list(entry)[-3:] == [
        "source_registers",
        "source_register_count",
        "destination_registers",
    ]


def test_query_cdc_prints_the_registers(root: Path) -> None:
    result = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(root))])
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    at = next(i for i, line in enumerate(lines) if line.startswith("mix "))
    assert lines[at + 1] == "    registers: top.a1, top.a2 -> top.q"
    assert "    registers: top.b0, top.b1, top.b2, top.b3, top.b4 (+1 more) -> top.wide_q" in lines


def test_query_cdc_by_destination(root: Path) -> None:
    db = str(default_db_path(root))
    result = CliRunner().invoke(main, ["query", "cdc", "--db", db, "--by-destination"])
    assert result.exit_code == 0, result.output
    heads = [line for line in result.output.splitlines() if line.startswith("top.")]
    assert heads == [
        "top.e  <- top.a1  1 crossing(s), 1 unsynchronized",
        "top.q  <- top.a1, top.a2  1 crossing(s), 1 unsynchronized",
        "top.t  <- top.a2  1 crossing(s), 1 unsynchronized",
        "top.u  <- top.a1  1 crossing(s), 1 unsynchronized",
        "top.w  <- src_reg.q  1 crossing(s), 1 unsynchronized",
        "top.wide_q  <- top.b0, top.b1, top.b2, top.b3, top.b4  1 crossing(s), 1 unsynchronized",
    ]
    result = CliRunner().invoke(main, ["query", "cdc", "--db", db, "--by-destination", "--json"])
    groups = json.loads(result.output)
    assert [(g["destination_register"], len(g["crossings"])) for g in groups] == [
        ("top.e", 1),
        ("top.q", 1),
        ("top.t", 1),
        ("top.u", 1),
        ("top.w", 1),
        ("top.wide_q", 1),
    ]


_FANIN = """\
module top(input clka, input clkb, input clkc, input d, output reg x);
  reg a, c;
  always @(posedge clka) a <= d;
  always @(posedge clkc) c <= d;
  always @(posedge clkb) x <= a ^ c;
endmodule
"""


def test_one_destination_of_several_crossings_is_one_finding(tmp_path: Path) -> None:
    (tmp_path / "top.sv").write_text(_FANIN)
    run_build(tmp_path)
    db = str(default_db_path(tmp_path))
    result = CliRunner().invoke(main, ["query", "cdc", "--db", db, "--by-destination", "--json"])
    groups = json.loads(result.output)
    assert [(g["destination_register"], g["source_registers"]) for g in groups] == [
        ("top.x", ["top.a", "top.c"])
    ]
    assert sorted(s["signal_name"] for s in groups[0]["crossings"]) == ["a", "c"]


def test_an_entry_with_no_destination_is_kept() -> None:
    from hdl_kgraph.cli.query import _by_destination

    entries = [
        {"signal_name": "n", "synchronizer": None, "destination_registers": ["top.r"]},
        {"signal_name": "m", "synchronizer": None},
    ]
    assert [g["destination_register"] for g in _by_destination(entries)] == ["top.r", None]


_SYNCED = """\
module top(input clka, input clkb, input d, output reg s2);
  reg a, s1;
  always @(posedge clka) a <= d;
  always @(posedge clkb) begin s1 <= a; s2 <= s1; end
endmodule
"""


def test_a_suppressed_entry_names_its_registers_too(tmp_path: Path) -> None:
    (tmp_path / "top.sv").write_text(_SYNCED)
    (tmp_path / "top.sdc").write_text(
        "create_clock -name A -period 10 [get_ports clka]\n"
        "create_clock -name B -period 7 [get_ports clkb]\n"
        "set_clock_groups -asynchronous -group A -group B\n"
    )
    run_build(tmp_path)
    payload = _payload(tmp_path)
    assert payload["cdc_suspects"] == []
    [entry] = payload["cdc_suppressed"]
    assert (entry["source_registers"], entry["destination_registers"]) == (["top.a"], ["top.s1"])
