"""An SDC object query that is not read takes its command with it (#609).

``set_false_path -from [all_inputs] -to [get_clocks B]`` lost its ``-from`` and
covered every crossing into ``B``; ``-from [get_registers a_q]`` alone did nothing,
without a word. Such a command is not read now, and the build says so. What reads
right without the query stays: the other groups of a ``set_clock_groups``, a
generated clock without its ``-source``, ``-from [all_clocks]`` beside a ``-to``.
NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.parser.tcl import SdcParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_unread_queries"
_ALL = ["a_q", "b_q", "c_q"]
_TO_B = "-to [get_clocks B]"


def _summary(root: Path, fixtures: Path, lines: str, mode: str = "synchronized") -> dict[str, Any]:
    (root / "top.sv").write_text((fixtures / _DIR / "top.sv").read_text())
    (root / "c.sdc").write_text((fixtures / _DIR / "clocks.sdc").read_text() + lines + "\n")
    run_build(root, options=BuildOptions(async_groups=mode))
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:  # closes it
        assert clock_summary_sql(conn) == payload
    return payload


def _listed(payload: dict[str, Any]) -> list[str]:
    """The crossings listed, ``*`` for one that is declared asynchronous."""
    return sorted(
        e["signal_name"] + "*" * bool(e.get("declared_async")) for e in payload["cdc_suspects"]
    )


def _warnings(lines: str) -> list[str]:
    return SdcParser().parse(Path("c.sdc"), lines + "\n").warnings


def _not_read(queries: str, line: str = "1", count: int = 1) -> str:
    return (
        f"c.sdc: {count} SDC command(s) with an object query that is not read or names "
        f"nothing ({queries}; line {line}); they constrain nothing"
    )


@pytest.mark.parametrize("mode", ["synchronized", "all"])
@pytest.mark.parametrize(
    ("line", "query"),
    [
        (f"set_false_path -from [all_inputs] {_TO_B}", "all_inputs"),
        (f"set_false_path -from [get_registers a_q] {_TO_B}", "get_registers"),
        (f"set_false_path -from [get_cell a_q_reg] {_TO_B}", "get_cell"),
        (f"set_false_path -from [my_proc a_q] {_TO_B}", "my_proc"),
        ("set_false_path -from [get_clocks A] -to [all_outputs]", "all_outputs"),
        ("set_false_path -from [get_clocks A] -to [all_registers -clock B]", "all_registers"),
        (f"set_false_path -through [get_registers x] {_TO_B}", "get_registers"),
        (f"set_false_path -through [all_clocks] {_TO_B}", "all_clocks"),
        ("set_false_path -from [get_registers c_q] -to [get_cells q_reg]", "get_registers"),
        (f"set_false_path -rise_from [all_inputs] -fall_from [all_inputs] {_TO_B}", "all_inputs"),
        # A query that names nothing, and an empty list.
        (f"set_false_path -from [get_ports] {_TO_B}", "get_ports"),
        (f"set_false_path -from [get_ports {{}}] {_TO_B}", "get_ports"),
        (f"set_false_path -from {{}} {_TO_B}", "{}"),
        (f"set_false_path -from [] {_TO_B}", "[]"),
        # Alone, these did nothing and said nothing.
        ("set_false_path -from [get_registers a_q]", "get_registers"),
        ("set_false_path [get_registers a_q]", "get_registers"),
        ("set_false_path -from [all_clocks]", "all_clocks"),
        ("set_case_analysis 0 [get_registers a_q]", "get_registers"),
        ("set_clock_groups -asynchronous -group [get_clocks A] -group [all_clocks]", "all_clocks"),
        ("set_clock_groups -asynchronous -group [get_registers a_q]", "get_registers"),
    ],
)
def test_a_command_with_an_unread_query_constrains_nothing(
    tmp_path: Path, fixtures_dir: Path, line: str, query: str, mode: str
) -> None:
    assert _listed(_summary(tmp_path, fixtures_dir, line, mode)) == _ALL
    assert _warnings(line) == [_not_read(query)]


def test_the_query_may_come_from_a_variable_or_a_loop(tmp_path: Path, fixtures_dir: Path) -> None:
    lines = (
        f"set regs [get_registers a_q]\nset_false_path -from $regs {_TO_B}\n"
        f"foreach r {{a_q c_q}} {{\n  set_false_path -from [get_registers $r] {_TO_B}\n}}"
    )
    assert _listed(_summary(tmp_path, fixtures_dir, lines)) == _ALL
    assert _warnings(lines) == [_not_read("get_registers", "2, 4", 2)]


@pytest.mark.parametrize(
    ("line", "listed"),
    [
        # Every clock is what a false path without the option covers.
        (f"set_false_path -from [all_clocks] {_TO_B}", ["a_q*", "c_q*"]),
        (f"set_false_path -from [get_clocks] {_TO_B}", ["a_q*", "c_q*"]),
        ("set_false_path -from [all_clocks] -through [get_nets a_q]", ["b_q", "c_q"]),
        # Neither a comment nor a value is an object.
        (f"set_false_path -comment [clock format 0] {_TO_B}", ["a_q*", "c_q*"]),
        ("set_case_analysis [expr 0] [get_ports s]", _ALL),
        ("create_clock -period [expr 3] -name C [get_nets c_q]", _ALL),
        # An empty list where a clock has no object, or a delay is set.
        ("create_clock -period 3 -name V {}", _ALL),
        ("set_input_delay 1 -clock A [all_inputs]", _ALL),
        ("set_max_delay 3 -from [all_inputs] -to [all_registers]", _ALL),
    ],
)
def test_what_reads_right_without_the_query_is_unchanged(
    tmp_path: Path, fixtures_dir: Path, line: str, listed: list[str]
) -> None:
    assert _listed(_summary(tmp_path, fixtures_dir, line)) == listed
    assert _warnings(line) == []


def test_clock_groups_keep_the_other_groups(tmp_path: Path, fixtures_dir: Path) -> None:
    line = "set_clock_groups -asynchronous -group A -group B -group [get_registers a_q]"
    assert _listed(_summary(tmp_path, fixtures_dir, line)) == ["a_q*", "c_q*"]
    assert _warnings(line) == [
        "c.sdc:1: set_clock_groups is read without a group (get_registers is not read or names "
        "nothing); its clocks are not declared"
    ]


@pytest.mark.parametrize(
    ("options", "query"),
    [
        ("-source [get_attribute [get_clocks A] sources]", "get_attribute"),
        ("-source [get_ports ca] -master_clock [get_master]", "get_master"),
    ],
)
def test_a_generated_clock_stays_without_its_source(options: str, query: str) -> None:
    line = f"create_generated_clock -name G {options} -divide_by 1 [get_nets a_q]"
    ir = SdcParser().parse(Path("c.sdc"), line + "\n")
    (clock,) = [n for n in ir.nodes if n.kind is NodeKind.CLOCK]
    assert clock.name == "G"
    assert clock.attrs["objects"] == ["a_q"]
    assert not clock.attrs.get("sources")
    assert "master_clock" not in clock.attrs
    assert ir.warnings == [
        f"c.sdc:1: create_generated_clock is read without the source of the clock ({query} is "
        "not read or names nothing); its master is not known"
    ]


def test_a_clock_on_an_unread_query_is_not_created() -> None:
    line = "create_clock -name C -period 5 [get_registers a_q]"
    ir = SdcParser().parse(Path("c.sdc"), line + "\n")
    assert [n for n in ir.nodes if n.kind is NodeKind.CLOCK] == []
    assert ir.warnings == [_not_read("get_registers")]
