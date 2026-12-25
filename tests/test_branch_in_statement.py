"""#737: `` `ifdef `` branches inside a statement.

The build without defines keeps every branch that holds whole statements, items or port
connections. One inside a statement was dropped, and its crossings with it. Nor is there a
crossing between two processes that no compile has together.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import BuildReport, default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_TOP = """module dst(input logic c, d, output logic q);
  always_ff @(posedge c) q <= d;
endmodule
module top(input logic ca, cb, d, en, output logic q);
  logic a, b, k;
  always_ff @(posedge ca) a <= d;
%s
endmodule
"""
_EITHER = "\n`ifdef X\n{}\n`else\n{}\n`endif\n"
_X = "X"


def _either(with_x: str, without: str) -> str:
    return _EITHER.format(with_x, without)


#: The table of the issue -> the signal of the crossing with X, and its mark.
_FORMS = {
    "right side": (f"  always_ff @(posedge cb) q <= {_either('a', 'd')};", "a", None),
    "assign": (f"  assign k = {_either('cb', 'ca')}; always_ff @(posedge k) q <= a;", "a", _X),
    "condition": (f"  always_ff @(posedge cb) if ({_either('a', 'en')}) q <= d;", "a", None),
    "event": (f"  always_ff @(posedge {_either('cb', 'ca')}) q <= a;", "a", None),
    "actual": (f"  dst u (.c({_either('cb', 'ca')}), .d(a), .q(q));", "d", _X),
    "ordered actual": (f"  dst u ({_either('cb', 'ca')}, a, q);", "d", _X),
    "part of an ordered actual": (f"  dst u (cb, {_either('a', 'en')} & d, q);", "d", _X),
    "beside an ordered list with branches": (
        f"  dst u ({_either('ca', 'cb')}, d, b);\n"
        f"  dst v (.c(cb), .d({_either('a', 'en')}), .q(q));",
        "a",
        _X,
    ),
    "one statement": (f"  always_ff @(posedge cb) {_either('q <= a;', 'q <= d;')}", "a", None),
    "any event": (f"  always @(posedge cb) if (en) q <= {_either('a', 'd')};", "a", None),
    "star": (
        f"  logic w; always @* w = {_either('a', 'd')};\n  always_ff @(posedge cb) q <= w;",
        "w",
        None,
    ),
    "one of a loop": (
        f"  for (genvar i = 0; i < 1; i++) always_ff @(posedge cb) q <= {_either('a', 'd')};",
        "a",
        None,
    ),
    "operand": ("  always_ff @(posedge cb) q <= d\n`ifdef X\n ^ a\n`endif\n;", "a", None),
    "selector": (
        f"  always_ff @(posedge cb) case ({_either('a', 'd')}) 1: q <= d; endcase",
        "a",
        None,
    ),
    "case item": (
        f"  always_ff @(posedge cb) case (en) 1: q <= {_either('a', 'd')}; endcase",
        "a",
        None,
    ),
    "index": (
        "  logic [1:0] m; always_ff @(posedge cb) begin m <= {d, d};"
        f" q <= m[{_either('a', 'en')}]; end",
        "a",
        None,
    ),
    "declaration": (f"  wire w = {_either('a', 'd')}; always_ff @(posedge cb) q <= w;", "w", None),
}


def _build(root: Path, files: dict[str, str], **options: Any) -> tuple[BuildReport, Any]:
    """The report and the ``clock_domains`` of a build, the same from both builders."""
    root.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (root / name).write_text(text)
    report = run_build(root, options=BuildOptions(**options))
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    found = summary.clock_summary(graph)
    assert json.loads(json.dumps(found)) == json.loads(store.load_summary("clock_domains"))
    return report, found


def _crossings(root: Path, text: str, **options: Any) -> list[tuple[str, str, str, float]]:
    report, found = _build(root, {"t.sv": text}, **options)
    assert report.parse_error_count == 0
    assert not [w for w in report.preproc_warnings if "both-branches" in w]
    return sorted(
        (s["signal_name"], s["driver_domain"], s["reader_domain"], s["confidence"])
        for s in found["cdc_suspects"]
    )


@pytest.mark.parametrize("form", _FORMS)
def test_a_branch_inside_a_statement_is_followed(tmp_path: Path, form: str) -> None:
    place, signal, only_with = _FORMS[form]
    text = _TOP % place
    report, found = _build(tmp_path / "all", {"t.sv": text})
    assert report.parse_error_count == 0
    assert not [w for w in report.preproc_warnings if "both-branches" in w]
    (row,) = found["cdc_suspects"]
    assert row["signal_name"] == signal
    assert row.get("only_with") == only_with
    assert only_with or row["confidence"] == 0.6
    (same,) = _build(tmp_path / "x", {"t.sv": text}, defines={"X": None})[1]["cdc_suspects"]
    assert same["signal_name"] == signal
    assert _build(tmp_path / "n", {"t.sv": text}, defines={"N": None})[1]["cdc_suspects"] == []


_NESTED = {
    "ifndef": "`ifndef X\n d\n`else\n a\n`endif",
    "elsif": "`ifdef Y\n d\n`elsif X\n a\n`else\n en\n`endif",
    "nested": "`ifdef Y\n d\n`else\n `ifdef X\n a\n `endif\n `ifndef X\n en\n `endif\n`endif",
    "two": "`ifdef Y\n d ^\n`endif\n`ifdef X\n a\n`else\n en\n`endif",
    "dead code": "`ifdef X\n a\n`else\n `ifdef X\n d ) (\n `else\n en\n `endif\n`endif",
}


@pytest.mark.parametrize("form", _NESTED)
def test_conditionals_of_every_form(tmp_path: Path, form: str) -> None:
    text = _TOP % f"  always_ff @(posedge cb) q <= (\n{_NESTED[form]}\n);"
    assert _crossings(tmp_path / "all", text) == [("a", "ca", "cb", 0.6)]
    assert _crossings(tmp_path / "x", text, defines={"X": None}) == [("a", "ca", "cb", 1.0)]


#: Conditionals that test X again: "%s" is what a compile with X reads, "b" is read by none.
_AGAIN = {
    "ifdef": "`ifdef X\n `ifdef X\n %s\n `else\n {b}\n `endif\n`else\n {d}\n`endif",
    "ifndef": "`ifdef X\n `ifndef X\n {b}\n `else\n %s\n `endif\n`else\n {d}\n`endif",
    "elsif": "`ifdef X\n %s\n`elsif X\n {b}\n`else\n {d}\n`endif",
    "else": "`ifndef X\n {d}\n`else\n `ifndef X\n {b}\n `endif\n `ifdef X\n %s\n `endif\n`endif",
    "header": '`ifdef X\n `include "h.svh"\n`else\n {d}\n`endif',
}
_AGAIN_IN = {
    "right side": ("  always_ff @(posedge cb) q <= d ^", "{}", ";"),
    "event": ("  always_ff @(posedge cb) b <= d;\n  always_ff @(posedge", "{}", ") q <= a;"),
    "only statement": ("  always_ff @(posedge cb)", "q <= {};", ""),
    "statement beside others": ("  always_ff @(posedge cb) begin b <= d;", "q <= {};", "end"),
    "actual": ("  dst u (.c(cb), .d(", "{}", "), .q(q));"),
    "ordered actual": ("  dst u (cb,", "{}", ", q);"),
    "named connection": ("  dst u (.c(cb), .q(q),", ".d({})", ");"),
}


@pytest.mark.parametrize("form", _AGAIN)
@pytest.mark.parametrize("place", _AGAIN_IN)
def test_a_macro_tested_again_inside_of_its_branch(tmp_path: Path, form: str, place: str) -> None:
    """No file falls back for a branch that no compile reads, whatever stands in it."""
    before, wanted, behind = _AGAIN_IN[place]
    names = ("cb", "cb", "ca") if place == "event" else ("a", "b", "d")
    read, dead, other = (wanted.format(name) for name in names)
    text = _AGAIN[form].format(b=dead, d=other)
    header = f"`ifdef X\n {read}\n`else\n {dead}\n`endif\n"
    if "%s" in text:
        text = text % read
    # Beside it a statement that does not parse with both branches.
    beside = f"  logic w; always_ff @(posedge {_either('cb', 'ca')}) w <= d;"
    text = _TOP % f"{beside}\n{before}\n{text}\n{behind}"
    files = {"t.sv": text, "h.svh": header} if form == "header" else {"t.sv": text}
    report, found = _build(tmp_path, files)
    # The header is read on its own, too, where it is no whole text.
    assert not [w for w in report.preproc_warnings if w.startswith("t.sv: both-branches")]
    assert report.parse_error_count == 0 or form == "header"
    (row,) = found["cdc_suspects"]
    assert row["signal_name"] == ("a" if "always_ff" in before else "d")
    assert (row["driver_domain"], row["reader_domain"]) in {("ca", "cb"), ("ca", "c")}


def test_whole_statements_in_a_branch_that_no_compile_reads(tmp_path: Path) -> None:
    """They keep their file from resolving a conditional that loses a crossing."""
    again = _AGAIN["ifdef"].format(b="q <= b;", d="q <= d;") % "q <= a;"
    text = _TOP % (
        f"  always_ff @(posedge {_either('cb', 'ca')}) b <= d;\n"
        f"  always_ff @(posedge cb) begin\n{again}\n  end"
    )
    assert ("a", "ca", "cb", 0.6) in _crossings(tmp_path, text)


@pytest.mark.parametrize("test", ["X", "(X)"])
def test_a_branch_that_undefines_its_macro(tmp_path: Path, test: str) -> None:
    """What it tests behind that is false, so a compile with X reads the `else."""
    inner = f"`undef X\n`ifdef {test}\n a\n`else\n b\n`endif"
    text = _TOP.replace("a <= d;", "begin a <= d; b <= d; end") % (
        f"  always_ff @(posedge cb) q <= d ^\n`ifdef {test}\n{inner}\n`else\n en\n`endif\n;"
    )
    assert _crossings(tmp_path / "all", text) == [("b", "ca", "cb", 0.6)]
    assert _crossings(tmp_path / "x", text, defines={"X": None}) == [("b", "ca", "cb", 1.0)]


