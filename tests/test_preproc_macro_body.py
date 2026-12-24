"""#433: directives in the text of a macro are read where the macro is used.

A macro whose text holds a conditional was expanded with the directives left
in the text and never read: every branch was kept, at full confidence, in
every mode, with no warning. A use of one is now read as if the macro's text
stood in its place.
"""

from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.parser.preprocessor import MacroTable, PreprocessedFile, Preprocessor
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "preproc_macro_body"

# (name, conditional): a conditional instance is the 0.6 both-branches one.
_U, _V, _W, _X = ("u", False), ("v", False), ("w", False), ("x", False)
_W_ALT, _X_ALT = ("w", True), ("x", True)

_NONE_A_B = {(): [_U, _V, _W_ALT], ("A",): [_V, _W], ("B",): [_U, _V]}
_EXPECTED: dict[str, dict[tuple[str, ...], list[tuple[str, bool]]]] = {
    # The control: the macro's text written in place of the use.
    "ctl": _NONE_A_B,
    "pick": _NONE_A_B,
    "ifndef": _NONE_A_B,
    "elsif": {(): [_U, _V, _W_ALT, _X_ALT], ("A",): [_V, _W], ("B",): [_V, _X]},
    # The tested name and the port from arguments; code behind the use.
    "args": _NONE_A_B,
    # A macro used in the branches, itself inside a macro without directives.
    "nested": _NONE_A_B,
    # Lines continued with `\`; B defines A between the definition and the use.
    # Without defines that branch is skipped, so A is not defined (#493).
    "multi": {(): [_U, _V, _W_ALT], ("A",): [_V, _W], ("B",): [_V, _W]},
    # Opened by the macro, closed by the source.
    "open": _NONE_A_B,
    # A `define and an `undef in the macro.
    "define": {(): [_V, _W, _X_ALT], ("A",): [_V, _W], ("B",): [_V, _W]},
    "include": {(): [_V, _W], ("A",): [_V, _W], ("B",): [_V]},
    # Behind // and in a block comment nothing is read, nor any line of it code.
    "comment": {(): [_V, _X_ALT], ("A",): [_V], ("B",): [_V, _X]},
}


@pytest.mark.parametrize(
    ("design", "defines"),
    [(design, defines) for design, rows in _EXPECTED.items() for defines in rows],
    ids=lambda value: value if isinstance(value, str) else "+".join(value) or "none",
)
def test_macro_body_directives_are_read_at_the_use(
    tmp_path: Path, fixtures_dir: Path, design: str, defines: tuple[str, ...]
) -> None:
    includes = design == "include"
    for name in (f"{design}.sv", *(["body.svh"] if includes else [])):
        shutil.copy(fixtures_dir / _DIR / name, tmp_path / name)
    options = BuildOptions(defines=dict.fromkeys(defines, "")) if defines else BuildOptions()
    report = run_build(tmp_path, options=options)
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    instances = {
        data["name"]: (data["file"], bool(data["attrs"].get("conditional")))
        for _, data in graph.nodes(data=True)
        if data["kind"] is NodeKind.INSTANCE
    }
    expected = _EXPECTED[design][defines]
    assert sorted((name, cond) for name, (_, cond) in instances.items()) == expected
    assert (report.preproc_warnings, report.parse_error_count) == ([], 0)
    # `ifdef B `else `include: with B the header is a file of its own.
    if includes and "B" not in defines:
        assert report.skipped == {"included": 1}
        assert instances["w"][0] == "body.svh"


def test_macro_body_conditional_in_the_cdc_report(tmp_path: Path, fixtures_dir: Path) -> None:
    """The crossing is unsynchronized without defines (before: both readers
    were kept at full confidence)."""
    shutil.copy(fixtures_dir / _DIR / "cdc.sv", tmp_path / "cdc.sv")
    for defines, unsynchronized in (({}, 1), ({"SYNC": ""}, 0)):
        run_build(tmp_path, options=BuildOptions(defines=defines))
        db = default_db_path(tmp_path)
        graph, _f, _m = SqliteStore(db).load()
        payload = summary.clock_summary(graph)
        with closing(sqlite3.connect(db)) as conn:
            assert clock_summary_sql(conn) == payload
        assert payload["unsynchronized_count"] == unsynchronized


