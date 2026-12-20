"""The graph-side clock fallback honours the build's stored settings (#285).

When a database has no stored ``clock_domains`` summary (older or
hand-edited), ``review`` recomputes the clock/CDC report from the loaded
graph. That recompute must use the ``[build].top`` and ``[cdc]`` settings
(``static``, ``same_clock``, ``async_groups``) the build stored in ``meta``,
as the stored summary and the SQL fallback (``clock_summary_sql``, which the
MCP ``clock_domains`` tool uses) do — else it reports crossings the config
hides, or hides unsynchronized crossings #276 keeps visible.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.review import build_review_digest
from hdl_kgraph.storage.query import GraphQuery
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_settings_from_meta

#: One design per setting: an SDC clock group (async_groups), a clock mux
#: pass-through (same_clock) and a DFT scan net (static).
_FILES = {
    "async_groups.sv": "async_groups/async_groups.sv",
    "async_groups.sdc": "async_groups/async_groups.sdc",
    "same_clock.sv": "same_clock/same_clock.sv",
    "case_scan.sv": "case_analysis/case_scan.sv",
}

_OPTIONS = BuildOptions(
    top=["ag_top", "ca_top", "same_clock_top"],
    static=["u_dft/scan_mode_o"],
    same_clock=clocks.same_clock_groups([["clk_i", "core_clk"]]),
    async_groups="all",
)


def _build(tmp_path: Path, fixtures_dir: Path) -> Path:
    root = tmp_path / "design"
    root.mkdir()
    for name, src in _FILES.items():
        (root / name).write_text((fixtures_dir / src).read_text())
    run_build(root, options=_OPTIONS)
    return default_db_path(root)


def _drop_clock_summary(db: Path) -> None:
    with sqlite3.connect(db) as conn:
        conn.execute("DELETE FROM summaries WHERE name = 'clock_domains'")
    assert SqliteStore(db).load_summary("clock_domains") is None


def test_settings_from_meta(tmp_path: Path, fixtures_dir: Path) -> None:
    db = _build(tmp_path, fixtures_dir)
    stored = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    graph, _f, meta = SqliteStore(db).load()
    settings = clock_settings_from_meta(meta)
    assert settings == (sorted(_OPTIONS.top), _OPTIONS.static, _OPTIONS.same_clock, "all")
    assert summary.clock_summary(graph, *settings) == stored
    # Each setting matters here: the default-settings recompute differs.
    assert summary.clock_summary(graph) != stored
    # A database without the keys (older) reads the defaults.
    assert clock_settings_from_meta({}) == ([], [], [], clocks.DEFAULT_ASYNC_GROUPS)


def test_review_fallback_equals_stored(tmp_path: Path, fixtures_dir: Path) -> None:
    db = _build(tmp_path, fixtures_dir)
    store = SqliteStore(db)
    graph, files, meta = store.load()
    payload = store.load_summary("clock_domains")
    assert payload is not None
    from_stored = build_review_digest(graph, files, meta, clock_summary_payload=payload)
    from_graph = build_review_digest(graph, files, meta)
    assert from_graph["analyses"] == from_stored["analyses"]
    # Without the meta settings the CDC section would differ (the #285 bug).
    defaults = build_review_digest(graph, files, {})
    assert defaults["analyses"]["cdc"] != from_stored["analyses"]["cdc"]


def test_review_cli_without_stored_summary(tmp_path: Path, fixtures_dir: Path) -> None:
    db = _build(tmp_path, fixtures_dir)

    def _analyses() -> dict:
        result = CliRunner().invoke(main, ["review", "--db", str(db), "--json"])
        assert result.exit_code == 0, result.output
        return dict(json.loads(result.output)["analyses"])

    before = _analyses()
    _drop_clock_summary(db)
    assert _analyses() == before


def test_mcp_clock_domains_without_stored_summary(tmp_path: Path, fixtures_dir: Path) -> None:
    """The MCP ``clock_domains`` tool serves ``GraphQuery.clock_domains``,
    whose fallback (``clock_summary_sql``) already reads the meta settings."""
    db = _build(tmp_path, fixtures_dir)
    stored = GraphQuery(db).clock_domains()
    _drop_clock_summary(db)
    assert GraphQuery(db).clock_domains() == stored
