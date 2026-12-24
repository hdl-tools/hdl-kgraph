"""#523: a half false path ``-through`` a net with logic before the crossing.

``-setup -through [get_nets a_q]`` with ``-hold -from [get_clocks a] -to
[get_cells q_reg]`` waives the crossing on ``m = ~a_q``, but the first line was
still said to complete nothing: it was judged by the crossings on ``a_q``
itself, and there is none. It is judged by every crossing it matches now, as a
half on a pin or an instance is. No verdict changes. NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import (
    CDC_READING,
    CDC_READING_META,
    default_db_path,
    run_build,
    run_update,
)
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_half_through"
_HOLD_Q = "-hold -from [get_clocks a] -to [get_cells q_reg]"
_HOLD_Y = "-hold -from [get_clocks a] -to [get_cells y_reg]"
_HOLD_Z = "-hold -from [get_clocks a] -to [get_cells z_reg]"


def _built(
    root: Path, fixtures_dir: Path, design: str, *lines: str
) -> tuple[list[str], list[str], list[str]]:
    """``(listed nets, objects said as an uncompleted half, warnings on one)``
    of *design* with a false path per line."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / design, root / design)
    sdc = (fixtures_dir / _DIR / "clocks.sdc").read_text()
    (root / "c.sdc").write_text(sdc + "".join(f"set_false_path {line}\n" for line in lines))
    report = run_build(root)
    store = SqliteStore(default_db_path(root))
    graph, _f, _m = store.load()
    payload: dict[str, Any] = summary.clock_summary(graph)
    assert json.loads(store.load_summary("clock_domains") or "{}") == payload
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    rows = payload.get("unmatched_names", [])
    halves = [r["name"] for r in rows if r["source"] == "sdc_half_false_path"]
    assert len(rows) == len(halves)
    return (
        sorted(s["signal_name"] for s in payload["cdc_suspects"]),
        halves,
        [w for w in report.warnings if "half" in w or "one edge" in w or "-setup" in w],
    )


@pytest.mark.parametrize(
    ("through", "hold", "left"),
    [
        ("[get_nets a_q]", _HOLD_Q, "n"),
        ("[get_pins a_q_reg/Q]", _HOLD_Q, "n"),
        ("[get_nets k_q]", _HOLD_Y, "m"),
        ("[get_nets k]", _HOLD_Y, "m"),
        ("[get_pins u/d]", _HOLD_Y, "m"),
        ("[get_pins u/q]", _HOLD_Y, "m"),
        ("[get_cells u]", _HOLD_Y, "m"),
    ],
)
def test_completed_past_logic(
    tmp_path: Path, fixtures_dir: Path, through: str, hold: str, left: str
) -> None:
    listed, halves, warnings = _built(
        tmp_path, fixtures_dir, "half.sv", f"-setup -through {through}", hold
    )
    assert listed == [left]
    assert halves == []
    assert warnings == []


@pytest.mark.parametrize(
    "other",
    [
        "-hold -through [get_nets a_q]",
        "-hold -to [get_nets m]",
        "-hold -through [get_nets a_q] -to [get_clocks b]",
    ],
)
def test_completed_by_other_forms(tmp_path: Path, fixtures_dir: Path, other: str) -> None:
    listed, halves, _w = _built(
        tmp_path, fixtures_dir, "half.sv", "-setup -through [get_nets a_q]", other
    )
    assert (listed, halves) == (["n"], [])


def test_completed_by_transition(tmp_path: Path, fixtures_dir: Path) -> None:
    listed, halves, _w = _built(
        tmp_path,
        fixtures_dir,
        "half.sv",
        "-rise -through [get_nets a_q]",
        _HOLD_Q.replace("-hold", "-fall"),
    )
    assert (listed, halves) == (["n"], [])


@pytest.mark.parametrize(
    "through", ["[get_nets a_q]", "[get_nets k]", "[get_pins u/d]", "[get_cells u]"]
)
def test_a_half_alone_is_said(tmp_path: Path, fixtures_dir: Path, through: str) -> None:
    listed, halves, warnings = _built(
        tmp_path, fixtures_dir, "half.sv", f"-setup -through {through}"
    )
    assert listed == ["m", "n"]
    assert halves == [through[1:-1].split()[1]]
    assert len(warnings) == 1


@pytest.mark.parametrize(("hold", "listed"), [(_HOLD_Q, "m"), (_HOLD_Z, "a_q")])
@pytest.mark.parametrize("through", ["[get_nets a_q]", "[get_pins a_q_reg/Q]"])
def test_one_waived_and_one_listed(
    tmp_path: Path, fixtures_dir: Path, through: str, hold: str, listed: str
) -> None:
    """The half stays timed for the crossing left, on its own net or past it."""
    left, halves, _w = _built(tmp_path, fixtures_dir, "two.sv", f"-setup -through {through}", hold)
    assert left == [listed]
    assert halves == [through[1:-1].split()[1]]


def test_both_waived(tmp_path: Path, fixtures_dir: Path) -> None:
    listed, halves, _w = _built(
        tmp_path, fixtures_dir, "two.sv", "-setup -through [get_nets a_q]", _HOLD_Q, _HOLD_Z
    )
    assert (listed, halves) == ([], [])


def test_a_net_without_a_crossing_keeps_its_note(tmp_path: Path, fixtures_dir: Path) -> None:
    """``d`` reaches no crossing from a clocked register: nothing completes
    that half, though ``a_q`` of the same line is completed."""
    listed, halves, _w = _built(
        tmp_path, fixtures_dir, "half.sv", "-setup -through [get_nets {a_q d}]", _HOLD_Q
    )
    assert listed == ["n"]
    assert halves == ["a_q d"]


def test_update_of_an_older_database(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def settle(self: clocks.FalsePaths, uncovered: Any) -> set[str]:
        return set(uncovered)

    with monkeypatch.context() as patched:
        patched.setattr(clocks.FalsePaths, "settle", settle)
        _l, halves, _w = _built(
            tmp_path, fixtures_dir, "half.sv", "-setup -through [get_nets a_q]", _HOLD_Q
        )
    assert halves == ["a_q"]
    with closing(sqlite3.connect(default_db_path(tmp_path))) as conn, conn:
        conn.execute("UPDATE meta SET value = 'inout-pins' WHERE key = ?", (CDC_READING_META,))
        conn.execute(
            "UPDATE meta SET value = json_set(value, '$.tool', 'older') WHERE key = ?",
            ("summary_inputs",),
        )
    run_update(tmp_path)
    store = SqliteStore(default_db_path(tmp_path))
    assert "unmatched_names" not in json.loads(store.load_summary("clock_domains") or "{}")
    assert store.load()[2][CDC_READING_META] == CDC_READING
