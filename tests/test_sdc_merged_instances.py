"""A false path on one instance's net leaves the other instance's crossing
listed (#516).

``dst u (.d(x))`` and ``dst v (.d(y))`` share one analysis of ``dst``, which
makes ``x`` and ``y`` one net through ``dst.d``. A false path on ``x``, or from
the register or instance driving it, waived the crossing on ``y`` with it. The
modules that merge the named net are analysed per instance path now; past the
limit (#180) the false path is undecided and both crossings stay listed.
NetworkX == stored == SQL.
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

_DIR = "sdc_merged_instances"
_UNDECIDED = "sdc_undecided_false_path"


def _write(root: Path, fixtures_dir: Path, design: str, *lines: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / design, root / design)
    sdc = (fixtures_dir / _DIR / "clocks.sdc").read_text()
    (root / "c.sdc").write_text(sdc + "".join(f"set_false_path {line}\n" for line in lines))


def _payload(root: Path) -> dict[str, Any]:
    """The clock payload of the build at *root*: NetworkX == stored == SQL."""
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:  # closes it
        assert clock_summary_sql(conn) == payload
    return payload


def _built(root: Path, fixtures_dir: Path, design: str, *lines: str) -> dict[str, Any]:
    _write(root, fixtures_dir, design, *lines)
    run_build(root)
    return _payload(root)


def _rows(payload: dict[str, Any]) -> tuple[list[str], list[str]]:
    """``(waived, listed)``: ``net>instance`` per crossing."""
    waived, listed = (
        sorted(f"{e['signal_name']}>{','.join(e['instances'])}" for e in payload.get(key, []))
        for key in ("cdc_suppressed", "cdc_suspects")
    )
    return waived, listed


def _said(payload: dict[str, Any]) -> list[tuple[str, str]]:
    return [(r["source"], r["name"]) for r in payload.get("unmatched_names", [])]


# -- the issue's table ------------------------------------------------------------

_X, _Y = "x>top.u", "y>top.v"
_XQ, _YQ = "x_q>top.u", "y_q>top.v"


@pytest.mark.parametrize(
    "line",
    [
        "-from [get_cells s1]",
        "-through [get_cells s1]",
        "-from [get_cells s1/q_reg]",
        "-from [get_pins s1/q_reg/Q]",
        "-from [get_pins s1/q]",
        "-through [get_pins s1/q]",
        "-through [get_nets x]",
        "-from [get_nets x]",
        "-through [get_nets s1/q]",
        "-through [get_pins u/d]",
        "-to [get_pins u/d]",
        "-from [get_pins s1/q] -to [get_pins u/d]",
        "-from [get_clocks a] -through [get_nets x] -to [get_clocks b]",
    ],
)
def test_the_first_instance_only(tmp_path: Path, fixtures_dir: Path, line: str) -> None:
    payload = _built(tmp_path, fixtures_dir, "base.sv", line)
    assert _rows(payload) == ([_X], [_Y])
    assert _said(payload) == []


@pytest.mark.parametrize(
    ("line", "waived"),
    [
        # Waived nothing before, with no note.
        ("-from [get_cells s2]", [_Y]),
        ("-from [get_cells s1] -to [get_cells v]", []),
        ("-through [get_nets {x y}]", [_X, _Y]),
        ("-from [get_cells {s1 s2}]", [_X, _Y]),
    ],
)
def test_the_others(tmp_path: Path, fixtures_dir: Path, line: str, waived: list[str]) -> None:
    payload = _built(tmp_path, fixtures_dir, "base.sv", line)
    assert _rows(payload) == (waived, [r for r in (_X, _Y) if r not in waived])
    assert _said(payload) == []


@pytest.mark.parametrize(
    "line",
    [
        "-from [get_cells x_q_reg]",
        "-from [get_pins x_q_reg/Q]",
        "-through [get_nets x_q]",
        "-from [get_clocks a] -through [get_nets x_q]",
        "-from [get_cells x_q_reg] -to [get_clocks b]",
        # As before #516.
        "-to [get_cells u]",
        "-to [get_cells u/q_reg]",
        "-through [get_pins u/d]",
    ],
)
def test_two_registers(tmp_path: Path, fixtures_dir: Path, line: str) -> None:
    payload = _built(tmp_path, fixtures_dir, "regs.sv", line)
    assert _rows(payload) == ([_XQ], [_YQ])
    assert _said(payload) == []


@pytest.mark.parametrize("line", ["-from [get_cells x_q_reg]", "-through [get_nets x_q]"])
def test_resets_in_both_views(tmp_path: Path, fixtures_dir: Path, line: str) -> None:
    payload = _built(tmp_path, fixtures_dir, "reset.sv", line)
    assert _rows(payload) == ([_XQ], [_YQ])
    assert (payload["rdc_count"], payload["rdc_suppressed_count"]) == (1, 1)
    assert payload["rdc_crossings"][0]["resets"] == ["top.y_q"]


def test_a_black_box_pin(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _built(tmp_path, fixtures_dir, "black_box.sv", "-through [get_pins u_bb/A]")
    assert _rows(payload) == ([_XQ], [_YQ])


# -- what is expanded -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "line", "modules"),
    [
        ("base.sv", "-through [get_nets x]", ["dst", "src"]),
        ("regs.sv", "-from [get_cells x_q_reg]", ["dst"]),
        # Clock objects split nothing, nor does a port that dst merges with
        # nothing (#583).
        ("regs.sv", "-from [get_ports d1]", []),
        ("regs.sv", "-from [get_clocks a] -to [get_clocks b]", []),
        # A capturing instance only itself, and here its driver's module is not.
        ("base.sv", "-to [get_cells u]", ["dst"]),
        # No design holds both x_q and y_q, but both are analysed (#584).
        ("tops.sv", "-from [get_cells x_q_reg]", ["dst"]),
    ],
)
def test_expanded_modules(
    tmp_path: Path, fixtures_dir: Path, design: str, line: str, modules: list[str]
) -> None:
    payload = _built(tmp_path, fixtures_dir, design, line)
    assert sorted(c["module"] for c in payload.get("instance_contexts", [])) == modules


def test_a_plain_name_of_the_shared_module_names_every_instance(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """``-hierarchical d`` is dst's own net, read by name in both instances: it
    does not split dst, and is not undecided."""
    payload = _built(tmp_path, fixtures_dir, "regs.sv", "-through [get_nets -hierarchical d]")
    assert (payload["cdc_suspects"], payload["cdc_suppressed_count"]) == ([], 1)
    assert _said(payload) == []


# -- past the limit ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "line", "name"),
    [
        ("base.sv", "-through [get_nets x]", "x"),
        ("base.sv", "-from [get_nets x]", "x"),
        ("base.sv", "-from [get_cells s1]", "s1"),
        ("regs.sv", "-from [get_cells x_q_reg]", "x_q_reg"),
        ("regs.sv", "-from [get_clocks a] -through [get_nets x_q]", "a x_q"),
        ("black_box.sv", "-through [get_pins u_bb/A]", "u_bb/A"),
    ],
)
def test_past_the_limit_both_stay_listed(
    tmp_path: Path,
    fixtures_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    design: str,
    line: str,
    name: str,
) -> None:
    monkeypatch.setattr(clocks, "MAX_CONTEXTS", 1)
    payload = _built(tmp_path, fixtures_dir, design, line)
    assert payload.get("cdc_suppressed_count", 0) == 0
    assert payload["cdc_suspect_count"] == 1  # one row for both
    assert _said(payload) == [(_UNDECIDED, name)]
    assert payload["cdc_analysis"] == "complete"


# -- update of a database built before ----------------------------------------------------


@pytest.mark.parametrize(
    ("design", "line", "rows"),
    [
        ("base.sv", "-through [get_nets x]", ([_X], [_Y])),
        # A black-box pin has no edge in the graph.
        ("black_box.sv", "-through [get_pins u_bb/A]", ([_XQ], [_YQ])),
    ],
)
def test_update_does_not_keep_an_older_verdict(
    tmp_path: Path,
    fixtures_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    design: str,
    line: str,
    rows: tuple[list[str], list[str]],
) -> None:
    _write(tmp_path, fixtures_dir, design, line)
    with monkeypatch.context() as patched:
        patched.setattr(clocks, "merging_formals", lambda *_a: {})
        run_build(tmp_path)
    with closing(sqlite3.connect(default_db_path(tmp_path))) as conn, conn:
        conn.execute("UPDATE meta SET value = 'every-launcher' WHERE key = ?", (CDC_READING_META,))
        conn.execute(
            "UPDATE meta SET value = json_set(value, '$.tool', 'older') WHERE key = ?",
            ("summary_inputs",),
        )
    store = SqliteStore(default_db_path(tmp_path))
    assert json.loads(store.load_summary("clock_domains") or "")["cdc_suspects"] == []
    messages: list[str] = []
    report = run_update(tmp_path, progress=messages.append)
    assert (report.full_rebuild_reason, report.up_to_date, report.reparsed) == (None, False, {})
    assert (
        "recomputing summaries (database predates false paths that keep to the instance they name)"
        in messages
    )
    assert _rows(_payload(tmp_path)) == rows
    assert store.load_meta()[CDC_READING_META] == CDC_READING
    assert run_update(tmp_path).up_to_date
