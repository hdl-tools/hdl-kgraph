"""#757: ``({v[1], s.b} == 2'b11)`` is a syntax error for the grammar.

A concatenation in the parentheses of an expression that holds a struct member behind a bit
or behind other nets was taken for the target of an assignment. The whole statement was lost,
and with it each crossing over the net that it drives.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import lint, summary
from hdl_kgraph.parser import member_lists, systemverilog
from hdl_kgraph.pipeline import BuildReport, default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_HEAD = """module sub(input logic [1:0] i, output logic o); assign o = ^i; endmodule
module top(input logic ca, cb, d, output logic q);
  typedef struct packed { logic a, b; } st;
  typedef struct packed { st [1:0] p; logic [1:0] w; } nt;
  st s; nt n;
  logic [1:0] v, x; logic [1:0][1:0] m; logic y;
  function automatic logic f(input logic [1:0] k); return ^k; endfunction
  always_ff @(posedge ca) begin v <= {d, d}; m <= {4{d}}; end
  always_ff @(posedge ca) begin s <= {d, d}; n <= {6{d}}; end
"""
_TAIL = """
  always_ff @(posedge cb) q <= y;
endmodule
"""
_X = " assign y = ^x;"


def _build(root: Path, text: str, *defines: str) -> tuple[BuildReport, dict[str, Any]]:
    """The report and the ``clock_domains`` of a build, the same from both builders."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "t.sv").write_text(text)
    return _payload(root, BuildOptions(defines=dict.fromkeys(defines)))


def _payload(root: Path, options: BuildOptions) -> tuple[BuildReport, dict[str, Any]]:
    report = run_build(root, options=options)
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    found: dict[str, Any] = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == found
    return report, found


def _domains(found: dict[str, Any]) -> set[tuple[str, str]]:
    return {
        (e["driver_domain"].split(".")[-1], e["reader_domain"].split(".")[-1])
        for e in found["cdc_suspects"]
    }


def _dump(root: Path) -> str:
    """Everything the database says of the design, without the text's own hash."""
    with sqlite3.connect(default_db_path(root)) as conn:
        rows = [
            list(row)
            for table in ("nodes", "edges", "summaries")
            for row in conn.execute(f"SELECT * FROM {table}")  # noqa: S608
        ]
    return json.dumps(rows, default=str)


_LISTS = [
    "{v[1], s.b}",
    "{v[1], s.b, v[0]}",
    "{v[0], n.w[0]}",
    "{m[0][1], s.b}",
    "{n.w[0], s.b}",
    "{s.a, s.b, s.a}",
    "{d, s.a, s.b}",
    "{{v[1], s.b}}",
    "{v[1], s.b & d}",
    "{v[1], s.b ? d : 1'b0}",
    # Read by the grammar.
    "{s.b, v[1]}",
    "{v[1:0], s.b}",
    "{v[1], (s.b)}",
    "{v[1], v[0]}",
    "{v[1], s}",
]


@pytest.mark.parametrize("items", _LISTS)
@pytest.mark.parametrize("use", ["({} == 2'b11)", "^({})", "(d ? {} : 2'b0)", "{}"])
def test_a_list_in_an_expression(tmp_path: Path, items: str, use: str) -> None:
    text = f"{_HEAD}  assign x = {use.format(items)};{_X}{_TAIL}"
    report, found = _build(tmp_path, text)
    assert report.parse_error_count == 0
    assert _domains(found) == {("ca", "cb")}


@pytest.mark.parametrize(
    "statement",
    [
        "always_comb if (({v[1], s.b} == 2'b11)) y = 1; else y = 0;",
        "always_comb if (d && ({v[1], s.b} == 2'b11)) y = 1; else y = 0;",
        "always_comb case (({v[1], s.b})) 2'b0: y = d; default: y = 0; endcase",
        "always_comb begin x = ({v[1], s.b}); y = ^x; end",
        "sub u (.i(({v[1], s.b})), .o(y));",
        "sub u (({v[1], s.b}), y);",
        "assign y = f(({v[1], s.b}));",
        "wire [1:0] w = ({v[1], s.b}); assign y = ^w;",
        "assign y = ({v[1], s.b} inside {2'b01, 2'b10});",
        "assign y = (d == {v[1], s.b});",
        "assign y = ({v[1], s.b} <= 2'b01);",
        "assign y = ({<<{v[1], s.b}} == ({v[1], s.b}));",
        "assign y = ({2{v[1], s.b}} == {2{({v[1], s.b})}});",
        "assign y = ({v[1],\n    s.b} == 2'b11);",
        "\n`define EQ(x) ({v[1], x} == 2'b11)\n  assign y = `EQ(s.b);",
        "function automatic logic g(); return ({v[1], s.b} == 2'b1); endfunction\n"
        "  assign y = g();",
    ],
)
def test_a_statement_with_a_list(tmp_path: Path, statement: str) -> None:
    report, found = _build(tmp_path, f"{_HEAD}  {statement}{_TAIL}")
    assert report.parse_error_count == 0
    assert _domains(found) == {("ca", "cb")}


