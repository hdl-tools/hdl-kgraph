"""#309: the flags of a ``get_*`` object query are not object names.

``[get_nets -quiet a_q]`` used to give the patterns ``-quiet`` and ``a_q``:
``-quiet`` was stored on the constraint, warned as a missing net and listed
in ``unmatched_names`` (and named an unnamed clock). Value-less flags that
change nothing the analysis models (``-quiet``, ``-verbose``,
``-hierarchical`` / ``-hier``, ``-nocase``, ``-include_generated_clocks``,
recorded for #311) are now dropped where the query is
parsed, so every consumer sees the same patterns. A flag that changes what
matches in a way not modelled (``-filter``, ``-regexp``,
``-of_objects``...) makes the command not known: it is not
read, and the build warns, as for an argument not evaluated (#270).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.parser.tcl import SdcParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_query_flags"


def _sdc(text: str) -> tuple[dict[str, dict[str, Any]], list[tuple[str, str, str]], list[str]]:
    """The nodes by name, the CONSTRAINS refs ``(role, query, pattern)`` and
    the warnings of one SDC file."""
    ir = SdcParser().parse(Path("c.sdc"), text)
    nodes = {n.name: n.attrs for n in ir.nodes if n.kind is not NodeKind.FILE}
    refs = [
        (str(r.attrs["role"]), str(r.attrs["query"]), r.target_name) for r in ir.unresolved_refs
    ]
    return nodes, refs, ir.warnings


def test_value_less_flags_are_dropped_from_every_object_list() -> None:
    nodes, refs, warnings = _sdc(
        "create_clock -name ca -period 10 [get_ports -quiet clk_a]\n"
        "create_clock -period 7 [get_ports -quiet clk_b]\n"
        "create_generated_clock -name g -source [get_pins -quiet u/c] -divide_by 2 "
        "[get_pins -hier u/q]\n"
        "set_false_path -from [get_clocks -quiet ca] -through [get_nets -quiet a_q] "
        "-to [get_cells -hierarchical -verbose u_x]\n"
        "set_false_path -rise_to [get_pins -nocase -quiet u/d] -fall_to [get_pins u/d]\n"
        "set_case_analysis 0 [get_ports -quiet d]\n"
        "set_multicycle_path 2 -to [get_pins -quiet {u/a u/b}]\n"
        "set_clock_groups -asynchronous -group {[get_clocks -quiet ca] g} "
        "-group [get_clocks -quiet clk_b]\n"
    )
    assert warnings == []
    assert nodes["ca"]["objects"] == ["clk_a"]
    # An unnamed clock takes its first object's name, not "-quiet".
    assert nodes["clk_b"]["objects"] == ["clk_b"]
    assert nodes["g"]["sources"] == ["u/c"]
    assert nodes["g"]["objects"] == ["u/q"]
    by_type = {attrs["set_type"]: attrs for name, attrs in nodes.items() if "@" in name}
    assert len(by_type) == 4
    paths = [attrs for name, attrs in nodes.items() if name.startswith("false_path@")]
    assert paths[0]["from"] == ["ca"]
    assert paths[0]["clock_objects"] == ["ca"]
    assert paths[0]["through"] == ["a_q"]
    assert paths[0]["to"] == ["u_x"]
    # Both edges of the same object (#297), whatever the query's flags.
    assert paths[1]["rise_to"] == paths[1]["fall_to"] == ["u/d"]
    assert by_type["case_analysis"]["to"] == ["d"]
    assert by_type["multicycle_path"]["to"] == ["u/a", "u/b"]
    assert by_type["clock_groups"]["groups"] == [["ca", "g"], ["clk_b"]]
    assert not [ref for ref in refs if ref[2].startswith("-")]


@pytest.mark.parametrize(
    "query",
    [
        "[get_nets -filter {NAME =~ a_q}]",
        "[get_nets -quiet -regexp {a_.*}]",
        "[get_pins -of_objects [get_cells u_x]]",
        "{a_q [get_nets -hier -filter {IS_X} *]}",
    ],
)
def test_a_flag_not_modelled_makes_the_command_not_read(query: str) -> None:
    nodes, refs, warnings = _sdc(f"set_false_path -through {query}\n")
    assert nodes == {}
    assert refs == []
    assert len(warnings) == 1
    assert warnings[0].startswith("c.sdc: 1 SDC command(s) with an object query option ")
    assert warnings[0].endswith("line 1); they constrain nothing")


def test_unknown_flags_are_named_once_per_file() -> None:
    nodes, _refs, warnings = _sdc(
        "create_clock -name ca -period 10 [get_ports -of_objects [get_nets c]]\n"
        "set_clock_groups -asynchronous -group [get_clocks -regexp {c.}] -group cb\n"
        "set_case_analysis 0 [get_pins -filter {REF_PIN_NAME == D} u/*]\n"
        "if {[llength [get_clocks -quiet ca]] > 0} { set_false_path -to [get_ports o] }\n"
    )
    # The clock is not read, so it is not known to exist for the guard
    # either: the `if` stays not evaluated.
    assert nodes == {}
    assert warnings == [
        "c.sdc: 1 SDC constraint command(s) inside Tcl control flow not evaluated "
        "(line 4); they constrain nothing",
        "c.sdc: 3 SDC command(s) with an object query option not modelled "
        "(-filter, -of_objects, -regexp; line 1, 2, 3); "
        "they constrain nothing",
    ]


def test_vivado_generated_clock_groups_read_the_named_clocks() -> None:
    # The usual XDC idiom: the named clocks are the group's objects; the
    # flag is recorded so the analysis adds their generated clocks (#311).
    nodes, refs, warnings = _sdc(
        "create_clock -name clk_a -period 10 [get_ports clk_a]\n"
        "create_clock -name clk_b -period 7 [get_ports clk_b]\n"
        "set_clock_groups -asynchronous "
        "-group [get_clocks -include_generated_clocks clk_a] "
        "-group [get_clocks -include_generated_clocks -quiet clk_b]\n"
    )
    assert warnings == []
    (groups,) = [attrs for name, attrs in nodes.items() if name.startswith("clock_groups@")]
    assert groups["groups"] == [["clk_a"], ["clk_b"]]
    assert groups["include_generated_clocks"] == [["clk_a"], ["clk_b"]]
    assert groups["asynchronous"] is True
    assert [ref for ref in refs if ref[0] == "group"] == [
        ("group", "clocks", "clk_a"),
        ("group", "clocks", "clk_b"),
    ]


def test_a_clock_option_value_is_not_an_object_query() -> None:
    # `-clock` is kept verbatim, never resolved: its flags change nothing.
    nodes, refs, warnings = _sdc(
        "set_input_delay 1 -clock [get_clocks -of_objects [get_pins u/C]] [get_ports -quiet d]\n"
    )
    assert warnings == []
    (attrs,) = nodes.values()
    assert attrs["clock"] == "[get_clocks -of_objects [get_pins u/C]]"
    assert attrs["to"] == ["d"]
    assert refs == [("to", "ports", "d")]


def _payload(root: Path, fixtures_dir: Path, sdc: str) -> tuple[dict[str, Any], Any]:
    root.mkdir()
    (root / "qtop.sv").write_text((fixtures_dir / _DIR / "qtop.sv").read_text())
    (root / "c.sdc").write_text((fixtures_dir / _DIR / sdc).read_text())
    report = run_build(root)
    db = default_db_path(root)
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    g, _f, _m = SqliteStore(db).load()
    assert summary.clock_summary(g) == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, report


def test_quiet_queries_read_as_the_plain_ones(tmp_path: Path, fixtures_dir: Path) -> None:
    plain, plain_report = _payload(tmp_path / "plain", fixtures_dir, "plain.sdc")
    quiet, quiet_report = _payload(tmp_path / "quiet", fixtures_dir, "quiet.sdc")
    assert quiet == plain
    assert "unmatched_names" not in quiet
    assert plain["cdc_suspect_count"] == 0
    assert quiet_report.warnings == plain_report.warnings
    assert not [w for w in quiet_report.warnings if "-quiet" in w or "-nocase" in w]
    assert quiet_report.preproc_warnings == []


def test_a_query_not_modelled_waives_nothing(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, report = _payload(tmp_path / "unknown", fixtures_dir, "unknown.sdc")
    assert payload["cdc_suspect_count"] == 2
    assert "static_nets" not in payload
    assert report.preproc_warnings == [
        "c.sdc: 2 SDC command(s) with an object query option not modelled "
        "(-filter, -of_objects; line 5, 6); they constrain nothing"
    ]
