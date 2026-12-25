"""A variable of the module that the loops of several processes share (#750).

`integer i;` for the loops of two clocked processes used to read as a crossing in both
directions, although each loop sets it before its process reads it.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.graph.lint import run_checks
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql, reset_summary_sql

_LOOP = "for (i = 0; i < 4; i = i + 1)"
_COPY = f"{_LOOP} o[i] <= d[i];"
_FROM_CA = ("i", "ca", "cb")


def _graph(root: Path) -> Any:
    assert run_build(root).parse_error_count == 0
    return SqliteStore(default_db_path(root)).load()[0]


def _entries(root: Path) -> list[dict[str, Any]]:
    """The crossings of the design in *root*. Both builders agree with the stored
    summary."""
    graph = _graph(root)
    store = SqliteStore(default_db_path(root))
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
        assert reset_summary_sql(conn) == summary.reset_summary(graph)
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    entries: list[dict[str, Any]] = payload["cdc_suspects"]
    return entries


def _rows(root: Path) -> set[tuple[str, str, str]]:
    return {(e["signal_name"], e["driver_domain"], e["reader_domain"]) for e in _entries(root)}


def _top(reader: str, rest: str = "", writer: str = f"{_LOOP} q[i] <= d[i];") -> str:
    """A process on `ca` with a loop over `i`, and *reader* on `cb`."""
    return (
        "module top (input logic ca, cb, input logic [3:0] d, output logic [3:0] o, r,"
        " output integer z);\n"
        "  integer i; logic [3:0] q, s; logic e;\n"
        "  task show(input v); o[i] <= v; endtask\n"
        "  task clear; for (i = 0; i < 4; i = i + 1) o[i] <= 0; endtask\n"
        "  task late; @(posedge e); endtask\n"
        "  function [3:0] turned(input [3:0] v);\n"
        "    for (i = 0; i < 4; i = i + 1) turned[i] = v[3-i];\n"
        "  endfunction\n"
        "  function [3:0] less(input [3:0] v); less = v - 1; endfunction\n"
        f"  always @(posedge ca) begin {writer} end\n"
        f"  always @(posedge cb) begin {reader} end\n"
        f"{rest}\nendmodule\n"
    )


def _design(tmp_path: Path, text: str) -> Path:
    (tmp_path / "top.sv").write_text(text)
    return tmp_path


@pytest.mark.parametrize(
    ("module", "expected"),
    [
        ("two_loops", set()),
        ("synchronizer", {("q", "multi_bit_n_flop")}),
        ("read_elsewhere", {("i", "no_synchronizer")}),
        ("in_subroutines", set()),
    ],
)
def test_the_fixture(
    tmp_path: Path, fixtures_dir: Path, module: str, expected: set[tuple[str, str]]
) -> None:
    shutil.copy(fixtures_dir / "cdc_shared_loop_variable" / "top.sv", tmp_path)
    found = {
        (e["signal_name"], (e["synchronizer"] or {"kind": e["why"]})["kind"])
        for e in _entries(tmp_path)
        if f":{module}." in e["signal_id"]
    }
    assert found == expected


@pytest.mark.parametrize(
    "reader",
    [
        _COPY,
        "for (i = 0; i < 4; i++) o[i] <= d[i];",
        "for (i = 3; i >= 0; i -= 1) o[i] <= d[i];",
        "for (i = 0; i < 4; ) begin o[i] <= d[i]; i = i + 1; end",
        f"{_LOOP} o[i] <= #1 d[i];",
        f"{_LOOP} begin $display(i); o[i] <= d[i]; end",
        f"if (d[0]) {_COPY} else {_LOOP} o[i] <= 0;",
        f"{_COPY} z <= i;",  # what this loop left in it
        f"{_LOOP} begin : b integer j; for (j = 0; j < i; j = j + 1) o[j] <= d[i]; end",
        f"{_LOOP} if (d[i]) begin o[i] <= d[i]; i = 4; end",
        "clear;",
        "o <= turned(d);",
        f"\n`ifdef A\n{_COPY}\nz <= i;\n`endif\n",
    ],
)
def test_no_crossing(tmp_path: Path, reader: str) -> None:
    assert _rows(_design(tmp_path, _top(reader))) == set()


@pytest.mark.parametrize(
    "reader",
    [
        "z <= i;",
        f"z <= i; {_COPY}",
        "for (; i < 4; i = i + 1) o[i] <= d[i];",
        "for (i = i; i < 4; i = i + 1) o[i] <= d[i];",
        f"if (d[0]) {_COPY} z <= i;",
        f"if (d[0]) {_COPY} else z <= i;",
        f"{_COPY} i <= 0;",
        f"{_COPY} force i = 0;",
        f"{_LOOP} show(d[i]);",
        f"show(d[0]); {_COPY}",
        f"{_LOOP} begin #1 o[i] <= d[i]; end",
        f"{_LOOP} begin @(negedge cb); o[i] <= d[i]; end",
        f"{_LOOP} begin wait (e); o[i] <= d[i]; end",
        f"fork {_COPY} join",
        f"{_LOOP} begin late; o[i] <= d[i]; end",
        f"{_LOOP} begin other.run(); o[i] <= d[i]; end",
        f"\n`ifdef A\n{_COPY}\n`endif\nz <= i;",
    ],
)
def test_a_value_of_the_other_process_may_be_read(tmp_path: Path, reader: str) -> None:
    assert _FROM_CA in _rows(_design(tmp_path, _top(reader)))


@pytest.mark.parametrize("step", ["i = i + 1", "i++", "i += 1", "++i"])
def test_a_reader_without_a_loop(tmp_path: Path, step: str) -> None:
    """Also with `i++`, which used to be no write."""
    writer = f"for (i = 0; i < 4; {step}) q[i] <= d[i];"
    root = _design(tmp_path, _top("z <= i;", writer=writer))
    assert _rows(root) == {_FROM_CA}
    names = {f.name for f in run_checks(_graph(root)) if f.check == "undriven-signal"}
    assert not any(name.endswith(".i") for name in names)


@pytest.mark.parametrize(
    "loop",
    [
        "for (i = q; i < 4; i = i + 1) o[i] <= d[i];",
        "for (i = 0; i < q; i = i + 1) o[i] <= d[i];",
        "for (i = 0; i < 4; i = i + q) o[i] <= d[i];",
        f"{_LOOP} begin if (d[0]) i = q; o[i] <= d[i]; end",
        f"{_LOOP} i = q; z <= i;",
        f"{_LOOP} i = less(q); z <= i;",
        f"{_LOOP} begin s[i] <= q[i]; o[i] <= s[i]; if (q[3]) i = 3; end",
    ],
)
def test_what_the_loop_variable_depends_on_is_a_condition(tmp_path: Path, loop: str) -> None:
    """A register of the other clock that the variable takes its value from still
    crosses, with logic behind it."""
    entries = _entries(_design(tmp_path, _top(loop)))
    assert {(e["signal_name"], e["why"]) for e in entries} == {("q", "logic_in_chain")}


@pytest.mark.parametrize("step", ["i = i + 1", "i++"])
def test_verdicts_are_those_of_a_variable_of_the_loop(tmp_path: Path, step: str) -> None:
    """Two flops per bit in the loop; logic in front of them stays logic."""
    found = []
    for at, (declared, value) in enumerate(
        [("", "q[i]"), ("int ", "q[i]"), ("", "q[i] & q[3-i]"), ("int ", "q[i] & q[3-i]")]
    ):
        root = tmp_path / str(at)
        root.mkdir()
        head = f"for ({declared}i = 0; i < 4; {step})"
        body = f"{head} begin s[i] <= {value}; o[i] <= s[i]; end"
        entries = _entries(_design(root, _top(body, writer=f"{head} q[i] <= d[i];")))
        assert [e["signal_name"] for e in entries] == ["q"]
        found.append((entries[0]["synchronizer"] or {"kind": entries[0]["why"]})["kind"])
    assert found[0] == found[1] == "multi_bit_n_flop"
    assert found[2] == found[3] != "multi_bit_n_flop"


def test_a_combinational_loop_takes_no_value_of_the_clocked_one(tmp_path: Path) -> None:
    rest = "  always @* begin for (i = 0; i < 4; i = i + 1) r[i] = d[i]; end\n"
    assert _rows(_design(tmp_path, _top("o <= r;", rest))) == set()
    rest = "  always @* begin for (; i < 4; i = i + 1) r[i] = d[i]; end\n"
    assert ("r", "ca", "cb") in _rows(_design(tmp_path, _top("o <= r;", rest)))


def test_the_reads_stay_in_the_graph(tmp_path: Path, fixtures_dir: Path) -> None:
    """With a role of their own, so `i` is no signal that nothing reads."""
    shutil.copy(fixtures_dir / "cdc_shared_loop_variable" / "top.sv", tmp_path)
    graph = _graph(tmp_path)
    roles: dict[str, set[str]] = {}
    for src, dst, data in graph.edges(data=True):
        if data["kind"] is EdgeKind.READS and graph.nodes[dst]["name"] == "i":
            assert graph.nodes[src]["kind"] is NodeKind.PROCESS
            module = dst.split(":")[-1].split(".")[0]
            roles.setdefault(module, set()).add(data["attrs"]["role"])
    assert roles == {
        "two_loops": {"loop"},
        "synchronizer": {"loop"},
        "read_elsewhere": {"loop", "rhs"},
        "in_subroutines": {"loop"},
    }
    assert not [f for f in run_checks(graph) if f.name.endswith(".i")]
