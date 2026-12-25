"""Type parameters, and parameters without the keyword, have a position (#586).

`el #(logic, 3)` for `#(parameter type T = logic, parameter int K = 0)` used to set `K` to
`logic`, and `3` to nothing.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.graph.lint import CHECKS
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql, reset_summary_sql

_ONE, _MANY = "n_flop", "multi_bit_n_flop"


def _built(root: Path) -> tuple[Any, list[str]]:
    """The graph of the design in *root* and its crossings. Both builders agree with
    the stored summary."""
    assert run_build(root).parse_error_count == 0
    store = SqliteStore(default_db_path(root))
    graph = store.load()[0]
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
        assert reset_summary_sql(conn) == summary.reset_summary(graph)
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return graph, [
        (e["synchronizer"] or {"kind": e["why"]})["kind"] for e in payload["cdc_suspects"]
    ]


def _bound(graph: Any) -> list[tuple[str, str]]:
    """``(parameter, value)`` of each override, in the order of the list."""
    rows = [
        (d["attrs"].get("position"), graph.nodes[v]["name"], d["attrs"]["value_text"])
        for _u, v, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.PARAMETERIZES
    ]
    return [(name, value) for _at, name, value in sorted(rows, key=lambda r: r[0] or 0)]


def _design(params: str, overrides: str, body: str = "", rest: str = "") -> str:
    return (
        f"typedef logic byte_t;\nmodule el {params} (input logic c, input logic [7:0] d,"
        f" output logic q); {body} T s;"
        " always_ff @(posedge c) begin s <= d[K]; q <= s; end endmodule\n"
        "module top (input logic ca, cb, input logic [7:0] d, output logic q, r);"
        " logic [7:0] a_q; always_ff @(posedge ca) a_q <= d;"
        f" el {overrides} u (.c(cb), .d(a_q), .q(q)); {rest} endmodule\n"
    )


_T_K = "#(parameter type T = logic, parameter int K = 0)"


@pytest.mark.parametrize(
    ("params", "overrides", "bound"),
    [
        (_T_K, "#(logic, 3)", ["T=logic", "K=3"]),
        (
            "#(parameter type T = logic, parameter int A = 0, parameter int K = 0)",
            "#(logic, 1, 3)",
            ["T=logic", "A=1", "K=3"],
        ),
        (_T_K, "#(byte_t, 3)", ["T=byte_t", "K=3"]),
        ("#(parameter int K = 0, parameter type T = logic)", "#(3, logic)", ["K=3", "T=logic"]),
        (
            "#(parameter type T = logic, U = bit, parameter int K = 0)",
            "#(logic, logic [3:0], 3)",
            ["T=logic", "U=logic [3:0]", "K=3"],
        ),
        ("#(type T = logic, int K = 0)", "#(logic, 3)", ["T=logic", "K=3"]),
        ("#(parameter int A = 0, type T = logic, int K = 0)", "#(1, logic, 3)",
         ["A=1", "T=logic", "K=3"]),
        ("#(localparam type U = bit, parameter type T = logic, int K = 0)", "#(logic, 3)",
         ["T=logic", "K=3"]),
    ],
    ids=["first", "three", "named_type", "last", "two_names", "bare", "between", "localparam"],
)  # fmt: skip
def test_overrides_by_position(
    tmp_path: Path, params: str, overrides: str, bound: list[str]
) -> None:
    (tmp_path / "t.sv").write_text(_design(params, overrides))
    graph, kinds = _built(tmp_path)
    assert [f"{name}={value}" for name, value in _bound(graph)] == bound
    assert kinds == [_ONE]
    # A type is no net.
    assert not [n for n, d in graph.nodes(data=True) if d["attrs"].get("unresolved")]


def test_a_list_in_the_body(tmp_path: Path) -> None:
    body = "parameter type T = logic; parameter int K = 0;"
    (tmp_path / "t.sv").write_text(_design("", "#(logic, 3)", body))
    graph, kinds = _built(tmp_path)
    assert (_bound(graph), kinds) == ([("T", "logic"), ("K", "3")], [_ONE])


def test_overrides_by_name(tmp_path: Path) -> None:
    (tmp_path / "t.sv").write_text(_design(_T_K, "#(.T(logic), .K(3))"))
    graph, kinds = _built(tmp_path)
    assert sorted(_bound(graph)) == [("K", "3"), ("T", "logic")]
    assert kinds == [_ONE]


@pytest.mark.parametrize(("other", "kind"), [("(bit, 3)", _ONE), ("(logic, 2)", _MANY)])
def test_two_instances(tmp_path: Path, other: str, kind: str) -> None:
    """One bit crosses if `K` is the same in both."""
    rest = f"el #{other} v (.c(cb), .d(a_q), .q(r));"
    (tmp_path / "t.sv").write_text(_design(_T_K, "#(logic, 3)", rest=rest))
    assert set(_built(tmp_path)[1]) == {kind}


@pytest.mark.parametrize("branch", ["type T = bit,", "int A = 1, parameter type T = bit,"])
def test_a_type_in_a_branch(tmp_path: Path, branch: str) -> None:
    """A compile without defines counts for the graph; the crossing stays wide."""
    params = (
        f"#(\n`ifdef X\n parameter {branch}\n`else\n parameter type T = logic,\n`endif\n"
        " parameter int K = 0)"
    )
    (tmp_path / "t.sv").write_text(_design(params, "#(logic, 3)"))
    graph, kinds = _built(tmp_path)
    assert (_bound(graph), kinds) == ([("T", "logic"), ("K", "3")], [_MANY])


def _branch(there: str, otherwise: str = "") -> str:
    return f"\n`ifdef X\n{there}\n`else\n{otherwise}\n`endif\n"


@pytest.mark.parametrize(
    ("params", "overrides", "bound", "kind"),
    [
        (_T_K, f"#({_branch('.T(bit),')} .K(3))", ["K=3", "T=bit"], _ONE),
        (_T_K, f"#(.T(logic), {_branch('.K(2)', '.K(3)')})", ["K=2", "K=3", "T=logic"], _ONE),
        (_T_K, f"#(logic {_branch(', 2', ', 3')})", ["K=2", "K=3", "T=logic"], _MANY),
        (_T_K, f"#({_branch('bit,', 'logic,')} 3)", ["K=3", "T=bit", "T=logic"], _MANY),
        (f"#(type T = logic {_branch(', int A = 1')}, int K = 0)", "#(logic, 3)",
         ["K=3", "T=logic"], _MANY),
    ],
    ids=["type", "value", "comma", "position", "declared"],
)  # fmt: skip
def test_overrides_in_branches(
    tmp_path: Path, params: str, overrides: str, bound: list[str], kind: str
) -> None:
    """A type binds as a number at its place does (#539, #735). By position beside a
    branch the crossing stays wide."""
    (tmp_path / "t.sv").write_text(_design(params, overrides))
    graph, kinds = _built(tmp_path)
    assert sorted(f"{name}={value}" for name, value in _bound(graph)) == bound
    assert kinds == [kind]


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ("#(int A = 0, B = 1)", [("A", 0), ("B", 1)]),
        ("#(A = 0)", [("A", 0)]),
        ("#(parameter int A = 0, int B = 1)", [("A", 0), ("B", 1)]),
        ("#(localparam int A = 0, int B = 1, parameter int C = 2)",
         [("A", None), ("B", None), ("C", 0)]),
        ("#(localparam int A = 0, type B = bit, parameter C = 2)",
         [("A", None), ("B", None), ("C", 0)]),
    ],
)  # fmt: skip
def test_the_keyword_may_be_left_out(
    tmp_path: Path, params: str, expected: list[tuple[str, int | None]]
) -> None:
    """The kind is that of the declaration before it (IEEE 1800 §6.20.1)."""
    (tmp_path / "t.sv").write_text(f"module m {params} (); endmodule\n")
    graph = _built(tmp_path)[0]
    found = {
        d["name"]: (d["attrs"].get("index"), d["attrs"]["is_localparam"])
        for _n, d in graph.nodes(data=True)
        if d["kind"] is NodeKind.PARAMETER
    }
    assert found == {name: (index, index is None) for name, index in expected}


def test_a_type_of_the_same_name_elsewhere(tmp_path: Path) -> None:
    """A typedef keeps its meaning where no type parameter has the name."""
    (tmp_path / "t.sv").write_text(
        "module el #(parameter type v_t = logic) (input v_t a, output v_t b);"
        " assign b = a; endmodule\n"
        "module top (input logic ca, cb, input logic [3:0] d, output logic r);\n"
        " typedef logic [3:0] v_t; v_t q; logic s; always_ff @(posedge ca) q <= d;\n"
        " always_ff @(posedge cb) begin s <= q[1]; r <= s; end endmodule\n"
    )
    assert _built(tmp_path)[1] == [_ONE]


def test_lint_has_no_finding_for_a_type(tmp_path: Path, fixtures_dir: Path) -> None:
    for name in ("el.sv", "top.sv"):
        shutil.copy(fixtures_dir / "type_parameter" / name, tmp_path)
    graph, kinds = _built(tmp_path)
    assert kinds == [_ONE] * len(kinds)
    assert len(kinds) == 2
    assert not CHECKS["redundant-override"](graph)