@pytest.mark.parametrize("conditionals", [3, 6])
def test_a_statement_that_parses_with_all_branches(tmp_path: Path, conditionals: int) -> None:
    """It needs no choices."""
    parts = "".join(f"\n`ifdef M{i}\n ^ a\n`else\n & d\n`endif" for i in range(conditionals))
    text = _TOP % f"  always_ff @(posedge cb) q <= d{parts}\n;"
    assert _crossings(tmp_path, text) == [("a", "ca", "cb", 0.6)]


@pytest.mark.parametrize(("conditionals", "followed"), [(3, True), (4, False)])
def test_more_than_eight_choices_are_said(
    tmp_path: Path, conditionals: int, followed: bool
) -> None:
    parts = " ^ ".join(f"(\n`ifdef M{i}\n a\n`else\n d\n`endif\n)" for i in range(conditionals))
    text = _TOP % f"  always_ff @(posedge cb) q <= {parts};"
    report, found = _build(tmp_path, {"t.sv": text})
    assert bool(found["cdc_suspects"]) == followed
    said = "are not listed: a (`ifdef M0 at t.sv:8), a (`ifdef M1"
    assert any(said in warning for warning in report.preproc_warnings) != followed


def test_what_the_selected_branch_reads_stays_certain(tmp_path: Path) -> None:
    text = _TOP % f"  always_ff @(posedge cb) q <= {_either('d', 'a')};"
    assert _crossings(tmp_path, text) == [("a", "ca", "cb", 1.0)]


