"""#304: SDC commands inside ``foreach`` loops over ``get_* -quiet NAME``.

``foreach VAR [get_ports -quiet NAME] { BODY }`` runs its body once when the
object exists: it is read as the #283/#295 existence guard on that object,
with ``$VAR`` bound to the object query. A list built by ``lappend`` in such
loops (in an outer ``foreach`` over a literal list too) keeps one guarded
chunk per loop; a ``[llength $list]`` test of it is the #295 chunk guard,
and a timing exception (or a delay / case analysis) over the list is read
once per chunk, under its guard. Unreadable forms keep the warning.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.parser.tcl import SdcParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_foreach_guards"

#: The payload keys a failed guard adds (its ``sdc_guard`` entry).
_UNMATCHED = ("unmatched_name_count", "unmatched_names")

_SKIPPED = "SDC constraint command(s) inside Tcl control flow not evaluated"
_UNEVALUATED = "SDC constraint command(s) with an argument not evaluated"


def _fixture(fixtures_dir: Path, name: str) -> str:
    return (fixtures_dir / _DIR / name).read_text()


def _build(root: Path, sv: str, sdc: str) -> dict:
    """The clock payload, the SQL one checked against the NetworkX one."""
    root.mkdir()
    (root / "ftop.sv").write_text(sv)
    (root / "c.sdc").write_text(sdc)
    run_build(root)
    db = default_db_path(root)
    g, _f, _m = SqliteStore(db).load()
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert summary.clock_summary(g, []) == payload
    return payload


def _entry(query: str, name: str, line: int) -> dict[str, object]:
    return {"source": "sdc_guard", "name": name, "query": query, "file": "c.sdc", "line": line}


@pytest.mark.parametrize(
    ("sdc", "same_as", "entries"),
    [
        ("loop.sdc", "plain.sdc", []),
        ("list.sdc", "plain.sdc", [_entry("nets", "nosuch", 4)]),
        ("exists.sdc", "plain.sdc", []),
        ("missing.sdc", "none.sdc", [_entry("ports", "nosuch", 3)]),
    ],
    ids=["loop", "list", "exists", "missing"],
)
def test_each_loop_reads_as_the_sdc_it_guards(
    fixtures_dir: Path, tmp_path: Path, sdc: str, same_as: str, entries: list[dict[str, object]]
) -> None:
    text = _fixture(fixtures_dir, sdc)
    assert SdcParser().parse(Path("c.sdc"), text).warnings == []
    sv = _fixture(fixtures_dir, "ftop.sv")
    want = _build(tmp_path / "want", sv, _fixture(fixtures_dir, same_as))
    got = _build(tmp_path / "got", sv, text)
    assert {k: v for k, v in got.items() if k not in _UNMATCHED} == want
    assert got.get("unmatched_names", []) == entries
    # The issue's repro: the false path on a_q suppresses both crossings.
    plain = _build(tmp_path / "plain", sv, _fixture(fixtures_dir, "plain.sdc"))
    none = _build(tmp_path / "none", sv, _fixture(fixtures_dir, "none.sdc"))
    assert (plain["cdc_suspect_count"], plain["cdc_suppressed_count"]) == (0, 2)
    assert (none["cdc_suspect_count"], none.get("cdc_suppressed_count", 0)) == (2, 0)


def _parse(sdc: str) -> tuple[list[tuple[int, dict[str, object]]], list[str]]:
    ir = SdcParser().parse(Path("c.sdc"), sdc)
    nodes = [(n.line_span[0], n.attrs) for n in ir.nodes[1:]]
    return nodes, ir.warnings


def _lit(query: str, name: str, line: int, negate: bool = False) -> dict[str, object]:
    out: dict[str, object] = {"query": query, "name": name, "line": line}
    if negate:
        out["negate"] = True
    return out


@pytest.mark.parametrize(
    ("query", "kind"),
    [("get_ports", "ports"), ("get_cells", "cells"), ("get_nets", "nets"), ("get_pins", "pins")],
)
def test_the_loop_variable_is_the_object(query: str, kind: str) -> None:
    nodes, warnings = _parse(
        f"foreach o [{query} -quiet u0/a] {{\n  set_false_path -from $o -to [get_ports b]\n}}\n"
    )
    assert warnings == []
    [(line, attrs)] = nodes
    assert line == 2
    assert attrs["from"] == ["u0/a"]  # not "-quiet"
    assert attrs["to"] == ["b"]
    assert attrs["guard"] == [_lit(kind, "u0/a", 1)]


def test_a_loop_over_a_guarded_clock_is_its_guard() -> None:
    sdc = (
        "if {[llength [get_ports -quiet tck]] > 0} {\n"
        "  create_clock -name tck -period 10 [get_ports tck]\n"
        "}\n"
        "foreach c [get_clocks -quiet tck] { set_false_path -from $c }\n"
    )
    nodes, warnings = _parse(sdc)
    assert warnings == []
    assert nodes[-1][1]["guard"] == [_lit("ports", "tck", 1)]


def test_a_loop_inside_a_guard_joins_it() -> None:
    # sky130_soc.sdc line 129.
    sdc = (
        "if {[llength [get_ports -quiet tck_i]] > 0} {\n"
        "  foreach x [get_ports -quiet trst_ni] { set_false_path -from $x }\n"
        "}\n"
    )
    nodes, warnings = _parse(sdc)
    assert warnings == []
    assert nodes == [
        (
            2,
            {
                "set_type": "false_path",
                "from": ["trst_ni"],
                "guard": [_lit("ports", "tck_i", 1), _lit("ports", "trst_ni", 2)],
            },
        )
    ]


def _list_sdc(names: list[str], use: str, base: str = "{}") -> str:
    return (
        f"set L {base}\n"
        f"foreach p {{{' '.join(names)}}} {{\n"
        "  foreach x [get_ports -quiet $p] { lappend L $x }\n"
        "}\n"
        f"{use}\n"
    )


def test_a_list_of_optional_ports_is_read_per_port() -> None:
    # sky130_soc.sdc lines 96-100: five chunks, more than MAX_CHUNK_GUARDS.
    names = ["scan_mode_i", "scan_en_i", "scan_rst_ni", "scan_clk_i", "scan_in_i"]
    nodes, warnings = _parse(_list_sdc(names, "if {[llength $L] > 0} { set_false_path -from $L }"))
    assert warnings == []
    assert [(line, a["from"], a["guard"]) for line, a in nodes] == [
        (5, [name], [_lit("ports", name, 3)]) for name in names
    ]


def test_an_empty_list_test_is_the_negation() -> None:
    names = [f"p{i}" for i in range(5)]
    nodes, warnings = _parse(
        _list_sdc(names, "if {[llength $L] == 0} { set_false_path -to [get_ports z] }")
    )
    assert warnings == []
    [(_line, attrs)] = nodes
    assert attrs["guard"] == [_lit("ports", n, 3, negate=True) for n in names]


def test_the_known_items_of_a_list_are_read_unguarded() -> None:
    nodes, warnings = _parse(_list_sdc(["a"], "set_false_path -through $L", base="{b}"))
    assert warnings == []
    assert [(a["through"], a.get("guard")) for _line, a in nodes] == [
        (["b"], None),
        (["a"], [_lit("ports", "a", 3)]),
    ]


def test_a_list_under_a_guard_drops_what_its_chunk_implies() -> None:
    sdc = (
        "if {[llength [get_ports -quiet tck]] > 0} {\n"
        "  set L {}\n"
        "  foreach p {tms tdi} {\n"
        "    foreach x [get_ports -quiet $p] { lappend L $x }\n"
        "  }\n"
        "  if {[llength $L] > 0} {\n"
        "    set_input_delay 2 -clock c -max $L\n"
        "    set_case_analysis 0 $L\n"
        "  }\n"
        "}\n"
    )
    nodes, warnings = _parse(sdc)
    assert warnings == []
    tck = _lit("ports", "tck", 1)
    assert [(line, a["set_type"], a["to"], a["guard"]) for line, a in nodes] == [
        (7, "input_delay", ["tms"], [tck, _lit("ports", "tms", 4)]),
        (7, "input_delay", ["tdi"], [tck, _lit("ports", "tdi", 4)]),
        (8, "case_analysis", ["tms"], [tck, _lit("ports", "tms", 4)]),
        (8, "case_analysis", ["tdi"], [tck, _lit("ports", "tdi", 4)]),
    ]


@pytest.mark.parametrize(
    "loop",
    [
        "foreach o [get_ports -quiet a*] {",  # a glob
        "foreach o [get_ports -quiet {a b}] {",  # two names
        "foreach o [get_ports -quiet -filter {direction == in} *] {",
        "foreach {o p} [get_ports -quiet a] {",  # two variables
        "foreach o [get_ports -quiet a] q [get_ports -quiet b] {",
        "foreach o [get_clocks -quiet nosuch] {",  # a clock this file did not create
        "foreach o [all_inputs] {",
    ],
)
def test_other_loops_stay_unread(loop: str) -> None:
    nodes, warnings = _parse(f"{loop}\n  set_false_path -from $o\n}}\n")
    assert nodes == []
    assert warnings == [f"c.sdc: 1 {_SKIPPED} (line 2); they constrain nothing"]


@pytest.mark.parametrize(
    "use",
    [
        # A chunk appended under a condition not known.
        "if {$u} { lappend L [get_ports c] }\nset_false_path -from $L",
        # A list the command does not take as a union.
        "set_clock_groups -asynchronous -group $L -group [get_clocks y]",
        "set_false_path -from [get_ports $L]",
        "set_false_path -from $L -to $L",
        "set_input_delay 2 -clock c $L -max",
    ],
    ids=["unknown-chunk", "group", "nested", "twice", "not-trailing"],
)
def test_a_list_read_otherwise_is_not_guessed(use: str) -> None:
    nodes, warnings = _parse(_list_sdc(["a"], use))
    assert nodes == []
    assert len(warnings) == 1 and _UNEVALUATED in warnings[0]


def test_the_loop_variable_is_not_known_after_the_loop() -> None:
    nodes, warnings = _parse(
        "foreach o [get_ports -quiet a] { set_false_path -from $o }\nset_false_path -to $o\n"
    )
    assert [line for line, _a in nodes] == [1]
    assert warnings == [
        f"c.sdc: 1 {_UNEVALUATED} ({{*}}, [list ...] or an unknown variable; "
        "line 2); they constrain nothing"
    ]
