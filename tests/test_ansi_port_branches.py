"""An ANSI port continues no port of another `` `ifdef `` branch (#488).

With no defines every branch is parsed. A port without a direction took that of
the port before it, even of one in a branch a compile without defines skips: an
input read as an output (false lint), or an output as an input, which hid the
crossing on a vector the instance connects to it by a bit. Type and direction
now come from the port that the compile reading the later one has before it.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.graph.lint import run_checks
from hdl_kgraph.parser.preprocessor import BranchTest, LineOrigin, same_compile
from hdl_kgraph.pipeline import (
    PORT_DECLS_META,
    PORT_DECLS_READING,
    BuildOptions,
    default_db_path,
    run_build,
    run_update,
)
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "ansi_port_branches"


def _build(root: Path, src: Path, *defines: str) -> Any:
    """Build a copy of *src* and check both summary builders agree on it."""
    root.mkdir()
    shutil.copy(src, root / src.name)
    if src.name == "forms.sv":
        shutil.copy(src.parent / "debug_ports.svh", root)
    report = run_build(root, options=BuildOptions(defines=dict.fromkeys(defines, "")))
    assert report.preproc_warnings == []  # no fallback
    store = SqliteStore(default_db_path(root))
    graph, files, _meta = store.load()
    # A header no branch includes is parsed on its own, and is no unit.
    assert [f.parse_error_count for f in files if f.path == src.name] == [0]
    with store._connect() as conn:
        assert clock_summary_sql(conn) == summary.clock_summary(graph)
    return graph


def _ports(graph: Any) -> dict[str, tuple[object, object]]:
    """``module.port -> (direction, type_text)``, by index in each module."""
    ports = [d for _, d in graph.nodes(data=True) if d["kind"] is NodeKind.PORT]
    ports.sort(key=lambda d: (d["qualified_name"].split(".")[0], d["attrs"]["index"]))
    return {
        d["qualified_name"]: (d["attrs"].get("direction"), d["attrs"].get("type_text"))
        for d in ports
    }


# -- the parser ------------------------------------------------------------------

_IN, _OUT = ("input", "input logic"), ("output", "output logic [1:0]")

#: forms.sv with no defines: each port's direction and type.
_FORMS: dict[str, dict[str, tuple[str, str]]] = {
    "plain": {
        "a": ("input", "input logic [7:0]"),
        "dbg0": ("output", "output logic"),
        "dbg1": ("output", "output logic"),
        "b": ("input", "input logic [7:0]"),
    },
    "chain": {
        "a": _IN,
        "f": _OUT,
        "g": _IN,
        "h": ("inout", "inout wire [3:0]"),
        "b": ("inout", "inout wire [3:0]"),
    },
    "chain_ifndef": {"a": _IN, "f": _OUT, "g": _IN, "b": _OUT},
    "nested": {
        "a": _IN,
        "d0": _OUT,
        "t": ("inout", "inout wire"),
        "u": ("input", "input logic [2:0]"),
        "d1": ("input", "input logic [2:0]"),
        "b": _IN,
    },
    "again": {
        "a": _IN,
        "d0": _OUT,
        "s": ("input", "input logic [2:0]"),
        "d1": _OUT,
        "b": ("input", "input logic [2:0]"),
    },
    "typed": {
        "a": ("input", "input logic [7:0]"),
        "d": ("output", "output logic"),
        "b": ("input", "logic [1:0]"),
        "c": ("input", "logic [1:0]"),
    },
    "expression": {"a": _IN, "d": _OUT, "b": _IN},
    "one_line": {"a": _IN, "f": _OUT, "g": _IN, "h": _IN, "b": _IN},
    "included": {
        "a": _IN,
        "i0": ("inout", "inout wire [2:0]"),
        "i1": ("inout", "inout wire [2:0]"),
        "b": _IN,
    },
}


def test_each_port_continues_the_one_before_it_in_its_compile(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    ports = _ports(_build(tmp_path / "both", fixtures_dir / _DIR / "forms.sv"))
    expected = {f"{m}.{p}": v for m, ps in _FORMS.items() for p, v in ps.items()}
    assert ports == expected
    # Port order and index are those of the text, as before.
    assert [p for p in ports if p.startswith("chain.")] == [f"chain.{p}" for p in "afghb"]


@pytest.mark.parametrize(
    "defines", [["UNRELATED"], ["DBG"], ["FPGA"], ["ASIC"], ["FPGA", "DBG"], ["DBG", "TRACE"]]
)
def test_a_build_with_the_defines_of_a_branch_agrees(
    tmp_path: Path, fixtures_dir: Path, defines: list[str]
) -> None:
    """Every port of the both-branches build reads as in the compile of its
    branch, and an unconditional one as in the compile without defines."""
    src = fixtures_dir / _DIR / "forms.sv"
    both, select = _build(tmp_path / "both", src), _build(tmp_path / "select", src, *defines)
    skipped = {
        d["qualified_name"]
        for _, d in both.nodes(data=True)
        if d["kind"] is NodeKind.PORT and d["attrs"].get("conditional")
    }
    alternatives, compiled = _ports(both), _ports(select)
    # What the defines select, and a compile without them skips (not d1 of
    # `nested` with TRACE: it is there without, too).
    own = {
        "UNRELATED": set(alternatives) - skipped,
        "DBG": {n for n in compiled if n.split(".")[1] in ("dbg0", "dbg1", "d0", "d1", "i0", "i1")},
        "FPGA": {"chain.f", "chain_ifndef.g", "one_line.f"},
        "ASIC": {"chain.g", "one_line.g"},
        "FPGA DBG": {"expression.d"},
        "DBG TRACE": {"nested.t"},
    }[" ".join(defines)]
    assert own and own <= set(compiled)
    assert (defines == ["UNRELATED"]) or own <= skipped
    assert {n: compiled[n] for n in own} == {n: alternatives[n] for n in own}


def test_a_list_that_starts_in_a_skipped_branch_reads_as_with_its_macro(tmp_path: Path) -> None:
    """Without the macro `b` has nothing to continue: no compile does that, so
    it stays what it was, the output of the compile with it."""
    text = "module m (\n`ifdef DBG\n  output logic [1:0] a,\n`endif\n  b\n);\nendmodule\n"
    (tmp_path / "m.sv").write_text(text)
    run_build(tmp_path)
    graph, _files, _meta = SqliteStore(default_db_path(tmp_path)).load()
    assert _ports(graph) == {"m.a": _OUT, "m.b": _OUT}


def test_an_expression_is_the_same_condition_when_written_the_same() -> None:
    on, off = BranchTest("(A || B)", True, False), BranchTest("(A || B)", False, False)
    assert same_compile([on], [on]) and same_compile([], [off])
    assert not same_compile([on], [off]) and not same_compile([], [on])
    # Decided by a macro the text defines: only what it is there counts.
    assert same_compile([BranchTest("", True, True)], [BranchTest("", False, False)])


def test_a_line_without_columns_is_in_one_branch() -> None:
    tests = (BranchTest("A", True, False),)
    assert LineOrigin("t.sv", 1, branches=tests).branches_at(5) == tests
    assert LineOrigin("t.sv", 1).branches_at(0) == ()


# -- lint and crossings --------------------------------------------------------------

_SKIPPED = "`ifdef DBG\n  {} logic dbg,\n`endif\n"


def _variant(tmp_path: Path, src: Path, direction: str, control: bool) -> Path:
    """*src*, or its control without the skipped branch."""
    text, branch = src.read_text(), _SKIPPED.format(direction)
    assert text.count(branch) == 1
    copy = tmp_path / "in" / src.name
    copy.parent.mkdir()
    copy.write_text(text.replace(branch, "") if control else text)
    return copy


@pytest.mark.parametrize("control", [False, True], ids=["skipped-branch", "control"])
def test_an_input_behind_a_skipped_output_is_not_linted(
    tmp_path: Path, fixtures_dir: Path, control: bool
) -> None:
    src = _variant(tmp_path, fixtures_dir / _DIR / "lint.sv", "output", control)
    graph = _build(tmp_path / "out", src)
    assert _ports(graph)["m.b"] == _IN
    # The skipped output itself has no driver in either branch.
    reported = {f.name for f in run_checks(graph, ["undriven-signal", "unread-signal"])}
    assert reported == (set() if control else {"m.dbg"})


@pytest.mark.parametrize("control", [False, True], ids=["skipped-branch", "control"])
def test_a_crossing_through_an_output_behind_a_skipped_input_is_listed(
    tmp_path: Path, fixtures_dir: Path, control: bool
) -> None:
    src = _variant(tmp_path, fixtures_dir / _DIR / "crossing.sv", "input", control)
    graph = _build(tmp_path / "out", src)
    assert _ports(graph)["m.q"] == ("output", "output logic")
    (entry,) = summary.clock_summary(graph)["cdc_suspects"]
    assert (entry["signal_name"], entry["synchronizer"]) == ("v", None)
    assert not [f.name for f in run_checks(graph) if f.name == "top.v"]


# -- update of a database built before ------------------------------------------------


@pytest.mark.parametrize(
    ("reading", "text", "reason"),
    [
        # `d` has the type of its own it always had, but x's direction.
        (
            "merged",
            "module a (input logic c,\n`ifdef D\n output logic x,\n`endif\n logic d);\nendmodule\n",
            "database predates typed continued ANSI ports",
        ),
        (
            "merged",
            "module a (input logic c, input_t d);\nendmodule\n",
            "database predates typed continued ANSI ports",
        ),
        (
            "inherited",
            "module a (input logic c);\nendmodule\n",
            "database predates ANSI ports continued per `ifdef branch",
        ),
    ],
    ids=["type-only", "type-named-like-a-direction", "since-482"],
)
def test_update_of_an_older_database_rebuilds_once(
    tmp_path: Path, reading: str, text: str, reason: str
) -> None:
    (tmp_path / "a.sv").write_text(text)
    db = run_build(tmp_path).db_path
    assert run_update(tmp_path).up_to_date
    SqliteStore(db).set_meta(PORT_DECLS_META, reading)
    assert run_update(tmp_path).full_rebuild_reason == reason
    assert SqliteStore(db).load_meta()[PORT_DECLS_META] == PORT_DECLS_READING
    assert run_update(tmp_path).up_to_date


def test_update_of_an_older_database_without_ports_stays_incremental(tmp_path: Path) -> None:
    (tmp_path / "p.sv").write_text("package p;\n  parameter A = 1;\nendpackage\n")
    db = run_build(tmp_path).db_path
    SqliteStore(db).set_meta(PORT_DECLS_META, "inherited")
    assert run_update(tmp_path).up_to_date
