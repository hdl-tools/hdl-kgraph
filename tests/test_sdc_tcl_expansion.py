"""#270: Tcl ``{*}`` expansion and ``[list ...]`` in SDC arguments.

``set_clock_groups -asynchronous {*}$groups`` used to read as the bare form
("all clocks asynchronous"), which hid crossings the SDC never declared safe;
``-group [list $g]`` named no clock. A ``{*}`` or ``[list ...]`` is now
evaluated when its value is known. When it is not, the command is not read at
all (never as a form with fewer arguments) and the file warns about it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import clocks
from hdl_kgraph.parser.tcl import SdcParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_tcl_expansion"

_CLOCKS = (
    "create_clock -name a -period 10 [get_ports ca]\n"
    "create_clock -name b -period 10 [get_ports cb]\n"
    "create_clock -name c -period 10 [get_ports cc]\n"
)

_UNEVALUATED = (
    "c.sdc: 1 SDC constraint command(s) with an argument not evaluated ({*}, "
    "[list ...] or an unknown variable; line 4); they constrain nothing"
)


def _listed(tmp_path: Path, fixtures_dir: Path, sdc: str) -> tuple[list[str], list[str]]:
    """The crossings no SDC declaration covers (``driver -> reader``) and the
    build's warnings, after checking the SQL clock summary matches the
    NetworkX one. A crossing the groups cover is listed too since #276, as it
    is unsynchronized, but flagged ``declared_async``."""
    (tmp_path / "gtop.sv").write_text((fixtures_dir / _DIR / "gtop.sv").read_text())
    (tmp_path / "c.sdc").write_text(sdc)
    report = run_build(tmp_path)
    db = default_db_path(tmp_path)
    g, _f, _m = SqliteStore(db).load()
    suspects = clocks.cdc_suspects(g)
    listed = sorted(
        f"{s.driver_domain} -> {s.reader_domain}"
        for s in suspects
        if not s.declared_safe and not s.declared_async
    )
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert payload.get("cdc_suspect_count", 0) == sum(1 for s in suspects if not s.declared_safe)
    assert not [s for s in suspects if s.declared_safe]  # no synchronizer, no waiver
    return listed, report.preproc_warnings


@pytest.mark.parametrize(
    "sdc",
    [
        "set_clock_groups -asynchronous -group a -group b",
        "set ga a; set gb b; set_clock_groups -asynchronous -group $ga -group $gb",
        "set ga {a}; set gb {b}\n"
        "set_clock_groups -asynchronous -group [list $ga] -group [list $gb]",
        "set grps [list -group a -group b]; set_clock_groups -asynchronous {*}$grps",
        "set g {}; lappend g -group a -group b; set_clock_groups -asynchronous {*}$g",
        "set_clock_groups -asynchronous {*}[list -group a -group b]",
        "set g {}\n"
        "foreach c {a b} { lappend g -group [get_clocks $c] }\n"
        "set_clock_groups -asynchronous {*}$g",
        "set_clock_groups -asynchronous -group [list [get_clocks a]] -group {b}",
    ],
    ids=["literal", "var", "list-var", "expand-list", "expand-lappend", "expand-literal",
         "expand-loop", "list-query"],
)  # fmt: skip
def test_the_issue_table_lists_only_ca_to_cc(fixtures_dir: Path, tmp_path: Path, sdc: str) -> None:
    listed, warnings = _listed(tmp_path, fixtures_dir, _CLOCKS + sdc)
    assert listed == ["ca -> cc"]
    assert warnings == []


def test_the_bare_form_keeps_its_meaning(fixtures_dir: Path, tmp_path: Path) -> None:
    listed, warnings = _listed(tmp_path, fixtures_dir, _CLOCKS + "set_clock_groups -asynchronous")
    assert listed == []
    assert warnings == []
    # A known empty list spliced in is not (#278): pass 1 may believe a list
    # empty that a command it does not follow filled.
    listed, warnings = _listed(
        tmp_path, fixtures_dir, _CLOCKS + "set g {}; set_clock_groups -asynchronous {*}$g"
    )
    assert listed == ["ca -> cb", "ca -> cc"]
    assert warnings == [_UNEVALUATED]


@pytest.mark.parametrize(
    "sdc",
    [
        "set_clock_groups -asynchronous {*}$unknown",
        "set_clock_groups -asynchronous {*}[get_clock_groups]",
        "set_clock_groups -asynchronous -group [list $unknown] -group b",
        "set_clock_groups -asynchronous -group $unknown -group b",
        "set_clock_groups -asynchronous -group [get_clocks $unknown] -group b",
    ],
)
def test_an_unknown_argument_suppresses_nothing_and_warns(
    fixtures_dir: Path, tmp_path: Path, sdc: str
) -> None:
    listed, warnings = _listed(tmp_path, fixtures_dir, _CLOCKS + sdc)
    assert listed == ["ca -> cb", "ca -> cc"]
    assert warnings == [_UNEVALUATED]


def test_a_port_guarded_group_is_declared(fixtures_dir: Path, tmp_path: Path) -> None:
    """The in-use SoC SDC's shape: since #283 the port guard is decided at
    analysis time; ``cc`` is a top-level port, so ``c`` is declared too."""
    listed, warnings = _listed(
        tmp_path, fixtures_dir, (fixtures_dir / _DIR / "optional.sdc").read_text()
    )
    assert listed == []
    assert warnings == []


def test_a_conditional_group_is_left_out(fixtures_dir: Path, tmp_path: Path) -> None:
    """The in-use SoC SDC's shape with a condition still not evaluated (a
    glob, #283): the groups that are sure are declared."""
    sdc = (fixtures_dir / _DIR / "optional.sdc").read_text()
    listed, warnings = _listed(
        tmp_path, fixtures_dir, sdc.replace("get_ports -quiet cc]", "get_ports -quiet cc*]")
    )
    assert listed == ["ca -> cc"]
    assert warnings == [
        "c.sdc: 1 SDC constraint command(s) inside Tcl control flow not evaluated "
        "(line 8); they constrain nothing",
        "c.sdc:18: set_clock_groups leaves out 1 group(s) that a Tcl condition not "
        "evaluated may add; their clocks are not declared",
    ]