# -- the preprocessor output -------------------------------------------------------


def _preprocess(
    tmp_path: Path, text: str, *defines: str, mode: str | None = None, depth: int = 64
) -> PreprocessedFile:
    path = tmp_path / "unit.sv"
    path.write_text(text)
    pre = Preprocessor(
        base=tmp_path,
        macros=MacroTable(dict.fromkeys(defines, "1")),
        branch_mode="select" if defines or mode == "select" else "both",
        max_expansion_depth=depth,
    )
    return pre.preprocess(path)


def _tokens(pp: PreprocessedFile) -> list[tuple[str, str, int, bool]]:
    """Every word of the output with where it comes from."""
    return [
        (word, origin.file, origin.line, origin.ambiguous)
        for origin, text in zip(pp.line_map, pp.text.splitlines(), strict=True)
        for word in text.split()
    ]


def _view(pp: PreprocessedFile, macros: set[str]) -> dict[str, object]:
    """What *pp* says, but for the uses and definitions of *macros*."""
    return {
        "tokens": _tokens(pp),
        "events": [
            (e.op, e.name, e.macro and (e.macro.body, e.macro.file, e.macro.line))
            for e in pp.macro_events
            if e.name not in macros
        ],
        "tests": pp.macro_tests,
        "includes": pp.includes,
        "warnings": pp.warnings,
        "ambiguous": pp.ambiguous_conditionals,
        "structural": pp.structural_conditionals,
    }


# (macro text, line using it as `M, that line with the text in its place)
_IN_PLACE = {
    "conditional": ("`ifdef A a; `else b; `endif", "x; `M y; // c"),
    "ifndef": ("`ifndef A a; `endif", "`M"),
    "elsif": ("`ifdef A a; `elsif B b; `else c; `endif", "x `M y"),
    "nested-conditional": ("`ifdef A `ifdef B ab; `else a; `endif `endif c;", "`M y"),
    "twice": ("`ifdef A a; `else b; `endif", "`M x `M"),
    "in-a-branch": ("`ifdef A a; `else b; `endif", "`ifndef Q `M `else x `endif y"),
    "opened": ("`ifdef A a;", "x `M y `else z"),
    "crossed": ("a; `else b;", "`ifndef Q x `M y `endif"),
    "closed": ("a; `endif b;", "`ifndef Q x `M y"),
    "argument-behind": ("x `ifdef", "`M A a; `else b; `endif"),
    "define": ("a; `define X new", "`M more"),
    "define-undef": ("`undef X `define A 2", "`M"),
    "undef": ("`X `undef X `X", "`X `M `X"),
    "include": ('a `include "h.svh" `H', "x `M y `H"),
    "include-angle": ("`ifdef A `include <h.svh> `endif", "x `M y"),
    "missing-include": ('`include "none.svh"', "x `M y"),
    "unmatched": ("`endif a", "x `M"),
    "no-name": ("`ifdef", "`M"),
    "unit": ("`ifdef A module p; `else module q; `endif", "`M"),
    "string": ('"`ifdef A" `ifdef A "a//" `endif', '`M "`endif"'),
    "undefineall": ("`undefineall `undef A", "`M `X"),
}


