"""A false path tells the instances of a module under two tops apart (#584).

``top1`` and ``top2`` instantiate ``dst`` and nothing instantiates them. One
analysis of ``dst`` stands for both designs, which makes ``x_q`` of the one and
``y_q`` of the other one net. The clocks of two designs do not meet, so nothing
was split for them, and a false path on ``x_q`` waived the crossing of ``top2``
with it, without a word. NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_tops_apart"
_UNDECIDED = "sdc_undecided_false_path"
_X, _Y = "x_q>top1.u", "y_q>top2.v"

Rows = tuple[list[str], list[str]]


def _built(
    root: Path, fixtures_dir: Path, design: str, *lines: str, top: tuple[str, ...] = ()
) -> dict[str, Any]:
    """The clock payload of *design* with the SDC *lines* and ``[build] top``."""
    shutil.copy(fixtures_dir / _DIR / design, root / design)
    sdc = (fixtures_dir / _DIR / "clocks.sdc").read_text()
    (root / "c.sdc").write_text(sdc + "".join(f"{line}\n" for line in lines))
    run_build(root, options=BuildOptions(top=list(top)))
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph, tops=top)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:  # closes it
        assert clock_summary_sql(conn, tops=top) == payload
    return payload


def _rows(payload: dict[str, Any]) -> Rows:
    """``(waived, listed)``: ``net>instances`` per crossing."""
    waived, listed = (
        sorted(f"{e['signal_name']}>{','.join(e['instances'])}" for e in payload.get(key, []))
        for key in ("cdc_suppressed", "cdc_suspects")
    )
    return waived, listed


def _said(payload: dict[str, Any]) -> list[tuple[str, str]]:
    return [(r["source"], r["name"]) for r in payload.get("unmatched_names", [])]


_OF_X = [
    "-through [get_nets x_q]",
    "-from [get_cells x_q_reg]",
    "-from [get_pins x_q_reg/Q]",
    "-to [get_cells u]",
    "-to [get_pins u/d]",
    "-through [get_pins u/d]",
    "-to [get_pins u/q_reg/D]",
    "-to [get_cells u/q_reg]",
    "-from [get_clocks a] -to [get_cells u]",
    "-from [get_cells x_q_reg] -to [get_cells u]",
]


@pytest.mark.parametrize("options", _OF_X)
def test_only_the_top_it_names(tmp_path: Path, fixtures_dir: Path, options: str) -> None:
    payload = _built(tmp_path, fixtures_dir, "two.sv", f"set_false_path {options}")
    assert (_rows(payload), _said(payload)) == (([_X], [_Y]), [])


@pytest.mark.parametrize("options", _OF_X)
def test_past_the_limit(
    tmp_path: Path, fixtures_dir: Path, options: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The two cannot be told apart: nothing is waived, and that is said."""
    monkeypatch.setattr(clocks, "MAX_CONTEXTS", 1)
    payload = _built(tmp_path, fixtures_dir, "two.sv", f"set_false_path {options}")
    assert _rows(payload)[0] == []
    assert payload["cdc_suspect_count"] == 2
    assert _said(payload)


@pytest.mark.parametrize(
    ("design", "sdc", "rows"),
    [
        ("three.sv", "net", ([_X], [_Y, "z_q>top3.w"])),
        ("three.sv", "pin", ([_Y], [_X, "z_q>top3.w"])),
        # A chip in a testbench beside a testbench of its sub-module.
        ("bench.sv", "chip", ([_X], [_Y])),
        ("bench.sv", "pin", ([_Y], [_X])),
        # One of the two is an instance of the other as well.
        ("inside.sv", "pin", ([_Y], [_X])),
        # dst is two levels down.
        ("deep.sv", "net", (["x_q>top1.u.i"], ["y_q>top2.v.i"])),
        ("deep.sv", "cell", (["x_q>top1.u.i"], ["y_q>top2.v.i"])),
        ("ports.sv", "port", (["x_o>top1.u"], ["y_o>top2.v"])),
        ("box.sv", "box", ([_X], [_Y])),
        # Both tops have what the line names: each its own.
        ("same.sv", "net", (["x_q>top1.u", "x_q>top2.u"], [])),
        ("same.sv", "reg", (["x_q>top1.u", "x_q>top2.u"], [])),
        ("same.sv", "pin", ([], ["d>", "d>"])),
    ],
)
def test_shapes(tmp_path: Path, fixtures_dir: Path, design: str, sdc: str, rows: Rows) -> None:
    line = (fixtures_dir / _DIR / f"{sdc}.sdc").read_text().splitlines()[2]
    payload = _built(tmp_path, fixtures_dir, design, line)
    assert _rows(payload) == rows


def test_both_views_of_a_reset(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _built(tmp_path, fixtures_dir, "reset.sv", "set_false_path -from [get_cells x_q_reg]")
    assert _rows(payload) == ([_X], [_Y])
    assert (payload["rdc_count"], payload["rdc_suppressed_count"]) == (1, 1)


@pytest.mark.parametrize("sdc", ["cell", "chip"])
def test_a_module_below_the_named_instance(tmp_path: Path, fixtures_dir: Path, sdc: str) -> None:
    """``u`` is a ``mid`` that holds a ``dst``; the other top has a ``dst`` alone."""
    name = {"cell": "u", "chip": "c/u"}[sdc]
    design = {"cell": "below.sv", "chip": "below_bench.sv"}[sdc]
    payload = _built(tmp_path, fixtures_dir, design, f"set_false_path -to [get_cells {name}]")
    waived, listed = _rows(payload)
    assert [w.split(">")[0] for w in waived] == ["x_q"]
    assert (len(listed), payload["cdc_suspects"][0]["driver_id"].split(":")[-1][:4]) == (1, "top2")
    assert _said(payload) == []


@pytest.mark.parametrize(
    ("top", "options", "rows"),
    [
        (("top1",), "-through [get_nets x_q]", ([_X], [_Y])),
        (("top1",), "-to [get_cells u]", ([_X], [_Y])),
        (("top1", "top2"), "-through [get_nets x_q]", ([_X], [_Y])),
        (("top2",), "-to [get_cells v]", ([_Y], [_X])),
    ],
)
def test_configured_top(
    tmp_path: Path, fixtures_dir: Path, top: tuple[str, ...], options: str, rows: Rows
) -> None:
    line = f"set_false_path {options}"
    payload = _built(tmp_path, fixtures_dir, "two.sv", line, top=top)
    assert _rows(payload) == rows


def test_two_halves_in_two_tops(tmp_path: Path, fixtures_dir: Path) -> None:
    """They made a whole for both crossings."""
    lines = ["set_false_path -setup -to [get_cells u]", "set_false_path -hold -to [get_cells v]"]
    payload = _built(tmp_path, fixtures_dir, "two.sv", *lines)
    assert _rows(payload)[0] == []
    assert {source for source, _name in _said(payload)} == {"sdc_half_false_path"}


@pytest.mark.parametrize("line", ["", "set_false_path -from [get_clocks a] -to [get_clocks b]"])
def test_nothing_is_split_without_such_a_name(
    tmp_path: Path, fixtures_dir: Path, line: str
) -> None:
    payload = _built(tmp_path, fixtures_dir, "two.sv", line)
    assert payload["instance_contexts"] == []
