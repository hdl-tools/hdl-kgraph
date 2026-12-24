"""The spellings of a ``set_case_analysis`` object (#481).

``p1/sel``, ``{p1/sel}``, ``"p1/sel"`` and ``[list p1/sel]`` are one word to Tcl,
but only the first tied the net: the braced name was read as a port, the quoted
one kept its quotes. NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_CLOCKS = """create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
"""


def _payload(root: Path) -> dict[str, Any]:
    db = default_db_path(root)
    payload = summary.clock_summary(SqliteStore(db).load()[0])
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload


def _design(root: Path, fixtures_dir: Path, sdc: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / "sdc_case_spellings" / "top.sv", root / "top.sv")
    (root / "c.sdc").write_text(f"{_CLOCKS}{sdc}\n")


def _build(root: Path, fixtures_dir: Path, sdc: str) -> tuple[dict[str, Any], list[str]]:
    _design(root, fixtures_dir, sdc)
    report = run_build(root)
    return _payload(root), [w for w in report.warnings if "c.sdc" in w]


_P1, _P2, _EN = "ktop.p1.sel", "ktop.p2.sel", "ktop.p1.en"


@pytest.mark.parametrize("value", ["0", "1", "{0}", '"1"'])
@pytest.mark.parametrize(
    ("words", "tied"),
    [
        ("p1/sel", [_P1]),
        ("{p1/sel}", [_P1]),
        ('"p1/sel"', [_P1]),
        ("[list p1/sel]", [_P1]),
        ("{ p1/sel }", [_P1]),
        ("{{p1/sel}}", [_P1]),
        ('{"p1/sel"}', [_P1]),
        ("{p1/sel_reg/Q}", [_P1]),
        ('"p1/sel_reg/Q"', [_P1]),
        ("{p1/se*}", [_P1]),
        ("{p1:sel}", [_P1]),
        ("{p1_sel}", [_P1]),
        ("{p1/sel p2/sel}", [_P1, _P2]),
        ('"p1/sel p2/sel"', [_P1, _P2]),
        ("[list p1/sel p2/sel]", [_P1, _P2]),
        ("{p1/sel} {p2/sel}", [_P1, _P2]),
        ("{[get_pins p1/sel_reg/Q] p2/sel}", [_P1, _P2]),
        ("[list [get_nets p1/sel] p2/sel]", [_P1, _P2]),
        ('"[get_nets p1/sel]"', [_P1]),
        ("{p1/gg.en}", [_EN]),
        ('"p1/gg/en_reg/Q"', [_EN]),
        ("{psel}", ["ktop.psel"]),
        ('"psel"', ["ktop.psel"]),
        ("[get_ports {psel}]", ["ktop.psel"]),
        ("{isel}", ["ktop.isel"]),
        ("{s[0]}", ["ktop.s"]),
        ("s\\[0\\]", ["ktop.s"]),
        ('"s\\[0\\]"', ["ktop.s"]),
        ("[list s\\[0\\]]", ["ktop.s"]),
        ("[list s\\[0\\] p1/sel]", ["ktop.p1.sel", "ktop.s"]),
        ('[list "s\\[0\\]"]', ["ktop.s"]),
        ("{s\\[0\\]}", ["ktop.s"]),
        ("[list {s\\[0\\]} p1/sel]", ["ktop.p1.sel", "ktop.s"]),
    ],
)
def test_each_spelling_ties_the_same_nets(
    tmp_path: Path, fixtures_dir: Path, value: str, words: str, tied: list[str]
) -> None:
    payload, warnings = _build(tmp_path, fixtures_dir, f"set_case_analysis {value} {words}")
    assert not warnings
    assert "unmatched_names" not in payload
    assert payload["static_nets"] == tied


def test_a_tie_ends_the_crossing_of_its_instance(tmp_path: Path, fixtures_dir: Path) -> None:
    def listed(payload: dict[str, Any]) -> dict[str, list[str] | None]:
        return {r["signal_name"]: r.get("instances") for r in payload["cdc_suspects"]}

    payload, _w = _build(tmp_path / "a", fixtures_dir, "set_case_analysis 0 {p1/sel}")
    assert listed(payload)["m"] == ["ktop.p2"]
    assert listed(payload)["n"] == ["ktop.p1", "ktop.p2"]
    payload, _w = _build(tmp_path / "b", fixtures_dir, 'set_case_analysis 0 "p1/gg.en psel"')
    assert listed(payload) == {"m": ["ktop.p1", "ktop.p2"], "n": ["ktop.p2"], "y": []}


@pytest.mark.parametrize(
    "sdc",
    [
        "set sels {p1/sel p2/sel}\nset_case_analysis 0 $sels",
        'foreach p {p1 p2} { set_case_analysis 0 "${p}/sel" }',
        "foreach p {p1 p2} { set_case_analysis 0 [list $p/sel] }",
    ],
)
def test_the_value_of_a_variable(tmp_path: Path, fixtures_dir: Path, sdc: str) -> None:
    payload, warnings = _build(tmp_path, fixtures_dir, sdc)
    assert not warnings
    assert payload["static_nets"] == [_P1, _P2]


@pytest.mark.parametrize("word", ["{}", "{scan_mode}", "{en}", "{p1/en}"], ids=str)
def test_a_name_that_matches_nothing_is_said_without_its_braces(
    tmp_path: Path, fixtures_dir: Path, word: str
) -> None:
    """``scan_mode`` is a port of the sub-module only, ``en`` in a block only: the
    bare name ties neither. An empty list has only its braces to show."""
    payload, (warning,) = _build(tmp_path / "a", fixtures_dir, f"set_case_analysis 0 {word}")
    name = word.strip("{}")
    assert f"SDC set_case_analysis target {name or '{}'!r} (c.sdc:3) matches no net" in warning
    assert "static_nets" not in payload
    if name:
        bare, warnings = _build(tmp_path / "b", fixtures_dir, f"set_case_analysis 0 {name}")
        assert bare == payload
        assert warnings == [warning]


def test_a_transition_in_braces_ties_nothing(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings = _build(tmp_path, fixtures_dir, "set_case_analysis {rise} {p1/sel}")
    assert not warnings
    assert "static_nets" not in payload


@pytest.mark.parametrize("command", ["set_input_delay 1 -clock a", "set_output_delay 1 -clock a"])
def test_other_commands_still_name_ports(tmp_path: Path, fixtures_dir: Path, command: str) -> None:
    _build(tmp_path, fixtures_dir, f"{command} {{psel d}}")
    graph = SqliteStore(default_db_path(tmp_path)).load()[0]
    queries = {
        (d["attrs"]["pattern"], d["attrs"]["query"])
        for u, _v, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CONSTRAINS and "delay" in u
    }
    assert queries == {("psel", "ports"), ("d", "ports")}


def test_the_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    shutil.copytree(fixtures_dir / "sdc_case_spellings", tmp_path / "r")
    run_build(tmp_path / "r")
    payload = _payload(tmp_path / "r")
    assert payload["static_nets"] == [_EN, _P1, _P2, "ktop.psel"]
    assert [row["name"] for row in payload["unmatched_names"]] == ["scan_mode"]


@pytest.mark.parametrize(
    ("old", "new"), [("{p1/sel}", "p1/sel"), ("p1/sel", "{p1/sel}"), ("0 p1/sel", "{0} p2/sel")]
)
def test_update_equals_build(tmp_path: Path, fixtures_dir: Path, old: str, new: str) -> None:
    command = "set_case_analysis 0 "
    first = command + (old if not old.startswith("0") else old[2:])
    for at in ("r", "f"):
        _design(tmp_path / at, fixtures_dir, first)
    run_build(tmp_path / "r")
    for at in ("r", "f"):
        path = tmp_path / at / "c.sdc"
        assert old in path.read_text()
        path.write_text(path.read_text().replace(old, new))
    run_update(tmp_path / "r")
    run_build(tmp_path / "f")
    assert _payload(tmp_path / "r") == _payload(tmp_path / "f")