def test_lines_and_errors_are_those_of_the_file(tmp_path: Path) -> None:
    """A statement is parsed once per branch, but the lines behind it do not move."""
    text = _TOP % (
        f"  always_ff @(posedge cb) q <= {_either('a', 'd')};\n  logic last;\n  always_ff ) ;"
    )
    report, _found = _build(tmp_path, {"t.sv": text})
    graph = SqliteStore(default_db_path(tmp_path)).load()[0]
    line = {d["name"]: d["line_span"][0] for _n, d in graph.nodes(data=True) if d.get("line_span")}
    lines = text.split("\n")
    assert line["last"] == lines.index("  logic last;") + 1
    assert report.parse_error_count >= 1


_FLOP = "  always_ff @(posedge {}) {} <= {};\n"


def test_no_crossing_between_branches_that_exclude_each_other(tmp_path: Path) -> None:
    """Neither for the event of every flop nor for whole processes, as the base listed."""
    clock = _either("cb", "ca")
    events = "".join(_FLOP.format(clock, *pair) for pair in (("a", "d"), ("b", "a"), ("q", "b")))
    whole = "".join(
        _either(_FLOP.format("cb", *pair), _FLOP.format("ca", *pair))
        for pair in (("a", "d"), ("b", "a"), ("q", "b"))
    )
    elsif = "".join(
        f"`ifdef X\n{_FLOP.format('ca', *p)}`elsif Y\n{_FLOP.format('cb', *p)}`endif\n"
        for p in (("a", "d"), ("q", "a"))
    )
    head = "module top(input logic ca, cb, d, output logic q);\n  logic a, b;\n"
    for name, body in {"events": events, "whole": whole, "elsif": elsif}.items():
        assert _crossings(tmp_path / name, f"{head}{body}endmodule\n") == []


