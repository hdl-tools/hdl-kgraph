"""The note of #294 asks for every launching register (#585).

``-to [get_ports x]`` names the port of ``top``. Where it waives a crossing at
the port ``x`` of a sub-module instead, a ``sdc_port_waiver`` entry says so. A
crossing is waived when each of its launching registers is (#517), but the note
was judged for the one the row names, the first: a second false path on that
one took the note away while the other register was still waived by the wrong
port only. NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import re
import shutil
from itertools import combinations
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_port_waiver_launchers"
_PORT = "set_false_path -to [get_ports x]"


def _built(root: Path, fixtures_dir: Path, design: str, *lines: str) -> dict[str, Any]:
    if not (root / design).exists():
        shutil.copy(fixtures_dir / _DIR / design, root / design)
    clocks = (fixtures_dir / _DIR / "first.sdc").read_text().splitlines()[:2]
    (root / "c.sdc").write_text("\n".join([*clocks, *lines]) + "\n")
    run_build(root)
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:  # closes it
        assert clock_summary_sql(conn) == payload
    return payload


def _from(number: int) -> str:
    return f"set_false_path -from [get_cells a{number}_q_reg]"


def _notes(payload: dict[str, Any]) -> list[tuple[str, int]]:
    """The notes of a payload whose one crossing is waived."""
    assert (payload["cdc_suspect_count"], payload["cdc_suppressed_count"]) == (0, 1)
    rows = payload.get("unmatched_names", [])
    assert {row["source"] for row in rows} <= {"sdc_port_waiver"}
    return [(row["name"], row["waived_count"]) for row in rows]


@pytest.mark.parametrize("port_first", [True, False])
@pytest.mark.parametrize(
    ("design", "covered"),
    [("two.sv", c) for n in range(3) for c in combinations((1, 2), n)]
    + [("three.sv", c) for n in range(4) for c in combinations((1, 2, 3), n)],
)
def test_each_register(
    tmp_path: Path, fixtures_dir: Path, design: str, covered: tuple[int, ...], port_first: bool
) -> None:
    """The note goes only when another false path covers every register."""
    others = [_from(number) for number in covered]
    lines = [_PORT, *others] if port_first else [*others, _PORT]
    count = 2 if design == "two.sv" else 3
    expected = [] if len(covered) == count else [("x", 1)]
    assert _notes(_built(tmp_path, fixtures_dir, design, *lines)) == expected


@pytest.mark.parametrize("covered", [1, 2])
def test_registers_in_the_other_order(tmp_path: Path, fixtures_dir: Path, covered: int) -> None:
    text = (fixtures_dir / _DIR / "two.sv").read_text()
    first, second = re.findall(r"  always_ff @\(posedge ca\).*\n", text)
    (tmp_path / "two.sv").write_text(text.replace(first + second, second + first))
    payload = _built(tmp_path, fixtures_dir, "two.sv", _PORT, _from(covered))
    assert _notes(payload) == [("x", 1)]


@pytest.mark.parametrize("covered", [1, 2])
def test_a_reset(tmp_path: Path, fixtures_dir: Path, covered: int) -> None:
    payload = _built(tmp_path, fixtures_dir, "reset.sv", _PORT, _from(covered))
    assert _notes(payload) == [("x", 1)]
    assert payload["rdc_suppressed_count"] == 2  # one per launching register


@pytest.mark.parametrize("covered", [1, 2])
def test_half_false_paths(tmp_path: Path, fixtures_dir: Path, covered: int) -> None:
    halves = [_PORT.replace(" -to", f" -{half} -to") for half in ("setup", "hold")]
    payload = _built(tmp_path, fixtures_dir, "two.sv", *halves, _from(covered))
    assert _notes(payload) == [("x", 1), ("x", 1)]


@pytest.mark.parametrize(
    "line",
    [
        "set_false_path -to [get_cells u_sub]",
        "set_false_path -to [get_pins u_sub/x]",
        "set_false_path -through [get_nets m]",
    ],
)
def test_a_line_that_covers_all_of_them(tmp_path: Path, fixtures_dir: Path, line: str) -> None:
    """The note is right to go."""
    assert _notes(_built(tmp_path, fixtures_dir, "two.sv", _PORT, _from(1), line)) == []


def test_no_note_without_a_waiver(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _built(tmp_path, fixtures_dir, "two.sv", _from(1))
    assert payload["cdc_suspect_count"] == 1
    assert "unmatched_names" not in payload
