"""``query cdc --all`` lists every crossing, not the top 50 (#825).

The stored ``clock_domains`` summary keeps at most
:data:`summary.MAX_CDC_ENTRIES` CDC entries, and ``query cdc`` answered only
from it, so a script that wanted every crossing had to load the graph and call
``cdc_report`` itself. ``--all`` recomputes the summary uncapped from SQLite
(still no full graph load), with the settings the database was built with,
and the capped text report says how to get the rest.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import BuildOptions, default_db_path, run_build
from hdl_kgraph.storage.query import GraphQuery
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DESIGN = ["cdc_unsync_reason.sv", "two_clock_cdc.sv"]
_CUT_KEYS = ("cdc_suspects_truncated", "cdc_suspects_omitted")


def _build(tmp_path: Path, fixtures_dir: Path, names: list[str], **options: object) -> Path:
    for name in names:
        shutil.copy(fixtures_dir / name, tmp_path / name)
    run_build(tmp_path, options=BuildOptions(**options))  # type: ignore[arg-type]
    return default_db_path(tmp_path)


def _cdc(db: Path, *flags: str) -> str:
    result = CliRunner().invoke(main, ["query", "cdc", "--db", str(db), *flags])
    assert result.exit_code == 0, result.output
    return result.output


def test_all_lists_every_entry_of_a_cut_list(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 1)
    db = _build(tmp_path, fixtures_dir, _DESIGN)
    capped = GraphQuery(db).clock_domains()
    assert len(capped["cdc_suspects"]) == 1 and capped["cdc_group_count"] > 1
    listed = json.loads(_cdc(db, "--json", "--all"))
    assert len(listed) == capped["cdc_group_count"]
    assert len(json.loads(_cdc(db, "--json"))) == 1


def test_the_uncapped_payload_keeps_the_counts_and_drops_the_cut(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 1)
    db = _build(tmp_path, fixtures_dir, _DESIGN)
    capped = GraphQuery(db).clock_domains()
    whole = GraphQuery(db).clock_domains(capped=False)
    assert all(key in capped for key in _CUT_KEYS)
    assert not any(key in whole for key in _CUT_KEYS)
    for key in ("cdc_suspect_count", "unsynchronized_count", "cdc_group_count"):
        assert whole[key] == capped[key]
    names = [s["signal_name"] for s in whole["cdc_suspects"]]
    assert capped["cdc_suspects"][0]["signal_name"] in names


def test_networkx_and_sql_agree_uncapped(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 1)
    db = _build(tmp_path, fixtures_dir, _DESIGN)
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.clock_summary(graph, capped=False)
    assert len(oracle["cdc_suspects"]) == oracle["cdc_group_count"] > 1
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn, capped=False) == oracle


def test_all_reads_the_settings_the_database_was_built_with(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 1)
    names = ["cdc_reuse.sv", "cdc_reuse_tb.sv", "cdc_reuse_tb_fifo.sv", "cdc_multi_top.sv"]
    db = _build(tmp_path, fixtures_dir, names, top=["rp_bank", "mt_soc"])
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.clock_summary(graph, ["mt_soc", "rp_bank"], capped=False)
    assert oracle != summary.clock_summary(graph, capped=False)
    whole = GraphQuery(db).clock_domains(capped=False)
    assert whole["cdc_suspects"] == oracle["cdc_suspects"]
    assert whole["cdc_group_count"] == oracle["cdc_group_count"]


def test_the_cut_text_report_names_all(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 1)
    db = _build(tmp_path, fixtures_dir, _DESIGN)
    cut = _cdc(db)
    assert (
        "listing 1 crossing(s), spread over clock pairs (`query cdc --all` lists every one)" in cut
    )
    every = _cdc(db, "--all")
    assert "listing " not in every and "--all" not in every
    for s in GraphQuery(db).clock_domains(capped=False)["cdc_suspects"]:
        assert s["signal_name"] in every


def test_all_changes_nothing_on_a_list_under_the_cap(tmp_path: Path, fixtures_dir: Path) -> None:
    db = _build(tmp_path, fixtures_dir, _DESIGN)
    assert "listing " not in _cdc(db)
    assert _cdc(db, "--all") == _cdc(db)
    assert _cdc(db, "--all", "--json") == _cdc(db, "--json")


def test_shape_cdc_uncapped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 1)
    rows = [
        {
            "signal_id": f"f.sv::signal:m.s{i}",
            "signal_name": f"s{i}",
            "file": "f.sv",
            "line": 3,
            "driver_id": f"f.sv::process:m.always@{i}",
            "driver_domain": "a_clk",
            "reader_id": "f.sv::process:m.always@9",
            "reader_domain": "b_clk",
            "confidence": 1.0,
            "declared_safe": False,
            "driver_instance": None,
            "reader_instance": None,
            "synchronizer": None,
            "unsynchronized": {"reason": "no_synchronizer", "via": None},
            "conditional": None,
            "site": None,
        }
        for i in range(3)
    ]
    cut = summary.shape_cdc(rows, rows[:2])
    whole = summary.shape_cdc(rows, rows[:2], capped=False)
    assert len(cut["cdc_suspects"]) == 1 and cut["cdc_suspects_truncated"]
    assert cut["cdc_suppressed_truncated"]
    assert len(whole["cdc_suspects"]) == 3 and not whole["cdc_suspects_truncated"]
    assert len(whole["cdc_suppressed"]) == 2 and not whole["cdc_suppressed_truncated"]
    assert whole["cdc_suspects_omitted"] == {} == whole["cdc_suppressed_omitted"]
