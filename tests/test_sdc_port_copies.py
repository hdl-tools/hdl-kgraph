"""A ``get_ports`` false path leaves the other ports' crossings listed (#583).

``dst u (.d(x_o))`` and ``dst v (.d(y_o))`` share one analysis of ``dst``, which
makes ``x_o`` and ``y_o`` one net through ``dst.d``. #516 tells the two apart for
a false path on a cell, pin or net; one on the port ``x_o`` waived the crossing
of ``y_o`` with it, without a word. The modules are analysed per instance for a
port object, too, but only where a crossing may run through what the port is
joined with. NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_port_copies"
_UNDECIDED = "sdc_undecided_false_path"


def _built(root: Path, fixtures_dir: Path, design: str, *lines: str) -> dict[str, Any]:
    """The clock payload of *design* with the SDC *lines*."""
    shutil.copy(fixtures_dir / _DIR / design, root / design)
    sdc = (fixtures_dir / _DIR / "clocks.sdc").read_text()
    (root / "c.sdc").write_text(sdc + "".join(f"{line}\n" for line in lines))
    return _payload(root)


def _payload(root: Path) -> dict[str, Any]:
    run_build(root)
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:  # closes it
        assert clock_summary_sql(conn) == payload
    return payload


def _rows(payload: dict[str, Any]) -> tuple[list[str], list[str]]:
    """``(waived, listed)``: ``net>instances`` per crossing."""
    waived, listed = (
        sorted(f"{e['signal_name']}>{','.join(e['instances'])}" for e in payload.get(key, []))
        for key in ("cdc_suppressed", "cdc_suspects")
    )
    return waived, listed


def _said(payload: dict[str, Any]) -> list[tuple[str, str]]:
    return [(r["source"], r["name"]) for r in payload.get("unmatched_names", [])]


def _apart(payload: dict[str, Any]) -> list[str]:
    return sorted(c["module"] for c in payload.get("instance_contexts", []))


_X, _Y = "x_o>top.u", "y_o>top.v"
_XI, _YI = "x_i>chip.u", "y_i>chip.v"


# -- a port of the top level ------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "waived"),
    [
        ("set_false_path -to [get_ports x_o]", [_X]),
        ("set_false_path -to [get_ports y_o]", [_Y]),
        ("set_false_path -to [get_ports x_?]", [_X]),
        ("set_false_path -to [get_ports {x_o y_o}]", [_X, _Y]),
        ("set_false_path -to [get_ports *_o]", [_X, _Y]),
    ],
)
def test_only_the_port_it_names(
    tmp_path: Path, fixtures_dir: Path, line: str, waived: list[str]
) -> None:
    payload = _built(tmp_path, fixtures_dir, "outs.sv", line)
    assert _rows(payload) == (waived, [r for r in (_X, _Y) if r not in waived])
    assert _said(payload) == []


def test_a_vhdl_entity(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _built(tmp_path, fixtures_dir, "base.vhd", "set_false_path -to [get_ports X_O]")
    assert _rows(payload) == (["x_o>rtl.u"], ["y_o>rtl.v"])


@pytest.mark.parametrize("role", ["from", "through"])
def test_an_output_port_that_starts_no_path(tmp_path: Path, fixtures_dir: Path, role: str) -> None:
    """As before: it names nothing (#347, #348). Nothing is split for it."""
    line = f"set_false_path -{role} [get_ports x_o]"
    payload = _built(tmp_path, fixtures_dir, "outs.sv", line)
    assert (_rows(payload), _apart(payload)) == (([], ["d>"]), [])
    assert _said(payload) == [("sdc_port_direction", "x_o")]


def test_half_false_paths(tmp_path: Path, fixtures_dir: Path) -> None:
    setup, hold = (f"set_false_path -{half} -to [get_ports " for half in ("setup", "hold"))
    payload = _built(tmp_path, fixtures_dir, "outs.sv", f"{setup}x_o]", f"{hold}x_o]")
    assert _rows(payload) == ([_X], [_Y])


def test_two_halves_on_two_ports(tmp_path: Path, fixtures_dir: Path) -> None:
    """They made a whole for both crossings."""
    setup, hold = (f"set_false_path -{half} -to [get_ports " for half in ("setup", "hold"))
    payload = _built(tmp_path, fixtures_dir, "outs.sv", f"{setup}x_o]", f"{hold}y_o]")
    assert _rows(payload) == ([], [_X, _Y])
    assert _said(payload) == [("sdc_half_false_path", "x_o"), ("sdc_half_false_path", "y_o")]


@pytest.mark.parametrize(
    "beside",
    [
        "set_clock_groups -asynchronous -group [get_clocks a] -group [get_clocks b]",
        "set_case_analysis 0 [get_ports x_o]",
        "create_clock -name c -period 3 [get_ports x_o]",
    ],
)
def test_another_command_on_the_port(tmp_path: Path, fixtures_dir: Path, beside: str) -> None:
    line = "set_false_path -to [get_ports x_o]"
    payload = _built(tmp_path, fixtures_dir, "outs.sv", beside, line)
    assert _Y in _rows(payload)[1]


# -- a port of a chip in a testbench ---------------------------------------------------


@pytest.mark.parametrize(
    "options",
    [
        "-from [get_ports x_i]",
        "-to [get_ports x_i]",
        "-through [get_ports x_i]",
        "-from [get_ports x_i] -to [get_clocks b]",
        "-from [get_clocks a] -through [get_ports x_i]",
    ],
)
def test_in_a_testbench(tmp_path: Path, fixtures_dir: Path, options: str) -> None:
    payload = _built(tmp_path, fixtures_dir, "bench.sv", f"set_false_path {options}")
    assert _rows(payload) == ([_XI], [_YI])
    assert _said(payload) == [("sdc_port", "x_i")]
    assert _apart(payload) == ["dst"]


# -- other ways to reach the shared module -----------------------------------------------


@pytest.mark.parametrize(
    ("design", "options", "rows"),
    [
        # Two levels down; x_o goes into two of the three copies.
        ("deep.sv", "-to [get_ports x_o]", (["x_o>top.u.i,top.w.i"], ["y_o>top.v.i"])),
        ("deep.sv", "-to [get_ports y_o]", (["y_o>top.v.i"], ["x_o>top.u.i,top.w.i"])),
        # Beside bits of a bus, an expression, an array and a loop. Nets, too.
        (
            "bits.sv",
            "-to [get_ports x_o]",
            (["x_o>top.u"], ["d>top.a,top.g[*].w,top.v", "d>top.n"]),
        ),
        (
            "bits.sv",
            "-through [get_nets x_o]",
            (["x_o>top.u"], ["d>top.a,top.g[*].w,top.v", "d>top.n"]),
        ),
        # An input that nothing drives has no crossing of its own.
        ("inputs.sv", "-from [get_ports d1]", ([], ["y>top.v"])),
        ("inputs.sv", "-from [get_ports d1] -to [get_clocks b]", ([], ["y>top.v"])),
    ],
)
def test_the_other_crossings_stay(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    options: str,
    rows: tuple[list[str], list[str]],
) -> None:
    payload = _built(tmp_path, fixtures_dir, design, f"set_false_path {options}")
    assert _rows(payload) == rows
    assert _said(payload) == []


def test_resets_in_both_views(tmp_path: Path, fixtures_dir: Path) -> None:
    line = "set_false_path -to [get_ports x_o]"
    payload = _built(tmp_path, fixtures_dir, "reset.sv", line)
    assert _rows(payload) == ([_X], [_Y])
    assert (payload["rdc_count"], payload["rdc_suppressed_count"]) == (1, 1)
    assert payload["rdc_crossings"][0]["resets"] == ["top.y_o"]


def test_a_header_in_two_like_named_modules(tmp_path: Path, fixtures_dir: Path) -> None:
    """The copies of a shared header (#512) are told apart as other instances are."""
    text = (fixtures_dir / _DIR / "outs.sv").read_text()
    dst, top = text.split("module top", 1)
    body = "  dst u (.cb(cb), .d(x_o), .q(q1));\n  dst v (.cb(cb), .d(y_o), .q(q2));\n"
    assert body in top
    (tmp_path / "pair.svh").write_text(body)
    top = "module top" + top.replace(body, '`include "pair.svh"\n')
    (tmp_path / "one.sv").write_text(dst + top)
    (tmp_path / "two.sv").write_text(top)
    sdc = (fixtures_dir / _DIR / "to.sdc").read_text()
    (tmp_path / "c.sdc").write_text(sdc)
    payload = _payload(tmp_path)
    waived, listed = _rows(payload)
    assert {row.split(">")[0] for row in waived} == {"x_o"}
    assert {row.split(">")[0] for row in listed} == {"y_o"}


# -- only where a port object needs it ------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "lines"),
    [
        # No false path names the port.
        ("outs.sv", ["set_output_delay 1 -clock a [get_ports x_o]"]),
        ("outs.sv", ["set_false_path -from [get_ports d1]"]),
        ("outs.sv", ["set_false_path -from [get_clocks a] -to [get_clocks b]"]),
        # With another option the port ends no crossing (#324).
        ("outs.sv", ["set_false_path -from [get_clocks a] -to [get_ports x_o]"]),
    ],
)
def test_nothing_is_split_without_need(
    tmp_path: Path, fixtures_dir: Path, design: str, lines: list[str]
) -> None:
    assert _apart(_built(tmp_path, fixtures_dir, design, *lines)) == []


