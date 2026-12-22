"""Ambiguous flattened ``get_cells`` hints carried into ``unmatched_names`` and
``query cdc`` / ``query rdc`` notes, plus ``waives nothing`` wording for
``set_false_path`` notes (#372).

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_flattened_ambiguous"


def _built(
    root: Path, fixtures_dir: Path, sdc: str, sdc_name: str = "clocks.sdc"
) -> tuple[dict[str, Any], list[str], Path]:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / "ambig.sv", root / "ambig.sv")
    text = (fixtures_dir / _DIR / sdc_name).read_text()
    (root / "c.sdc").write_text(text + sdc)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "SDC" in w], db


def test_ambiguous_flattened_payload_and_query_note(tmp_path: Path, fixtures_dir: Path) -> None:
    """2-way ambiguous flattened name carries ``flattened`` in unmatched_names
    and prints its readings in ``query cdc`` and ``query rdc``, while keeping
    the build warnings unchanged (#372)."""
    payload, warnings, db = _built(
        tmp_path, fixtures_dir, "set_false_path -to [get_cells u_x_y_z]\n"
    )
    assert warnings == [
        "SDC get_cells name 'u_x_y_z' (c.sdc:3) reads as 2 flattened instance paths "
        "(u_x/y_z, u_x_y/z); it names none of them, so name one by its path",
        "SDC set_false_path object 'u_x_y_z' (c.sdc:3) matches no net; it waives nothing",
    ]
    assert payload["unmatched_names"] == [
        {
            "source": "set_false_path",
            "name": "u_x_y_z",
            "file": "c.sdc",
            "line": 3,
            "flattened": ["u_x/y_z", "u_x_y/z"],
        }
    ]
    for sub in ("cdc", "rdc"):
        out = CliRunner().invoke(main, ["query", sub, "--db", str(db)])
        assert out.exit_code == 0, out.output
        assert (
            "note: matches no net, so it waives nothing: "
            "u_x_y_z (set_false_path, c.sdc:3; reads as 2 flattened instance paths: "
            "u_x/y_z, u_x_y/z)." in out.output
        )


def test_ambiguous_flattened_cap_and_more(tmp_path: Path, fixtures_dir: Path) -> None:
    """4-way ambiguous flattened name caps ``flattened`` at MAX_FLAT_LISTED (3)
    and records ``flattened_count``."""
    payload, warnings, db = _built(
        tmp_path, fixtures_dir, "set_false_path -to [get_cells u_a_b_c_d]\n"
    )
    assert warnings == [
        "SDC get_cells name 'u_a_b_c_d' (c.sdc:3) reads as 4 flattened instance paths "
        "(u_a/b/c_d, u_a/b_c_d, u_a_b/c_d, +1 more); it names none of them, "
        "so name one by its path",
        "SDC set_false_path object 'u_a_b_c_d' (c.sdc:3) matches no net; it waives nothing",
    ]
    assert payload["unmatched_names"] == [
        {
            "source": "set_false_path",
            "name": "u_a_b_c_d",
            "file": "c.sdc",
            "line": 3,
            "flattened": ["u_a/b/c_d", "u_a/b_c_d", "u_a_b/c_d"],
            "flattened_count": 4,
        }
    ]
    out = CliRunner().invoke(main, ["query", "cdc", "--db", str(db)])
    assert out.exit_code == 0, out.output
    assert (
        "note: matches no net, so it waives nothing: "
        "u_a_b_c_d (set_false_path, c.sdc:3; reads as 4 flattened instance paths: "
        "u_a/b/c_d, u_a/b_c_d, u_a_b/c_d, +1 more)." in out.output
    )


def test_unambiguous_and_typo_boundaries(tmp_path: Path, fixtures_dir: Path) -> None:
    """Explicit path waives cleanly with no unmatched entry; a plain typo has
    no ``flattened`` key and prints the concise ``waives nothing`` note."""
    payload, warnings, _db = _built(
        tmp_path / "ok", fixtures_dir, "set_false_path -to [get_cells u_x/y_z]\n"
    )
    assert warnings == []
    assert "unmatched_names" not in payload

    payload2, warnings2, db2 = _built(
        tmp_path / "typo", fixtures_dir, "set_false_path -to [get_cells u_nope]\n"
    )
    assert warnings2 == [
        "SDC set_false_path object 'u_nope' (c.sdc:3) matches no net; it waives nothing"
    ]
    assert payload2["unmatched_names"] == [
        {"source": "set_false_path", "name": "u_nope", "file": "c.sdc", "line": 3}
    ]
    out = CliRunner().invoke(main, ["query", "cdc", "--db", str(db2)])
    assert out.exit_code == 0, out.output
    assert (
        "note: matches no net, so it waives nothing: u_nope (set_false_path, c.sdc:3)."
        in out.output
    )


def test_mixed_sources_note_wording(tmp_path: Path, fixtures_dir: Path) -> None:
    """When both ``set_case_analysis`` and ``set_false_path`` miss, the note
    uses ``ties, merges or waives nothing`` and still attaches the flattened
    readings to the ``set_false_path`` entry (#372)."""
    _payload, _warnings, db = _built(
        tmp_path,
        fixtures_dir,
        "set_case_analysis 0 [get_nets nosuch_tie]\nset_false_path -to [get_cells u_x_y_z]\n",
    )
    out = CliRunner().invoke(main, ["query", "cdc", "--db", str(db)])
    assert out.exit_code == 0, out.output
    assert (
        "note: matches no net, so it ties, merges or waives nothing: "
        "nosuch_tie (set_case_analysis, c.sdc:3), "
        "u_x_y_z (set_false_path, c.sdc:4; reads as 2 flattened instance paths: "
        "u_x/y_z, u_x_y/z)." in out.output
    )
