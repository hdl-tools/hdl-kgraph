"""#579: positional connections of `` `ifdef `` branches that replace each other.

In both-branches mode the connection of a skipped branch had no port of its own
when a connection of the selected one stood in its place, so its crossing was not
listed. It now binds to the port it has in the compile that reads its branch, at 0.6.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.parser.positional import Copy, bind_positional
from hdl_kgraph.parser.preprocessor import BranchTest
from hdl_kgraph.parser.sv_normalize import BRANCH_COMMA, separate_branches
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_CAP = "module cap (input logic c, d, output logic q);"
_HEAD = "  always_ff @(posedge cb) b_q <= e;\n"


def _build(
    root: Path, fixtures_dir: Path, *defines: str, body: str = "", cap: str = _CAP, name: str = ""
) -> Any:
    """The graph of the fixture, with the instance *body* and the header *cap*. No
    parse error, no fallback, and the summary builders agree."""
    text = (fixtures_dir / "positional_branches" / (name or "top.sv")).read_text()
    if body:
        text = text[: text.index(_HEAD) + len(_HEAD)] + body + "\nendmodule\n"
    assert text.count(_CAP) == 1
    (root / "top.sv").write_text(text.replace(_CAP, cap))
    report = run_build(root, options=BuildOptions(defines=dict.fromkeys(defines)))
    assert (report.parse_error_count, report.preproc_warnings) == (0, [])
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    with store._connect() as conn:
        assert clock_summary_sql(conn) == summary.clock_summary(graph)
    return graph


def _crossings(graph: Any) -> list[tuple[str, str]]:
    suspects = summary.clock_summary(graph)["cdc_suspects"]
    return [(s["signal_name"], s["driver_domain"]) for s in suspects]


def _bound(graph: Any, kind: EdgeKind = EdgeKind.CONNECTS) -> list[tuple[str, str, float]]:
    text = "expr_text" if kind is EdgeKind.CONNECTS else "value_text"
    return [
        (d["attrs"][text], port, d["confidence"])
        for _at, port, d in sorted(
            (
                (d["attrs"]["position"], graph.nodes[v]["name"], d)
                for _u, v, d in graph.edges(data=True)
                if d["kind"] is kind and d["attrs"].get("position") is not None
            ),
            key=lambda row: row[0],
        )
    ]


@pytest.mark.parametrize("name", ["top.sv", "commas.sv"])
def test_the_crossing_of_the_skipped_branch_is_listed(
    tmp_path: Path, fixtures_dir: Path, name: str
) -> None:
    graph = _build(tmp_path, fixtures_dir, name=name)
    assert ("d", "ca") in _crossings(graph)
    assert _bound(graph)[-4:] == [
        ("cb", "c", 1.0),
        ("a_q", "d", 0.6),
        ("b_q", "d", 1.0),
        ("q", "q", 1.0),
    ]
    edges = [d["attrs"] for *_e, d in graph.edges(data=True) if d["kind"] is EdgeKind.CONNECTS]
    assert not [a for a in edges if {"branches", "compile"} & a.keys()]


def test_parameter_overrides_that_share_the_comma(tmp_path: Path, fixtures_dir: Path) -> None:
    graph = _build(tmp_path, fixtures_dir, name="commas.sv")
    assert _bound(graph, EdgeKind.PARAMETERIZES) == [
        ("16", "W", 0.6),
        ("8", "W", 1.0),
        ("4", "D", 1.0),
    ]


@pytest.mark.parametrize(
    "body",
    [
        "cap u (cb,\n`ifndef X\n b_q\n`else\n a_q\n`endif\n , q);",
        "cap u (cb, `ifdef X a_q `else b_q `endif , q);",
        "cap u (cb,\n`ifdef X\n a_q // c\n`else\n b_q\n`endif\n );",
        "cap u (cb\n`ifdef X\n , a_q\n`else\n , b_q\n`endif\n , q);",
        "cap u (\n`ifdef X\n cb, a_q\n`else\n cb, b_q\n`endif\n , q);",
        "cap u (cb,\n`ifdef Y\n 1'b0,\n`elsif X\n a_q,\n`else\n b_q,\n`endif\n q);",
        "cap u (cb,\n`ifdef Y\n 1'b0\n`elsif X\n a_q\n`else\n b_q\n`endif\n , q);",
        # In the place of a blank, and of one with an attribute (#577).
        "cap u (cb,\n`ifdef X\n a_q\n`endif\n , q);",
        "cap u (cb,\n`ifdef X\n a_q\n`else\n (* k *)\n`endif\n , q);",
        "cap u (cb,\n`ifdef X\n (* k *) a_q\n`else\n (* k *) b_q\n`endif\n , q);",
        "cap #() u [1:0] (cb,\n`ifdef X\n a_q\n`else\n b_q\n`endif\n , q);",
        "cap w (cb, 1'b0, ), u (cb,\n`ifdef X\n a_q\n`else\n b_q\n`endif\n , q);",
        "if (1) begin : g\n cap u (cb,\n`ifdef X\n a_q\n`else\n b_q\n`endif\n , q);\n end",
        "if (1) cap u (cb,\n`ifdef X\n a_q\n`else\n b_q\n`endif\n , q);",
        # The whole instance is in a skipped branch as well.
        "`ifdef Z\n cap u (cb,\n`ifdef X\n b_q,\n`else\n a_q,\n`endif\n q);\n`endif",
        "`ifdef Z\n cap u (cb,\n`ifdef X\n a_q,\n`else\n b_q,\n`endif\n q);\n`endif",
        # By name.
        "cap u (.c(cb),\n`ifdef X\n .d(a_q),\n`else\n .d(b_q),\n`endif\n .q(q));",
        "cap u (.c(cb),\n`ifdef X\n .d(a_q)\n`else\n .d(b_q)\n`endif\n , .q(q));",
        # The crossing of the selected branch.
        "cap u (cb,\n`ifdef X\n b_q\n`else\n a_q\n`endif\n , q);",
    ],
)
def test_forms_of_the_list(tmp_path: Path, fixtures_dir: Path, body: str) -> None:
    assert _crossings(_build(tmp_path, fixtures_dir, body=body)) == [("d", "ca")]


@pytest.mark.parametrize(
    ("cap", "body"),
    [
        # `en` is there with X only, in the module and in the instance.
        (
            "module cap (\n`ifdef X\n input logic en,\n`endif\n input logic c, d, output logic q);",
            "cap u (\n`ifdef X\n d,\n`endif\n cb,\n`ifdef X\n a_q,\n`else\n b_q,\n`endif\n q);",
        ),
        # `t` is not there with X.
        (
            "module cap (input logic c,\n`ifdef T\n input logic t,\n`endif\n"
            " input logic d, output logic q);",
            "cap u (cb,\n`ifdef X\n a_q,\n`else\n b_q,\n`endif\n q);",
        ),
        # Both branches declare `d`, X behind another port.
        (
            "module cap (input logic c,\n`ifdef X\n input logic en, d,\n`else\n input logic d,\n"
            "`endif\n output logic q);",
            "cap u (cb,\n`ifdef X\n d, a_q,\n`else\n b_q,\n`endif\n q);",
        ),
        # X has a connection and a port more, under different macros.
        (
            "module cap (\n`ifdef T\n input logic en,\n`endif\n input logic c, d, output logic q);",
            "cap u (\n`ifdef X\n d, cb, a_q,\n`else\n cb, b_q,\n`endif\n q);",
        ),
    ],
    ids=["same-macro", "other-macro", "both-declare", "more"],
)
def test_ports_of_branches(tmp_path: Path, fixtures_dir: Path, cap: str, body: str) -> None:
    graph = _build(tmp_path, fixtures_dir, body=body, cap=cap)
    assert _crossings(graph) == [("d", "ca")]
    assert ("a_q", "d", 0.6) in _bound(graph)


@pytest.mark.parametrize("names", [("", "", "", ""), (".c(", ".d(", ".q(", ")")])
def test_two_clocks_on_one_port_stay_two(
    tmp_path: Path, fixtures_dir: Path, names: tuple[str, ...]
) -> None:
    """Were they one net, the crossing between them would be gone, here and in the
    rest of the design."""
    c, d, q, end = names
    body = (
        f"cap u (\n`ifdef X\n {c}ca{end},\n`else\n {c}cb{end},\n`endif\n {d}a_q{end}, {q}q{end});\n"
        "  logic s;\n  always_ff @(posedge cb) s <= a_q;"
    )
    graph = _build(tmp_path, fixtures_dir, body=body)
    assert _crossings(graph) == [("d", "ca")] * 2  # into `cap` and into `s`


_X, _NOT_X = BranchTest("X", True, False), BranchTest("X", False, False)


def test_a_repeated_connection_adds_nothing() -> None:
    ports = [[Copy((), (0, 1))], [Copy((), (1, 1))]]
    both = [((_X,), "clk"), ((_NOT_X,), "clk"), ((), "d")]
    assert bind_positional(both, ports) == [None, 0, 1]
    other = [((_X,), "clk2"), ((_NOT_X,), "clk"), ((), "d")]
    assert bind_positional(other, ports) == [0, 0, 1]
    # No compile has a port for it.
    more = [((_X,), "a"), ((), "clk"), ((), "d")]
    assert bind_positional(more, ports) == [None, 0, 1]


@pytest.mark.parametrize(
    ("text", "separated"),
    [
        ("cap u (\na\nb\n, c);", True),
        ("cap #(\na\nb\n) u (c);", True),
        ("begin : n\ncap u (\na\nb\n); end", True),
        ("(* k *) cap u (\n(* k *) {a}\n(* k *) ~b\n);", True),
        # Not two operands, or not in a connection list.
        ("cap u (\na\n+ b\n);", False),
        ("cap u (f(\na\nb\n));", False),
        ("module cap (\nmy_t\nyour_t\n a);", False),
        ("function t f (\nmy_t\nyour_t\n a);", False),
        ("assign x = f (\na\nb\n);", False),
        ("cap u (\na // b\n\n);", False),
    ],
)
def test_separate_branches(text: str, separated: bool) -> None:
    """Every line is a branch of its own."""
    found = separate_branches(text, lambda one, other: one[0] != other[0])
    assert (BRANCH_COMMA in found) is separated
    assert found.replace(BRANCH_COMMA, "") == text
    assert separate_branches(text, lambda _one, _other: False) == text
