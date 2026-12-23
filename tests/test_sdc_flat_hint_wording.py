"""#396: the ``query cdc`` / ``query rdc`` hint for an ambiguous flattened
object says what its readings are, as the build warning does (#392).

A ``get_nets`` / ``get_pins`` / register object under a flattened prefix
reads as several *paths* (a net, a pin, a register), not instance paths:
its ``unmatched_names`` entry carries ``flattened_instance: false`` and the
note says ``reads as 2 flattened paths: ...``. A ``get_cells`` instance
keeps ``flattened instance paths`` and its entry is unchanged, byte for
byte. The constraint's (or clock's) ``flat_ambiguous`` attr keeps a list
for instance readings (as since #372, so older graphs read as before) and
``{"paths": [...], "instance": false}`` for the others.

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import networkx as nx
import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_flat_hint_wording"

_N = ["u_x/y_z/n", "u_x_y/z/n"]
_INST = ["u_x/y_z", "u_x_y/z"]

#: (source, name, line, readings, instance) for every line of hint.sdc
#: past the two clocks, in payload order.
_ROWS: list[tuple[str, str, int, list[str], bool]] = [
    ("set_case_analysis", "u_x_y_z", 12, _INST, True),
    ("set_case_analysis", "u_x_y_z/n", 9, _N, False),
    ("sdc_clock", "u_x_y_z/n", 10, _N, False),
    ("set_false_path", "u_x_y_z", 11, _INST, True),
    ("set_false_path", "u_x_y_z/n", 3, _N, False),
    ("set_false_path", "u_x_y_z/n_reg", 6, ["u_x/y_z/n_reg", "u_x_y/z/n_reg"], False),
    ("set_false_path", "u_x_y_z/q", 5, ["u_x/y_z/q", "u_x_y/z/q"], False),
    ("set_false_path", "u_x_y_z/q_reg/D", 4, ["u_x/y_z/q_reg/D", "u_x_y/z/q_reg/D"], False),
    ("set_false_path", "u_x_y_z_q_reg", 7, ["u_x/y_z/q_reg", "u_x_y/z/q_reg"], False),
    ("set_false_path", "u_x_y_z_q_reg/D", 8, ["u_x/y_z/q_reg/D", "u_x_y/z/q_reg/D"], False),
]


def _build(
    root: Path, fixtures_dir: Path, sv: str, sdc: str, sdc_text: str | None = None
) -> tuple[nx.MultiDiGraph, dict[str, Any], Path]:
    root.mkdir(parents=True, exist_ok=True)
    src = fixtures_dir / sv.split("/")[0]
    shutil.copy(fixtures_dir / sv, root / Path(sv).name)
    (root / "c.sdc").write_text(sdc_text if sdc_text is not None else (src / sdc).read_text())
    run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return graph, payload, db


def _entry(source: str, name: str, line: int, readings: list[str], instance: bool) -> dict:
    row: dict[str, Any] = {"source": source, "name": name}
    if source == "sdc_clock":
        row["clock"] = "z"
    row |= {"file": "c.sdc", "line": line, "flattened": readings}
    if not instance:
        row["flattened_instance"] = False
    return row


def _label(source: str) -> str:
    return "SDC clock z" if source == "sdc_clock" else source


def test_payload_marks_object_readings(tmp_path: Path, fixtures_dir: Path) -> None:
    """Every net / pin / register object's entry carries
    ``flattened_instance: false``, last; the two ``get_cells u_x_y_z``
    instance entries carry no such key (#396)."""
    _g, payload, _db = _build(tmp_path, fixtures_dir, f"{_DIR}/hint.sv", "hint.sdc")
    assert payload["unmatched_names"] == [_entry(*r) for r in _ROWS]
    assert payload["unmatched_name_count"] == len(_ROWS)
    for row in payload["unmatched_names"]:
        if "flattened_instance" in row:
            assert list(row)[-1] == "flattened_instance"


@pytest.mark.parametrize("sub", ["cdc", "rdc"])
def test_note_says_paths_for_objects(tmp_path: Path, fixtures_dir: Path, sub: str) -> None:
    """``query cdc`` / ``query rdc`` say "flattened paths" for a net, pin
    or register object (folded registers too) and keep "flattened instance
    paths" for the instance (#396)."""
    _g, _p, db = _build(tmp_path, fixtures_dir, f"{_DIR}/hint.sv", "hint.sdc")
    out = CliRunner().invoke(main, ["query", sub, "--db", str(db)])
    assert out.exit_code == 0, out.output
    for source, name, line, readings, instance in _ROWS:
        what = "instance paths" if instance else "paths"
        assert (
            f"{name} ({_label(source)}, c.sdc:{line}; reads as 2 flattened {what}: "
            f"{', '.join(readings)})"
        ) in out.output
    assert out.output.count("flattened instance paths") == 2


def test_note_matches_build_warning(tmp_path: Path, fixtures_dir: Path) -> None:
    """The note and the build warning use the same word for each object."""
    root = tmp_path / "w"
    root.mkdir()
    shutil.copy(fixtures_dir / _DIR / "hint.sv", root / "hint.sv")
    (root / "c.sdc").write_text((fixtures_dir / _DIR / "hint.sdc").read_text())
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    out = CliRunner().invoke(main, ["query", "cdc", "--db", str(db)])
    assert out.exit_code == 0, out.output
    for _source, name, line, readings, instance in _ROWS:
        what = "instance paths" if instance else "paths"
        warning = next(w for w in report.warnings if f"name {name!r} (c.sdc:{line})" in w)
        assert f"reads as 2 flattened {what} ({', '.join(readings)})" in warning


def test_attr_shape(tmp_path: Path, fixtures_dir: Path) -> None:
    """The stored attr keeps a list for instance readings and marks the
    others ``{"paths": [...], "instance": false}`` (#396)."""
    graph, _p, _db = _build(tmp_path, fixtures_dir, f"{_DIR}/hint.sv", "hint.sdc")
    by_line = {
        d["line_span"][0]: d["attrs"]["flat_ambiguous"]
        for _n, d in graph.nodes(data=True)
        if "flat_ambiguous" in d.get("attrs", {})
    }
    assert by_line[11] == {"u_x_y_z": _INST}
    assert by_line[12] == {"u_x_y_z": _INST}
    assert by_line[3] == {"u_x_y_z/n": {"paths": _N, "instance": False}}
    assert by_line[10] == {"u_x_y_z/n": {"paths": _N, "instance": False}}


def test_more_than_three_paths(tmp_path: Path, fixtures_dir: Path) -> None:
    """A net under a 4-way prefix: ``flattened`` is capped at three, then
    ``flattened_count`` and ``flattened_instance``; the note says
    "4 flattened paths: ..., +1 more" (#396)."""
    _g, payload, db = _build(
        tmp_path,
        fixtures_dir,
        "sdc_flattened_ambiguous/ambig.sv",
        "",
        "create_clock -name ca -period 10 [get_ports clk_a]\n"
        "create_clock -name cb -period 7 [get_ports clk_b]\n"
        "set_false_path -to [get_nets u_a_b_c_d/q]\n",
    )
    assert payload["unmatched_names"] == [
        {
            "source": "set_false_path",
            "name": "u_a_b_c_d/q",
            "file": "c.sdc",
            "line": 3,
            "flattened": ["u_a/b/c_d/q", "u_a/b_c_d/q", "u_a_b/c_d/q"],
            "flattened_count": 4,
            "flattened_instance": False,
        }
    ]
    out = CliRunner().invoke(main, ["query", "cdc", "--db", str(db)])
    assert out.exit_code == 0, out.output
    assert (
        "u_a_b_c_d/q (set_false_path, c.sdc:3; reads as 4 flattened paths: "
        "u_a/b/c_d/q, u_a/b_c_d/q, u_a_b/c_d/q, +1 more)." in out.output
    )


def test_readings_accept_both_attr_forms() -> None:
    """``flat_ambiguous_readings`` reads a list (instance paths, as a graph
    built before #396 stores every reading) and the marked mapping."""
    rows = [
        ("tc1", {"flat_ambiguous": {"u_x_y_z": _INST}}, "c.sdc", 3),
        ("tc2", {"flat_ambiguous": {"u_x_y_z/n": {"paths": _N, "instance": False}}}, "c.sdc", 4),
        ("tc3", {"flat_ambiguous": {"u_e": {"paths": []}}}, "c.sdc", 5),
        ("tc4", {}, "c.sdc", 6),
    ]
    assert clocks.flat_ambiguous_readings(rows) == {
        ("u_x_y_z", "c.sdc", 3): clocks.FlatReadings(_INST, True),
        ("u_x_y_z/n", "c.sdc", 4): clocks.FlatReadings(_N, False),
    }


def test_old_payload_keeps_instance_wording(tmp_path: Path, fixtures_dir: Path) -> None:
    """A payload entry without ``flattened_instance`` (a graph built before
    #396) still prints "flattened instance paths", byte for byte."""
    _g, _p, db = _build(tmp_path, fixtures_dir, f"{_DIR}/hint.sv", "hint.sdc")
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    for row in payload["unmatched_names"]:
        row.pop("flattened_instance", None)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE summaries SET payload = ? WHERE name = 'clock_domains'",
            (json.dumps(payload),),
        )
    out = CliRunner().invoke(main, ["query", "cdc", "--db", str(db)])
    assert out.exit_code == 0, out.output
    assert "flattened paths" not in out.output
    assert out.output.count("flattened instance paths") == len(_ROWS)
