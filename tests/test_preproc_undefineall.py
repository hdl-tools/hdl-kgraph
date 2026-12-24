"""#538: `` `undefineall `` undefines every macro that the sources define.

It was left to the parser, so the macros stayed defined, the wrong branch was
read, and a crossing in the other one was not listed, with no warning. The
macros of the command line stay (a decision: tools differ).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.parser.preprocessor import MacroTable, PreprocessedFile, Preprocessor
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage import ir_codec
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_LINE = "`undefineall\n"


def _crossings(
    root: Path, *defines: str, options: BuildOptions | None = None
) -> list[tuple[str, float]]:
    run_build(root, options=options or BuildOptions(defines=dict.fromkeys(defines)))
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return [(e["signal_name"], e["confidence"]) for e in payload["cdc_suspects"]]


@pytest.mark.parametrize(
    ("place", "listed"),
    [
        ("`define ALT\n`undefineall\n", True),
        ("`define ALT\n`undef ALT\n", True),  # the control
        ("`define ALT\n", False),
        ("`define ALT\n`resetall\n", False),  # sets no macro back
        ("`define ALT\n// `undefineall\n", False),
        ("`undefineall\n`define ALT\n", False),
        ("`define ALT `undefineall\n", False),  # the text of ALT
        ("`define ALT\nwire w; `undefineall wire v;\n", True),
        ("`define ALT\n`define CLEAR `undefineall\n`CLEAR\n", True),
        ('`define ALT\n`include "clear.svh"\n', True),
    ],
)
def test_undefineall_selects_the_other_branch(
    tmp_path: Path, fixtures_dir: Path, place: str, listed: bool
) -> None:
    text = (fixtures_dir / "undefineall" / "top.sv").read_text()
    assert text.count(_LINE) == 1
    (tmp_path / "top.sv").write_text(text.replace(_LINE, place))
    (tmp_path / "clear.svh").write_text(_LINE)
    assert _crossings(tmp_path) == ([("a_q", 1.0)] if listed else [])


def test_undefineall_reaches_the_macros_of_earlier_files(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    for name in ("a_cfg.sv", "top.sv"):
        shutil.copy(fixtures_dir / "undefineall" / name, tmp_path)
    assert _crossings(tmp_path) == [("a_q", 1.0)]


@pytest.mark.parametrize(
    ("order", "listed"),
    [("a_cfg z_clear top", True), ("a_cfg top z_clear", False), ("z_clear a_cfg top", False)],
)
def test_undefineall_acts_in_filelist_order(
    tmp_path: Path, fixtures_dir: Path, order: str, listed: bool
) -> None:
    shutil.copy(fixtures_dir / "undefineall" / "a_cfg.sv", tmp_path)
    text = (fixtures_dir / "undefineall" / "top.sv").read_text()
    (tmp_path / "top.sv").write_text(text.replace(_LINE, ""))
    (tmp_path / "z_clear.sv").write_text(_LINE)
    (tmp_path / "files.f").write_text("".join(f"{name}.sv\n" for name in order.split()))
    options = BuildOptions(filelists=[tmp_path / "files.f"])
    assert _crossings(tmp_path, options=options) == ([("a_q", 1.0)] if listed else [])


def test_macros_of_the_command_line_stay(tmp_path: Path, fixtures_dir: Path) -> None:
    shutil.copy(fixtures_dir / "undefineall" / "top.sv", tmp_path)
    assert _crossings(tmp_path, "ALT") == []
    assert _crossings(tmp_path, "OTHER") == [("a_q", 1.0)]


def _preprocess(
    tmp_path: Path, text: str, *defines: str, macros: MacroTable | None = None
) -> PreprocessedFile:
    table = macros or MacroTable({d.partition("=")[0]: d.partition("=")[2] for d in defines})
    unit = tmp_path / "unit.sv"
    mode = "select" if table.options else "both"
    return Preprocessor(base=tmp_path, macros=table, branch_mode=mode).preprocess(unit, text)


def _words(pp: PreprocessedFile) -> list[tuple[str, bool]]:
    lines = pp.text.splitlines()
    return [
        (line.strip(), origin.ambiguous)
        for line, origin in zip(lines, pp.line_map, strict=True)
        if line.strip()
    ]


def test_a_redefined_command_line_macro_has_its_own_text_again(tmp_path: Path) -> None:
    text = "`define W 9\n`define X 1\n`undefineall\na `W;\nb `X;\n"
    assert _words(_preprocess(tmp_path, text, "W=4")) == [("a 4;", False), ("b `X;", False)]


def test_a_command_line_macro_that_was_undefined_stays_so(tmp_path: Path) -> None:
    text = "`undef W\n`undefineall\n`ifdef W\na;\n`else\nb;\n`endif\n"
    assert _words(_preprocess(tmp_path, text, "W=4")) == [("b;", False)]


def test_undefineall_of_a_skipped_branch_opens_the_names(tmp_path: Path) -> None:
    """As `` `undef `` of each name there: both sides of a later test are kept,
    and a use has the text a compile without defines gives it."""
    text = (
        "`define A 1\n`ifdef Q\n`undefineall\nin `A;\n`ifdef A\nx;\n`else\ny;\n`endif\n`endif\n"
        "out `A;\n`ifdef A\nz;\n`else\nw;\n`endif\n"
    )
    pp = _preprocess(tmp_path, text)
    expected = [("in `A;", True), ("x;", True), ("y;", True)]
    expected += [("out 1;", False), ("z;", False), ("w;", True)]
    assert _words(pp) == expected
    named = _preprocess(tmp_path, text.replace("`undefineall", "`undef A"))
    assert (pp.text, pp.line_map) == (named.text, named.line_map)


