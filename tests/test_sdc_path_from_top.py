"""An SDC path starts at the top level (#647).

``p/r`` named the ``r`` of every ``p``, however deep, so
``set_false_path -through [get_nets p/r]`` waived the crossings of ``x/p`` and
``y/p`` without a word. A timing tool starts a path at its current design and
matches nothing there. Now a path whose first step is only further down names
nothing, in each form a path is written in, and a warning gives the full paths.
Where the first step is at the top level and further down too, the path names the
one at the top level only. ``-hierarchical`` and a glob as the first step name
what they did.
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


# -- a path that starts at the top level and further down ------------------------------------


def _listed(payload: dict[str, Any]) -> list[str]:
    return sorted(i for e in payload["cdc_suspects"] for i in e.get("instances") or ["every one"])


@pytest.mark.parametrize(
    ("obj", "copies"),
    [
        ("-through [get_nets p/r]", ["p"]),
        ("-through [get_nets {p/r*}]", ["p"]),
        ("-from [get_cells p/r_reg]", ["p"]),
        ("-from [get_pins p/r_reg/Q]", ["p"]),
        ("-from [get_clocks a] -to [get_pins p/q_reg/D]", ["p"]),
        ("-from [get_cells p/r_reg] -to [get_cells p/q_reg]", ["p"]),
        ("-through [get_nets {p:r}]", ["p"]),
        ("-from [get_cells {p:r_reg}]", ["p"]),
        ("-through [get_nets p_r]", ["p"]),
        ("-from [get_cells p_r_reg]", ["p"]),
        ("-from [get_cells p]", ["p"]),
        ("-through [get_pins p/u_bb/A]", ["p"]),
        ("-through [get_pins {p:u_bb:A}]", ["p"]),
        ("-through [get_nets b/u1/r]", ["b.u1"]),
        ("-through [get_nets {b/u*/r}]", ["b.u1", "b.u2"]),
        ("-from [get_cells b/u1]", ["b.u1"]),
        ("-through [get_pins {b/u*/u_bb/A}]", ["b.u1", "b.u2"]),
        ("-through [get_nets g.u/r]", ["g.u"]),
        ("-from [get_cells g_u_r_reg]", ["g.u"]),
        ("-through [get_nets {arr[0]/r}]", ["arr[0]"]),
        ("-from [get_cells {arr[*]/r_reg}]", ["arr"]),
        ("-from [get_cells arr_1__r_reg]", ["arr[1]"]),
        ("-through [get_pins {arr[1]/u_bb/A}]", ["arr[1]"]),
    ],
)
def test_the_top_level_goes_first(
    tmp_path: Path, fixtures_dir: Path, obj: str, copies: list[str]
) -> None:
    """``mid y`` has the instances of ``top`` by the same names, all of the same
    modules: one crossing stood for both."""
    payload, warnings = _built(tmp_path, fixtures_dir, "both.sv", f"set_false_path {obj}")
    assert (_waived(payload), warnings) == ([f"top.{copy}" for copy in copies], [])
    if "[" not in copies[0]:  # an array's other element is of the top level, too
        assert {f"mid.{copy}" for copy in copies} <= set(_listed(payload))
    full, _w = _built(
        tmp_path / "y",
        fixtures_dir,
        "both.sv",
        "set_false_path -through [get_nets y/p/r]",
    )
    assert _waived(full) == ["mid.p"]


@pytest.mark.parametrize("obj", ["nets p/r", "nets P/R", "cells P_R_REG", "nets {p:r}"])
def test_the_top_level_goes_first_in_vhdl(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    option = "-through" if obj.startswith("nets") else "-from"
    line = f"set_false_path {option} [get_{obj}]"
    payload, warnings = _built(tmp_path, fixtures_dir, "both.vhd", line)
    assert (_waived(payload), _listed(payload), warnings) == (["in_top.p"], ["in_mid.p"], [])


@pytest.mark.parametrize(
    ("obj", "waived", "warned"),
    [
        ("-through [get_nets {p*/r}]", 1, 0),
        ("-from [get_cells -hierarchical p]", 1, 0),
        # No name for one of them, as before.
        ("-through [get_pins -hierarchical p/u_bb/A]", 0, 1),
        ("-through [get_nets -hierarchical p/r]", 0, 1),
    ],
)
def test_every_level_is_read_as_before(
    tmp_path: Path, fixtures_dir: Path, obj: str, waived: int, warned: int
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "both.sv", f"set_false_path {obj}")
    assert (len(_waived(payload)) > 0, len(warnings)) == (bool(waived), warned)
    assert "top.p" not in _waived(payload)  # never that one alone


@pytest.mark.parametrize(
    "line",
    [
        "set_false_path -through [get_nets p/r]",
        "set_false_path -from [get_cells p/r_reg]",
        "set_false_path -from [get_cells {p:r_reg}]",
        "set_false_path -through [get_nets p_r]",
        "set_false_path -from [get_cells p]",
        "set_false_path -through [get_pins p/u_bb/A]",
        "set_case_analysis 0 [get_nets p/r]",
        "set_case_analysis 0 [get_nets {p:r}]",
        "set_case_analysis 0 [get_pins p/u_bb/A]",
        "create_clock -name k -period 9 [get_nets p/r]",
    ],
)
def test_past_the_expansion_limit(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch, line: str
) -> None:
    """The copies are one analysis of ``leaf``: nothing is waived, tied or clocked
    for the sake of the one that is named, and that is said."""
    monkeypatch.setattr(clocks, "MAX_CONTEXTS", 1)
    payload, warnings = _built(tmp_path, fixtures_dir, "both.sv", line)
    bare, none = _built(tmp_path / "bare", fixtures_dir, "both.sv")
    assert (payload.get("cdc_suppressed", []), payload.get("static_nets", [])) == ([], [])
    assert (payload["cdc_suspects"], payload["domains"]) == (bare["cdc_suspects"], bare["domains"])
    assert len(payload["unmatched_names"]) == 1
    assert (len(warnings) <= 1, none) == (True, [])


@pytest.mark.parametrize(
    ("tops", "obj", "waived", "listed"),
    [
        # spare and top are two designs: the path names the p of each, as before.
        ((), "p/r", 2, "mid.p"),
        ((), "y/p/r", 1, "leaf"),
        (("top",), "p/r", 2, "mid.p"),
        # top is around the configured mid, spare is not.
        (("mid",), "p/r", 2, "top.p"),
        (("mid",), "y/p/r", 1, "leaf"),
    ],
)
def test_which_top_level(
    tmp_path: Path, fixtures_dir: Path, tops: tuple[str, ...], obj: str, waived: int, listed: str
) -> None:
    line = f"set_false_path -from [get_cells {obj}_reg]"
    spare = "module spare(input logic ca, cb, d);\n"
    spare += "  leaf p (.ca(ca), .cb(cb), .d(d), .q());\nendmodule\n"
    payload, warnings = _built(tmp_path, fixtures_dir, "both.sv", line, tops=tops, extra=spare)
    assert warnings == []
    assert sum(e["occurrence_count"] for e in payload["cdc_suppressed"]) == waived
    assert sum(e["occurrence_count"] for e in payload["cdc_suspects"]) == 9 - waived
    assert listed in _listed(payload)


# -- a path that one top-level unit has at the top and another further down ------------------


def _other(owner: str, name: str, units: str, *paths: str) -> str:
    return (
        f"SDC {owner} object {name!r} (c.sdc:3) names only what the top level of {units} has: a "
        "path starts at the top level, and in another top-level unit this one fits only further "
        f"down: write the full path ({', '.join(paths)}), or set [build].top to the unit the file "
        "is for"
    )


@pytest.mark.parametrize(
    ("obj", "path"),
    [
        ("-through [get_nets p/r]", "u/p/r"),
        ("-through [get_nets {p/r*}]", "{u/p/r*}"),
        ("-from [get_cells p/r_reg]", "u/p/r_reg"),
        ("-to [get_pins p/q_reg/D]", "u/p/q_reg/D"),
        ("-from [get_cells p/r_reg] -to [get_clocks b]", "u/p/r_reg"),
        ("-through [get_nets {p:r}]", "{u:p:r}"),
        ("-from [get_cells p_r_reg]", "u/p_r_reg"),
        ("-through [get_pins p/u_bb/A]", "u/p/u_bb/A"),
    ],
)
def test_another_top_level_unit_has_it_further_down(
    tmp_path: Path, fixtures_dir: Path, obj: str, path: str
) -> None:
    """The path names the ``p`` of ``unit_tb`` only, and that is said: the file may be
    for ``chip``, which ``chip_tb`` instantiates."""
    line = f"set_false_path {obj}"
    payload, warnings = _built(tmp_path, fixtures_dir, "benches.sv", line)
    name = path.strip("{}")[2:]
    assert warnings == [_other("set_false_path", name, "unit_tb", path)]
    assert (_waived(payload), _listed(payload)) == (["unit_tb.p"], ["chip.p"])
    (row,) = payload["unmatched_names"]
    assert list(row) == ["source", "name", "file", "line", "command", "named_in", "below"]
    shown = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(tmp_path))])
    assert f"{name} (set_false_path, c.sdc:3; names only what the top level of" in shown.output
    # What the warning says to do: both ways, chip's crossing is waived and nothing is said.
    chip, none = _built(tmp_path / "top", fixtures_dir, "benches.sv", line, tops=("chip",))
    assert (chip["cdc_suspects"], none) == ([], [])
    full = line.replace(name, path.strip("{}"))
    chip, none = _built(tmp_path / "full", fixtures_dir, "benches.sv", full)
    assert (_waived(chip), none) == (["chip.p"], [])


@pytest.mark.parametrize(
    ("line", "owners"),
    [
        ("set_case_analysis 0 [get_nets p/r]", ["set_case_analysis"]),
        ("set_case_analysis 0 [get_pins p/u_bb/A]", ["set_case_analysis"]),
        ("create_clock -name k -period 9 [get_nets p/dv]", ["clock 'k'"]),
        (
            "create_generated_clock -name k -divide_by 2 -source [get_nets p/ca] [get_nets p/dv]",
            ["clock 'k'", "generated clock 'k' -source"],
        ),
        (
            "create_generated_clock -name k -divide_by 1 -source [get_pins p/dv_reg/C]"
            " [get_nets u/p/dv]",
            ["generated clock 'k' -source"],
        ),
    ],
)
def test_every_command_says_it(
    tmp_path: Path, fixtures_dir: Path, line: str, owners: list[str]
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "benches.sv", line)
    assert sorted(w.split(" object ")[0] for w in warnings) == sorted(f"SDC {o}" for o in owners)
    assert all("the top level of unit_tb has" in w for w in warnings)
    if "case" in line:
        assert payload["static_nets"] == ["unit_tb.p.r"]
    assert _built(tmp_path / "top", fixtures_dir, "benches.sv", line, tops=("chip",))[1] == []


def test_a_clock_is_told_apart_there(tmp_path: Path, fixtures_dir: Path) -> None:
    """``k`` is the clock of the ``p`` it names: the crossing of ``chip``'s, which is
    another design, is not declared asynchronous for its sake."""
    design = tmp_path / "src" / _DIR
    design.mkdir(parents=True)
    text = (fixtures_dir / _DIR / "benches.sv").read_text()
    (design / "benches.sv").write_text(text.replace("(posedge ca) r", "(posedge dv) r"))
    shutil.copy(fixtures_dir / _DIR / "clocks.sdc", design)
    groups = "set_clock_groups -asynchronous -group a -group k -group b"
    for name, tops in (("none", ()), ("bench", ("unit_tb",))):
        line = "create_clock -name k -period 9 [get_nets p/dv]"
        root = tmp_path / name
        payload, _w = _built(root, tmp_path / "src", "benches.sv", line, groups, tops=tops)
        rows = {
            tuple(e["instances"]): e.get("declared_async", False) for e in payload["cdc_suspects"]
        }
        assert rows == {("chip.p",): False, ("unit_tb.p",): True}


_CLOCK = (
    "create_clock -name k -period 9 [get_nets p/dv]",
    "set_clock_groups -asynchronous -group a -group k -group b",
)


@pytest.mark.parametrize("lines", [_CLOCK, ("set_case_analysis 0 [get_nets p/r]",)])
def test_a_module_that_two_tops_have_at_other_levels(
    tmp_path: Path, fixtures_dir: Path, lines: tuple[str, ...]
) -> None:
    """Both tops have a ``p`` at the top level, so the path is no question, but
    only ``one``'s is a ``leaf``: the ``leaf`` further down in ``two`` is not named."""
    ports, bind = "(input logic ca, cb, d);", "(.ca(ca), .cb(cb), .d(d)"
    design = tmp_path / "src" / _DIR
    design.mkdir(parents=True)
    text = (fixtures_dir / _DIR / "benches.sv").read_text()
    leaf = text[text.index("module leaf") : text.index("module chip")]
    (design / "two.sv").write_text(
        leaf.replace("(posedge ca) r", "(posedge dv) r")
        + f"module mid{ports} logic dv, r; leaf p {bind}, .q()); endmodule\n"
        + f"module one{ports} leaf p {bind}, .q()); endmodule\n"
        + f"module two{ports} mid p {bind}); endmodule\n"
    )
    shutil.copy(fixtures_dir / _DIR / "clocks.sdc", design)
    payload, warnings = _built(tmp_path / "out", tmp_path / "src", "two.sv", *lines)
    assert not [w for w in warnings if "names only what" in w]
    if lines is _CLOCK:
        rows = {
            tuple(e["instances"]): e.get("declared_async", False) for e in payload["cdc_suspects"]
        }
        assert rows == {("one.p",): True, ("mid.p",): False}
    else:
        assert "one.p.r" in payload["static_nets"]
        assert "two.p.p.r" not in payload["static_nets"]