_LAUNCH = "always_ff @(posedge {}) rst_q <= rst_n;\n"
_USE = "always_ff @(posedge {} or negedge rst_q) if (!rst_q) q <= 0; else q <= d;\n"
_CLOCK = _either("cb", "ca")
_EVENTS = _LAUNCH.format(_CLOCK) + _USE.format(_CLOCK)
_WHOLE = "".join(_either(p.format("cb"), p.format("ca")) for p in (_LAUNCH, _USE))
#: A launcher that is in every compile, beside one that is excluded.
_ALWAYS = (
    "logic r0, r1;\nassign rst_q = r0 & r1;\n"
    + _LAUNCH.format(_CLOCK).replace("rst_q", "r0")
    + _LAUNCH.format("ca").replace("rst_q", "r1")
    + _either(_USE.format("cb"), "")
)


@pytest.mark.parametrize(
    ("body", "behind", "count"),
    [
        (_EVENTS, "", None),
        (_WHOLE, "", None),
        (_EVENTS, "`define Z\n", None),
        (_EVENTS, "`define X\n", 2),
        (_WHOLE, "`undef X\n", 2),
        (_EVENTS, "`undefineall\n", 2),
        (_EVENTS, '`include "gone.svh"\n', 2),
        (_ALWAYS, "", 1),
        (_LAUNCH.format("ca") + _USE.format(_CLOCK), "", 1),
    ],
)
def test_a_reset_crossing_between_branches_that_exclude_each_other(
    tmp_path: Path, body: str, behind: str, count: int | None
) -> None:
    """The same rule and conditions as for the clock crossings."""
    head = "module top(input logic ca, cb, d, rst_n, output logic q);\n  logic rst_q;\n"
    _report, found = _build(tmp_path, {"t.sv": f"{head}{body}endmodule\n{behind}"})
    assert found.get("rdc_count") == count
    if body == _ALWAYS:
        (row,) = found["rdc_crossings"]
        assert row["launch_domains"] == ["ca"]


_M0 = "module m0(input logic ca, cb, d, output logic q);\n{}endmodule\n".format(
    _either(_FLOP.format("cb", "q", "d"), _FLOP.format("ca", "q", "d"))
)
_M1 = _M0.replace("m0", "m1")
_CHIP = """module top(input logic ca, cb, d, output logic q);
  logic n;
  m0 u0(.ca(ca), .cb(cb), .d(d), .q(n));
  m1 u1(.ca(ca), .cb(cb), .d(n), .q(q));
endmodule
"""


@pytest.mark.parametrize(
    ("between", "listed"),
    [
        ("", False),
        ("`define Z\n", False),
        ("`undef Z\n", False),
        ("`ifdef Z\n`define X\n`endif\n", True),
        ("`undef X\n", True),
        ("`undefineall\n", True),
        ('`include "gone.svh"\n', True),
        ('`include "here.svh"\n', True),
    ],
)
def test_a_macro_that_a_source_changes_excludes_nothing(
    tmp_path: Path, between: str, listed: bool
) -> None:
    """The two files may then be read with another X: a real crossing."""
    files = {"m0.sv": _M0 + between, "m1.sv": _M1, "top.sv": _CHIP}
    if "here" in between:
        files["here.svh"] = "`undef X\n"
    _report, found = _build(tmp_path, files)
    assert bool(found["cdc_suspects"]) == listed


def test_a_launcher_that_is_not_excluded_keeps_the_row(tmp_path: Path) -> None:
    """A row names one of the registers behind its net, not all."""
    body = (
        _either(_FLOP.format("ca", "a", "d"), _FLOP.format("cb", "a", "d"))
        + _FLOP.format("ca", "b", "d")
        + "  logic n; assign n = a ^ b;\n"
        + _either("", _FLOP.format("cb", "q", "n"))
    )
    text = f"module top(input logic ca, cb, d, output logic q);\n  logic a, b;\n{body}endmodule\n"
    assert [row[:3] for row in _crossings(tmp_path, text)] == [("n", "ca", "cb")]


