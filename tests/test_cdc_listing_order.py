"""Which CDC entries a cut list shows when one launch process fans out wide (#234).

The #217 round-robin over (clock pair, reason) groups let one launching
register crowd the 50 listed entries: seen under many tops it is many clock
pairs, and in one pair its crossings sort ahead of another launcher's by
name. A cut list now takes each next entry from the launch process listed
least, then from the group listed least. Counts never change, and
``cdc_suspects_omitted`` still accounts for every unlisted group.
"""

from __future__ import annotations

import json
import random
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql


def _occurrence(
    name: str, pair: str = "a_clk>b_clk", launcher: str = "wide", **overrides: Any
) -> dict[str, Any]:
    driver, reader = pair.split(">")
    base: dict[str, Any] = {
        "signal_id": f"f.sv::signal:m.{name}",
        "signal_name": name,
        "file": "f.sv",
        "line": 3,
        "driver_id": f"f.sv::process:m.{launcher}",
        "driver_domain": driver,
        "reader_id": "f.sv::process:m.always@5",
        "reader_domain": reader,
        "confidence": 1.0,
        "declared_safe": False,
        "driver_instance": None,
        "reader_instance": None,
        "synchronizer": None,
        "unsynchronized": {"reason": "no_synchronizer", "via": None},
        "conditional": None,
        "site": None,
    }
    return base | overrides


def _payload(suspects: list[dict[str, Any]]) -> dict[str, Any]:
    return summary.assemble_clock_payload("complete", [], suspects, [], [])


def _names(payload: dict[str, Any]) -> list[str]:
    return [s["signal_name"] for s in payload["cdc_suspects"]]


def _fan_out() -> list[dict[str, Any]]:
    """One launcher reaching six clock pairs (as under six tops), two
    crossings each, named to sort first, and two other launchers' crossings
    sharing its first pair."""
    return [
        *(_occurrence(f"a{p}{i}", pair=f"t{p}_clk>u{p}_clk") for p in range(6) for i in range(2)),
        _occurrence("timer_irq", pair="t0_clk>u0_clk", launcher="timer"),
        _occurrence("sw_rst_n", pair="t0_clk>u0_clk", launcher="reset"),
    ]


def test_a_wide_launcher_cannot_crowd_out_another(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 6)
    payload = _payload(_fan_out())
    # By group alone (#217): a00, a10, ..., a50 — one per pair, all from the
    # wide launcher, and timer_irq / sw_rst_n sort after a00 in their group.
    # Now each launcher's first crossing goes first, then the wide launcher's
    # next ones, to the pairs listed least.
    assert _names(payload) == ["a00", "a10", "a20", "a30", "sw_rst_n", "timer_irq"]
    assert payload["cdc_suspects_omitted"] == {
        "t0_clk -> u0_clk: no_synchronizer": 1,
        "t1_clk -> u1_clk: no_synchronizer": 1,
        "t2_clk -> u2_clk: no_synchronizer": 1,
        "t3_clk -> u3_clk: no_synchronizer": 1,
        "t4_clk -> u4_clk: no_synchronizer": 2,
        "t5_clk -> u5_clk: no_synchronizer": 2,
    }
    # Every unlisted group is accounted for.
    assert (
        len(payload["cdc_suspects"]) + sum(payload["cdc_suspects_omitted"].values())
        == (payload["unsynchronized_group_count"])
    )


def test_after_each_launcher_the_least_listed_group_goes_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 9)
    # Round 1: one per launcher — a00 (t0), sw_rst_n, timer_irq, all in t0.
    # Then the wide launcher alone: t1..t5 have no entry yet, so they go
    # before a second t0 crossing; then t1 again (t0 has three).
    assert _names(_payload(_fan_out())) == [
        "a00",
        "a10",
        "a11",
        "a20",
        "a30",
        "a40",
        "a50",
        "sw_rst_n",
        "timer_irq",
    ]


def test_one_launcher_is_the_round_robin_over_groups(monkeypatch: pytest.MonkeyPatch) -> None:
    """With a single launch process the order is #217's, unchanged."""
    suspects = [o for o in _fan_out() if o["driver_id"].endswith(".wide")]
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 8)
    assert _names(_payload(suspects)) == ["a00", "a01", "a10", "a11", "a20", "a30", "a40", "a50"]


def test_counts_do_not_change(monkeypatch: pytest.MonkeyPatch) -> None:
    full = _payload(_fan_out())
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 5)
    cut = _payload(_fan_out())
    for key in ("cdc_suspect_count", "unsynchronized_count", "cdc_group_count"):
        assert cut[key] == full[key]
    assert all(entry in full["cdc_suspects"] for entry in cut["cdc_suspects"])


def test_the_selection_is_input_order_free(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 7)
    occurrences = [o | {"reader_instance": f"t{i}.u"} for o in _fan_out() for i in range(3)]
    expected = _payload(occurrences)
    for seed in range(5):
        shuffled = list(occurrences)
        random.Random(seed).shuffle(shuffled)
        assert _payload(shuffled) == expected


# -- the crowding fixture: both builders -----------------------------------------


def test_the_crowding_fixture_lists_the_second_launcher(tmp_path: Path, fixtures_dir: Path) -> None:
    """At the real cap: 60 crossings of one process sorting first by name in
    the pair key_q shares, plus that process's one crossing into clk_c."""
    shutil.copy(fixtures_dir / "listing" / "crowding.sv", tmp_path / "crowding.sv")
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.clock_summary(graph)
    assert oracle["cdc_suspect_count"] == oracle["unsynchronized_group_count"] == 62
    assert oracle["cdc_suspects_truncated"] is True
    listed = {(s["signal_name"], s["reader_domain"]) for s in oracle["cdc_suspects"]}
    assert len(listed) == summary.MAX_CDC_ENTRIES
    assert ("key_q", "clk_b") in listed
    assert ("a_59", "clk_c") in listed
    assert oracle["cdc_suspects_omitted"] == {"clk_a -> clk_b: no_synchronizer": 12}
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == oracle
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == oracle