#: Version 0.5.0 of the grammar takes these for a target, too, without parentheses around the
#: list (#775).
_IN_LISTS = [
    "{{v[1], s.b}, d}",
    "{d, {v[1], s.b}}",
    "{{{v[1], s.b}, d}, d}",
    "{{v[1], pk::K}, d}",
    "{{v[1], pk::K, s.b}, {v[0], pk::K}}",
    "{{d, v[pk::K]}, d}",
    "{(d + v[pk::K]), d}",
    "{(d ? v[pk::K] : d), d}",
    "{(d + m[pk::K][pk::K +: 1]), d}",
    "{(v[1] && n.w[pk::K]), d}",
    "m[d & v[pk::K]]",
    "m[({v[1], s.b})]",
    "m[{v[1], cl#(1)::K}]",
    "{{v[1], cl#(1)::K}, d}",
    "f({v[1], pk::f(v[pk::K])})",
    "{{v[1], pk::t'(d)}, d}",
]


@pytest.mark.parametrize("use", ["{}", "({} == 3'b11)", "(d ? {} : 3'b0)"])
@pytest.mark.parametrize("items", _IN_LISTS)
def test_a_list_in_a_list(tmp_path: Path, items: str, use: str) -> None:
    """Of these, nothing in the graph says that they were read with more parentheses."""
    package = (
        "package pk; localparam K = 1; typedef logic t;\n"
        "  function automatic logic f(input logic i); return i; endfunction\n"
        "endpackage\n"
        "class cl #(int W = 1); localparam K = W; endclass\n"
    )
    text = f"{package}{_HEAD}  assign x = {use.format(items)};{_X}{_TAIL}"
    report, found = _build(tmp_path, text)
    assert report.parse_error_count == 0
    assert _domains(found) == {("ca", "cb")}
    dump = _dump(tmp_path)
    assert "(pk::K)" not in dump and "\\u000b" not in dump
    assert "K" not in {e["signal_name"] for e in found["cdc_suspects"]}


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("x = {{a, s.b}, c};", ["s.b"]),
        ("x = {a, s.b};", []),
        ("{{a, s.b}, c} = x;", []),
        ("; {{a, s.b}, c} = x;", []),
        ("two u (.o({y, s.b}));", []),
        ("{{a, s.b}, c} <= x;", []),
        ("x = {a, v[p::K]};", ["p::K"]),
        ("x = {{a, p::f(b)}, s.w[p::K]};", ["p::K", "p::f(b)"]),
        ("x = v[p::K];", []),
        ("x = {{a, p::t'(b)}, c};", ["p::t'(b)"]),
        ("x = {{a, p::t'{a, b}}, c};", ["p::t'{a, b}"]),
        ("x = {{a, c#(1)::K, 2'(b)}, c};", ["c#(1)::K"]),
        ("x = {{a, c#(1)}, c};", []),
        ("x = m[{a, s.b}];", ["s.b"]),
        ("m[{a, s.b}] = x;", ["s.b"]),
        ("{v[p::K], a} = x;", ["p::K"]),
    ],
)
def test_the_members_of_a_text(text: str, found: list[str]) -> None:
    lists = member_lists.member_lists(text.encode())
    assert [text[a:b] for _extent, members in lists for a, b in members] == found