def test_a_false_path_splits_nothing_without_a_crossing(tmp_path: Path, fixtures_dir: Path) -> None:
    """No crossing can run through what x_o is joined with."""
    line = "set_false_path -to [get_ports x_o]"
    for name in ("plain", "with", "open"):
        (tmp_path / name).mkdir()
    # The register behind y_o tells the instances of `same` apart (#723), as it could be
    # taken for that of x_o. The undriven z_i does not tell those of `buff` apart.
    assert _apart(_built(tmp_path / "plain", fixtures_dir, "idle.sv")) == ["same"]
    assert _apart(_built(tmp_path / "with", fixtures_dir, "idle.sv", line)) == ["same"]
    # Without y_o there is only the undriven z_i to join x_o with.
    payload = _built(tmp_path / "open", fixtures_dir, "idle.sv", line)
    design = tmp_path / "open" / "idle.sv"
    text = design.read_text()
    assert text.count("same v (.ca(ca), .d(y_o)") == 1
    design.write_text(text.replace("same v (.ca(ca), .d(y_o)", "same v (.ca(ca), .d(z_i)"))
    without = _payload(tmp_path / "open")
    assert _apart(without) == []
    assert without["cdc_suspect_count"] == payload["cdc_suspect_count"] == 0
    assert without["cdc_suppressed_count"] == payload["cdc_suppressed_count"] == 1


# -- past the limit ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "options", "said"),
    [
        ("outs.sv", "-to [get_ports x_o]", [(_UNDECIDED, "x_o")]),
        ("deep.sv", "-to [get_ports x_o]", [(_UNDECIDED, "x_o")]),
        ("inputs.sv", "-from [get_ports d1]", [(_UNDECIDED, "d1")]),
        ("bench.sv", "-from [get_ports x_i]", [("sdc_port", "x_i"), (_UNDECIDED, "x_i")]),
        ("bench.sv", "-through [get_ports x_i]", [("sdc_port", "x_i"), (_UNDECIDED, "x_i")]),
    ],
)
def test_past_the_limit_nothing_is_waived(
    tmp_path: Path,
    fixtures_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    design: str,
    options: str,
    said: list[tuple[str, str]],
) -> None:
    monkeypatch.setattr(clocks, "MAX_CONTEXTS", 1)
    payload = _built(tmp_path, fixtures_dir, design, f"set_false_path {options}")
    assert payload.get("cdc_suppressed_count", 0) == 0
    assert payload["cdc_suspect_count"] == 1  # one row for all
    assert _said(payload) == said
    assert payload["cdc_analysis"] == "complete"
