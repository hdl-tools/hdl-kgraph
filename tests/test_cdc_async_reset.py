"""#820: ``[cdc] reset_reads = "rdc"`` leaves a reset-only read to the RDC view.

``always @(posedge clkb or negedge rst_a_n) if (!rst_a_n) ...`` reads
``rst_a_n`` in its reset test, and pass 1 records that read like any other, so
a reset launched in ``clka`` is listed as an unsynchronized ``clka -> clkb``
CDC crossing, once per process it resets, as well as in the RDC view. That
stays the default (``"cdc"``). With ``"rdc"`` the CDC list leaves such a read
out and only the RDC view reports the reset.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildConfig, BuildOptions, ConfigError, resolve_build_options
from hdl_kgraph.graph import summary
from hdl_kgraph.graph.clocks import ResetUse, reset_test_reads
from hdl_kgraph.merge import run_merge
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.review import build_review_digest
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import (
    clock_summary_sql,
    configured_reset_reads,
    reset_reads_from_meta,
)

_FILES = ("top.sv", "top_vhdl.vhd")
_DATA_READ = (
    "if (!rst_a_n) q <= 1'b0; else q <= d;",
    "if (!rst_a_n) q <= 1'b0; else q <= rst_a_n;",
)


def _root(tmp_path: Path, fixtures_dir: Path, edit: tuple[str, str] | None = None) -> Path:
    root = tmp_path / "design"
    root.mkdir(exist_ok=True)
    src = fixtures_dir / "cdc_async_reset"
    for name in _FILES:
        text = (src / name).read_text()
        if edit is not None and name == "top.sv":
            assert edit[0] in text
            text = text.replace(*edit)
        (root / name).write_text(text)
    return root


def _summary(root: Path, mode: str = "cdc") -> dict:
    run_build(root, options=BuildOptions(reset_reads=mode))
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.clock_summary(graph, reset_reads=mode)
    with sqlite3.connect(db) as conn:
        assert clock_summary_sql(conn) == oracle  # NetworkX == SQL, from the meta
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == oracle
    return oracle


def _readers(payload: dict) -> set[str]:
    return {s["reader_id"].split("::")[-1] for s in payload["cdc_suspects"]}


_ALL = {
    "process:top.always@6",
    "process:also_data.always@15",
    "process:also_cond.always@25",
    "process:sync_reset.always@34",
    "process:rtl.process@22",
}


def test_by_default_a_reset_read_stays_a_cdc_crossing(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _summary(_root(tmp_path, fixtures_dir))
    assert _readers(payload) == _ALL
    assert {s["signal_name"] for s in payload["cdc_suspects"]} == {"rst_a_n"}


def test_rdc_mode_leaves_a_reset_only_read_to_the_rdc_view(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    payload = _summary(_root(tmp_path, fixtures_dir), "rdc")
    # `top` and `also_cond` read the reset only in its test: gone. `also_data`
    # reads it as data too and `sync_reset` has a synchronous reset: both
    # stay. So does VHDL `vtop`, whose reset pass 1 finds by name only and the
    # RDC view does not report: it stays a CDC crossing, not hidden in both.
    assert _readers(payload) == _ALL - {"process:top.always@6", "process:also_cond.always@25"}
    assert payload["cdc_suspect_count"] == payload["unsynchronized_count"] == 3


@pytest.mark.parametrize("mode", ["cdc", "rdc"])
def test_the_rdc_report_is_the_same_either_way(
    tmp_path: Path, fixtures_dir: Path, mode: str
) -> None:
    payload = _summary(_root(tmp_path, fixtures_dir), mode)
    assert payload["rdc_count"] == 3
    assert sorted(
        (entry["resets"], entry["launch_domains"], entry["reset_domains"], entry["why"])
        for entry in payload["rdc_crossings"]
    ) == [
        (["also_cond.rst_a_n"], ["clka"], ["clkb"], "no_synchronizer"),
        (["also_data.rst_a_n"], ["clka"], ["clkb"], "no_synchronizer"),
        (["top.rst_a_n"], ["clka"], ["clkb"], "no_synchronizer"),
    ]


def test_a_data_read_of_the_reset_brings_the_crossing_back(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    payload = _summary(_root(tmp_path, fixtures_dir, _DATA_READ), "rdc")
    assert "process:top.always@6" in _readers(payload)
    assert payload["cdc_suspect_count"] == 4


# -- config, meta, update, merge, review ------------------------------------------


def test_config_reads_reset_reads(tmp_path: Path) -> None:
    path = tmp_path / "hdl-kgraph.toml"
    path.write_text('[cdc]\nreset_reads = "rdc"\n')
    config = BuildConfig.load(path)
    assert not config.warnings
    assert resolve_build_options(config).reset_reads == "rdc"
    path.write_text("[cdc]\n")
    assert resolve_build_options(BuildConfig.load(path)).reset_reads == "cdc"


@pytest.mark.parametrize("value", ['"none"', "true", '["rdc"]'])
def test_config_rejects_other_values(tmp_path: Path, value: str) -> None:
    path = tmp_path / "hdl-kgraph.toml"
    path.write_text(f"[cdc]\nreset_reads = {value}\n")
    with pytest.raises(ConfigError, match=r'\[cdc\]\.reset_reads must be one of "cdc", "rdc"'):
        BuildConfig.load(path)


def test_a_missing_or_unknown_meta_value_reads_as_the_default(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    root = _root(tmp_path, fixtures_dir)
    run_build(root, options=BuildOptions(reset_reads="rdc"))
    db = default_db_path(root)
    with sqlite3.connect(db) as conn:
        assert configured_reset_reads(conn) == "rdc"
        conn.execute("DELETE FROM meta WHERE key = 'cdc_reset_reads'")
        assert configured_reset_reads(conn) == "cdc"
        conn.execute("INSERT INTO meta (key, value) VALUES ('cdc_reset_reads', '\"odd\"')")
        assert configured_reset_reads(conn) == "cdc"
        conn.execute("UPDATE meta SET value = 'not json' WHERE key = 'cdc_reset_reads'")
        assert configured_reset_reads(conn) == "cdc"
    assert reset_reads_from_meta({}) == "cdc"
    assert reset_reads_from_meta({"cdc_reset_reads": '"rdc"'}) == "rdc"


@pytest.mark.parametrize(("before", "after"), [("cdc", "rdc"), ("rdc", "cdc")])
@pytest.mark.parametrize("bounded", [False, True], ids=["inmem", "bounded"])
def test_update_recomputes_on_a_mode_change(
    tmp_path: Path, fixtures_dir: Path, before: str, after: str, bounded: bool
) -> None:
    """A mode change alone re-runs the summaries; update == build."""
    root = _root(tmp_path, fixtures_dir)
    run_build(root, options=BuildOptions(reset_reads=before))
    report = run_update(root, options=BuildOptions(reset_reads=after, bounded_link=bounded))
    assert not report.up_to_date
    updated = json.loads(SqliteStore(default_db_path(root)).load_summary("clock_domains") or "{}")
    assert updated == _summary(root, after)
    again = run_update(root, options=BuildOptions(reset_reads=after, bounded_link=bounded))
    assert again.up_to_date


def test_merge_carries_the_mode(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _root(tmp_path, fixtures_dir)
    src, out = tmp_path / "a.db", tmp_path / "out.db"
    run_build(root, db_path=src, options=BuildOptions(reset_reads="rdc"))
    report = run_merge([src], out)
    assert not report.warnings
    assert SqliteStore(out).load_meta()["cdc_reset_reads"] == '"rdc"'
    built = SqliteStore(src).load_summary("clock_domains")
    assert SqliteStore(out).load_summary("clock_domains") == built
    with sqlite3.connect(out) as conn:
        assert json.dumps(clock_summary_sql(conn)) == built


def test_merge_of_different_modes_uses_the_default(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _root(tmp_path, fixtures_dir)
    a_db, b_db, out = tmp_path / "a.db", tmp_path / "b.db", tmp_path / "out.db"
    run_build(root, db_path=a_db, options=BuildOptions(reset_reads="rdc"))
    run_build(root, db_path=b_db)
    report = run_merge([a_db, b_db], out)
    assert report.warnings == [
        f"sources were built with different [cdc] reset_reads ({a_db}: 'rdc'; {b_db}: 'cdc'); "
        "the merged summaries use 'cdc'. Pass `merge --config` to set it."
    ]
    assert SqliteStore(out).load_meta()["cdc_reset_reads"] == '"cdc"'
    assert SqliteStore(out).load_summary("clock_domains") == SqliteStore(b_db).load_summary(
        "clock_domains"
    )


def test_the_review_fallback_reads_the_mode(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _root(tmp_path, fixtures_dir)
    run_build(root, options=BuildOptions(reset_reads="rdc"))
    store = SqliteStore(default_db_path(root))
    graph, files, meta = store.load()
    payload = store.load_summary("clock_domains")
    assert payload is not None
    stored = build_review_digest(graph, files, meta, clock_summary_payload=payload)
    assert build_review_digest(graph, files, meta, clock_summary_payload=None) == stored
    # Without the mode the recompute differs: the setting is read, not lucky.
    default = {k: v for k, v in meta.items() if k != "cdc_reset_reads"}
    assert build_review_digest(graph, files, default, clock_summary_payload=None) != stored


# -- the rule -------------------------------------------------------------------


def _use(attrs: dict[str, Any] | None, is_async: bool = True, name: str = "rst_n") -> ResetUse:
    return ("p", "net", name, attrs, is_async)


_ASSIGNS = {"assigns": [["q", "copy", [], []], ["q", "copy", ["d"], []]], "cond_reads": []}


@pytest.mark.parametrize(
    ("use", "dropped"),
    [
        (_use(_ASSIGNS), True),
        # Read as data, as an index, in a condition or locally: kept.
        (_use({**_ASSIGNS, "assigns": [["q", "copy", ["rst_n"], []]]}), False),
        (_use({**_ASSIGNS, "assigns": [["q", "copy", ["m"], ["rst_n & 1"]]]}), False),
        (_use({**_ASSIGNS, "cond_reads": ["rst_n"]}), False),
        (_use({**_ASSIGNS, "local_reads": ["rst_n"]}), False),
        # Another net of a similar name is no read of it.
        (_use({**_ASSIGNS, "assigns": [["q", "copy", ["rst_n_q"], []]]}), True),
        # What pass 1 did not record, or a task call, is not known: kept.
        (_use(None), False),
        (_use({"cond_reads": []}), False),
        (_use({**_ASSIGNS, "task_calls": ["t"]}), False),
        # A reset found by name only, which the RDC view does not report: kept.
        (_use(_ASSIGNS, is_async=False), False),
    ],
)
def test_reset_test_reads(use: ResetUse, dropped: bool) -> None:
    assert reset_test_reads([use]) == ({("p", "net")} if dropped else set())
