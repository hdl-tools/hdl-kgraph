"""An SDC path starts at the top level (#647).

``p/r`` named the ``r`` of every ``p``, however deep, so
``set_false_path -through [get_nets p/r]`` waived the crossings of ``x/p`` and
``y/p`` without a word. A timing tool starts a path at its current design and
matches nothing there. Now a path whose first step is only further down names
nothing, in each form a path is written in, and a warning gives the full paths.
``-hierarchical`` and a glob as the first step name what they did.
NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import re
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

_DIR = "sdc_path_from_top"


def _write(root: Path, fixtures: Path, design: str, *lines: str, extra: str = "") -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / design).write_text((fixtures / _DIR / design).read_text() + extra)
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
    root: Path,
    fixtures: Path,
    design: str,
    *lines: str,
    tops: tuple[str, ...] = (),
    extra: str = "",
) -> tuple[dict[str, Any], list[str]]:
    _write(root, fixtures, design, *lines, extra=extra)
    report = run_build(root, options=BuildOptions(top=list(tops)))
    return _payload(root, tops), [w for w in report.warnings if "SDC" in w]


def _waived(payload: dict[str, Any]) -> list[str]:
    """The instances whose crossing is waived; the module where every one's is."""
    return sorted(
        label
        for e in payload.get("cdc_suppressed", [])
        for label in e.get("instances") or [f"every {e['signal_name']}"]
    )


def _low(*paths: str) -> str:
    return (
        "a path starts at the top level, and this one fits only further down: write the full "
        f"path ({', '.join(paths)}), or set [build].top to the unit the "
        "file is for"
    )


def _said(warnings: list[str]) -> list[str]:
    """The full paths of the one warning."""
    (warning,) = warnings
    found = re.search(r"write the full path \((.*?)\), or set", warning)
    assert found, warning
    return found[1].split(", ")


# -- a path that starts further down -------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "obj", "paths"),
    [
        ("issue.sv", "-through [get_nets p/r]", ["x/p/r", "y/p/r"]),
        ("issue.sv", "-from [get_nets {p/r*}]", ["{x/p/r*}", "{y/p/r*}"]),
        ("issue.sv", "-from [get_cells p/r_reg]", ["x/p/r_reg", "y/p/r_reg"]),
        ("issue.sv", "-from [get_pins p/r_reg/Q]", ["x/p/r_reg/Q", "y/p/r_reg/Q"]),
        ("issue.sv", "-from [get_clocks a] -to [get_pins p/q_reg/D]", ["x/p/q_reg/D"]),
        ("issue.sv", "-from [get_cells p_r_reg]", ["x/p_r_reg", "y/p_r_reg"]),
        ("issue.sv", "-through [get_nets p_r]", ["x/p_r", "y/p_r"]),
        ("issue.sv", "-through [get_nets {p:r}]", ["{x:p:r}", "{y:p:r}"]),
        ("issue.sv", "-from [get_cells {p:r_reg}]", ["{x:p:r_reg}", "{y:p:r_reg}"]),
        ("issue.vhd", "-through [get_nets p/r]", ["x/p/r", "y/p/r"]),
        ("issue.vhd", "-through [get_nets P/R]", ["x/P/R", "y/P/R"]),
        ("issue.vhd", "-from [get_cells P_R_REG]", ["x/P_R_REG", "y/P_R_REG"]),
        ("forms.sv", "-through [get_nets g.u/r]", ["x/g.u/r", "y/g.u/r"]),
        ("forms.sv", "-through [get_nets g/u/r]", ["x/g/u/r", "y/g/u/r"]),
        ("forms.sv", "-from [get_cells g_u_r_reg]", ["x/g_u_r_reg", "y/g_u_r_reg"]),
        ("forms.sv", "-through [get_nets {lp[1].e/r}]", ["{x/lp[1].e/r}", "{y/lp[1].e/r}"]),
        ("forms.sv", "-from [get_cells {arr[0]/r_reg}]", ["{x/arr[0]/r_reg}"]),
        ("forms.sv", "-from [get_cells {arr[*]/r_reg}]", ["{x/arr[*]/r_reg}"]),
        ("forms.sv", r"-through [get_nets {\k-m/r}]", [r"{x/\k-m/r}", r"{y/\k-m/r}"]),
        ("forms.sv", "-through [get_pins u_bb/A]", ["x/u_bb/A", "y/u_bb/A"]),
        ("forms.sv", "-through [get_pins {u_bb:A}]", ["{x:u_bb:A}", "{y:u_bb:A}"]),
    ],
)
def test_a_path_from_below_names_nothing(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str, paths: list[str]
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, design, f"set_false_path {obj}")
    assert _waived(payload) == []
    assert _said(warnings)[: len(paths)] == paths
    (row,) = payload["unmatched_names"]
    assert (row["source"], row["relative"]) == ("set_false_path", True)
    assert [p.strip("{}") for p in _said(warnings)] == row["below"]


