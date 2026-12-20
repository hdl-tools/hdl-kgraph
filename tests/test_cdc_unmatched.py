"""Names that match no net (#254).

A ``[cdc] static`` pattern, a ``[cdc] same_clock`` member, or an SDC
``set_case_analysis`` / ``create_generated_clock`` object that matches no
net does nothing. ``build`` and ``update`` warn about each one, ``status
--errors``, ``query cdc`` and ``query rdc`` print it, and the clock payload
lists it (``unmatched_name_count`` / ``unmatched_names``, appended last,
present only when non-empty). A config whose names all match reads exactly
as before.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "cdc_unmatched"
_KEYS = ["unmatched_name_count", "unmatched_names"]
#: The issue's example: `scan_mod` (the net is `scan_mode`) and `clk_z`.
_TYPO = BuildOptions(static=["scan_mod"], same_clock=[["clk_a", "clk_z"]])
_FIXED = BuildOptions(static=["scan_mode"], same_clock=[["clk_a", "clk_b"]])


def _tree(root: Path, fixtures_dir: Path, sdc: str | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / "unmatched.sv", root / "design.sv")
    if sdc is not None:
        shutil.copy(fixtures_dir / _DIR / sdc, root / "clocks.sdc")
    return root


def _payload(root: Path, options: BuildOptions) -> dict:
    """The stored payload, checked against the NetworkX oracle and the SQL
    fallback (which reads the config from the database)."""
    db = default_db_path(root)
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    graph, _f, _m = SqliteStore(db).load()
    assert payload == summary.clock_summary(
        graph, (), options.static, clocks.same_clock_groups(options.same_clock)
    )
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload  # NetworkX / SQL parity
    return payload


def _build(root: Path, options: BuildOptions) -> tuple[list[str], dict]:
    report = run_build(root, options=options)
    return report.warnings, _payload(root, options)


def _names(payload: dict) -> list[tuple[str, str]]:
    return [(r["source"], r["name"]) for r in payload.get("unmatched_names", [])]


# -- the issue's example ------------------------------------------------------


def test_the_example_warns_about_scan_mod_and_clk_z_only(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    warnings, payload = _build(_tree(tmp_path, fixtures_dir), _TYPO)
    assert warnings == [
        "[cdc] static pattern 'scan_mod' matches no net; it ties nothing",
        "[cdc] same_clock member 'clk_z' matches no net (group: clk_a, clk_z)",
    ]
    assert not any("'clk_a'" in w for w in warnings)
    assert list(payload)[-2:] == _KEYS
    assert payload["unmatched_name_count"] == 2
    assert payload["unmatched_names"] == [
        {"source": "static", "name": "scan_mod"},
        {"source": "same_clock", "name": "clk_z", "group": ["clk_a", "clk_z"]},
    ]


def test_the_sdc_form_warns_with_file_and_line(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _tree(tmp_path, fixtures_dir, sdc="unmatched_typo.sdc")
    warnings, payload = _build(root, BuildOptions())
    assert warnings == [
        "SDC set_case_analysis target 'scan_mod' (clocks.sdc:5) matches no net; it ties nothing",
        "SDC generated-clock object 'clk_q' matches no net (group: clk_q, u_buf/clk_o)",
    ]
    assert payload["unmatched_names"] == [
        {"source": "set_case_analysis", "name": "scan_mod", "file": "clocks.sdc", "line": 5},
        {"source": "sdc_same_clock", "name": "clk_q", "group": ["clk_q", "u_buf/clk_o"]},
    ]
    assert "static_nets" not in payload


def test_a_name_declared_only_in_an_excluded_file_is_unmatched(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    root = _tree(tmp_path, fixtures_dir)
    shutil.copy(fixtures_dir / _DIR / "unmatched_excluded.sv", root / "excluded.sv")
    options = BuildOptions(
        static=_TYPO.static, same_clock=_TYPO.same_clock, exclude=("excluded.sv",)
    )
    _warnings, payload = _build(root, options)
    assert _names(payload) == [("static", "scan_mod"), ("same_clock", "clk_z")]
    # Built with the file, both names match.
    with_file = _tree(tmp_path / "with", fixtures_dir)
    shutil.copy(fixtures_dir / _DIR / "unmatched_excluded.sv", with_file / "excluded.sv")
    warnings, payload = _build(with_file, _TYPO)
    assert warnings == []
    assert "unmatched_names" not in payload


def test_the_list_is_capped_and_the_count_exact(tmp_path: Path, fixtures_dir: Path) -> None:
    typos = [f"no_net_{i:02}" for i in range(12)]
    warnings, payload = _build(_tree(tmp_path, fixtures_dir), BuildOptions(static=typos))
    assert payload["unmatched_name_count"] == 12
    assert [r["name"] for r in payload["unmatched_names"]] == typos[: clocks.MAX_UNMATCHED_NAMES]
    assert len(warnings) == clocks.MAX_UNMATCHED_NAMES + 1
    assert warnings[-1].startswith("2 more name(s) match no net")


# -- all names match: nothing changes ----------------------------------------


def test_a_config_whose_names_all_match_adds_nothing(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _tree(tmp_path, fixtures_dir, sdc="unmatched_ok.sdc")
    warnings, payload = _build(root, _FIXED)
    assert warnings == []
    assert not any(key in payload for key in _KEYS)
    assert payload["static_nets"] == ["um_top.scan_mode"]
    db = str(default_db_path(root))
    for args in (["query", "cdc"], ["query", "rdc"], ["status", "--errors"]):
        result = CliRunner().invoke(main, [*args, "--db", db])
        assert result.exit_code == 0, result.output
        assert "matches no net" not in result.output
    result = CliRunner().invoke(main, ["status", "--errors", "--db", db])
    assert result.output == "no parse errors, preprocessor warnings, or skipped files\n"


# -- the CLI --------------------------------------------------------------------


def test_the_cli_warns_notes_and_update_clears_it(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _tree(tmp_path, fixtures_dir, sdc="unmatched_typo.sdc")
    (root / "hdl-kgraph.toml").write_text(
        '[cdc]\nstatic = ["scan_mod"]\nsame_clock = [["clk_a", "clk_z"]]\n'
    )
    result = CliRunner().invoke(main, ["build", str(root)])
    assert result.exit_code == 0, result.output
    assert "warning: [cdc] static pattern 'scan_mod' matches no net" in result.output
    assert "warning: [cdc] same_clock member 'clk_z' matches no net" in result.output
    assert "warning: SDC set_case_analysis target 'scan_mod' (clocks.sdc:5)" in result.output
    db = str(default_db_path(root))
    note = (
        "note: matches no net, so it ties or merges nothing: scan_mod ([cdc] static), "
        "clk_z ([cdc] same_clock), scan_mod (set_case_analysis, clocks.sdc:5), "
        "clk_q (SDC generated clock)."
    )
    for args in (["query", "cdc"], ["query", "rdc"]):
        result = CliRunner().invoke(main, [*args, "--db", db])
        assert result.exit_code == 0, result.output
        assert result.output.splitlines()[0] == note
    result = CliRunner().invoke(main, ["status", "--errors", "--db", db])
    assert result.output.splitlines() == [
        "warning: [cdc] static pattern 'scan_mod' matches no net; it ties nothing",
        "warning: [cdc] same_clock member 'clk_z' matches no net (group: clk_a, clk_z)",
        "warning: SDC set_case_analysis target 'scan_mod' (clocks.sdc:5) matches no net; "
        "it ties nothing",
        "warning: SDC generated-clock object 'clk_q' matches no net (group: clk_q, u_buf/clk_o)",
    ]
    # Fixing the config alone: `update` re-parses nothing and drops those two.
    (root / "hdl-kgraph.toml").write_text(
        '[cdc]\nstatic = ["scan_mode"]\nsame_clock = [["clk_a", "clk_b"]]\n'
    )
    result = CliRunner().invoke(main, ["update", str(root)])
    assert result.exit_code == 0, result.output
    assert "no files re-parsed" in result.output
    assert "[cdc] static pattern" not in result.output
    assert "[cdc] same_clock member" not in result.output
    assert "warning: SDC set_case_analysis target 'scan_mod'" in result.output
    # Fixing the SDC alone: the last ones go too.
    shutil.copy(fixtures_dir / _DIR / "unmatched_ok.sdc", root / "clocks.sdc")
    result = CliRunner().invoke(main, ["update", str(root)])
    assert result.exit_code == 0, result.output
    assert "matches no net" not in result.output
    payload = json.loads(SqliteStore(default_db_path(root)).load_summary("clock_domains") or "{}")
    assert not any(key in payload for key in _KEYS)
    result = CliRunner().invoke(main, ["status", "--errors", "--db", db])
    assert "matches no net" not in result.output


def test_update_reports_the_warning_while_the_typo_stays(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    root = _tree(tmp_path, fixtures_dir)
    run_build(root, options=_FIXED)
    report = run_update(root, options=_TYPO)
    assert report.build is not None
    assert [w.split(" matches")[0] for w in report.build.warnings] == [
        "[cdc] static pattern 'scan_mod'",
        "[cdc] same_clock member 'clk_z'",
    ]
    assert _names(_payload(root, _TYPO)) == [("static", "scan_mod"), ("same_clock", "clk_z")]
