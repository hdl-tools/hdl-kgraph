"""#823: ``[rdc] implies`` declares that asserting one reset always asserts
another.

The data path ``a (rst_a_n) -> q (rst_b_n)`` of one clock is listed in
``rdc_data_crossings``: while ``rst_a_n`` asserts alone, ``a`` changes
asynchronously to the clock. When the reset tree is outside the design (two
ports, say), only a declaration can say that ``rst_a_n`` never asserts alone::

    [rdc]
    implies = [["rst_a_n", "rst_b_n"]]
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
from hdl_kgraph.storage.summaries import clock_summary_sql, configured_implies, implies_from_meta

AB = ("rst_a_n", "rst_b_n")

# (launcher, reader, source resets, reader resets) of each listed entry.
A_Q = ("top.always@14", "top.always@16", ["top.rst_a_n"], ["top.rst_b_n"])
A_R = ("top.always@14", "top.always@21", ["top.rst_a_n"], ["top.rst_c_n"])
Q_P = ("top.always@16", "top.always@18", ["top.rst_b_n"], ["top.rst_a_n"])
E_R = ("top.always@20", "top.always@21", ["top.rst_b_n"], ["top.rst_c_n"])


def _root(tmp_path: Path, fixtures_dir: Path) -> Path:
    root = tmp_path / "design"
    root.mkdir(exist_ok=True)
    src = fixtures_dir / "rdc_reset_implies" / "top.sv"
    (root / "top.sv").write_text(src.read_text())
    return root


@pytest.fixture
def built(tmp_path: Path, fixtures_dir: Path) -> Path:
    root = _root(tmp_path, fixtures_dir)
    run_build(root)
    return default_db_path(root)


def _payload(db: Path, pairs: list[tuple[str, str]]) -> dict[str, Any]:
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.clock_summary(graph, implies=pairs)
    with sqlite3.connect(db) as conn:
        assert clock_summary_sql(conn, implies=pairs) == oracle  # NetworkX == SQL
    return oracle


def _rows(payload: dict[str, Any]) -> list[tuple[str, str, list[str], list[str]]]:
    return [
        (e["launcher"], e["reader"], e["source_resets"], e["reader_resets"])
        for e in payload.get("rdc_data_crossings", [])
    ]


def _qualifiers(payload: dict[str, Any]) -> dict[str, str]:
    return {
        f"{e['launcher']} -> {e['reader']}": e["qualifier"]
        for e in payload.get("rdc_data_crossings", [])
        if "qualifier" in e
    }


def test_without_a_declaration_every_path_is_listed(built: Path) -> None:
    payload = _payload(built, [])
    assert _rows(payload) == [A_Q, A_R, Q_P, E_R]
    assert payload["rdc_data_count"] == 4
    assert "rdc_data_implied_count" not in payload
    assert not _qualifiers(payload)


def test_a_declared_pair_hides_that_direction_only(built: Path) -> None:
    payload = _payload(built, [AB])
    # a -> q is hidden; q -> p (rst_b_n does not assert rst_a_n) stays, and so
    # do the paths into rst_c_n.
    assert _rows(payload) == [A_R, Q_P, E_R]
    assert payload["rdc_data_count"] == 3
    assert payload["rdc_data_implied_count"] == 1
    # e (rst_b_n) now resets whenever rst_a_n asserts, so it qualifies a -> r.
    assert _qualifiers(payload) == {"top.always@14 -> top.always@21": "top.e"}
    assert not payload.get("unmatched_names")


def test_declarations_chain(built: Path) -> None:
    payload = _payload(built, [("rst_a_n", "rst_c_n"), ("rst_c_n", "rst_b_n")])
    # rst_a_n asserts rst_c_n, which asserts rst_b_n: a -> r and a -> q go.
    assert _rows(payload) == [Q_P, E_R]
    assert payload["rdc_data_implied_count"] == 2


def test_a_pattern_that_matches_no_net_warns(built: Path) -> None:
    payload = _payload(built, [("rst_a_n", "nope_n"), ("rst_x_*", "rst_b_n")])
    assert _rows(payload) == [A_Q, A_R, Q_P, E_R]  # nothing implied
    assert "rdc_data_implied_count" not in payload
    assert [u for u in payload["unmatched_names"] if u["source"] == "rdc_implies"] == [
        {"source": "rdc_implies", "name": "nope_n", "pair": ["rst_a_n", "nope_n"]},
        {"source": "rdc_implies", "name": "rst_x_*", "pair": ["rst_x_*", "rst_b_n"]},
    ]
    assert [line for line in clocks.unmatched_lines(payload) if "[rdc]" in line] == [
        "[rdc] implies pattern 'nope_n' matches no net (pair: rst_a_n implies nope_n); "
        "it implies nothing",
        "[rdc] implies pattern 'rst_x_*' matches no net (pair: rst_x_* implies rst_b_n); "
        "it implies nothing",
    ]


def test_every_path_hidden_leaves_only_the_count(tmp_path: Path) -> None:
    (tmp_path / "top.sv").write_text(
        "module top(input clk, input rst_a_n, input rst_b_n, input d, output reg q);\n"
        "  reg a;\n"
        "  always @(posedge clk or negedge rst_a_n) if (!rst_a_n) a <= 1'b0; else a <= d;\n"
        "  always @(posedge clk or negedge rst_b_n) if (!rst_b_n) q <= 1'b0; else q <= a;\n"
        "endmodule\n"
    )
    run_build(tmp_path)
    payload = _payload(default_db_path(tmp_path), [AB])
    assert "rdc_data_count" not in payload and "rdc_data_crossings" not in payload
    assert payload["rdc_data_implied_count"] == 1


def test_query_rdc_counts_the_hidden_paths(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _root(tmp_path, fixtures_dir)
    run_build(root, options=BuildOptions(implies=[AB]))
    result = CliRunner().invoke(main, ["query", "rdc", "--db", str(default_db_path(root))])
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[0] == (
        "1 data path(s) not listed: [rdc] implies declares their source resets assert the reader's"
    )
    assert lines[1].startswith("3 data path(s) between flops of one clock")
    assert "    top.always@14 -> top.always@21 reads a  [qualified by top.e]" in lines


# --- configuration and storage (#823) ---


def _built(root: Path, pairs: list[tuple[str, str]]) -> tuple[dict[str, Any], list[str]]:
    report = run_build(root, options=BuildOptions(implies=pairs))
    db = default_db_path(root)
    stored = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    graph, _f, _m = SqliteStore(db).load()
    assert stored == summary.clock_summary(graph, implies=sorted(set(pairs)))
    with sqlite3.connect(db) as conn:
        assert clock_summary_sql(conn) == stored  # NetworkX == SQL, from the meta
    return stored, report.warnings


def test_config_reads_implies(tmp_path: Path) -> None:
    path = tmp_path / "hdl-kgraph.toml"
    path.write_text('[rdc]\nimplies = [[" rst_a_n", "rst_b_n "]]\norder = 1\n')
    config = BuildConfig.load(path)
    assert config.rdc_implies == [AB]
    assert config.warnings == ["unknown key [rdc].order ignored"]
    assert resolve_build_options(config).implies == [AB]


@pytest.mark.parametrize(
    "value",
    ['"rst_a_n"', '["rst_a_n", "rst_b_n"]', '[["rst_a_n"]]', '[["a", "b", "c"]]', '[["a", " "]]'],
)
def test_config_rejects_a_malformed_list(tmp_path: Path, value: str) -> None:
    path = tmp_path / "hdl-kgraph.toml"
    path.write_text(f"[rdc]\nimplies = {value}\n")
    with pytest.raises(
        ConfigError,
        match=r"\[rdc\]\.implies must be a list of \[reset, implied reset\] pairs "
        "of non-empty strings",
    ):
        BuildConfig.load(path)


def test_config_rejects_a_section_that_is_no_table(tmp_path: Path) -> None:
    path = tmp_path / "hdl-kgraph.toml"
    path.write_text('rdc = "x"\n')
    with pytest.raises(ConfigError, match=r"\[rdc\] must be a table"):
        BuildConfig.load(path)


def test_the_build_stores_the_list_and_warns(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _root(tmp_path, fixtures_dir)
    payload, warnings = _built(root, [AB, ("rst_a_n", "nope_n"), AB])
    assert _rows(payload) == [A_R, Q_P, E_R]
    meta = SqliteStore(default_db_path(root)).load_meta()
    assert json.loads(meta["rdc_implies"]) == [["rst_a_n", "nope_n"], list(AB)]
    assert implies_from_meta(meta["rdc_implies"]) == [("rst_a_n", "nope_n"), AB]
    with sqlite3.connect(default_db_path(root)) as conn:
        assert configured_implies(conn) == [("rst_a_n", "nope_n"), AB]
    assert [w for w in warnings if "[rdc]" in w] == [
        "[rdc] implies pattern 'nope_n' matches no net (pair: rst_a_n implies nope_n); "
        "it implies nothing"
    ]
    assert implies_from_meta(None) == [] and implies_from_meta("{") == []
    assert implies_from_meta('{"a": 1}') == []


@pytest.mark.parametrize(("before", "after"), [([], [AB]), ([AB], [])])
@pytest.mark.parametrize("bounded", [False, True], ids=["inmem", "bounded"])
def test_update_recomputes_on_a_list_change(
    tmp_path: Path,
    fixtures_dir: Path,
    before: list[tuple[str, str]],
    after: list[tuple[str, str]],
    bounded: bool,
) -> None:
    """A change of the list alone re-runs the summaries; update == build."""
    root = _root(tmp_path, fixtures_dir)
    run_build(root, options=BuildOptions(implies=before))
    report = run_update(root, options=BuildOptions(implies=after, bounded_link=bounded))
    assert not report.up_to_date
    updated = json.loads(SqliteStore(default_db_path(root)).load_summary("clock_domains") or "{}")
    expected, _w = _built(root, after)
    assert updated == expected
    again = run_update(root, options=BuildOptions(implies=after, bounded_link=bounded))
    assert again.up_to_date


def test_merge_unions_the_lists(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _root(tmp_path, fixtures_dir)
    a_db, b_db, out = tmp_path / "a.db", tmp_path / "b.db", tmp_path / "out.db"
    run_build(root, db_path=a_db, options=BuildOptions(implies=[AB]))
    run_build(root, db_path=b_db)
    report = run_merge([a_db, b_db], out)
    assert not report.warnings
    assert json.loads(SqliteStore(out).load_meta()["rdc_implies"]) == [list(AB)]
    built = SqliteStore(a_db).load_summary("clock_domains")
    assert SqliteStore(out).load_summary("clock_domains") == built
    with sqlite3.connect(out) as conn:
        assert json.dumps(clock_summary_sql(conn)) == built


def test_merge_config_sets_the_list(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _root(tmp_path, fixtures_dir)
    a_db, out = tmp_path / "a.db", tmp_path / "out.db"
    run_build(root, db_path=a_db)
    config = tmp_path / "merge.toml"
    config.write_text('[rdc]\nimplies = [["rst_a_n", "rst_b_n"]]\n')
    result = CliRunner().invoke(
        main, ["merge", str(a_db), "--db", str(out), "--config", str(config)]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(SqliteStore(out).load_meta()["rdc_implies"]) == [list(AB)]
    payload = json.loads(SqliteStore(out).load_summary("clock_domains") or "{}")
    assert _rows(payload) == [A_R, Q_P, E_R]


def test_the_review_fallback_reads_the_list(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The digest carries no RDC counts, so the setting is checked as passed."""
    root = _root(tmp_path, fixtures_dir)
    run_build(root, options=BuildOptions(implies=[AB]))
    graph, files, meta = SqliteStore(default_db_path(root)).load()
    seen: list[Any] = []
    real = summary.clock_summary

    def spy(*args: Any, **kwargs: Any) -> dict[str, Any]:
        seen.append(kwargs.get("implies"))
        return real(*args, **kwargs)

    monkeypatch.setattr(summary, "clock_summary", spy)
    build_review_digest(graph, files, meta, clock_summary_payload=None)
    without = {k: v for k, v in meta.items() if k != "rdc_implies"}
    build_review_digest(graph, files, without, clock_summary_payload=None)
    assert seen == [[AB], []]
