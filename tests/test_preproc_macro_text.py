"""Which text a use of a macro stands for (#511).

With no defines, a `` `define `` or `` `undef `` in a branch that a compile without
defines skips replaced the macro's text for all code behind it. A flop clocked by
such a macro was read on the wrong clock, so its crossing was not listed. A use now
stands for the text that compile has; inside the skipped branch its own holds.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.parser.preprocessor import MacroTable, PreprocessedFile, Preprocessor
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage import ir_codec
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "preproc_macro_text"
_LISTED = "no_synchronizer"
_DEFINES = pytest.mark.parametrize("defines", [(), ("OTHER",)], ids=["none", "OTHER"])


def _verdicts(root: Path, *defines: str) -> dict[str, tuple[Any, float]]:
    """``module -> (synchronizer or why there is none, confidence)``."""
    report = run_build(root, options=BuildOptions(defines=dict.fromkeys(defines, "")))
    assert (report.preproc_warnings, report.parse_error_count) == ([], 0)
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return {
        entry["signal_id"].rpartition(":")[2].partition(".")[0]: (
            (entry["synchronizer"] or {}).get("kind") or entry["why"],
            entry["confidence"],
        )
        for entry in payload["cdc_suspects"]
    }


@_DEFINES
def test_the_text_of_a_skipped_branch_hides_no_crossing(
    tmp_path: Path, fixtures_dir: Path, defines: tuple[str, ...]
) -> None:
    shutil.copy(fixtures_dir / _DIR / "hidden.sv", tmp_path)
    modules = (
        "undefined_and_redefined",
        "redefined",
        "undefined",
        "default_first",
        "with_arguments",
        "through_another",
        "deep_branch",
    )
    assert _verdicts(tmp_path, *defines) == {
        **dict.fromkeys(modules, (_LISTED, 1.0)),
        "width": ("multi_bit_n_flop", 1.0),
    }


@_DEFINES
@pytest.mark.parametrize("name", ["files", "header"])
def test_a_skipped_branch_of_another_file(
    tmp_path: Path, fixtures_dir: Path, name: str, defines: tuple[str, ...]
) -> None:
    shutil.copytree(fixtures_dir / _DIR / name, tmp_path, dirs_exist_ok=True)
    assert _verdicts(tmp_path, *defines) == {"top": (_LISTED, 1.0)}


@_DEFINES
def test_what_stays(tmp_path: Path, fixtures_dir: Path, defines: tuple[str, ...]) -> None:
    shutil.copy(fixtures_dir / _DIR / "same.sv", tmp_path)
    if defines:  # then CLK_4 has no text: no build but one with FPGA has it
        text = (tmp_path / "same.sv").read_text()
        (tmp_path / "same.sv").write_text(text.replace("posedge `CLK_4", "posedge clk_a"))
    assert _verdicts(tmp_path, *defines) == dict.fromkeys(
        ["selected_last", "no_conditional", "set_again"], (_LISTED, 1.0)
    )


# -- the preprocessor output ---------------------------------------------------------


def _preprocess(
    tmp_path: Path, text: str, macros: MacroTable | None = None, mode: str = "both"
) -> PreprocessedFile:
    path = tmp_path / "unit.sv"
    path.write_text(text)
    pre = Preprocessor(
        base=tmp_path,
        macros=MacroTable() if macros is None else macros,
        branch_mode="both" if mode == "both" else "select",
    )
    return pre.preprocess(path)


def _words(pp: PreprocessedFile) -> str:
    """The text in one line, what a compile without defines skips in brackets."""
    lines = zip(pp.text.splitlines(), pp.line_map, strict=False)
    return " ".join(
        f"[{text.strip()}]" if origin.ambiguous else text.strip()
        for text, origin in lines
        if text.strip()
    )


_ONE = "`define A one\n"
_FAST = "`ifdef FAST\n`define A fast\n"

_CASES = {
    "after": (_ONE + _FAST + "`endif\n`A\n", "one"),
    "inside": (_ONE + _FAST + "`A\n`endif\n`A\n", "[fast] one"),
    "inside_before": (_ONE + "`ifdef FAST\n`A\n`define A fast\n`endif\n`A\n", "[one] one"),
    "inside_undef": (_ONE + "`ifdef FAST\n`undef A\n`A\n`endif\n`A\n", "[`A] one"),
    "other_branch": (_ONE + _FAST + "`else\n`A\n`endif\n", "one"),
    "next_skipped_branch": (_ONE + _FAST + "`elsif SLOW\n`A\n`endif\n", "[one]"),
    "same_test_again": (_ONE + _FAST + "`endif\n`ifdef FAST\n`A\n`endif\n", "[one]"),
    # Behind an inner branch the text of the outer one holds again.
    "outer_after_inner": (
        _ONE + _FAST + "`ifdef X\n`define A x\n`A\n`endif\n`A\n`endif\n`A\n",
        "[x] [fast] one",
    ),
    "outer_undef_after_inner": (
        _ONE + "`ifdef FAST\n`undef A\n`ifdef X\n`define A x\n`endif\n`A\n`endif\n`A\n",
        "[`A] one",
    ),
    "selected_inside_skipped": (
        _ONE + "`ifdef FAST\n`ifndef X\n`define A fast\n`endif\n`A\n`endif\n`A\n",
        "[fast] one",
    ),
    # Selected code sets it for all.
    "set_again": (_ONE + _FAST + "`endif\n`define A two\n`A\n", "two"),
    "undef_after": (_ONE + _FAST + "`endif\n`undef A\n`A\n", "`A"),
    "undef_then_skipped": (_ONE + "`undef A\n" + _FAST + "`endif\n`A\n", "fast"),
    # Only skipped branches define it: the last text, as nothing else is known.
    "only_skipped": (_FAST + "`endif\n`A\n", "fast"),
    "only_skipped_twice": (_FAST + "`elsif SLOW\n`define A slow\n`endif\n`A\n", "slow"),
    "only_skipped_undef": (_FAST + "`undef A\n`endif\n`A\n", "`A"),
    # Arguments, and a macro in the text of another.
    "arguments": (
        "`define A(x) one_``x\n`ifdef FAST\n`define A(x, y) fast_``x``y\n`A(1, 2)\n`endif\n`A(3)\n",
        "[fast_12] one_3",
    ),
    "object_and_function": (_ONE + "`ifdef FAST\n`define A(x) x\n`endif\n`A (3)\n", "one (3)"),
    "nested_use": (
        _ONE + "`define B <`A>\n`ifdef FAST\n`define A fast\n`B\n`endif\n`B\n",
        "[<fast>] <one>",
    ),
    # A text that holds a directive (#433).
    "directive_text": (
        "`define A `ifdef FAST\n`ifdef X\n`define A `ifndef FAST\n`endif\n"
        "`A\nyes\n`else\nno\n`endif\n",
        "[yes] no",
    ),
    "directive_text_skipped": (
        _ONE + "`ifdef X\n`define A `ifdef FAST\n`endif\n`A\n",
        "one",
    ),
    "directive_text_kept": (
        "`define A `ifdef FAST\n`ifdef X\n`define A one\n`endif\n`A\nyes\n`endif\n",
        "[yes]",
    ),
    "directive_text_of_the_outer": (
        "`ifdef X\n`define A `ifdef FAST\n`ifdef Y\n`define A one\n`endif\n"
        "`A\nyes\n`endif\n`endif\n",
        "[yes]",
    ),
    "include_name": (
        '`define A "one.svh"\n`ifdef FAST\n`define A "fast.svh"\n`endif\n`include `A\n',
        "from_one",
    ),
}


@pytest.mark.parametrize("case", _CASES)
def test_the_text_of_a_use(tmp_path: Path, case: str) -> None:
    (tmp_path / "one.svh").write_text("from_one\n")
    (tmp_path / "fast.svh").write_text("from_fast\n")
    text, expected = _CASES[case]
    pp = _preprocess(tmp_path, text)
    assert (_words(pp), pp.warnings) == (expected, [])


@pytest.mark.parametrize("case", [c for c in _CASES if not c.startswith(("only", "undef_then"))])
def test_full_confidence_is_what_a_compile_without_defines_reads(tmp_path: Path, case: str) -> None:
    (tmp_path / "one.svh").write_text("from_one\n")
    text, _ = _CASES[case]
    kept = [w for w in _words(_preprocess(tmp_path, text)).split() if w[0] != "["]
    assert kept == _words(_preprocess(tmp_path, text, mode="select")).split()


def test_the_use_points_at_the_definition_it_reads(tmp_path: Path) -> None:
    (tmp_path / "t.sv").write_text(
        "`define W 1\n`ifdef FAST\n`define W 2\n`endif\n"
        "module t;\n  localparam A = `W;\nendmodule\n"
    )
    run_build(tmp_path)
    graph, _files, _meta = SqliteStore(default_db_path(tmp_path)).load()
    used = [
        (graph.nodes[v]["name"], graph.nodes[v]["line_span"][0])
        for _u, v, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.USES_MACRO
    ]
    assert used == [("W", 1)]


# -- the table across files ----------------------------------------------------------


def _body(table: MacroTable, name: str) -> str | None:
    macro = table.get(name)
    return None if macro is None else macro.body


def test_the_table_carries_both_texts(tmp_path: Path) -> None:
    """To the next file, into a copy, back to before a unit (which a fallback
    starts from), and through the stored events."""
    table = MacroTable()
    first = _preprocess(
        tmp_path,
        _ONE + _FAST + "`endif\n`define B one\n`ifdef FAST\n`undef B\n`define C fast\n`endif\n",
        table,
    )
    names = ("A", "B", "C", "D")
    texts = ["one", "one", "fast", None]
    tested = [True, None, False, False]

    def state(table: MacroTable) -> tuple[list[str | None], list[bool | None]]:
        return [_body(table, n) for n in names], [table.tested(n) for n in names]

    assert state(table) == (texts, tested)
    assert state(table.copy()) == (texts, tested)
    second = _preprocess(
        tmp_path,
        "`undef A\n`define B two\n`define C two\n"
        "`ifdef FAST\n`define D fast\n`define B x\n`endif\n",
        table,
    )
    assert state(table) == ([None, "two", "two", "fast"], [False, True, True, False])
    assert state(table.before(second)) == (texts, tested)
    replayed = MacroTable()
    for event in ir_codec.macro_events_from_json(ir_codec.macro_events_to_json(first.macro_events)):
        replayed.apply(event)
    assert state(replayed) == (texts, tested)


def test_the_recorded_state_says_what_a_use_depends_on(tmp_path: Path) -> None:
    """`update` parses a unit again if a macro it uses has another text now
    (#446), also when a skipped branch of the unit sets it."""

    def deps(text: str, *earlier: str) -> tuple[str, MacroTable]:
        table = MacroTable()
        for config in earlier:
            _preprocess(tmp_path, config, table)
        start = table.copy()
        return _preprocess(tmp_path, text, table).macro_deps_json(), start

    def now(*earlier: str) -> MacroTable:
        return deps("", *earlier)[1]

    # The text a use has, not the last one.
    recorded, start = deps("`A\n", _ONE)
    assert start.stale_dependency(recorded) is None
    # Another one in a skipped branch leaves the text, but it is no longer certain which
    # bits an index with it takes (#664).
    assert now(_ONE + _FAST + "`endif\n").stale_dependency(recorded) == "`A changed"
    assert now(_ONE + "`ifdef FAST\n" + _ONE + "`endif\n").stale_dependency(recorded) is None
    assert now("`define A two\n").stale_dependency(recorded) == "`A changed"
    # Its own skipped branch sets it: the earlier text holds behind that.
    own = _FAST + "`endif\n`A\n"
    recorded, start = deps(own, _ONE)
    assert start.stale_dependency(recorded) is None
    assert now("`define A two\n").stale_dependency(recorded) == "`A changed"
    assert now().stale_dependency(recorded) == "`A no longer defined"
    # No earlier text: its own is used, until an earlier file has one, and also
    # if that is the very text a skipped branch of an earlier file had.
    recorded, start = deps(own)
    assert start.stale_dependency(recorded) is None
    assert now(_ONE).stale_dependency(recorded) == "`A now defined"
    recorded, _ = deps(own, "`ifdef X\n`define A one\n`endif\n")
    assert now("`ifndef X\n`define A one\n`endif\n").stale_dependency(recorded) is not None
    # A use inside the branch that sets it, or behind its own, depends on none.
    for text in (_FAST + "`A\n`endif\n", _ONE + "`A\n", _FAST + "`endif\n" + _ONE + "`A\n"):
        assert "A" not in json.loads(deps(text)[0])["expanded"]
