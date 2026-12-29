"""#819: ``[cdc] clock_cells`` declares library clock cells with no body.

An ICG instance of a cell with no model (``ICG_CELL u (.CK(clk), ..., .Q(gclk))``)
made ``gclk`` a clock domain of its own, so a ``clk`` flop read by a ``gclk``
flop was listed as a crossing. #216 joins a gate only on structure, never on a
name; the declaration says which pin passes the clock to which.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildConfig, BuildOptions, ConfigError, resolve_build_options
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.merge import run_merge
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.review import build_review_digest
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import (
    clock_cells_from_meta,
    clock_summary_sql,
    configured_clock_cells,
)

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


# --- configuration and storage (#819) ---


def _root(tmp_path: Path, fixtures_dir: Path) -> Path:
    root = tmp_path / "design"
    root.mkdir(exist_ok=True)
    src = fixtures_dir / "cdc_clock_cells" / "top.sv"
    (root / "top.sv").write_text(src.read_text())
    return root


def _built(root: Path, cells: list[clocks.ClockCell]) -> tuple[dict[str, Any], list[str]]:
    report = run_build(root, options=BuildOptions(clock_cells=cells))
    db = default_db_path(root)
    stored = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    graph, _f, _m = SqliteStore(db).load()
    assert stored == summary.clock_summary(graph, clock_cells=sorted(set(cells)))
    with sqlite3.connect(db) as conn:
        assert clock_summary_sql(conn) == stored  # NetworkX == SQL, from the meta
    return stored, report.warnings


def test_config_reads_clock_cells(tmp_path: Path) -> None:
    path = tmp_path / "hdl-kgraph.toml"
    path.write_text(
        '[cdc]\nclock_cells = [{ cell = "ICG_*", clock_in = "CK", clock_out = "Q", x = 1 }]\n'
    )
    config = BuildConfig.load(path)
    assert config.cdc_clock_cells == [ICG]
    assert config.warnings == ["unknown key 'x' in [cdc].clock_cells entry 1 ignored"]
    assert resolve_build_options(config).clock_cells == [ICG]


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ('"ICG_*"', r"\[cdc\]\.clock_cells must be a list of tables"),
        ('["ICG_*"]', r"\[cdc\]\.clock_cells entry 1 must be a table"),
        (
            '[{ cell = "ICG_*", clock_in = "CK" }]',
            r"\[cdc\]\.clock_cells entry 1: 'clock_out' \(a non-empty string\) is required",
        ),
        (
            '[{ cell = " ", clock_in = "CK", clock_out = "Q" }]',
            r"entry 1: 'cell' \(a non-empty string\) is required",
        ),
    ],
)
def test_config_rejects_a_malformed_list(tmp_path: Path, value: str, message: str) -> None:
    path = tmp_path / "hdl-kgraph.toml"
    path.write_text(f"[cdc]\nclock_cells = {value}\n")
    with pytest.raises(ConfigError, match=message):
        BuildConfig.load(path)


def test_the_build_stores_the_list_and_warns(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _root(tmp_path, fixtures_dir)
    payload, warnings = _built(root, [ICG, ("NOPE_*", "A", "Z"), ICG])
    assert _rows(payload) == [("c", "k"), ("c", "oclk")]
    meta = SqliteStore(default_db_path(root)).load_meta()
    assert json.loads(meta["cdc_clock_cells"]) == [["ICG_*", "CK", "Q"], ["NOPE_*", "A", "Z"]]
    assert clock_cells_from_meta(meta["cdc_clock_cells"]) == [ICG, ("NOPE_*", "A", "Z")]
    with sqlite3.connect(default_db_path(root)) as conn:
        assert configured_clock_cells(conn) == [ICG, ("NOPE_*", "A", "Z")]
    assert [w for w in warnings if "clock_cells" in w] == [
        "[cdc] clock_cells cell 'NOPE_*' matches no instance; it passes no clock"
    ]
    assert clock_cells_from_meta(None) == [] and clock_cells_from_meta("{") == []


@pytest.mark.parametrize(("before", "after"), [([], [ICG]), ([ICG], [])])
@pytest.mark.parametrize("bounded", [False, True], ids=["inmem", "bounded"])
def test_update_recomputes_on_a_list_change(
    tmp_path: Path,
    fixtures_dir: Path,
    before: list[clocks.ClockCell],
    after: list[clocks.ClockCell],
    bounded: bool,
) -> None:
    """A change of the list alone re-runs the summaries; update == build."""
    root = _root(tmp_path, fixtures_dir)
    run_build(root, options=BuildOptions(clock_cells=before))
    report = run_update(root, options=BuildOptions(clock_cells=after, bounded_link=bounded))
    assert not report.up_to_date
    updated = json.loads(SqliteStore(default_db_path(root)).load_summary("clock_domains") or "{}")
    expected, _w = _built(root, after)
    assert updated == expected
    again = run_update(root, options=BuildOptions(clock_cells=after, bounded_link=bounded))
    assert again.up_to_date


def test_merge_unions_the_lists(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _root(tmp_path, fixtures_dir)
    a_db, b_db, out = tmp_path / "a.db", tmp_path / "b.db", tmp_path / "out.db"
    run_build(root, db_path=a_db, options=BuildOptions(clock_cells=[ICG]))
    run_build(root, db_path=b_db)
    report = run_merge([a_db, b_db], out)
    assert not report.warnings
    assert json.loads(SqliteStore(out).load_meta()["cdc_clock_cells"]) == [list(ICG)]
    built = SqliteStore(a_db).load_summary("clock_domains")
    assert SqliteStore(out).load_summary("clock_domains") == built
    with sqlite3.connect(out) as conn:
        assert json.dumps(clock_summary_sql(conn)) == built


def test_merge_config_sets_the_list(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _root(tmp_path, fixtures_dir)
    a_db, out = tmp_path / "a.db", tmp_path / "out.db"
    run_build(root, db_path=a_db)
    config = tmp_path / "merge.toml"
    config.write_text(
        '[cdc]\nclock_cells = [{ cell = "ICG_*", clock_in = "CK", clock_out = "Q" }]\n'
    )
    result = CliRunner().invoke(
        main, ["merge", str(a_db), "--db", str(out), "--config", str(config)]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(SqliteStore(out).load_meta()["cdc_clock_cells"]) == [list(ICG)]
    payload = json.loads(SqliteStore(out).load_summary("clock_domains") or "{}")
    assert _rows(payload) == [("c", "k"), ("c", "oclk")]


def test_the_review_fallback_reads_the_list(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _root(tmp_path, fixtures_dir)
    run_build(root, options=BuildOptions(clock_cells=[ICG]))
    store = SqliteStore(default_db_path(root))
    graph, files, meta = store.load()
    payload = store.load_summary("clock_domains")
    assert payload is not None
    stored = build_review_digest(graph, files, meta, clock_summary_payload=payload)
    assert build_review_digest(graph, files, meta, clock_summary_payload=None) == stored
    # Without the list the recompute differs: the setting is read, not lucky.
    without = {k: v for k, v in meta.items() if k != "cdc_clock_cells"}
    assert build_review_digest(graph, files, without, clock_summary_payload=None) != stored
