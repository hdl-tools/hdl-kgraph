"""A register, pin or net named without a path is one of the top level (#582).

``[get_cells a_q_reg]``, ``[get_pins a_q_reg/Q]`` and ``[get_nets a_q]`` stood
for the ``a_q`` of every module, as pass 2 binds the name to every net that has
it. A timing tool looks such a name up in its current design and needs
``-hierarchical`` to search every level, the rule ``[get_cells p]`` follows since
#521. In ``base.sv`` ``top``, ``m1`` (``u``) and ``m2`` (``v``) each have
``a_q``, a divided clock ``div`` and ``sel``; in ``no_top.sv`` only m1 and m2 do.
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
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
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

_DIR = "sdc_top_level_names"
_TOP = ["top"]
_BLOCKS = ["m1", "m2"]
_ALL = [*_BLOCKS, *_TOP]


def _write(root: Path, fixtures: Path, design: str, *lines: str) -> None:
    shutil.copy(fixtures / _DIR / design, root / design)
    clock_lines = (fixtures / _DIR / "clocks.sdc").read_text()
    (root / "c.sdc").write_text(clock_lines + "".join(f"{line}\n" for line in lines))


def _payload(root: Path, tops: tuple[str, ...] = ()) -> dict[str, Any]:
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph, tops)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:  # closes it
        assert clock_summary_sql(conn, tops) == payload
    return payload


def _built(
    root: Path, fixtures: Path, design: str, *lines: str, tops: tuple[str, ...] = ()
) -> tuple[dict[str, Any], list[str]]:
    _write(root, fixtures, design, *lines)
    report = run_build(root, options=BuildOptions(top=list(tops)))
    return _payload(root, tops), [w for w in report.warnings if "SDC" in w]


def _modules(payload: dict[str, Any], key: str, signal: str = "a_q") -> list[str]:
    """The modules whose *signal* crosses under *key*; those of base.vhd by line."""
    units = {11: "m1", 25: "m2", 39: "top"}
    out = set()
    for entry in (e for e in payload.get(key, []) if e["signal_name"] == signal):
        unit, process = entry["driver_id"].rsplit(":", 1)[-1].split(".")
        out.add(units[int(process.split("@")[1])] if unit == "rtl" else unit)
    return sorted(out)


def _hint(*paths: str, units: str = "2 modules (m1, m2)") -> str:
    shown = ", ".join(f"{{{p}}}" if set(p) & set("[*?") else p for p in paths)
    return (
        "without a path or -hierarchical it names the top level only, and that name is in "
        f"{units} further down: use -hierarchical, or a path ({shown}), or set [build].top "
        "to the unit the file is for"
    )


@pytest.mark.parametrize("design", ["base.sv", "base.vhd"])
@pytest.mark.parametrize(
    ("line", "waived"),
    [
        ("-from [get_cells a_q_reg]", _TOP),
        ("-from [get_cells {*_q_reg}]", _TOP),
        ("-from [get_pins a_q_reg/Q]", _TOP),
        ("-from [get_pins a_q_reg/C]", _TOP),
        ("-from [get_nets a_q]", _TOP),
        ("-from [get_nets {a_*}]", _TOP),
        ("-through [get_nets a_q]", _TOP),
        ("-through [get_pins a_q_reg/Q]", _TOP),
        ("-from [get_clocks a] -through [get_nets a_q] -to [get_clocks b]", _TOP),
        # Every level, in each spelling of the option.
        ("-from [get_cells -hierarchical a_q_reg]", _ALL),
        ("-from [get_pins -hier {*_q_reg/Q}]", _ALL),
        ("-through [get_nets a_q -hierarchical]", _ALL),
        ("-from {[get_nets -hierarchical a_q]}", _ALL),
        ("-from [list [get_nets a_q] [get_nets -hierarchical a_q]]", _ALL),
        # A path says which one, and a flattened name is one: as before.
        ("-from [get_cells u/a_q_reg]", ["m1"]),
        ("-from [get_pins {a_q_reg/Q u/a_q_reg/Q}]", ["m1", "top"]),
        ("-from [get_nets u_a_q]", ["m1"]),
    ],
)
def test_the_top_level_only(
    tmp_path: Path, fixtures_dir: Path, design: str, line: str, waived: list[str]
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, design, f"set_false_path {line}")
    assert _modules(payload, "cdc_suppressed") == waived
    if "get_clocks" not in line:
        assert _modules(payload, "cdc_suspects") == [m for m in _ALL if m not in waived]
    assert warnings == []


@pytest.mark.parametrize(
    ("line", "waived"),
    [
        ("-from [get_cells -hierarchical a_q_reg]", ["m", "n"]),
        ("-from [get_pins -hierarchical a_q_reg/Q]", ["m", "n"]),
        ("-from [get_nets -hierarchical {a_*}]", ["m", "n"]),
        ("-through [get_nets -hierarchical a_q]", ["m", "n"]),
        ("-from [get_nets a_q]", []),
        # A path without a glob still names one, and these fit two copies.
        ("-from [get_nets -hierarchical s/a_q]", []),
        ("-from [get_nets -hierarchical u/s/a_q]", ["n"]),
        ("-from [get_nets {*/a_q}]", ["m", "n"]),
    ],
)
def test_every_copy_of_a_module(
    tmp_path: Path, fixtures_dir: Path, line: str, waived: list[str]
) -> None:
    """``u`` and ``v`` are analysed apart: ``-hierarchical`` names the net of both."""
    payload, warnings = _built(tmp_path, fixtures_dir, "copies.sv", f"set_false_path {line}")
    assert _modules(payload, "cdc_suppressed") == waived
    left = _modules(payload, "cdc_suspects")
    assert left == (["m", "n"] if "u/s" in line else [m for m in ["m", "n"] if m not in waived])
    assert bool(warnings) is not bool(waived)


def test_a_clock_on_every_copy(tmp_path: Path, fixtures_dir: Path) -> None:
    """A clock on ``[get_nets -hierarchical div]`` is defined on each copy."""
    shutil.copy(fixtures_dir / _DIR / "copies.sv", tmp_path)
    shutil.copy(fixtures_dir / _DIR / "copies.sdc", tmp_path)
    report = run_build(tmp_path)
    assert [w for w in report.warnings if "SDC" in w] == []
    (entry,) = _payload(tmp_path)["cdc_suspects"]
    assert (entry["signal_name"], entry["declared_async"]) == ("r", True)


def test_a_capturing_register(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings = _built(
        tmp_path, fixtures_dir, "base.sv", "set_false_path -to [get_cells dq_reg]"
    )
    assert _modules(payload, "cdc_suppressed", "q") == _TOP
    assert _modules(payload, "cdc_suspects", "q") == _BLOCKS
    assert warnings == []


@pytest.mark.parametrize(
    ("obj", "waived"),
    [
        ("[get_nets div]", _TOP),
        ("[get_pins div_reg/Q]", _TOP),
        ("[get_nets {di*}]", _TOP),
        ("[get_nets -hierarchical div]", _ALL),
    ],
)
@pytest.mark.parametrize(
    "command",
    ["create_clock -period 3", "create_generated_clock -source [get_ports ca] -divide_by 2"],
)
def test_a_clock(
    tmp_path: Path, fixtures_dir: Path, command: str, obj: str, waived: list[str]
) -> None:
    """``-through q -to [get_clocks k]`` waives the crossings k captures."""
    payload, warnings = _built(
        tmp_path,
        fixtures_dir,
        "base.sv",
        f"{command} -name k {obj}",
        "set_false_path -through [get_nets -hierarchical q] -to [get_clocks k]",
    )
    assert _modules(payload, "cdc_suppressed", "q") == waived
    assert warnings == []


@pytest.mark.parametrize(
    ("obj", "tied"),
    [
        ("[get_nets sel]", ["top.sel"]),
        ("sel", ["top.sel"]),
        ("[get_nets {se?}]", ["top.sel"]),
        ("[get_nets -hierarchical sel]", ["m1.sel", "m2.sel", "top.sel"]),
    ],
)
def test_case_analysis(tmp_path: Path, fixtures_dir: Path, obj: str, tied: list[str]) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "base.sv", f"set_case_analysis 0 {obj}")
    assert (payload["static_nets"], warnings) == (tied, [])


def test_case_analysis_every_level_without_one_at_the_top(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    line = "set_case_analysis 0 [get_nets -hierarchical sel]"
    payload, warnings = _built(tmp_path, fixtures_dir, "no_top.sv", line)
    assert (payload["static_nets"], warnings) == (["m1.sel", "m2.sel"], [])


def test_case_analysis_of_a_name_in_one_block_only(tmp_path: Path, fixtures_dir: Path) -> None:
    """A name that one net has was tied wherever that net is."""
    _write(tmp_path, fixtures_dir, "no_top.sv", "set_case_analysis 0 [get_nets sel]")
    text = (tmp_path / "no_top.sv").read_text()
    head, tail = text.split("module m2", 1)
    (tmp_path / "no_top.sv").write_text(head + "module m2" + tail.replace("sel", "other"))
    warnings = run_build(tmp_path).warnings
    assert "static_nets" not in _payload(tmp_path)
    assert warnings == [
        "SDC set_case_analysis target 'sel' (c.sdc:3) matches no net; it ties nothing; "
        + _hint("u/sel", units="1 module (m1)")
    ]


@pytest.mark.parametrize(
    ("line", "source", "name", "said"),
    [
        (
            "set_false_path -from [get_cells a_q_reg]",
            "set_false_path",
            "a_q_reg",
            "SDC set_false_path object 'a_q_reg' (c.sdc:3) matches no net; it waives nothing",
        ),
        (
            "set_false_path -through [get_pins a_q_reg/Q]",
            "set_false_path",
            "a_q_reg/Q",
            "SDC set_false_path object 'a_q_reg/Q' (c.sdc:3) matches no net; it waives nothing",
        ),
        (
            "set_false_path -to [get_nets {a_*}]",
            "set_false_path",
            "a_*",
            "SDC set_false_path object 'a_*' (c.sdc:3) matches no net; it waives nothing",
        ),
        (
            "set_case_analysis 0 sel",
            "set_case_analysis",
            "sel",
            "SDC set_case_analysis target 'sel' (c.sdc:3) matches no net; it ties nothing",
        ),
        (
            "create_clock -name k -period 3 [get_nets div]",
            "sdc_clock",
            "div",
            "SDC clock 'k' object 'div' (c.sdc:3) matches no net",
        ),
        (
            "create_generated_clock -name k -source [get_ports ca] -divide_by 2 "
            "[get_pins div_reg/Q]",
            "sdc_clock",
            "div_reg/Q",
            "SDC clock 'k' object 'div_reg/Q' (c.sdc:3) matches no net",
        ),
    ],
)
def test_a_name_from_below_is_said(
    tmp_path: Path, fixtures_dir: Path, line: str, source: str, name: str, said: str
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "no_top.sv", line)
    paths = [f"u/{name}", f"v/{name}"]
    assert payload.get("cdc_suppressed", []) == []
    assert "static_nets" not in payload
    assert warnings == [f"{said}; {_hint(*paths)}"]
    (entry,) = payload["unmatched_names"]
    assert (entry["source"], entry["name"], entry["line"]) == (source, name, 3)
    assert list(entry)[-2:] == ["declared_in", "below"]
    assert (entry["declared_in"], entry["below"]) == (_BLOCKS, paths)
    shown = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(tmp_path))])
    assert "use -hierarchical, or a path (" in shown.output


def test_what_the_warning_says_works(tmp_path: Path, fixtures_dir: Path) -> None:
    for obj in ("-hierarchical a_q_reg", "{u/a_q_reg v/a_q_reg}"):
        line = f"set_false_path -from [get_cells {obj}]"
        payload, warnings = _built(tmp_path, fixtures_dir, "no_top.sv", line)
        assert _modules(payload, "cdc_suppressed") == _BLOCKS
        assert (_modules(payload, "cdc_suspects"), warnings) == ([], [])


@pytest.mark.parametrize("design", ["base.sv", "no_top.sv"])
def test_a_configured_top_below_another(tmp_path: Path, fixtures_dir: Path, design: str) -> None:
    """``[build].top = m1`` is the way out for the SDC file of ``m1``."""
    payload, warnings = _built(
        tmp_path,
        fixtures_dir,
        design,
        "create_clock -name k -period 3 [get_nets div]",
        "set_case_analysis 0 [get_nets sel]",
        "set_false_path -from [get_cells a_q_reg]",
        tops=("m1",),
    )
    assert _modules(payload, "cdc_suppressed") == ["m1"]
    assert (payload["static_nets"], warnings) == (["m1.sel"], [])


def test_reset_crossings(tmp_path: Path) -> None:
    """The RDC report reads the same rule."""

    def unit(name: str, more: str = "") -> str:
        return (
            f"module {name}(input logic ca, cb, d, output logic q{'' if not more else ', y'});\n"
            "  logic r_q;\n  always_ff @(posedge ca) r_q <= d;\n"
            "  always_ff @(posedge cb or negedge r_q) if (!r_q) q <= 1'b0; else q <= 1'b1;\n"
            f"{more}endmodule\n"
        )

    (tmp_path / "d.sv").write_text(
        unit("m1") + unit("top", "  m1 u (.ca(ca), .cb(cb), .d(d), .q(y));\n")
    )
    clock_lines = (
        "create_clock -name a -period 5 [get_ports ca]\n"
        "create_clock -name b -period 7 [get_ports cb]\n"
    )
    for obj, listed in (
        ("[get_cells r_q_reg]", ["m1.r_q"]),
        ("[get_cells -hierarchical r_q_reg]", []),
        ("[get_nets u/r_q]", ["top.r_q"]),
    ):
        (tmp_path / "c.sdc").write_text(f"{clock_lines}set_false_path -from {obj}\n")
        run_build(tmp_path)
        rows = _payload(tmp_path).get("rdc_crossings", [])
        assert sorted(reset for e in rows for reset in e["resets"]) == listed


# -- update --------------------------------------------------------------------


def _older(root: Path) -> None:
    """Make the database at *root* one from before #582: no net object says
    -hierarchical."""
    with closing(sqlite3.connect(default_db_path(root))) as conn, conn:
        conn.execute("UPDATE meta SET value = 'top-level-cells' WHERE key = ?", (CDC_READING_META,))
        conn.execute(
            "UPDATE meta SET value = json_set(value, '$.tool', 'older') WHERE key = ?",
            ("summary_inputs",),
        )
        conn.execute("UPDATE edges SET attrs = json_remove(attrs, '$.hierarchical')")


@pytest.mark.parametrize(
    ("line", "reparsed", "waived"),
    [
        ("set_false_path -from [get_cells a_q_reg]", {}, _TOP),
        ("create_clock -name k -period 3 [get_nets div]", {}, []),
        (
            "set_false_path -from [get_nets -hierarchical a_q]",
            {"c.sdc": "-hierarchical not recorded"},
            _ALL,
        ),
    ],
)
def test_update_does_not_keep_an_older_verdict(
    tmp_path: Path,
    fixtures_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    line: str,
    reparsed: dict[str, str],
    waived: list[str],
) -> None:
    _write(tmp_path, fixtures_dir, "base.sv", line)
    with monkeypatch.context() as patched:
        patched.setattr(clocks, "low_objects", lambda *_a: clocks.LowObjects())
        run_build(tmp_path)
    _older(tmp_path)
    messages: list[str] = []
    report = run_update(tmp_path, progress=messages.append)
    assert (report.full_rebuild_reason, report.up_to_date, report.reparsed) == (
        None,
        False,
        reparsed,
    )
    said = "predates register, pin and net names without a path naming the top level only"
    assert any(said in m for m in messages) == (not reparsed)
    assert _modules(_payload(tmp_path), "cdc_suppressed") == waived
    assert SqliteStore(default_db_path(tmp_path)).load_meta()[CDC_READING_META] == CDC_READING
    assert run_update(tmp_path).up_to_date


def test_update_leaves_other_older_databases_alone(tmp_path: Path, fixtures_dir: Path) -> None:
    _write(tmp_path, fixtures_dir, "base.sv", "set_false_path -from [get_ports d]")
    run_build(tmp_path)
    _older(tmp_path)
    assert run_update(tmp_path).up_to_date