def _sdc(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    ir = SdcParser().parse(Path("c.sdc"), text)
    return [n.attrs for n in ir.nodes if n.kind is NodeKind.TIMING_CONSTRAINT], ir.warnings


def test_other_commands_are_not_read_without_their_objects() -> None:
    attrs, warnings = _sdc(
        "set_false_path -from {*}$x\n"
        "set_false_path -to [get_pins $p/d]\n"
        "set_case_analysis {*}$args\n"
        "set_case_analysis 0 {*}[list [get_ports scan_mode]]\n"
        "set ends [list [get_pins u0/d] [get_pins u1/d]]\n"
        "set_false_path -to $ends\n"
        "set_false_path -to [list [get_pins u2/d] $q]\n"
    )
    assert [(a["set_type"], a.get("to")) for a in attrs] == [
        ("case_analysis", ["scan_mode"]),
        ("false_path", ["u0/d", "u1/d"]),
    ]
    assert warnings == [
        "c.sdc: 4 SDC constraint command(s) with an argument not evaluated ({*}, "
        "[list ...] or an unknown variable; line 1, 2, 3, 7); they constrain nothing"
    ]


def test_conditional_appends() -> None:
    # A clock this file created exists; one it did not is not known.
    attrs, warnings = _sdc(
        "create_clock -name a -period 1 [get_ports a]\n"
        "set g {}\n"
        "foreach c {a x y} {\n"
        "    if {[llength [get_clocks -quiet $c]] > 0} { lappend g -group [get_clocks $c] }\n"
        "}\n"
        "if {[llength $g] >= 2 && [llength $g] <= 6} { set_clock_groups -async {*}$g }\n"
        "if {[llength $g] == 4} { set_false_path -to [get_pins maybe/d] }\n"
    )
    # Only one group is sure (a): read as is, it would declare nothing;
    # a single group is not read at all.
    assert attrs == []
    assert warnings == [
        "c.sdc: 1 SDC constraint command(s) inside Tcl control flow not evaluated "
        "(line 7); they constrain nothing",
        "c.sdc: 1 SDC constraint command(s) with an argument not evaluated ({*}, "
        "[list ...] or an unknown variable; line 6); they constrain nothing",
    ]
    # A list a condition may have appended to is only spliced into
    # set_clock_groups: elsewhere it is not known.
    attrs, warnings = _sdc(
        "set g {-group a -group b}\n"
        "if {$mode} { lappend g -group c }\n"
        "set_false_path -to {*}$g\n"
        "set_clock_groups -asynchronous {*}$g\n"
        "lappend g -group d\n"
        "set_clock_groups -asynchronous {*}$g\n"
    )
    assert [a.get("groups") for a in attrs] == [[["a"], ["b"]]]
    assert warnings == [
        "c.sdc: 2 SDC constraint command(s) with an argument not evaluated ({*}, "
        "[list ...] or an unknown variable; line 3, 6); they constrain nothing",
        "c.sdc:4: set_clock_groups leaves out 1 group(s) that a Tcl condition not "
        "evaluated may add; their clocks are not declared",
    ]
    # A body that does anything but append known items is skipped as before.
    attrs, warnings = _sdc(
        "set g {-group a -group b}\n"
        "if {$mode} { lappend g -group c; set x 1 }\n"
        "set_clock_groups -asynchronous {*}$g\n"
    )
    assert attrs == []
    assert len(warnings) == 1
