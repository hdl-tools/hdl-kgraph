"""A header that an `` `ifdef `` branch includes which a compile without defines skips, and
the code that it reads, too (#537)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import BuildOptions, default_db_path, run_build, run_update
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_BODY = """module x(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
"""
_GUARD = "`ifndef X_SVH\n`define X_SVH\n{body}`endif\n"
_INCLUDE = '`include "x.svh"\n'
_USE = "module b(input logic ca, cb, d, output logic q);\n  x u (.*);\nendmodule\n"
_OTHER = "module a; endmodule\n"
_SIM = f"`ifdef SIM\n{_INCLUDE}`endif\n"
_FPGA = f"`ifdef FPGA\n{_INCLUDE}`endif\n"

_guard = pytest.mark.parametrize("guard", [True, False], ids=["guard", "no guard"])


def _write(root: Path, files: dict[str, str], guard: bool = True) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "x.svh").write_text(_GUARD.format(body=_BODY) if guard else _BODY)
    for name, text in files.items():
        (root / name).write_text(text)


def _load(root: Path) -> tuple[Any, dict[str, Any]]:
    """The graph and the clock summary; both builders agree on it."""
    store = SqliteStore(default_db_path(root))
    graph = store.load()[0]
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return graph, json.loads(json.dumps(payload))


def _rows(root: Path, *defines: str) -> tuple[list[float], list[bool]]:
    """The confidence of each crossing, and for each module ``x`` whether it is of a
    skipped branch only."""
    run_build(root, options=BuildOptions(defines=dict.fromkeys(defines)))
    graph, payload = _load(root)
    modules = [
        bool(data["attrs"].get("conditional"))
        for _, data in graph.nodes(data=True)
        if data["kind"] is NodeKind.MODULE and data["name"] == "x"
    ]
    return [row["confidence"] for row in payload["cdc_suspects"]], modules


@_guard
@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({"a.sv": _SIM + _OTHER, "b.sv": _INCLUDE + _USE}, ([1.0], [False])),
        ({"b.sv": _INCLUDE + _USE, "z.sv": _SIM + _OTHER}, ([1.0], [False])),
        ({"a.sv": _SIM + _OTHER, "b.sv": _FPGA + _USE}, ([0.6], [True])),
        ({"t.sv": _SIM + _FPGA + _USE}, ([0.6], [True])),
        ({"t.sv": _SIM + _INCLUDE + _USE}, ([1.0], [False])),
        ({"t.sv": _INCLUDE + _SIM + _USE}, ([1.0], [False])),
        ({"t.sv": f"`ifdef SIM\n{_INCLUDE}`else\n{_INCLUDE}`endif\n{_USE}"}, ([1.0], [False])),
        ({"t.sv": _SIM + _USE}, ([0.6], [True])),
    ],
    ids=[
        "skipped file first",
        "selected file first",
        "skipped in both files",
        "two branches",
        "skipped, then selected",
        "selected, then skipped",
        "both ways",
        "skipped only",
    ],
)
def test_the_module_is_there_once(
    tmp_path: Path, files: dict[str, str], expected: Any, guard: bool
) -> None:
    _write(tmp_path, files, guard)
    assert _rows(tmp_path) == expected
    assert _rows(tmp_path, "OTHER") == ([1.0], [False])


def test_the_edges_are_those_of_the_selected_copy(tmp_path: Path) -> None:
    """Without the file whose branch is skipped, nothing about ``x`` is different."""
    found = []
    for name, files in {"with": {"a.sv": _SIM + _OTHER}, "without": {}}.items():
        root = tmp_path / name
        _write(root, {**files, "b.sv": _INCLUDE + _USE})
        run_build(root)
        graph, _payload = _load(root)
        found.append(
            sorted(
                (src, dst, data["kind"].value, data["confidence"], str(data["attrs"]))
                for src, dst, data in graph.edges(data=True)
                if src.startswith("x.svh::")
            )
        )
        assert graph.nodes["x.svh::module:x"]["unit"] == "b.sv"
    assert found[0] == found[1]


def test_what_the_two_copies_say_differently_stays(tmp_path: Path) -> None:
    """The branch sets another clock for the same text: both are listed, at 0.6 the one
    that a compile without defines does not have."""
    header = _BODY.replace("posedge ca", "posedge `CK")
    _write(
        tmp_path, {"a.sv": f"`define CK cb\n{_SIM}{_OTHER}", "b.sv": f"`define CK ca\n{_INCLUDE}"}
    )
    (tmp_path / "x.svh").write_text(header)
    run_build(tmp_path)
    graph, _payload = _load(tmp_path)
    clocks = {
        (dst.rsplit(".", 1)[-1], data["confidence"])
        for _src, dst, data in graph.out_edges("x.svh::process:x.always@3", data=True)
        if data["kind"] is EdgeKind.CLOCKED_BY
    }
    assert clocks == {("ca", 1.0), ("cb", 0.6)}


def test_a_header_of_other_text_is_another_module(tmp_path: Path) -> None:
    """Two branches that set another macro before they include the header: both stay."""
    text = _BODY.replace("posedge ca", "posedge `CK")
    body = "".join(
        f"`ifdef {macro}\n`undef CK\n`define CK {clock}\n{_INCLUDE}`endif\n"
        for macro, clock in (("SIM", "ca"), ("FPGA", "cb"))
    )
    _write(tmp_path, {"t.sv": body + _USE})
    (tmp_path / "x.svh").write_text(text)
    assert _rows(tmp_path)[1] == [True, True]


def test_a_header_in_two_modules_is_in_each(tmp_path: Path) -> None:
    (tmp_path / "body.svh").write_text(
        "logic a_q;\nalways_ff @(posedge ca) a_q <= d;\nalways_ff @(posedge cb) q <= a_q;\n"
    )
    ports = "(input logic ca, cb, d, output logic q);"
    (tmp_path / "t.sv").write_text(
        f'`ifdef SIM\nmodule m{ports}\n`include "body.svh"\nendmodule\n`endif\n'
        f'module n{ports}\n`include "body.svh"\nendmodule\n'
    )
    run_build(tmp_path)
    rows = _load(tmp_path)[1]["cdc_suspects"]
    assert sorted((r["driver_id"].split(":")[-1][0], r["confidence"]) for r in rows) == [
        ("m", 0.6),
        ("n", 1.0),
    ]


def test_a_package_and_a_class_in_two_branches(tmp_path: Path) -> None:
    (tmp_path / "p.svh").write_text(
        "package pk;\n  parameter W = 4;\nendpackage\nclass c;\n  int n;\nendclass\n"
    )
    include = '`include "p.svh"\n'
    (tmp_path / "t.sv").write_text(f"`ifdef SIM\n{include}`endif\n{include}module t; endmodule\n")
    run_build(tmp_path)
    graph, _payload = _load(tmp_path)
    kinds = (NodeKind.PACKAGE, NodeKind.CLASS, NodeKind.PARAMETER)
    nodes = [d for _, d in graph.nodes(data=True) if d["kind"] in kinds]
    assert sorted((d["name"], d["attrs"].get("conditional")) for d in nodes) == [
        ("W", None),
        ("c", None),
        ("pk", None),
    ]


@pytest.mark.parametrize("bounded", [False, True], ids=["inmem", "bounded"])
def test_update_follows_the_copy_that_wins(tmp_path: Path, bounded: bool) -> None:
    """The `` `include `` of a.sv moves out of the branch and back, then that of b.sv into
    one: the owner and the confidence are those of a build each time."""
    _write(tmp_path, {"a.sv": _SIM + _OTHER, "b.sv": _INCLUDE + _USE})
    run_build(tmp_path)
    edits = [
        ("b.sv", _FPGA + _USE, "a.sv", 0.6),
        ("b.sv", _INCLUDE + _USE, "b.sv", 1.0),
        ("a.sv", _INCLUDE + _OTHER, "a.sv", 1.0),
        ("a.sv", _SIM + _OTHER, "b.sv", 1.0),
        ("b.sv", _USE, "a.sv", 0.6),
        ("b.sv", _INCLUDE + _USE, "b.sv", 1.0),
        ("a.sv", _OTHER, "b.sv", 1.0),
    ]
    for name, text, unit, confidence in edits:
        (tmp_path / name).write_text(text)
        run_update(tmp_path, options=BuildOptions(bounded_link=bounded))
        graph, payload = _load(tmp_path)
        assert graph.nodes["x.svh::module:x"]["unit"] == unit
        assert [row["confidence"] for row in payload["cdc_suspects"]] == [confidence]
