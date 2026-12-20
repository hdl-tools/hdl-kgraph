"""#278: a ``{*}`` that expands to nothing never makes the bare form.

After #270, ``set_clock_groups -asynchronous {*}$g`` read as the bare form
("all clocks asynchronous") when the SDC pass 1 believed ``$g`` empty, but
``$g`` was filled by a command pass 1 does not follow (``append``, ``eval``
with bare words, ``source``, ...). A ``set_clock_groups`` with a ``{*}``
argument and no ``-group`` is now not read, with the "argument not
evaluated" warning, and a variable such a command may write is forgotten,
so a stale non-empty value is not used either.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hdl_kgraph.graph import clocks
from hdl_kgraph.parser.tcl import SdcParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_empty_expansion"

_CLOCKS = (
    "create_clock -name a -period 5 [get_ports ca]\n"
    "create_clock -name b -period 5 [get_ports cb]\n"
    "create_clock -name c -period 5 [get_ports cc]\n"
    "set g {}\n"
)

#: The nine forms of the issue, each in place of the line that fills ``g``.
_FORMS = {
    "append": 'append g "-group a -group b"',
    "eval-bare": "eval lappend g -group a -group b",
    "source": "source groups.tcl",
    "lassign": "lassign [mycmd] g",
    "regexp": 'regexp {(.*)} "-group a -group b" g',
    "upvar-proc": "proc add {v c} { upvar $v l; lappend l -group $c }\nadd g a; add g b",
    "qualified": "lappend ::g -group a -group b",
    "nested": "set n [llength [lappend g -group a -group b]]",
    "if-condition": "if {[catch {lappend g -group a -group b}]} {}",
}


def _crossings(tmp_path: Path, fixtures_dir: Path, sdc: str) -> tuple[list[str], list[str]]:
    """Each crossing as ``driver -> reader [flags]`` and the build warnings,
    after checking the SQL clock summary matches the NetworkX one."""
    (tmp_path / "gtop.sv").write_text((fixtures_dir / _DIR / "gtop.sv").read_text())
    (tmp_path / "c.sdc").write_text(sdc)
    report = run_build(tmp_path)
    db = default_db_path(tmp_path)
    g, _f, _m = SqliteStore(db).load()
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    out = []
    for s in clocks.cdc_suspects(g):
        flags = [
            name
            for name, on in (
                ("synchronized", bool(s.synchronizer)),
                ("declared_async", s.declared_async),
                ("suppressed", s.declared_safe),
            )
            if on
        ]
        out.append(f"{s.driver_domain} -> {s.reader_domain} {flags}")
    return sorted(out), report.preproc_warnings


_NOTHING_DECLARED = [
    "ca -> cb []",
    "ca -> cc ['synchronized']",
    "ca -> cc []",
]


def _unevaluated(line: int) -> str:
    return (
        "c.sdc: 1 SDC constraint command(s) with an argument not evaluated ({*}, "
        f"[list ...] or an unknown variable; line {line}); they constrain nothing"
    )


@pytest.mark.parametrize("form", list(_FORMS), ids=list(_FORMS))
def test_a_list_filled_by_an_unfollowed_command_is_not_read(
    fixtures_dir: Path, tmp_path: Path, form: str
) -> None:
    body = _FORMS[form]
    sdc = _CLOCKS + body + "\nset_clock_groups -asynchronous {*}$g\n"
    crossings, warnings = _crossings(tmp_path, fixtures_dir, sdc)
    # Nothing marked declared async, nothing suppressed.
    assert crossings == _NOTHING_DECLARED
    line = sdc.count("\n")
    assert _unevaluated(line) in warnings


def test_the_literal_groups_are_the_expected_reading(fixtures_dir: Path, tmp_path: Path) -> None:
    sdc = (fixtures_dir / _DIR / "literal.sdc").read_text()
    crossings, warnings = _crossings(tmp_path, fixtures_dir, sdc)
    assert crossings == [
        "ca -> cb ['declared_async']",
        "ca -> cc ['synchronized']",
        "ca -> cc []",
    ]
    assert warnings == []


def test_the_bare_form_keeps_its_meaning(fixtures_dir: Path, tmp_path: Path) -> None:
    sdc = _CLOCKS + "set_clock_groups -asynchronous\n"
    crossings, warnings = _crossings(tmp_path, fixtures_dir, sdc)
    # Every clock asynchronous: the synchronized crossing is suppressed and
    # the unsynchronized ones stay listed, declared async (#276).
    assert crossings == [
        "ca -> cb ['declared_async']",
        "ca -> cc ['declared_async']",
        "ca -> cc ['synchronized', 'suppressed']",
    ]
    assert warnings == []


def test_a_list_known_to_be_empty_is_not_the_bare_form(fixtures_dir: Path, tmp_path: Path) -> None:
    """#275 read it as Tcl runs it; #278 reverses that for set_clock_groups."""
    for expand in ("{*}$g", "{*}{}", "{*}[list]"):
        sdc = _CLOCKS + f"set_clock_groups -asynchronous {expand}\n"
        crossings, warnings = _crossings(tmp_path, fixtures_dir, sdc)
        assert crossings == _NOTHING_DECLARED
        assert warnings == [_unevaluated(5)]


@pytest.mark.parametrize("sdc", ["append.sdc", "stale.sdc"])
def test_fixtures(fixtures_dir: Path, tmp_path: Path, sdc: str) -> None:
    text = (fixtures_dir / _DIR / sdc).read_text()
    crossings, warnings = _crossings(tmp_path, fixtures_dir, text)
    assert crossings == _NOTHING_DECLARED
    assert warnings == [_unevaluated(text.count("\n"))]


def _groups(text: str) -> tuple[list[object], list[str]]:
    ir = SdcParser().parse(Path("c.sdc"), text)
    nodes = [n.attrs for n in ir.nodes if n.kind is NodeKind.TIMING_CONSTRAINT]
    return [a.get("groups") for a in nodes], ir.warnings


@pytest.mark.parametrize(
    "write",
    [
        'append g " -group c"',
        "eval lappend g -group c",
        "source more.tcl",
        "lassign [mycmd] g",
        "regexp {(.*)} x g",
        "addgrp g c",
        "lappend ::g -group c",
        "set ::g {-group c}",
        "set n [llength [lappend g -group c]]",
        "if {[catch {lappend g -group c}]} {}",
        "incr n [llength [lappend g -group c]]",
        "namespace eval ns { set ::g {} }",
        "set name g; eval lappend $name -group c",
    ],
)
def test_a_stale_non_empty_list_is_not_used(write: str) -> None:
    groups, warnings = _groups(
        f"set g {{-group a -group b}}\n{write}\nset_clock_groups -asynchronous {{*}}$g\n"
    )
    assert groups == []
    assert len(warnings) == 1
    assert "argument not evaluated" in warnings[0]


def test_commands_that_write_nothing_keep_the_list() -> None:
    groups, warnings = _groups(
        "set g {-group a -group b}\n"
        "set n [llength $g]\n"
        "set p [get_ports -quiet [lindex $g 1]]\n"
        "set_load 0.1 [all_outputs]\n"
        'puts "groups: [join $g]"\n'
        "if {[llength [get_clocks -quiet a]] > 0} { set x 1 }\n"
        "create_generated_clock -name d -source [get_ports ca] -divide_by 2 [get_pins u/q]\n"
        "set_clock_groups -asynchronous {*}$g\n"
    )
    assert groups == [[["a"], ["b"]]]
    assert warnings == []
