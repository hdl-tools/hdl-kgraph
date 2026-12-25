"""#735: a branch of a list that ends without a comma, and not with a ``)``.

The comma between two branches of a connection list was put behind a ``)`` only, and
none in the header of a module. Such a list did not parse, so it was read as in a
compile without defines, and the crossings of its other branches were not listed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.parser.sv_normalize import BRANCH_COMMA, ORDERED_NAME, separate_branches
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DST = "module dst (input logic c, d, output logic q);"
_BODY = "\n  always_ff @(posedge c) q <= d;\nendmodule\n"
_TOP = """module top (input logic c, ca, d0, output logic q);
  logic d;
  logic [1:0] v;
  logic \\e! ;
  always_ff @(posedge c) d <= d0;
"""


def _build(tmp_path: Path, text: str, *defines: str) -> Any:
    """The graph of *text*: no parse error, no fallback, equal summaries."""
    (tmp_path / "t.sv").write_text(text)
    report = run_build(tmp_path, options=BuildOptions(defines=dict.fromkeys(defines)))
    assert (report.parse_error_count, report.preproc_warnings) == (0, [])
    store = SqliteStore(default_db_path(tmp_path))
    graph, _files, _meta = store.load()
    with store._connect() as conn:
        assert clock_summary_sql(conn) == summary.clock_summary(graph)
    return graph


def _rows(graph: Any) -> list[tuple[str, str, str | None]]:
    suspects = summary.clock_summary(graph)["cdc_suspects"]
    return [(s["signal_name"], s["driver_domain"], s.get("only_with")) for s in suspects]


def _instance(connections: str, header: str = _DST) -> str:
    return f"{header}{_BODY}{_TOP}  dst z (\n{connections}\n  );\nendmodule\n"


_ENDS = [
    ".c(ca), .q, .d",
    ".c(ca), .*",
    "ca, d, q",
    ".c(ca), .d(d), .q(q)",
    "ca, d, v[0]",
    "ca, d, {q}",
    "ca, d, \\e! ",
    "ca, d, q // , )",
    "ca, d, ",
]
_STARTS = [".c(c), .d(d), .q(q)", ".*", "c, d, q", "(c), d, q", "(* k *) c, d, q", "{c}, d"]


@pytest.mark.parametrize("other", _STARTS)
@pytest.mark.parametrize("branch", _ENDS)
def test_every_end_and_every_start(tmp_path: Path, branch: str, other: str) -> None:
    text = _instance(f"`ifdef X\n  {branch}\n`else\n  {other}\n`endif")
    assert _rows(_build(tmp_path, text)) == [("d", "c", "X")]


@pytest.mark.parametrize("other", [", c, d, q", "(* k *), c, d, q"])
@pytest.mark.parametrize("branch", [".c(ca), .d, .q", "1'b0, ca, d, q", ", ca, d, q"])
def test_a_branch_that_starts_with_a_blank(tmp_path: Path, branch: str, other: str) -> None:
    header = "module dst (input logic e, c, d, output logic q);"
    text = _instance(f"`ifdef X\n  {branch}\n`else\n  {other}\n`endif", header)
    assert _rows(_build(tmp_path, text)) == [("d", "c", "X")]


def test_a_branch_that_ends_with_a_literal(tmp_path: Path) -> None:
    header = "module dst (input logic c, d, output logic q, input logic e);"
    text = _instance("`ifdef X\n  ca, d, q, 1'b0\n`else\n  c, d, q, 1'b1\n`endif", header)
    assert _rows(_build(tmp_path, text)) == [("d", "c", "X")]


@pytest.mark.parametrize(
    "connections",
    [
        "`ifdef X\n .c(ca), .d, .q\n`elsif Y\n .c(ca), .*\n`else\n c, d, q\n`endif",
        "`ifdef Y\n .*\n`elsif X\n ca, d, q\n`else\n .c, .d, .q\n`endif",
        # The comma is there, behind the branches or in front of them.
        "`ifdef X\n .c(ca), .d\n`else\n .c, .d\n`endif\n , .q",
        ".q\n`ifdef X\n , .d, .c(ca)\n`else\n , .d, .c\n`endif",
        "`ifdef X\n ca, d,\n`else\n c, d,\n`endif\n q",
        # Lists of both styles, several times.
        "`ifdef X\n ca, d\n`else\n .c, .d\n`endif\n ,\n`ifdef X\n q\n`else\n .q\n`endif",
        "`ifdef X\n ca, d // x\n`else\n /* y */ .c, .d\n`endif\n ,\n"
        "`ifdef X\n q\n`else\n .q\n`endif",
    ],
)
def test_forms(tmp_path: Path, connections: str) -> None:
    text = _instance(connections)
    assert _rows(_build(tmp_path, text)) == [("d", "c", "X")]
    assert _rows(_build(tmp_path, text, "X")) == [("d", "c", None)]


def test_two_branches_that_make_one_expression(tmp_path: Path) -> None:
    """``q`` and ``.c(c)`` parse as a call of the method ``q.c``, with no error."""
    text = _instance("`ifdef X\n  ca, d, q\n`else\n  .c(c)\n`endif")
    assert _rows(_build(tmp_path, text)) == [("d", "c", "X")]
    text = _instance("`ifdef X\n  ca, d, q\n`else\n  (c), d, q\n`endif")
    assert _rows(_build(tmp_path, text)) == [("d", "c", "X")]


@pytest.mark.parametrize(
    ("header", "ports"),
    [
        ("input logic c, d, e\n`else\n input logic c, d", "c d q"),
        ("input logic c, input d\n`else\n input wire c, input logic d", "c d q"),
        ("input logic c, d, input logic [3:0] e [2]\n`else\n input logic c, d", "c d q"),
    ],
)
def test_the_ports_of_a_module(tmp_path: Path, header: str, ports: str) -> None:
    cap = f"module dst (\n`ifdef X\n {header}\n`endif\n , output logic q);"
    graph = _build(tmp_path, _instance("`ifdef X\n .c(ca),\n`else\n .c(c),\n`endif\n .d, .q", cap))
    assert _rows(graph) == [("d", "c", "X")]
    found = [
        d["name"]
        for n, d in graph.nodes(data=True)
        if "port:dst." in n and not d["attrs"].get("conditional")
    ]
    assert sorted(found) == ports.split()


def test_the_ports_of_a_non_ansi_module(tmp_path: Path) -> None:
    cap = (
        "module dst (q,\n`ifdef X\n c, d, e\n`else\n c, d\n`endif\n );\n input c, d;\n"
        "`ifdef X\n input e;\n`endif\n output reg q;"
    )
    graph = _build(tmp_path, _instance("`ifdef X\n .c(ca),\n`else\n .c(c),\n`endif\n .d, .q", cap))
    assert _rows(graph) == [("d", "c", "X")]


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("parameter W = 4", "parameter W = 8, V = 2"),
        ("parameter logic [1:0] W = 2'b0, V = (1)", "parameter int W = 8"),
        ("parameter type T = logic", "parameter W = 8"),
    ],
)
@pytest.mark.parametrize("package", ["", " import p::*;"])
def test_the_parameters_of_a_module(tmp_path: Path, one: str, other: str, package: str) -> None:
    cap = (
        f"package p; endpackage\nmodule dst{package} #(\n`ifdef X\n {one}\n`else\n {other}\n"
        "`endif\n) (input logic c, d, output logic q);"
    )
    graph = _build(tmp_path, _instance("`ifdef X\n .c(ca),\n`else\n .c(c),\n`endif\n .d, .q", cap))
    assert _rows(graph) == [("d", "c", "X")]
    names = {d["name"] for _n, d in graph.nodes(data=True) if d["kind"].value == "parameter"}
    assert names >= {"W"}


@pytest.mark.parametrize(
    ("one", "other", "expected"),
    [
        ("16", ".W(32)", [(None, "16", 0.6), ("W", "32", 1.0)]),
        (".W(16)", "32", [(None, "32", 1.0), ("W", "16", 0.6)]),
        ("2 * 8", "32", [(None, "2 * 8", 0.6), (None, "32", 1.0)]),
    ],
)
def test_parameter_overrides(tmp_path: Path, one: str, other: str, expected: list[Any]) -> None:
    cap = "module dst #(parameter W = 1) (input logic c, d, output logic q);"
    text = _instance(".c(ca), .d, .q", cap)
    text = text.replace("dst z", f"dst #(\n`ifdef X\n {one}\n`else\n {other}\n`endif\n) z")
    graph = _build(tmp_path, text)
    found = [
        (d["attrs"].get("param_name"), d["attrs"]["value_text"], d["confidence"])
        for _u, _v, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.PARAMETERIZES
    ]
    assert sorted(found, key=str) == sorted(expected, key=str)


def test_the_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    """Branches in the header, the parameters and the connections at once."""
    text = (fixtures_dir / "branch_ends" / "top.sv").read_text()
    assert _rows(_build(tmp_path, text)) == [("d", "c", "X")]
    assert _rows(_build(tmp_path, text, "X")) == [("d", "c", None)]


def test_the_connections_of_both_styles(tmp_path: Path) -> None:
    """Each has the port it has in its own compile, and no helper name is left."""
    graph = _build(tmp_path, _instance("`ifdef X\n  .c(ca), .q, .d\n`else\n  c, , q\n`endif"))
    found = sorted(
        (d["attrs"].get("position"), graph.nodes[v]["name"], d["attrs"]["expr_text"])
        for _u, v, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CONNECTS and d["attrs"].get("position") is not None
    )
    assert found == [(0, "c", "c"), (1, "d", ""), (2, "q", "q")]
    assert "\\x01" not in repr(graph.edges(data=True)) + repr(graph.nodes(data=True))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("cap u (\n.a, .q\n.*\n);", "cap u (\n.a, .q@\n.*\n);"),
        ("cap u (\nq[0]\n.a\n);", "cap u (\n$q[0])@\n.a\n);"),
        ("cap u (\n\\e! \n(* k *) .a\n);", "cap u (\n$\\e!~)~@ \n(* k *) .a\n);"),
        ("cap u (\n.a\n(* k *) b\n);", "cap u (\n.a@\n(* k *) $b)\n);"),
        ("cap u (\na, ,\n.b\n);", "cap u (\n$a), $),$)@\n.b\n);"),
        ("module cap (\ninput a\ninput b\n);", "module cap (\ninput a@\ninput b\n);"),
        ("module cap #(\nW = 1\nW = 2\n) ();", "module cap #(\nW = 1@\nW = 2\n) ();"),
        # One entry of which only a part is in a branch.
        ("module cap (input logic\n[1:0]\n[2:0]\n a);", None),
        ("module cap (\nmy_t\nyour_t\n a);", None),
        ("cap u (c\n+ a\n+ b\n);", None),
        # The commas are there.
        ("cap u (\na,\nb,\n c);", None),
        ("cap u (c\n, a\n, b\n);", None),
        # No list of connections or ports.
        ("function f (\ninput a\ninput b\n);", None),
        ("assign x = f (\na\nb\n);", None),
    ],
)
def test_separate_branches(text: str, expected: str | None) -> None:
    """The lines in the middle that start without a blank are a branch each."""

    def exclusive(one: tuple[int, int], other: tuple[int, int]) -> bool:
        def branch(place: tuple[int, int]) -> int:
            line = lines[place[0]]
            return place[0] if 0 < place[0] < len(lines) - 1 and line[0] != " " else 0

        return 0 != branch(other) != branch(one)

    lines = text.split("\n")
    shown = [(BRANCH_COMMA, "@"), (f".{ORDERED_NAME}\f(", "$"), ("\f", "~")]
    found = separate_branches(text, exclusive, strict=True)
    for old, new in shown:
        found = found.replace(old, new)
    assert found == (expected or text)