@pytest.mark.parametrize(
    ("design", "obj", "tops"),
    [
        # One design has both: the rule, and no question which is meant.
        ("both.sv", "nets p/r", ()),
        ("benches.sv", "nets p/r", ("unit_tb",)),
        ("benches.sv", "nets u/p/r", ()),
        ("benches.sv", "nets {p*/r}", ()),
        ("benches.sv", "nets -hierarchical p/r", ()),
    ],
)
def test_nothing_is_said(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str, tops: tuple[str, ...]
) -> None:
    line = f"set_false_path -through [get_{obj}]"
    payload, warnings = _built(tmp_path, fixtures_dir, design, line, tops=tops)
    assert (warnings, "unmatched_names" in payload) == ([], False)
    assert payload["cdc_suppressed"]


def test_many_other_tops(tmp_path: Path, fixtures_dir: Path) -> None:
    """Both lists are cut. One entry stands for ``-from`` and ``-to`` of a line. The
    ``p`` below a unit that has one at the top, too, is not listed."""
    ports, bind = "(input logic ca, cb, d);", "(.ca(ca), .cb(cb), .d(d)"
    extra = "".join(
        f"module t{i}{ports} chip v{i} {bind}); endmodule\n"
        f"module s{i}{ports} leaf p {bind}, .q()); endmodule\n"
        for i in range(5)
    )
    extra += f"module both{ports} leaf p {bind}, .q()); chip low {bind}); endmodule\n"
    line = "set_false_path -from [get_nets p/r] -to [get_nets p/r]"
    payload, warnings = _built(tmp_path, fixtures_dir, "benches.sv", line, extra=extra)
    row = next(r for r in payload["unmatched_names"] if r["source"] == "sdc_other_top")
    assert (row["named_in"], row["named_in_count"]) == (["both", "s0", "s1", "s2", "s3"], 7)
    assert (row["below"], row["below_count"]) == (["u/p/r", "v0/p/r", "v1/p/r"], 6)
    said = [w for w in warnings if "names only what" in w]
    units, paths = "both, s0, s1, s2, s3, +2 more", "u/p/r, v0/p/r, v1/p/r, +3 more"
    assert said == [_other("set_false_path", "p/r", units, paths)]


