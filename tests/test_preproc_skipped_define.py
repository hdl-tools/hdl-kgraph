"""#493: a macro that only a skipped branch defines is open for a test.

With no defines, a `` `define `` in a branch that a compile without defines
skips made the macro count as defined from there on: a later `` `ifndef `` on
it was settled as false, and the code such a compile reads was dropped.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.graph.lint import run_checks
from hdl_kgraph.parser.preprocessor import MacroTable, PreprocessedFile, Preprocessor
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage import ir_codec
from hdl_kgraph.storage.sqlite_store import SqliteStore

_DIR = "preproc_skipped_define"

# -- the issue's rows ---------------------------------------------------------------


def _crossings(
    tmp_path: Path, fixtures_dir: Path, names: list[str], *defines: str
) -> tuple[list[tuple[str, str, float]], list[str]]:
    """``(signal, reason, confidence)`` per listed crossing, and the names of
    the alternatives."""
    for name in names:
        shutil.copy(fixtures_dir / _DIR / name, tmp_path / name)
    report = run_build(tmp_path, options=BuildOptions(defines=dict.fromkeys(defines, "")))
    assert (report.preproc_warnings, report.parse_error_count) == ([], 0)
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    suspects = summary.clock_summary(graph)["cdc_suspects"]
    return (
        [(s["signal_name"], s["why"], s["confidence"]) for s in suspects],
        sorted(d["name"] for _, d in graph.nodes(data=True) if d["attrs"].get("conditional")),
    )


#: Design -> what is kept as an alternative: `assign q = ...;` of a skipped side.
_LISTED: dict[str, list[str]] = {
    "plain.sv": [],
    "b_top.sv": [],
    "else_side.sv": [],
    "wrong_side.sv": ["assign@9"],
    "file_guard.sv": [],
    "expression.sv": ["assign@8"],
    "chain.sv": ["assign@11", "assign@9"],
    "macro_text.sv": [],
    "from_header.sv": [],
}
#: The file that sets the macro, if it is another one.
_CONFIG = {"b_top.sv": ["a_cfg.sv"], "from_header.sv": ["cfg.svh"]}


@pytest.mark.parametrize("defines", [(), ("OTHER",)], ids=["none", "OTHER"])
@pytest.mark.parametrize("design", _LISTED)
def test_crossing_behind_a_skipped_define_is_listed(
    tmp_path: Path, fixtures_dir: Path, design: str, defines: tuple[str, ...]
) -> None:
    """At full confidence, as with an unrelated define; what a compile without
    defines skips is kept as an alternative."""
    assert _crossings(tmp_path, fixtures_dir, [design, *_CONFIG.get(design, [])], *defines) == (
        [("a_q", "no_synchronizer", 1.0)],
        [] if defines else _LISTED[design],
    )


@pytest.mark.parametrize("defines", [(), ("OTHER",)], ids=["none", "OTHER"])
def test_define_in_the_selected_branch_leaves_the_other_side(
    tmp_path: Path, fixtures_dir: Path, defines: tuple[str, ...]
) -> None:
    """A build with FAST has the crossing (#755); one with OTHER has not."""
    rows, _kept = _crossings(tmp_path, fixtures_dir, ["selected.sv"], *defines)
    assert rows == ([] if defines else [("a_q", "no_synchronizer", 0.6)])


def test_lint_reads_the_code_behind_a_skipped_define(tmp_path: Path, fixtures_dir: Path) -> None:
    """It said that `q` is never driven and `a_q` never read."""
    shutil.copy(fixtures_dir / _DIR / "plain.sv", tmp_path)
    run_build(tmp_path)
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    assert [f for f in run_checks(graph) if f.name in ("plain.q", "plain.a_q")] == []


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
    """The words of the output; one in brackets is an alternative."""
    return " ".join(
        f"[{word}]" if origin.ambiguous else word
        for origin, text in zip(pp.line_map, pp.text.splitlines(), strict=True)
        for word in text.split()
    )


_SKIPPED = "`ifdef FAST\n`define A 1\n`endif\n"
_TEST = "`ifdef A\nyes\n`else\nno\n`endif\n"

_CASES = {
    # Only a skipped branch defines it: both sides, the define-less one first.
    "skipped": (_SKIPPED + _TEST, "[yes] no"),
    "skipped-ifndef": (_SKIPPED + "`ifndef A\nno\n`else\nyes\n`endif\n", "no [yes]"),
    "skipped-else": ("`ifndef FAST\n`else\n`define A\n`endif\n" + _TEST, "[yes] no"),
    "skipped-elsif": ("`ifdef FAST\n`elsif SLOW\n`define A\n`endif\n" + _TEST, "[yes] no"),
    "nested": ("`ifdef FAST\n`ifndef X\n`define A\n`endif\n`endif\n" + _TEST, "[yes] no"),
    # Selected code settles it, before or after, whatever the skipped one does.
    "selected-after": (_SKIPPED + "`define A 2\n" + _TEST, "yes"),
    "selected-before": ("`define A 2\n" + _SKIPPED + _TEST, "yes"),
    # ... if every compile reads it (#755; test_preproc_open_define.py).
    "selected-else": ("`ifdef FAST\n`else\n`define A\n`endif\n" + _TEST, "yes [no]"),
    "selected-undef": (_SKIPPED + "`undef A\n" + _TEST, "[yes] no"),
    "skipped-both": ("`ifdef FAST\n`define A\n`undef A\n`endif\n" + _TEST, "[yes] no"),
    # The other way round: a skipped `undef leaves a compile without defines
    # its macro, so that side leads; both are kept, as one with FAST lacks it.
    "skipped-undef": ("`define A\n`ifdef FAST\n`undef A\n`endif\n" + _TEST, "yes [no]"),
    "skipped-redefine": ("`define A\n`ifdef FAST\n`undef A\n`define A 2\n`endif\n" + _TEST, "yes"),
    # A default: the ordinary one, and one whose macro a skipped branch sets.
    "default": ("`ifndef A\n`define A 8\n`endif\n`A\n" + _TEST, "8 yes"),
    "default-skipped": (_SKIPPED + "`ifndef A\n`define A 8\n`endif\n`A\n" + _TEST, "8 yes"),
    # Inside the branch that defines it (nothing else reads that), it is
    # defined, up to the end of the branch.
    "inside": ("`ifdef FAST\n`define A\n" + _TEST + "`endif\n", "[yes]"),
    "inside-guard": (
        "`ifdef FAST\n" + 2 * "`ifndef G\n`define G\nbody\n`endif\n" + "`endif\n",
        "[body]",
    ),
    "inside-undef": ("`define A\n`ifdef FAST\n`undef A\n" + _TEST + "`endif\n", "[yes] [no]"),
    "inside-inner": (
        "`ifdef FAST\n`ifdef X\n`define A\n`endif\n" + _TEST + "`endif\n",
        "[yes] [no]",
    ),
    "next-branch": ("`ifdef FAST\n`define A\n`elsif SLOW\n" + _TEST + "`endif\n", "[yes] [no]"),
    "own-elsif": ("`ifdef FAST\n`define A\n`elsif A\nyes\n`else\nno\n`endif\n", "[yes] no"),
    # In an expression: open, unless another name decides.
    "and": (_SKIPPED + "`ifdef (A && B)\nyes\n`else\nno\n`endif\n", "[yes] no"),
    "or": (_SKIPPED + "`ifdef (A || B)\nyes\n`else\nno\n`endif\n", "[yes] no"),
    "not": (_SKIPPED + "`ifdef (!A)\nno\n`else\nyes\n`endif\n", "no [yes]"),
    "decided": (_SKIPPED + "`define B\n`ifdef (A || B)\nyes\n`else\nno\n`endif\n", "yes"),
    "undefined-or": (
        "`define A\n`ifdef FAST\n`undef A\n`endif\n`ifdef (A || B)\nyes\n`else\nno\n`endif\n",
        "yes [no]",
    ),
    # A use finds the text where only a skipped branch defines it, but the one a
    # compile without defines has, if any (#511; `test_preproc_macro_text.py`).
    "use": (_SKIPPED + "`A\n", "1"),
    "use-replaced": ("`define A 2\n" + _SKIPPED + "`A\n", "2"),
}


@pytest.mark.parametrize("case", _CASES)
def test_tests_of_a_macro_from_a_skipped_branch(tmp_path: Path, case: str) -> None:
    text, expected = _CASES[case]
    pp = _preprocess(tmp_path, text)
    assert (_words(pp), pp.warnings) == (expected, [])


@pytest.mark.parametrize("case", [c for c in _CASES if not c.startswith("use")])
def test_full_confidence_is_what_a_compile_without_defines_reads(tmp_path: Path, case: str) -> None:
    text, _ = _CASES[case]
    kept = [w for w in _words(_preprocess(tmp_path, text)).split() if w[0] != "["]
    assert kept == _words(_preprocess(tmp_path, text, mode="select")).split()


def test_guarded_header_of_a_skipped_and_a_selected_place(tmp_path: Path) -> None:
    """The selected place reads it, whichever comes first; a second time in
    one branch, or behind the selected one, it is empty."""
    (tmp_path / "h.svh").write_text("`ifndef H\n`define H\nbody\n`endif\n")
    skipped, selected = '`ifdef FAST\n`include "h.svh"\n`endif\n', '`include "h.svh"\n'
    for text, expected in (
        (skipped + selected, "[body] body"),
        (selected + skipped, "body"),
        (selected + selected, "body"),
        (skipped + selected + skipped, "[body] body"),
        (f"`ifdef FAST\n{selected}{selected}`endif\n", "[body]"),
    ):
        assert _words(_preprocess(tmp_path, text)) == expected


def test_macro_from_a_skipped_branch_of_an_earlier_file(tmp_path: Path) -> None:
    """The shared table carries the mark, and a copy and the table before the
    unit (which a fallback starts from) do too."""
    table = MacroTable()
    first = _preprocess(tmp_path, _SKIPPED + "`define B\n`ifdef FAST\n`undef B\n`endif\n", table)
    assert [table.tested(name) for name in ("A", "B", "C")] == [False, None, False]
    assert [table.copy().tested(name) for name in ("A", "B")] == [False, None]
    second = _preprocess(tmp_path, "`define A\n`define B\n`undef C\n" + _TEST, table)
    assert _words(second) == "yes"
    assert [table.tested(name) for name in ("A", "B")] == [True, True]
    before = table.before(second)
    assert [(before.defined(n), before.tested(n)) for n in ("A", "B")] == [
        (True, False),
        (False, None),
    ]
    # Replaying the stored events gives the same table.
    replayed = MacroTable()
    stored = ir_codec.macro_events_to_json(first.macro_events)
    for event in ir_codec.macro_events_from_json(stored):
        replayed.apply(event)
    assert [(replayed.defined(n), replayed.tested(n)) for n in ("A", "B")] == [
        (True, False),
        (False, None),
    ]
    # Only the events of a skipped branch say so. The last one: B is open (#755).
    events = json.loads(stored)
    assert [event.get("skipped") for event in events] == [True, None, True, None]
    assert (events[-1]["op"], events[-1]["names"]) == ("open", ["B"])


def test_recorded_state_of_a_macro_a_skipped_branch_sets(tmp_path: Path) -> None:
    """A unit's test depends on the files before it although a skipped branch
    of its own sets the macro first (#446)."""
    deps = _preprocess(tmp_path, _SKIPPED + _TEST).macro_deps_json()
    assert json.loads(deps)["tested"] == {"FAST": False, "A": False}
    table = MacroTable()
    assert table.stale_dependency(deps) is None
    _preprocess(tmp_path, _SKIPPED, table)  # still open: the test reads the same
    assert table.stale_dependency(deps) is None
    _preprocess(tmp_path, "`define A 1\n", table)
    assert table.stale_dependency(deps) == "`A now defined"

    deps = _preprocess(tmp_path, _TEST, table).macro_deps_json()
    assert json.loads(deps)["tested"] == {"A": True}
    _preprocess(tmp_path, "`ifdef FAST\n`undef A\n`endif\n", table)
    assert table.stale_dependency(deps) == "`A changed"
    deps = _preprocess(tmp_path, _TEST, table).macro_deps_json()
    assert json.loads(deps)["tested"] == {"A": None}
    assert table.stale_dependency(deps) is None
    _preprocess(tmp_path, "`undef A\n" + _SKIPPED, table)
    assert table.stale_dependency(deps) == "`A no longer defined"
    # Set in selected code, or tested in the branch that set it: its own.
    for text in ("`define A\n" + _TEST, "`ifdef FAST\n`define A\n" + _TEST + "`endif\n"):
        assert "A" not in _preprocess(tmp_path, text).macro_tests
