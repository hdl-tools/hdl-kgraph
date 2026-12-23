"""#392: a ``get_nets`` / ``get_pins`` / register object under a flattened
instance prefix that reads as several instance paths (#351, #372).

The build warning names the object's own query and the whole object, with
its readings (``SDC get_nets name 'u_x_y_z/n' ... reads as 2 flattened
paths (u_x/y_z/n, u_x_y/z/n)``), and its ``unmatched_names`` entry
(``set_false_path``, ``set_case_analysis`` or ``sdc_clock``) carries
``flattened`` (and ``flattened_instance: false``, #396), so ``query cdc``
/ ``query rdc`` print the hint, "flattened paths" as the warning. A plain
``get_cells`` instance keeps its #372 wording.

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_flattened_objects"


def _built(root: Path, fixtures_dir: Path, sdc: str) -> tuple[dict[str, Any], list[str], Path]:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / "objs.sv", root / "objs.sv")
    (root / "c.sdc").write_text((fixtures_dir / _DIR / "clocks.sdc").read_text() + sdc)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "SDC" in w], db


def _ambiguous(query: str, name: str, tail: str, what: str = "paths") -> str:
    return (
        f"SDC {query} name {name!r} (c.sdc:3) reads as 2 flattened {what} "
        f"(u_x/y_z{tail}, u_x_y/z{tail}); it names none of them, so name one by its path"
    )


def _fp_miss(name: str) -> str:
    return f"SDC set_false_path object {name!r} (c.sdc:3) matches no net; it waives nothing"


@pytest.mark.parametrize(
    ("line", "query", "name", "tail"),
    [
        ("set_false_path -through [get_nets u_x_y_z/n]", "get_nets", "u_x_y_z/n", "/n"),
        (
            "set_false_path -to [get_pins u_x_y_z/q_reg/D]",
            "get_pins",
            "u_x_y_z/q_reg/D",
            "/q_reg/D",
        ),
        (
            "set_false_path -through [get_pins u_x_y_z/n_reg/Q]",
            "get_pins",
            "u_x_y_z/n_reg/Q",
            "/n_reg/Q",
        ),
        ("set_false_path -from [get_cells u_x_y_z/n_reg]", "get_cells", "u_x_y_z/n_reg", "/n_reg"),
        # A register folded into the flattened name (#373): the pin form
        # named get_cells before #392.
        ("set_false_path -to [get_pins u_x_y_z_q_reg/D]", "get_pins", "u_x_y_z_q_reg/D", ""),
    ],
    ids=["nets-through", "pins-to", "pins-through", "register-from", "folded-pin"],
)
def test_false_path_object_warning_and_hint(
    tmp_path: Path, fixtures_dir: Path, line: str, query: str, name: str, tail: str
) -> None:
    """The warning names the query and the whole object; the
    ``set_false_path`` entry carries ``flattened``; ``query cdc`` and
    ``query rdc`` print the readings (#392)."""
    payload, warnings, db = _built(tmp_path, fixtures_dir, line + "\n")
    if tail:
        readings = [f"u_x/y_z{tail}", f"u_x_y/z{tail}"]
        expected = _ambiguous(query, name, tail)
    else:  # folded: the readings split the register off the prefix
        readings = ["u_x/y_z/q_reg/D", "u_x_y/z/q_reg/D"]
        expected = (
            f"SDC {query} name {name!r} (c.sdc:3) reads as 2 flattened paths "
            "(u_x/y_z/q_reg/D, u_x_y/z/q_reg/D); it names none of them, so name one by its path"
        )
    assert warnings == [expected, _fp_miss(name)]
    assert payload["unmatched_names"] == [
        {
            "source": "set_false_path",
            "name": name,
            "file": "c.sdc",
            "line": 3,
            "flattened": readings,
            "flattened_instance": False,
        }
    ]
    for sub in ("cdc", "rdc"):
        out = CliRunner().invoke(main, ["query", sub, "--db", str(db)])
        assert out.exit_code == 0, out.output
        assert (
            f"note: matches no net, so it waives nothing: {name} (set_false_path, c.sdc:3; "
            f"reads as 2 flattened paths: {', '.join(readings)})." in out.output
        )


def test_case_analysis_object(tmp_path: Path, fixtures_dir: Path) -> None:
    """A ``set_case_analysis`` ``get_nets`` object: the query and object in
    the warning, ``flattened`` on its entry and in the note (#392)."""
    payload, warnings, db = _built(
        tmp_path, fixtures_dir, "set_case_analysis 0 [get_nets u_x_y_z/n]\n"
    )
    assert warnings == [
        _ambiguous("get_nets", "u_x_y_z/n", "/n"),
        "SDC set_case_analysis target 'u_x_y_z/n' (c.sdc:3) matches no net; it ties nothing",
    ]
    assert payload["unmatched_names"] == [
        {
            "source": "set_case_analysis",
            "name": "u_x_y_z/n",
            "file": "c.sdc",
            "line": 3,
            "flattened": ["u_x/y_z/n", "u_x_y/z/n"],
            "flattened_instance": False,
        }
    ]
    out = CliRunner().invoke(main, ["query", "cdc", "--db", str(db)])
    assert out.exit_code == 0, out.output
    assert (
        "note: matches no net, so it ties or merges nothing: u_x_y_z/n (set_case_analysis, "
        "c.sdc:3; reads as 2 flattened paths: u_x/y_z/n, u_x_y/z/n)." in out.output
    )


def test_clock_object(tmp_path: Path, fixtures_dir: Path) -> None:
    """A ``create_clock`` ``get_nets`` object: the ``sdc_clock`` entry
    carries ``flattened`` too (#392)."""
    payload, warnings, db = _built(
        tmp_path, fixtures_dir, "create_clock -name z -period 3 [get_nets u_x_y_z/n]\n"
    )
    assert warnings == [
        _ambiguous("get_nets", "u_x_y_z/n", "/n"),
        "SDC clock 'z' object 'u_x_y_z/n' (c.sdc:3) matches no net",
    ]
    assert payload["unmatched_names"] == [
        {
            "source": "sdc_clock",
            "name": "u_x_y_z/n",
            "clock": "z",
            "file": "c.sdc",
            "line": 3,
            "flattened": ["u_x/y_z/n", "u_x_y/z/n"],
            "flattened_instance": False,
        }
    ]
    out = CliRunner().invoke(main, ["query", "cdc", "--db", str(db)])
    assert out.exit_code == 0, out.output
    assert (
        "u_x_y_z/n (SDC clock z, c.sdc:3; reads as 2 flattened paths: "
        "u_x/y_z/n, u_x_y/z/n)." in out.output
    )


def test_case_analysis_cell_gets_hint(tmp_path: Path, fixtures_dir: Path) -> None:
    """A ``set_case_analysis`` ``get_cells`` instance keeps its #351
    warning and now carries ``flattened`` on its entry as well (#392)."""
    payload, warnings, _db = _built(
        tmp_path, fixtures_dir, "set_case_analysis 0 [get_cells u_x_y_z]\n"
    )
    assert warnings[0] == _ambiguous("get_cells", "u_x_y_z", "", "instance paths")
    assert payload["unmatched_names"] == [
        {
            "source": "set_case_analysis",
            "name": "u_x_y_z",
            "file": "c.sdc",
            "line": 3,
            "flattened": ["u_x/y_z", "u_x_y/z"],
        }
    ]


def test_cells_instance_unchanged(tmp_path: Path, fixtures_dir: Path) -> None:
    """The plain ``get_cells`` instance keeps the #372 wording, byte for
    byte; two objects under one prefix each get their own warning."""
    payload, warnings, _db = _built(
        tmp_path,
        fixtures_dir,
        "set_false_path -to [get_cells u_x_y_z]\n"
        "set_false_path -through [get_nets {u_x_y_z/n u_x_y_z/q}]\n",
    )
    assert (
        "SDC get_cells name 'u_x_y_z' (c.sdc:3) reads as 2 flattened instance paths "
        "(u_x/y_z, u_x_y/z); it names none of them, so name one by its path"
    ) in warnings
    flat = {r["name"]: r.get("flattened") for r in payload["unmatched_names"]}
    assert flat == {
        "u_x_y_z": ["u_x/y_z", "u_x_y/z"],
        "u_x_y_z/n": ["u_x/y_z/n", "u_x_y/z/n"],
        "u_x_y_z/q": ["u_x/y_z/q", "u_x_y/z/q"],
    }
    assert sum("SDC get_nets name" in w for w in warnings) == 2


def test_explicit_path_unaffected(tmp_path: Path, fixtures_dir: Path) -> None:
    """Naming the object by its path waives it with no warning."""
    payload, warnings, _db = _built(
        tmp_path, fixtures_dir, "set_false_path -through [get_nets u_x/y_z/n]\n"
    )
    assert warnings == []
    assert "unmatched_names" not in payload