@pytest.mark.parametrize(
    "target",
    [
        "always_ff @(posedge ca) {y, r.b} <= ({v[1], s.b});",
        "always_ff @(posedge ca) {r.a, r.b, y} <= {1'b0, ({v[1], s.b})};",
        "always_comb begin {y, r.b} = 2'b0; if (({v[1], s.b} == 2'b1)) {r.a, r.b, y} = 3'd1; end",
        "assign {<<{y, r.b}} = ({v[1], s.b});",
        "assign {y, {r.a, r.b}} = {({v[1], s.b}), d};",
        "always_comb if (({y, r.a, r.b} = 3'b1) == ({v[1], s.b})) x = 0;",
        "two u (.o({y, r.b}), .i(({v[1], s.b})));",
        "two u ({y, r.b}, ({v[1], s.b}));",
    ],
)
def test_a_target_stays_one(tmp_path: Path, target: str) -> None:
    """The list that is written has no parentheses: they are not allowed there."""
    two = "module two(output logic [1:0] o, input logic [1:0] i); assign o = i; endmodule\n"
    text = f"{two}{_HEAD}  st r;\n  {target}{_TAIL}"
    report, found = _build(tmp_path, text)
    assert report.parse_error_count == 0
    assert _domains(found) == {("ca", "cb")}
    graph, _files, _meta = SqliteStore(default_db_path(tmp_path)).load()
    drives = {b for _a, b, d in graph.edges(data=True) if d["kind"] is EdgeKind.DRIVES}
    if not target.startswith("two"):
        assert {"t.sv::signal:top.y", "t.sv::signal:top.r"} <= drives


def test_the_graph_is_that_of_the_text_with_parentheses(tmp_path: Path) -> None:
    """Written by hand, where the text has blanks for them: every column is the same."""
    body = """  logic [1:0] z;
  assign x = ({v[1],<s.b>} == 2'b11); sub u1 (.i(({v[1],<s.b>})), .o()); assign y = ^x;
  sub u2 (({d,<s.a>,<s.b>}), );
  always_ff @(posedge cb) if (({v[0],<n.w[1]>} == 1)) q <= d;
  always_ff @(posedge cb) z <= ({v[1],<s.b>}); assign y = ^z;
  p1: assert property (@(posedge ca) ({v[1],<s.b>} == 2'b1) |-> d);
endmodule
"""
    dumps, said = [], []
    for name, first, last in (("found", " ", " "), ("hand", "(", ")")):
        text = re.sub(r"<([sn]\.\S+?)>", rf"{first}\1{last}", body)
        report, _found = _build(tmp_path / name, _HEAD + text)
        assert report.parse_error_count == 0
        dumps.append(_dump(tmp_path / name))
        graph, _files, _meta = SqliteStore(default_db_path(tmp_path / name)).load()
        found_by_lint = [lint.unconnected_ports(graph), lint.open_ports(graph)]
        found_by_lint += [lint.undriven_signals(graph), lint.unread_signals(graph)]
        said.append((found_by_lint, report.preproc_warnings))
    assert said[0] == said[1]
    found, hand = dumps
    assert "({v[1], s.b })" in found
    assert "\\u000b" not in found and "\\u000c" not in found
    for member in ("s.a", "s.b", "n.w[1]"):
        assert f"({member})" not in found
        hand = hand.replace(f"({member})", f" {member} ")
    assert found == hand


def test_a_text_that_parses_is_read_once() -> None:
    source = (
        f"{_HEAD}  assign x = {{v[1], s.b}}; assign y = ({{s.b, v[1]}} == 2'b1);{_TAIL}".encode()
    )
    read: list[bytes] = []

    class Spy:
        def parse(self, text: bytes) -> Any:
            read.append(text)
            return systemverilog._extern_parser().parse(text)

    found, tree = systemverilog._parsed(Spy(), source)  # type: ignore[arg-type]
    assert found is source
    assert read == [source]
    assert not tree.root_node.has_error


_ERRORS = {
    "in the list": "assign x = ({v[1], s.b} == );",
    "in a target": "assign ({x) = d;",
    "no list": "assign x = 1 +* 2;",
    "no end": "always_comb begin x = (d; end",
}


@pytest.mark.parametrize("wrong", _ERRORS)
@pytest.mark.parametrize("first", [True, False])
def test_a_real_error_stays_at_its_place(tmp_path: Path, wrong: str, first: bool) -> None:
    """A statement of another module is read. The errors are those of the text that has the
    parentheses in this one."""
    good = "module g(input logic ca, cb, d, output logic q);" + _HEAD.split("output logic q);")[1]
    good += "  assign y = ({v[1], s.b} == 2'b11);" + _TAIL
    bad = f"module bad(input logic d);\n  logic [1:0] x, v;\n  {_ERRORS[wrong]}\nendmodule\n"
    hand = good.replace("s.b}", "(s.b)}")
    errors = []
    for name, module in (("found", good), ("hand", hand)):
        text = bad + module if first else module + bad
        report, found = _build(tmp_path / name, text)
        assert _domains(found) == {("ca", "cb")}
        errors.append((report.file_error_details, _places(text)))
    assert errors[0] == errors[1]
    line = 3 if first else good.count("\n") + 3
    assert errors[0][0]["t.sv"][0].startswith(f"t.sv:{line}: syntax error near `")