@pytest.mark.parametrize(
    "obj",
    [
        "-through [get_nets p/r]",
        "-from [get_cells p/r_reg]",
        "-through [get_nets p_r]",
        "-from [get_cells {p:r_reg}]",
    ],
)
def test_the_full_paths_of_the_warning_work(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    _p, warnings = _built(tmp_path / "low", fixtures_dir, "issue.sv", f"set_false_path {obj}")
    name = obj.split(" ")[-1].strip("{}]")
    for path, copy in zip(_said(warnings), ("top.x.p", "top.y.p"), strict=True):
        line = f"set_false_path {obj}".replace(name, path.strip("{}"))
        payload, none = _built(tmp_path / copy, fixtures_dir, "issue.sv", line)
        assert (_waived(payload), none) == ([copy], [])


@pytest.mark.parametrize(
    ("design", "obj", "waived"),
    [
        ("issue.sv", "-through [get_nets x/p/r]", ["top.x.p"]),
        ("issue.sv", "-from [get_cells x_p_r_reg]", ["top.x.p"]),
        ("issue.sv", "-through [get_nets {x:p:r}]", ["top.x.p"]),
        ("issue.vhd", "-through [get_nets X/p/R]", ["rtl.x.p"]),
        ("forms.sv", "-through [get_nets x/g.u/r]", ["top.x.g.u"]),
        ("forms.sv", "-from [get_cells {x/lp[1].e/r_reg}]", ["top.x.lp[1].e"]),
        ("forms.sv", "-from [get_cells {x_arr_0__r_reg}]", ["top.x.arr[0]"]),
        ("forms.sv", r"-through [get_nets {x/\k-m/r}]", [r"top.x.\k-m"]),
        ("forms.sv", "-through [get_pins x/u_bb/A]", ["top.x"]),
        # Every level.
        ("issue.sv", "-from [get_cells -hierarchical p/r_reg]", ["every r"]),
        ("issue.sv", "-through [get_nets {*/p/r}]", ["every r"]),
        ("issue.vhd", "-through [get_nets {*/P/R}]", ["every r"]),
        ("forms.sv", "-through [get_pins -hierarchical u_bb/A]", ["every n"]),
        ("forms.sv", "-through [get_pins {*/u_bb/A}]", ["every n"]),
    ],
)
def test_as_before(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str, waived: list[str]
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, design, f"set_false_path {obj}")
    assert (_waived(payload), warnings) == (waived, [])


def test_hierarchical_is_kept_per_option(tmp_path: Path, fixtures_dir: Path) -> None:
    """A pin of a black-box cell has no edge that says ``-hierarchical``: the SDC
    command does, for the option it is in."""
    pin = "u_bb/A]"
    line = f"set_false_path -from [get_pins -hier {pin} -through [get_pins {pin}"
    payload, _w = _built(tmp_path, fixtures_dir, "forms.sv", line)
    assert _waived(payload) == []


# -- what the top level is ------------------------------------------------------------------

_TB = """module tb;
  logic ca, cb, d, e, q1, q2;
  top u_chip (.ca(ca), .cb(cb), .d(d), .e(e), .q1(q1), .q2(q2));
endmodule
"""


@pytest.mark.parametrize(
    ("tops", "obj", "waives", "paths"),
    [
        # Nothing instantiates tb.
        ((), "u_chip/x/p/r", True, []),
        ((), "x/p/r", False, ["u_chip/x/p/r"]),
        ((), "p/r", False, ["u_chip/x/p/r", "u_chip/y/p/r"]),
        # A configured top, and still the testbench around it.
        (("top",), "u_chip/x/p/r", True, []),
        (("top",), "x/p/r", True, []),
        (("mid",), "p/r", True, []),
        (("mid",), "x/p/r", False, ["u_chip/x/p/r"]),
    ],
)
def test_the_top_level(
    tmp_path: Path,
    fixtures_dir: Path,
    tops: tuple[str, ...],
    obj: str,
    waives: bool,
    paths: list[str],
) -> None:
    line = f"set_false_path -through [get_nets {obj}]"
    payload, warnings = _built(tmp_path, fixtures_dir, "issue.sv", line, tops=tops, extra=_TB)
    assert bool(_waived(payload)) is waives
    said = [w for w in warnings if "set_false_path" in w]  # tb has no port ca
    assert (_said(said) if said else []) == paths


def test_a_lower_path_hides_no_flattened_name(tmp_path: Path, fixtures_dir: Path) -> None:
    """``u_v/r`` fits ``w/u_v/r``, further down, and may be ``u/v/r`` flattened by a
    tool that joins with ``_``: the warning names both."""
    line = "set_false_path -through [get_nets u_v/r]"
    payload, (warning,) = _built(tmp_path, fixtures_dir, "trap.sv", line)
    assert _waived(payload) == []
    assert payload["unmatched_names"][0]["flattened_name_of"] == ["u/v/r"]
    assert warning.endswith(_low("w/u_v/r") + "; if it is the flattened name of u/v/r, write that")


def test_a_register_is_not_found_in_a_net(tmp_path: Path, fixtures_dir: Path) -> None:
    """A net of the name at the top level, which no flop drives, is no register: the
    path is one of the lower levels."""
    extra = "module wire_only(input logic d); logic r; assign r = d; endmodule\n"
    design = (fixtures_dir / _DIR / "issue.sv").read_text()
    source = tmp_path / "src" / _DIR
    source.mkdir(parents=True)
    (source / "issue.sv").write_text(
        design.replace("  mid x (", "  wire_only p (.d(d));\n  mid x (") + extra
    )
    shutil.copy(fixtures_dir / _DIR / "clocks.sdc", source)
    payload, warnings = _built(
        tmp_path / "out", tmp_path / "src", "issue.sv", "set_false_path -from [get_cells p/r_reg]"
    )
    assert (_waived(payload), _said(warnings)) == ([], ["x/p/r_reg", "y/p/r_reg"])


# -- clocks and case analysis -----------------------------------------------------------------

_GROUPS = "set_clock_groups -asynchronous -group {a k} -group b"


@pytest.mark.parametrize(
    ("line", "low"),
    [
        ("create_clock -name k -period 9 [get_nets {}p/dv]", "x/p/dv"),
        ("create_clock -name k -period 9 [get_pins {}p/dv_reg/Q]", "x/p/dv_reg/Q"),
        ("create_clock -name k -period 9 [get_nets {}p_dv]", "x/p_dv"),
        (
            "create_generated_clock -name k -divide_by 2 -source [get_ports ca] [get_nets {}p/dv]",
            "x/p/dv",
        ),
        (
            "create_generated_clock -name k -divide_by 2 -source [get_pins {}p/ck]"
            " [get_nets x/p/dv]",
            "x/p/ck",
        ),
        ("set_case_analysis 0 [get_nets {}p/s]", "x/p/s"),
    ],
)
def test_clocks_and_case_analysis(tmp_path: Path, fixtures_dir: Path, line: str, low: str) -> None:
    """They follow the same rule, and each is said. No crossing is lost: a clock on
    nothing declares nothing asynchronous, and a net that is not tied crosses."""
    below, warnings = _built(tmp_path / "low", fixtures_dir, "clk.sv", line.format(""), _GROUPS)
    assert warnings[0].endswith(_low(low))
    assert "static_nets" not in below and not below.get("cdc_suppressed")
    shown = CliRunner().invoke(
        main, ["query", "cdc", "--db", str(default_db_path(tmp_path / "low"))]
    )
    assert _low(low) in shown.output
    bare, _w = _built(tmp_path / "none", fixtures_dir, "clk.sv")
    nets = {e["signal_name"] for e in bare["cdc_suspects"]}
    assert nets <= {e["signal_name"] for e in below["cdc_suspects"]}
    joined = "x_" if "p_dv" in line else "x/"
    full, warnings = _built(tmp_path / "full", fixtures_dir, "clk.sv", line.format(joined), _GROUPS)
    assert not [w for w in warnings if "top level" in w]
    assert (full.get("static_nets") == ["div.s"]) is ("case_analysis" in line)


# -- databases from before ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "line", "reparsed", "waived"),
    [
        ("issue.sv", "set_false_path -through [get_nets p/r]", {}, []),
        ("issue.sv", "set_false_path -through [get_nets p_r]", {}, []),
        ("forms.sv", "set_false_path -through [get_pins u_bb/A]", {}, []),
        (
            "forms.sv",
            "set_false_path -through [get_pins -hier u_bb/A]",
            {"c.sdc": "-hierarchical paths not recorded"},
            ["every n"],
        ),
    ],
)
def test_update_does_not_keep_an_older_verdict(
    tmp_path: Path,
    fixtures_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    design: str,
    line: str,
    reparsed: dict[str, str],
    waived: list[str],
) -> None:
    _write(tmp_path, fixtures_dir, design, line)
    with monkeypatch.context() as patched:
        patched.setattr(clocks, "low_objects", lambda *_a: ({}, frozenset()))
        run_build(tmp_path)
    with closing(sqlite3.connect(default_db_path(tmp_path))) as conn, conn:
        conn.execute("UPDATE meta SET value = 'slash-names' WHERE key = ?", (CDC_READING_META,))
        conn.execute(
            "UPDATE meta SET value = json_set(value, '$.tool', 'older') WHERE key = ?",
            ("summary_inputs",),
        )
        conn.execute("UPDATE nodes SET attrs = json_remove(attrs, '$.hierarchical_objects')")
    messages: list[str] = []
    report = run_update(tmp_path, progress=messages.append)
    assert (report.full_rebuild_reason, report.up_to_date, report.reparsed) == (
        None,
        False,
        reparsed,
    )
    said = "predates SDC paths starting at the top level"
    assert any(said in m for m in messages) == (not reparsed)
    assert _waived(_payload(tmp_path)) == waived
    assert SqliteStore(default_db_path(tmp_path)).load_meta()[CDC_READING_META] == CDC_READING
    assert run_update(tmp_path).up_to_date