@pytest.mark.parametrize("defines", [(), ("A",), ("B",)], ids=["none", "A", "B"])
@pytest.mark.parametrize("case", _IN_PLACE)
def test_macro_text_reads_as_if_in_place(
    tmp_path: Path, case: str, defines: tuple[str, ...]
) -> None:
    """Same words from the same lines at the same confidence, same macros
    set, tested and included, same warnings; in both modes."""
    (tmp_path / "h.svh").write_text("`define H from_h\nh `X;\n")
    body, use = _IN_PLACE[case]
    head, tail = f"`define X old\n`define M {body}\n", "\nz `X;\n`ifdef A\nq;\n`endif\n"
    for mode in ("both", "select"):
        used = _preprocess(tmp_path, f"{head}{use}{tail}", *defines, mode=mode)
        there = _preprocess(tmp_path, f"{head}{use.replace('`M', body)}{tail}", *defines, mode=mode)
        assert _view(used, {"M"}) == _view(there, {"M"})
        assert "M" in {u.name for u in used.macro_uses if u.macro is not None}


def test_macro_text_lines_come_from_the_use(tmp_path: Path) -> None:
    """Each output line maps to the line of the use, whatever its own line in
    the macro's text; the alternative stands on lines of its own."""
    text = "`define M a; \\\n `ifdef A \\\n b; \\\n `else \\\n c; \\\n `endif d;\n\nx; `M y;\nz;\n"
    pp = _preprocess(tmp_path, text)
    assert _tokens(pp) == [
        ("x;", "unit.sv", 8, False),
        ("a;", "unit.sv", 8, False),
        ("b;", "unit.sv", 8, True),
        ("c;", "unit.sv", 8, False),
        ("d;", "unit.sv", 8, False),
        ("y;", "unit.sv", 8, False),
        ("z;", "unit.sv", 9, False),
    ]
    assert pp.ambiguous_conditionals == [("unit.sv", 8, "`ifdef A")]


def test_macro_text_is_read_with_the_macros_at_the_use(tmp_path: Path) -> None:
    text = "`define M `ifdef Q q; `else n; `endif\n`M\n`define Q\n`M\n`undef Q\n`M\n"
    pp = _preprocess(tmp_path, text, "A")
    assert [(word, line) for word, _, line, _ in _tokens(pp)] == [("n;", 2), ("q;", 4), ("n;", 6)]
    # The unit's own `define comes after the first test: that one is recorded.
    assert pp.macro_tests == {"Q": False}


def test_define_in_a_macro_text(tmp_path: Path) -> None:
    """Its text ends with its line: one of the macro's lines, else the source
    line, as if it stood there."""
    pp = _preprocess(
        tmp_path, "`define M(n, v) `define n v \\\n a;\n`M(P, 1) b;\n`P\n`define N `define R 1\n"
        "`N + 2 /* c\n d */ e;\n`R\n", "A"
    )  # fmt: skip
    assert [(e.name, e.macro and e.macro.body) for e in pp.macro_events] == [
        ("M", "`define n v \n a;"),
        ("P", "1"),
        ("N", "`define R 1"),
        ("R", "1 + 2"),
    ]
    assert " ".join(word for word, *_ in _tokens(pp)) == "a; b; 1 e; 1 + 2"
    assert [(d.name, d.line) for d in pp.macro_defs] == [("M", 1), ("P", 3), ("N", 5), ("R", 6)]
    assert pp.warnings == []


def test_macro_in_a_skipped_branch_is_not_read(tmp_path: Path) -> None:
    """As a compiler: an `endif in a macro does not end the skipping, while in
    both-branches mode the branch is kept, so its macros are read."""
    text = "`define DONE `endif\n`define N `define Q\n`ifdef A\na; `N\n`DONE\nb;\n"
    pp = _preprocess(tmp_path, text, "B")
    assert _tokens(pp) == []
    assert pp.warnings == ["unit.sv: unterminated `ifdef at end of file"]
    assert (pp.macro_tests, pp.macro_expands) == ({"A": False}, {})
    pp = _preprocess(tmp_path, text)
    assert _tokens(pp) == [("a;", "unit.sv", 4, True), ("b;", "unit.sv", 6, False)]
    assert pp.warnings == []