_CUT = {
    "header": "  case (1) 1:\n`ifdef X\n  dst u (.c(cb),\n`else\n  dst u (.c(ca),\n`endif\n"
    "    .d(a), .q(q)); endcase",
    "module": "  case (1) 1:\n`ifdef X\n  dst\n`else\n  other\n`endif\n"
    "  u (.c(cb), .d(a), .q(q)); endcase",
    "range": "  logic [\n`ifdef X\n 3\n`else\n 1\n`endif\n :0] v; assign q = b;",
}


@pytest.mark.parametrize(
    ("form", "named"), [("header", "cb (`ifdef X at t.sv:8)"), ("module", ""), ("range", "")]
)
def test_a_branch_that_is_not_followed_is_said(tmp_path: Path, form: str, named: str) -> None:
    """With the signals it names, not the port of a connection, nor constants."""
    report, _found = _build(tmp_path, {"t.sv": _TOP % _CUT[form]})
    (warning,) = [w for w in report.preproc_warnings if "both-branches" in w]
    said = f"crossings over signals of the skipped branches are not listed: {named};"
    assert (said in warning) == bool(named)
    assert ("crossings over" in warning) == bool(named)
    assert "\n" not in warning


def _tables(root: Path) -> list[list[tuple[Any, ...]]]:
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    nodes = sorted(
        (n, json.dumps(d, sort_keys=True, default=str)) for n, d in graph.nodes(data=True)
    )
    edges = sorted(
        (u, v, json.dumps(d, sort_keys=True, default=str)) for u, v, d in graph.edges(data=True)
    )
    clocks = store.load_summary("clock_domains")
    return [nodes, edges, [(clocks,), (store.load_summary("reset_domains"),)]]


@pytest.mark.parametrize("bounded", [True, False])
def test_update_is_a_build_when_a_branch_changes(
    tmp_path: Path, fixtures_dir: Path, bounded: bool
) -> None:
    """In the statement, around it, in the event, and in the macros of another file."""
    first = (fixtures_dir / "branch_in_statement" / "top.sv").read_text()
    steps = [
        {"top.sv": first.replace("      ^ a\n", "      ^ d\n")},
        {"top.sv": first.replace("`ifdef X", "`ifndef X")},
        {"m0.sv": _M0 + "`undef X\n"},
        {"m0.sv": _M0},
        {"here.svh": "`undef X\n"},
        {"here.svh": "// nothing\n"},
        {"top.sv": first, "m1.sv": _M1.replace("`ifdef X", "`ifdef Y")},
    ]
    root = tmp_path / "p"
    files = {"top.sv": first, "m0.sv": _M0, "m1.sv": _M1, "here.svh": "// nothing\n"}
    files["chip.sv"] = '`include "here.svh"\n' + _CHIP.replace("module top", "module chip")
    _build(root, files)
    for number, step in enumerate(steps):
        for name, text in step.items():
            (root / name).write_text(text)
        report = run_update(root, options=BuildOptions(bounded_link=bounded))
        assert report.build is not None
        fresh = tmp_path / f"fresh{number}"
        shutil.copytree(root, fresh, ignore=shutil.ignore_patterns(".hdl-kgraph"))
        run_build(fresh)
        assert _tables(root) == _tables(fresh)


def test_both_builders_read_the_fixture_alike(tmp_path: Path, fixtures_dir: Path) -> None:
    text = (fixtures_dir / "branch_in_statement" / "top.sv").read_text()
    _report, found = _build(tmp_path, {"top.sv": text})
    rows = sorted(
        (s["reader_id"].split("process:")[1].split(".")[0], s.get("only_with"))
        for s in found["cdc_suspects"]
    )
    assert rows == [
        ("cap", _X),
        ("clock", _X),
        ("condition", None),
        ("operand", None),
        ("single", None),
    ]
    store = SqliteStore(default_db_path(tmp_path))
    with store._connect() as conn:
        assert json.loads(json.dumps(clock_summary_sql(conn))) == json.loads(json.dumps(found))