def test_undefineall_is_no_code_and_leaves_what_shares_its_line(tmp_path: Path) -> None:
    pp = _preprocess(tmp_path, "a; `undefineall b;\n`undefineall\n`undefineall // c\nd;\n")
    assert [line.split() for line in pp.text.splitlines()] == [["a;", "b;"], [], [], ["d;"]]
    assert [e.op for e in pp.macro_events] == ["undefineall"] * 3
    assert pp.macro_uses == []


def test_undefineall_is_one_event_that_a_replay_applies_to_any_table(tmp_path: Path) -> None:
    pp = _preprocess(tmp_path, "`undefineall\n`define NEW 1\n", macros=MacroTable({"OPT": "4"}))
    stored = ir_codec.macro_events_to_json(pp.macro_events)
    assert [(e.op, e.name) for e in pp.macro_events] == [("undefineall", ""), ("define", "NEW")]
    table = MacroTable({"OPT": "4"})
    _preprocess(tmp_path, "`define LATER 2\n`define OPT 5\n", macros=table)
    for event in ir_codec.macro_events_from_json(stored):
        table.apply(event)
    assert (table.defined("LATER"), table.defined("NEW")) == (False, True)
    assert (table.get("OPT") or pytest.fail("OPT is gone")).body == "4"


def test_macro_state_behind_undefineall_is_the_units_own(tmp_path: Path) -> None:
    """Nothing an earlier file defines shows behind it, but for whether a
    macro of the command line is still defined."""
    table = MacroTable({"OPT": "4", "SAME": "1"})
    _preprocess(tmp_path, "`define EARLY 1\n`define OPT 5\n", macros=table)
    text = "`ifdef FIRST\n`endif\n`undefineall\n`ifdef EARLY\n`endif\n`ifdef OPT\n`endif\n`OPT\n"
    pp = _preprocess(tmp_path, text + "`ifdef SAME\n`endif\n", macros=table)
    assert pp.macro_tests == {"FIRST": False, "OPT": True, "SAME": True}
    assert pp.macro_expands == {}
    deps = pp.macro_deps_json()
    later = MacroTable({"OPT": "4", "SAME": "1"})
    later.define(MacroTable({"EARLY": "2"}).options["EARLY"])
    assert later.stale_dependency(deps) is None
    later.undef("OPT")
    assert later.stale_dependency(deps) == "`OPT no longer defined"


def test_the_table_before_a_unit_with_undefineall(tmp_path: Path) -> None:
    """The select-mode fallback (#408) starts from it."""
    table = MacroTable()
    _preprocess(tmp_path, "`define A 1\n`ifdef Q\n`define B 2\n`endif\n", macros=table)
    before = table.copy()
    pp = _preprocess(tmp_path, "`undefineall\n`define A 3\n", macros=table)
    restored = table.before(pp)
    assert restored.plain == before.plain
    assert [restored.last(n) for n in "AB"] == [before.last(n) for n in "AB"]