def test_nested_macros_and_arguments(tmp_path: Path) -> None:
    """A macro named by an argument, pasted together, taking its arguments
    from behind the outer one, or used in a branch, is read all the same."""
    head = "`define PICK(x) `ifdef A x``_a `else x``_n `endif\n"
    for line, defined, undefined in (
        ("`define W(m) < m >\n`W(`PICK(p))", "< p_a >", "< p_n >"),
        ("`define W(m) < `m(p) >\n`W(PICK)", "< p_a >", "< p_n >"),
        ("`define W(m) `P``m(p)\n`W(ICK)", "p_a", "p_n"),
        ("`define W `ifdef A `endif `PICK\n`W(p) y", "p_a y", "p_n y"),
        ("`define W `ifdef A `PICK(p) `else `PICK(q) `endif\n`W y", "p_a y", "q_n y"),
        # Not used: an argument the text drops.
        ("`define W(m) gone\n`W(`PICK(p)) y", "gone y", "gone y"),
        # A text that ends inside a string takes the rest of the line into it.
        (
            '`define W `ifdef A `endif "\n`W `undef A" `PICK(p)',
            '" `undef A" p_a',
            '" `undef A" p_n',
        ),
    ):
        for define, expected in (("A", defined), ("B", undefined)):
            pp = _preprocess(tmp_path, f"{head}{line}\n", define)
            assert pp.text.split() == expected.split(), line
            assert pp.warnings == []


def test_macro_text_recursion_is_bounded(tmp_path: Path) -> None:
    """A macro is not expanded inside its own text, and a chain stops at the
    depth limit with the warning any other expansion gets."""
    pp = _preprocess(tmp_path, "`define R a `ifdef A x `else `R `endif\n`R b `R\n", "B")
    assert pp.text.split() == ["a", "`R", "b", "a", "`R"]
    assert pp.warnings == []
    chain = "".join(f"`define C{n} `ifdef A `endif c{n} `C{n + 1}\n" for n in range(5))
    pp = _preprocess(tmp_path, f"{chain}`define C5 end\n`C0\n", "A", depth=3)
    assert pp.text.split()[:3] == ["c0", "c1", "c2"]
    assert pp.warnings == ["unit.sv:7: macro expansion depth limit at `C3"]


def test_macro_with_many_conditionals_stays_small(tmp_path: Path) -> None:
    """Macro text is padded to the column of its use, not to its own: the
    output grows with the text, not with its square."""
    uses = " ".join(["`P"] * 2000)
    head = f"`define P `ifdef A a; `else b; `endif\n`define M {uses}\n"
    pp = _preprocess(tmp_path, f"{head}  `M z;\n")
    assert [(word, alt) for word, _, _, alt in _tokens(pp)] == [
        *[("a;", True), ("b;", False)] * 2000,
        ("z;", False),
    ]
    assert len(pp.text) < 40_000


def test_lines_without_a_directive_in_their_macros_are_unchanged(tmp_path: Path) -> None:
    """Next to a macro that holds one: same text, spaces included."""
    text = 'a  `X(1,  2)  b ;  \n\t`Y // `X(3, 4) `P\n"`P" /* `P */ `Z\n`X(1\n'
    head = "`define X(p, q) p  +\\\n  q\n`define Y y  \n"
    plain = _preprocess(tmp_path, f"{head}\n{text}", "A")
    pick = _preprocess(tmp_path, f"{head}`define Q `ifdef A `endif\n{text}", "A")
    assert pick.text == plain.text
    assert (pick.warnings, pick.macro_expands) == (plain.warnings, plain.macro_expands)


def test_macro_behind_a_line_comment_stays_in_it(tmp_path: Path) -> None:
    """A text of several lines is not copied behind ``//``, where all but its
    first line would be code; no directive in it is read."""
    head = "`define L l1; \\\n l2;\n`define D(x) x \\\n `undef X \\\n `ifdef A\n`define X 1\n"
    text = '// `L z\na; // `D(1) z\n"//" `L\n// `X\nb `X;\n'
    pp = _preprocess(tmp_path, f"{head}{text}", "B")
    assert [line for line in pp.text.splitlines() if line] == [
        "// `L z",
        "a; // `D(1) z",
        '"//" l1; ',
        " l2;",
        "// 1",
        "b 1;",
    ]
    assert ([e.op for e in pp.macro_events], pp.macro_tests, pp.warnings) == (
        ["define"] * 3,
        {},
        [],
    )