def test_past_the_limit_it_matches_no_net(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One warning, which says that nothing is waived."""
    monkeypatch.setattr(clocks, "MAX_CONTEXTS", 0)
    line = "set_false_path -through [get_nets p/r]"
    payload, warnings = _built(tmp_path, fixtures_dir, "benches.sv", line)
    assert (_waived(payload), len(warnings)) == ([], 1)
    assert "matches no net; it waives nothing" in warnings[0]


def test_alternatives_of_one_instance(tmp_path: Path, fixtures_dir: Path) -> None:
    """Both readings of a ``p`` that an `` `ifdef `` declares twice are of the top
    level, and no design has both."""
    source = tmp_path / "src" / _DIR
    source.mkdir(parents=True)
    text = (fixtures_dir / _DIR / "both.sv").read_text()
    head, top = text.split("module top")
    p = "  leaf p (.ca(ca), .cb(cb), .d(d), .q());\n"
    other = head[head.index("module leaf") : head.index("module blk")].replace("leaf", "other")
    both = f"`ifdef FPGA\n{p}`else\n{p.replace('leaf', 'other')}`endif\n"
    (source / "both.sv").write_text(f"{head}{other}module top{top.replace(p, both)}")
    shutil.copy(fixtures_dir / _DIR / "clocks.sdc", source)
    line = "set_false_path -from [get_cells p/r_reg]"
    payload, warnings = _built(tmp_path / "out", tmp_path / "src", "both.sv", line)
    assert (len(_waived(payload)), warnings) == (2, [])
    assert "mid.p" in _listed(payload)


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


@pytest.mark.parametrize(
    "line",
    [
        "create_clock -name k -period 9 [get_nets {}p/dv]",
        "create_clock -name k -period 9 [get_pins {}p/dv_reg/Q]",
        "create_clock -name k -period 9 [get_nets {}p_dv]",
        "create_generated_clock -name k -divide_by 1 -source [get_nets {}p/ck] [get_nets {}p/dv]",
        "create_generated_clock -name k -divide_by 1 -source [get_pins {}p/dv_reg/C]"
        " [get_nets {}p/dv]",
    ],
)
def test_a_clock_at_both_levels(tmp_path: Path, fixtures_dir: Path, line: str) -> None:
    """The clock is defined on the copy of the top level, as the full path defines it
    on the lower one: only the crossing of that copy is declared asynchronous."""
    for prefix, copy in (("", "top.p"), ("y_" if "p_dv" in line else "y/", "mid.p")):
        root = tmp_path / copy
        payload, warnings = _built(
            root, fixtures_dir, "both_clk.sv", line.replace("{}", prefix), _GROUPS
        )
        rows = [e for e in payload["cdc_suspects"] if e["signal_name"] == "a"]
        assert [e["instances"] for e in rows if e.get("declared_async")] == [[copy]]
        assert [e["instances"] for e in rows] == [["mid.p"], ["top.p"]]
        assert warnings == []


@pytest.mark.parametrize("obj", ["{}p/s", "{}p_s"])
def test_a_tie_at_both_levels(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    for prefix, copy, crosses in (("", "top.p", "mid.p"), ("y", "mid.p", "top.p")):
        path = obj.replace("{}", prefix and prefix + obj[3])
        line = f"set_case_analysis 0 [get_nets {path}]"
        payload, warnings = _built(tmp_path / copy, fixtures_dir, "both_clk.sv", line)
        assert (payload["static_nets"], warnings) == ([f"{copy}.s"], [])
        rows = [e["instances"] for e in payload["cdc_suspects"] if e["signal_name"] == "a"]
        assert rows == [[crosses]]


# -- databases from before ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "line", "reparsed", "waived"),
    [
        ("issue.sv", "set_false_path -through [get_nets p/r]", {}, []),
        ("issue.sv", "set_false_path -through [get_nets p_r]", {}, []),
        ("forms.sv", "set_false_path -through [get_pins u_bb/A]", {}, []),
        ("both.sv", "set_false_path -through [get_nets p/r]", {}, ["top.p"]),
        ("both.sv", "set_false_path -through [get_pins p/u_bb/A]", {}, ["top.p"]),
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
        patched.setattr(clocks, "low_objects", lambda *_a: clocks.LowObjects())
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
