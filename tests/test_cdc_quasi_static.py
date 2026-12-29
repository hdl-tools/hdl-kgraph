"""#827: ``[cdc] quasi_static`` lists the unsynchronized crossings of a register that
is stable while another clock reads it apart, without tying it.

``[cdc] static`` ties a net like ``set_case_analysis 0``: logic it selects is read
as if it were 0, so a real crossing behind it (``mode_a ? da_q : 1'b0``) is not
listed. A quasi-static register has some value, not 0: only the crossings on the
register itself are set apart (``quasi_static: true``, not counted as
unsynchronized), and every other crossing reads as without the setting.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildConfig, BuildOptions, ConfigError, resolve_build_options
from hdl_kgraph.graph import summary
from hdl_kgraph.merge import run_merge
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.review import build_review_digest
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import (
    clock_summary_sql,
    configured_quasi_static,
    quasi_static_from_meta,
)


def _root(tmp_path: Path, fixtures_dir: Path) -> Path:
    root = tmp_path / "design"
    root.mkdir(exist_ok=True)
    src = fixtures_dir / "cdc_quasi_static" / "top.sv"
    (root / "top.sv").write_text(src.read_text())
    return root


def _summary(root: Path, quasi: list[str] | None = None, static: list[str] | None = None) -> dict:
    report = run_build(root, options=BuildOptions(quasi_static=quasi or [], static=static or []))
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.clock_summary(graph, static=static or [], quasi_static=quasi or [])
    with sqlite3.connect(db) as conn:
        assert clock_summary_sql(conn) == oracle  # NetworkX == SQL, from the meta
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == oracle
    oracle["_warnings"] = report.warnings
    return oracle


def _rows(payload: dict) -> list[tuple[str, str, bool]]:
    return sorted(
        (s["signal_name"], s.get("why") or s["synchronizer"]["kind"], bool(s.get("quasi_static")))
        for s in payload["cdc_suspects"]
    )


def test_without_the_setting_every_crossing_counts(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _summary(_root(tmp_path, fixtures_dir))
    assert _rows(payload) == [
        ("mode_a", "n_flop", False),
        ("mode_a", "no_synchronizer", False),
        ("sel_d", "logic_before_sync", False),
    ]
    assert payload["unsynchronized_count"] == 2
    assert "quasi_static_count" not in payload


def test_a_quasi_static_register_is_listed_apart(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _summary(_root(tmp_path, fixtures_dir), ["mode_a"])
    assert _rows(payload) == [
        ("mode_a", "n_flop", False),  # synchronized: as before
        ("mode_a", "no_synchronizer", True),  # the register itself
        ("sel_d", "logic_before_sync", False),  # through the logic it selects
    ]
    assert payload["cdc_suspect_count"] == 3
    assert payload["unsynchronized_count"] == 1
    assert payload["unsynchronized_group_count"] == 1
    assert payload["quasi_static_count"] == 1
    assert [k for k in payload if k != "_warnings"][-1] == "quasi_static_count"  # last
    assert payload["_warnings"] == []


def test_static_instead_hides_the_crossing_behind_the_register(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """The contrast that #827 is about: static ties mode_a, so sel_d is not listed."""
    payload = _summary(_root(tmp_path, fixtures_dir), static=["mode_a"])
    assert "sel_d" not in {s["signal_name"] for s in payload["cdc_suspects"]}
    assert payload["static_suppressed_count"] == 1


def test_a_pattern_that_names_no_net_warns(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _summary(_root(tmp_path, fixtures_dir), ["mode_a", "mode_x"])
    assert payload["unmatched_names"] == [{"source": "quasi_static", "name": "mode_x"}]
    assert payload["_warnings"] == [
        "[cdc] quasi_static pattern 'mode_x' matches no net; it marks nothing"
    ]
    assert payload["quasi_static_count"] == 1


def test_query_cdc_marks_and_notes_them(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _root(tmp_path, fixtures_dir)
    run_build(root, options=BuildOptions(quasi_static=["mode_a"]))
    result = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(root))])
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert (
        "note: 1 unsynchronized crossing(s) on [cdc] quasi_static nets are listed "
        "[quasi-static] and not counted above." in lines
    )
    marked = [line for line in lines if line.endswith("[quasi-static]")]
    assert len(marked) == 1 and marked[0].startswith("mode_a ")


def test_config_reads_quasi_static(tmp_path: Path) -> None:
    path = tmp_path / "hdl-kgraph.toml"
    path.write_text('[cdc]\nquasi_static = ["u_cfg/mode_q", "cfg_*"]\n')
    config = BuildConfig.load(path)
    assert config.cdc_quasi_static == ["u_cfg/mode_q", "cfg_*"]
    assert config.warnings == []
    assert resolve_build_options(config).quasi_static == ["u_cfg/mode_q", "cfg_*"]