def test_macro_dependencies_of_a_macro_text(tmp_path: Path) -> None:
    """#446: the names its conditionals test and the macros it uses are
    recorded, but for a skipped branch and for what the unit set itself."""
    pre = Preprocessor(base=tmp_path, macros=MacroTable({"A": "1"}))
    (tmp_path / "defs.sv").write_text(
        "`define M `ifdef A `define L `ifdef L `K `endif `else `ifdef N `endif `J `endif\n"
        "`define K `ifndef T k; `endif\n"
    )
    (tmp_path / "unit.sv").write_text("`M\n")
    pre.preprocess(tmp_path / "defs.sv")
    pp = pre.preprocess(tmp_path / "unit.sv")
    # The `define takes the rest of the line, the conditional stays open.
    assert pp.macro_tests == {"A": True}
    (tmp_path / "defs.sv").write_text(
        "`define M `ifdef A `undef L `ifndef L `K `endif `else `ifdef N `endif `J `endif\n"
        "`define K `ifndef T k; `endif\n"
    )
    pre = Preprocessor(base=tmp_path, macros=MacroTable({"A": "1"}))
    pre.preprocess(tmp_path / "defs.sv")
    pp = pre.preprocess(tmp_path / "unit.sv")
    assert pp.macro_tests == {"A": True, "T": False}
    assert set(pp.macro_expands) == {"M", "K"}


def test_select_twin_sees_the_macros_before_the_unit(tmp_path: Path) -> None:
    """#408: the table a unit is read again with knows which macros hold
    directives, also one the unit undefined or defined over."""
    pick = "`define M `ifdef Q q; `else n; `endif\n"
    for last in ("`undef M\n", "`define M 1\n"):
        pre = Preprocessor(base=tmp_path, branch_mode="both")
        (tmp_path / "defs.sv").write_text(pick)
        pre.preprocess(tmp_path / "defs.sv")
        (tmp_path / "unit.sv").write_text(f"`M\n{last}")
        pp = pre.preprocess(tmp_path / "unit.sv")
        assert pp.text.split() == ["q;", "n;"]
        twin = pre.selecting(pre.macros.before(pp))
        assert twin.preprocess(tmp_path / "unit.sv").text.split() == ["n;"]


def test_unit_opened_in_a_macro_branch_warns(tmp_path: Path) -> None:
    """#408: the check for a design unit that crosses a skipped branch reads
    the macro's text like source."""
    text = "`define HEAD `ifdef A module m(input a); `else module m; `endif\n`HEAD\nendmodule\n"
    pp = _preprocess(tmp_path, text)
    assert pp.structural_conditionals == [("unit.sv", 2, "`ifdef A")]
    (warning,) = pp.warnings
    assert warning.startswith("unit.sv:2: `ifdef A: both-branches mode keeps the `ifdef branch")


def test_header_a_macro_includes_is_read_in_its_includer(tmp_path: Path) -> None:
    """#443: a header named only in a macro's text, sorted before the file
    that uses the macro, is not parsed on its own first."""
    (tmp_path / "a_body.svh").write_text("  sub w (.a(a));\n")
    (tmp_path / "top.sv").write_text(
        '`define BODY `include "a_body.svh"\n'
        "module sub(input logic a);\nendmodule\n"
        "module top(input logic a);\n  `BODY\nendmodule\n"
    )
    report = run_build(tmp_path)
    assert (report.skipped, report.parse_error_count) == ({"included": 1}, 0)
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    assert "a_body.svh::instance:top.w" in graph
