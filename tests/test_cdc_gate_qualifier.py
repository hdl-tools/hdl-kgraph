"""#821: data qualified by a synchronized select through a mux or a gate is a
``handshake``, like data captured under a synchronized enable.

``always @(posedge clkb) if (s2) dout <= data_a;`` was already recognised. The
same qualification written as combinational logic in front of the flop, a hold
mux (``s2 ? data_a : dout``) or an AND (``s2 & pulse_a``), was listed as an
unsynchronized crossing (``logic_in_chain`` / ``logic_before_sync``).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql


@pytest.fixture
def payload(tmp_path: Path, fixtures_dir: Path) -> dict:
    src = fixtures_dir / "cdc_gate_qualifier" / "top.sv"
    (tmp_path / "top.sv").write_text(src.read_text())
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.clock_summary(graph)
    with sqlite3.connect(db) as conn:
        assert clock_summary_sql(conn) == oracle  # NetworkX == SQL
    return oracle


def _verdicts(payload: dict) -> dict[str, tuple[str, str | None]]:
    out: dict[str, tuple[str, str | None]] = {}
    for s in payload["cdc_suspects"]:
        sync = s["synchronizer"]
        out[s["signal_name"]] = (sync["kind"], sync.get("via")) if sync else (s["why"], None)
    return out


def test_a_gate_on_a_synchronized_select_qualifies(payload: dict) -> None:
    verdicts = _verdicts(payload)
    via = "top.always@12"  # the s1/s2 synchronizer of v_a
    assert verdicts["next"] == ("handshake", via)  # hold mux
    assert verdicts["g"] == ("handshake", via)  # AND gate
    assert verdicts["o"] == ("handshake", via)  # OR gate on the inverted select
    assert verdicts["data_a"] == ("handshake", via)  # capture enable, as before
    assert verdicts["v_a"] == ("n_flop", None)


def test_what_a_synchronized_select_does_not_qualify_stays_listed(payload: dict) -> None:
    verdicts = _verdicts(payload)
    assert verdicts["nraw"] == ("logic_in_chain", None)  # the raw, unsynchronized control
    assert verdicts["nboth"] == ("logic_before_sync", None)  # data on both arms
    assert verdicts["gc"] == ("logic_before_sync", None)  # data of a third clock
    assert verdicts["gl"] == ("logic_in_chain", None)  # the gated net used in logic
    assert payload["unsynchronized_count"] == 4