def test_config_rejects_a_non_list(tmp_path: Path) -> None:
    path = tmp_path / "hdl-kgraph.toml"
    path.write_text('[cdc]\nquasi_static = "mode_a"\n')
    with pytest.raises(ConfigError, match=r"quasi_static"):
        BuildConfig.load(path)


def test_the_list_is_stored_with_the_build(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _root(tmp_path, fixtures_dir)
    run_build(root, options=BuildOptions(quasi_static=["mode_a", "mode_a"]))
    meta = SqliteStore(default_db_path(root)).load_meta()
    assert meta["cdc_quasi_static"] == '["mode_a"]'
    assert quasi_static_from_meta(meta) == ["mode_a"]
    with sqlite3.connect(default_db_path(root)) as conn:
        assert configured_quasi_static(conn) == ["mode_a"]
    assert quasi_static_from_meta({}) == []


@pytest.mark.parametrize(("before", "after"), [([], ["mode_a"]), (["mode_a"], [])])
@pytest.mark.parametrize("bounded", [False, True], ids=["inmem", "bounded"])
def test_update_recomputes_on_a_list_change(
    tmp_path: Path, fixtures_dir: Path, before: list[str], after: list[str], bounded: bool
) -> None:
    """A change of the list alone re-runs the summaries; update == build."""
    root = _root(tmp_path, fixtures_dir)
    run_build(root, options=BuildOptions(quasi_static=before))
    report = run_update(root, options=BuildOptions(quasi_static=after, bounded_link=bounded))
    assert not report.up_to_date
    updated = json.loads(SqliteStore(default_db_path(root)).load_summary("clock_domains") or "{}")
    expected = _summary(root, after)
    expected.pop("_warnings")
    assert updated == expected
    again = run_update(root, options=BuildOptions(quasi_static=after, bounded_link=bounded))
    assert again.up_to_date


def test_merge_unions_the_lists(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _root(tmp_path, fixtures_dir)
    a_db, b_db, out = tmp_path / "a.db", tmp_path / "b.db", tmp_path / "out.db"
    run_build(root, db_path=a_db, options=BuildOptions(quasi_static=["mode_a"]))
    run_build(root, db_path=b_db)
    report = run_merge([a_db, b_db], out)
    assert not report.warnings
    assert SqliteStore(out).load_meta()["cdc_quasi_static"] == '["mode_a"]'
    built = SqliteStore(a_db).load_summary("clock_domains")
    assert SqliteStore(out).load_summary("clock_domains") == built
    with sqlite3.connect(out) as conn:
        assert json.dumps(clock_summary_sql(conn)) == built


def test_the_review_fallback_reads_the_list(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _root(tmp_path, fixtures_dir)
    run_build(root, options=BuildOptions(quasi_static=["mode_a"]))
    store = SqliteStore(default_db_path(root))
    graph, files, meta = store.load()
    payload = store.load_summary("clock_domains")
    assert payload is not None
    stored = build_review_digest(graph, files, meta, clock_summary_payload=payload)
    assert build_review_digest(graph, files, meta, clock_summary_payload=None) == stored
    # Without the list the recompute differs: the setting is read, not lucky.
    without = {k: v for k, v in meta.items() if k != "cdc_quasi_static"}
    assert build_review_digest(graph, files, without, clock_summary_payload=None) != stored


_PORTED = """\
module top(input clka, input clkb, input we, input d, output reg qm, output reg qc);
  wire mode_o;
  regs u_regs (.clka(clka), .we(we), .d(d), .mode_q(mode_o));
  always @(posedge clkb) qm <= mode_o;
  wire mode_c = mode_o;
  always @(posedge clkb) qc <= mode_c;
endmodule
module regs(input clka, input we, input d, output reg mode_q);
  always @(posedge clka) if (we) mode_q <= d;
endmodule
"""


@pytest.mark.parametrize("pattern", ["u_regs/mode_q", "mode_o"])
def test_a_port_connection_carries_it_but_an_assign_copy_does_not(
    tmp_path: Path, pattern: str
) -> None:
    root = tmp_path / "design"
    root.mkdir()
    (root / "top.sv").write_text(_PORTED)
    payload = _summary(root, [pattern])
    assert _rows(payload) == [
        ("mode_c", "no_synchronizer", False),  # a net of its own: listed as before
        ("mode_q", "no_synchronizer", True),  # the register, by either name
    ]
    assert payload["quasi_static_count"] == 1
