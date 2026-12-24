"""A ``get_pins`` glob matching pins of a hierarchical instance and nets (#431).

In a joint ``set_false_path`` every match of such a glob (``{u/[qs]}``) was
read as a pin on the path, so it waived nothing where the list ``{u/s u/q}``
did, and ``{u/[qm]}`` waived the crossing on the net ``m``. Each match now has
its own reading, and the note names the pins it is about.
NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.cli.query import _cdc_unmatched_note
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.graph.clocks import MAX_FLAT_LISTED
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_CLOCKS = """create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
"""
_OPTIONS = BuildOptions(top=["gtop"])


def _payload(root: Path) -> dict[str, Any]:
    db = default_db_path(root)
    payload = summary.clock_summary(SqliteStore(db).load()[0])
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload


def _built(root: Path, fixtures_dir: Path, sdc: str) -> tuple[dict[str, Any], list[str]]:
    shutil.copytree(fixtures_dir / "sdc_pin_globs", root)
    (root / "globs.sdc").write_text(f"{_CLOCKS}{sdc}\n")
    report = run_build(root, options=_OPTIONS)
    return _payload(root), [w for w in report.warnings if "globs.sdc" in w]


def _waived(payload: dict[str, Any]) -> list[str]:
    waived = [e["signal_name"] for e in payload.get("cdc_suppressed", [])]
    listed = [e["signal_name"] for e in payload["cdc_suspects"]]
    assert sorted(waived + listed) == ["d", "m", "w"]
    return sorted(waived)


def _pins(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [e for e in payload.get("unmatched_names", []) if e["source"] == "sdc_pin_direction"]


@pytest.mark.parametrize(
    ("command", "names", "listed", "waived"),
    [
        ("-from [get_clocks a] -to [get_pins {%s}]", "u/[qs]", "u/q u/s", ["d"]),
        ("-from [get_clocks a] -to [get_pins {%s}]", "u/[sde]", "u/s u/d u/e", ["d"]),
        (
            "-from [get_clocks a] -to [get_pins {%s}]",
            "u/?",
            "u/d u/e u/q u/o u/s u/l u/m u/n",
            ["d", "m"],
        ),
        ("-to [get_clocks b] -from [get_pins {%s}]", "u/[el]", "u/e u/l", ["w"]),
        ("-to [get_clocks b] -from [get_pins {%s}]", "u/[lo]", "u/l u/o", ["w"]),
        # A net that starts the crossing ends no path: this waived `m`, silently.
        ("-from [get_clocks a] -to [get_pins {%s}]", "u/[qm]", "u/q u/m", []),
        ("-from [get_clocks a] -to [get_pins {%s}]", "u/[qn]", "u/q u/n", ["m"]),
        # Pins only: points on the path, as before (`d` passes `u/d`).
        ("-from [get_clocks a] -to [get_pins {%s}]", "u/[eq]", "u/e u/q", []),
        ("-to [get_clocks b] -from [get_pins {%s}]", "u/[de]", "u/d u/e", ["d"]),
        # The other option still has to match the same crossing.
        ("-from [get_pins u/l] -to [get_pins {%s}]", "u/[qs]", "u/q u/s", []),
        # Alone, a net names the crossings on it, none here.
        ("-to [get_pins {%s}]", "u/[qs]", "u/q u/s", []),
        ("-from [get_pins {%s}]", "u/[el]", "u/e u/l", []),
    ],
)
def test_a_glob_waives_what_the_list_of_its_matches_does(
    command: str,
    names: str,
    listed: str,
    waived: list[str],
    tmp_path: Path,
    fixtures_dir: Path,
) -> None:
    glob, _w = _built(tmp_path / "glob", fixtures_dir, f"set_false_path {command % names}")
    plain, _w = _built(tmp_path / "list", fixtures_dir, f"set_false_path {command % listed}")
    assert _waived(glob) == _waived(plain) == waived


def test_the_note_names_the_pin_of_a_mixed_glob(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings = _built(
        tmp_path / "r", fixtures_dir, "set_false_path -from [get_clocks a] -to [get_pins {u/[qs]}]"
    )
    [row] = _pins(payload)
    assert row == {
        "source": "sdc_pin_direction",
        "name": "u/[qs]",
        "file": "globs.sdc",
        "line": 3,
        "role": "to",
        "direction": "output",
        "pins": ["u/q"],
    }
    assert list(row)[-1] == "pins"
    assert warnings == [
        "SDC set_false_path -to object 'u/[qs]' (globs.sdc:3) matches an output pin of a "
        "hierarchical instance (u/q), which is no path endpoint: the pin is read as a point on "
        "the path, waiving only the crossings on its net that pass it; to waive a flop's "
        "crossings, name the flop"
    ]
    assert "u/[qs] (-to output pin (u/q), globs.sdc:3)" in _cdc_unmatched_note(payload)


def test_a_glob_of_noted_pins_only_keeps_its_note(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings = _built(
        tmp_path / "r", fixtures_dir, "set_false_path -to [get_clocks b] -from [get_pins {u/[de]}]"
    )
    [row] = _pins(payload)
    assert "pins" not in row
    assert "of a hierarchical instance, which is no path startpoint: it is read" in warnings[0]


def test_many_pins_are_counted(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings = _built(
        tmp_path / "r", fixtures_dir, "set_false_path -to [get_clocks b] -from [get_pins u/*]"
    )
    [row] = _pins(payload)
    assert row["pins"] == ["u/ca", "u/cb", "u/d"]
    assert (len(row["pins"]), row["pin_count"]) == (MAX_FLAT_LISTED, 4)
    assert "(u/ca, u/cb, u/d, +1 more)" in warnings[0]


def test_the_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    shutil.copytree(fixtures_dir / "sdc_pin_globs", tmp_path / "r")
    run_build(tmp_path / "r", options=_OPTIONS)
    assert _waived(_payload(tmp_path / "r")) == ["d", "w"]


def test_update_equals_build_when_a_match_becomes_a_port(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """`s` as an output port is a pin: the glob then waives nothing."""
    sdc = "set_false_path -from [get_clocks a] -to [get_pins {u/[qs]}]"
    root = tmp_path / "r"
    before, _w = _built(root, fixtures_dir, sdc)
    assert _waived(before) == ["d"]
    path = root / "base.sv"
    text = path.read_text().replace("output logic q, o);", "output logic q, o, s);")
    path.write_text(text.replace("logic s, l, m, n;", "logic l, m, n;"))
    run_update(root, options=_OPTIONS)
    updated = _payload(root)
    assert _waived(updated) == []
    assert "pins" not in _pins(updated)[0]
    run_build(root, options=_OPTIONS)
    assert _payload(root) == updated