def test_an_error_that_hides_the_next_list(tmp_path: Path) -> None:
    """The grammar finds no fault in the last statement until those before it are read."""
    text = (
        f"{_HEAD}  logic z, w, u;\n  always_ff @(posedge ca) begin u <= ; end\n"
        "  assign z = ({d, s.a, s.a} == 1);\n  assign w = ^({v[1], s.b});\n"
        "  always_comb if (({v[1], n.w[0]} == 1)) y = d; else y = v[0];\n"
        "  always_ff @(posedge cb) x <= {z, w};" + _TAIL
    )
    report, found = _build(tmp_path, text)
    assert report.file_error_details == {"t.sv": ["t.sv:11: missing `simple_identifier`"]}
    assert {e["signal_name"] for e in found["cdc_suspects"]} == {"z", "w", "y"}


def _places(text: str) -> list[tuple[int, int]]:
    """The row and the column in *text* of each syntax error of its tree."""
    source, tree = systemverilog._parsed(systemverilog._extern_parser(), text.encode())
    starts = [start for start, _end in systemverilog._error_extents(tree.root_node)]
    before = [member_lists.unmarked(source[:start].decode()).split("\n") for start in starts]
    return sorted((len(lines), len(lines[-1])) for lines in before)


#: ``<`` .. ``|`` .. ``>``: what stands if X is set, and if it is not.
_BRANCHES = {
    "member": "assign y = ({v[1], <s.b|s.a>} == 2'b11);",
    "item": "assign y = ^({v[1], <s.a,|> s.b});",
    "last item": "assign y = ^({v[1] <, s.a|>});",
    "operator": "assign y = <({v[1], s.b} == 2'b11)|^({d, s.a, s.b})>;",
    "statement": "<assign y = ({v[1], s.b} == 1);|assign y = ^({v[0], s.a});>",
    "name of an instance": "<sub|sub #()> u (.i(({v[1], s.b})), .o(y));",
    "connections": "sub u (<.i(({v[1], s.b}))|.i(({v[0], s.a}))>, .o(y));",
    "last connection": "sub u (.o(y), <.i(({v[1], s.b}))|.i(({v[0], s.a}))>);",
}


@pytest.mark.parametrize("form", _BRANCHES)
def test_a_list_with_branches(tmp_path: Path, form: str) -> None:
    code = _BRANCHES[form].replace("<", "\n`ifdef X\n  ").replace("|", "\n`else\n  ")
    text = f"{_HEAD}  {code}{_TAIL}".replace(">", "\n`endif\n  ")
    for name, defines in (("all", ()), ("x", ("X",)), ("n", ("N",))):
        report, found = _build(tmp_path / name, text, *defines)
        assert report.parse_error_count == 0
        assert not report.preproc_warnings
        assert _domains(found) == {("ca", "cb")}
        hand = re.sub(r"\bs\.[ab]\b", r"(\g<0>)", text)
        assert _build(tmp_path / "hand", hand, *defines)[1] == found


def test_a_task_of_another_file(tmp_path: Path) -> None:
    """Its text is stored as it is written, and is read again in the other file."""
    (tmp_path / "p.sv").write_text(
        "package p;\n  typedef struct packed { logic a, b; } st;\n"
        "  task automatic put(input logic [1:0] v, input st s, output logic o);\n"
        "    o = ({v[1], s.b} == 2'b11);\n  endtask\nendpackage\n"
    )
    text = _HEAD.replace("typedef struct packed { logic a, b; } st;", "import p::*;")
    text += "  always_ff @(posedge cb) put(v, s, y);\n  assign q = y;\nendmodule\n"
    (tmp_path / "t.sv").write_text(text)
    report, found = _payload(tmp_path, BuildOptions())
    assert report.parse_error_count == 0
    assert _domains(found) == {("ca", "cb")}
    assert {e["signal_name"] for e in found["cdc_suspects"]} == {"v", "s"}
    dump = _dump(tmp_path)
    assert "({v[1], s.b} == 2'b11)" in dump
    assert "(s.b)" not in dump and "\\u000b" not in dump


def test_the_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    text = (fixtures_dir / "member_lists" / "top.sv").read_text()
    report, found = _build(tmp_path, text)
    assert report.parse_error_count == 0
    assert {e["signal_name"] for e in found["cdc_suspects"]} >= {"y", "x", "w", "t", "s", "v"}
    assert _domains(found) == {("ca", "cb")}
