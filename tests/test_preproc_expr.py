"""#453: `ifdef, `ifndef and `elsif take an expression over macro names.

IEEE 1800-2023 22.6 allows a parenthesised expression where a macro name
stands. It was never read: the `else branch was used whatever was defined,
`elsif said nothing, and `ifndef left the expression in the output.
"""

from __future__ import annotations

import itertools
import shutil
import sqlite3
from collections.abc import Callable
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

_DIR = "preproc_expr"

# (name, conditional): a conditional instance is the 0.6 both-branches one.
_U, _V, _W, _Z_ALT = ("u", False), ("v", False), ("w", False), ("z", True)
_U_ALT, _W_ALT = ("u", True), ("w", True)


def _instances(
    root: Path, defines: tuple[str, ...]
) -> tuple[list[tuple[str, bool]], list[str], int]:
    options = BuildOptions(defines=dict.fromkeys(defines, "")) if defines else BuildOptions()
    report = run_build(root, options=options)
    graph, _f, _m = SqliteStore(default_db_path(root)).load()
    instances = sorted(
        (data["name"], bool(data["attrs"].get("conditional")))
        for _, data in graph.nodes(data=True)
        if data["kind"] is NodeKind.INSTANCE
    )
    return instances, report.preproc_warnings, report.parse_error_count


# -- the issue's rows ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("condition", "defines", "expected"),
    [
        ("`ifdef (A && B)", ("A", "B"), [_W]),
        ("`ifdef (A && B)", ("A",), [_U]),
        ("`ifdef (A && B)", ("B",), [_U]),
        ("`ifdef (A || B)", ("B",), [_W]),
        ("`ifdef (!A)", ("B",), [_W]),
        ("`ifdef (A)", ("A",), [_W]),
        ("`ifdef (A)", ("B",), [_U]),
        ("`ifdef (A -> B)", ("C",), [_W]),
        ("`ifdef (A -> B)", ("A",), [_U]),
        ("`ifdef (A <-> B)", ("C",), [_W]),
        ("`ifdef (A <-> B)", ("B",), [_U]),
        ("`ifndef (A && B)", ("A",), [_W]),
        ("`ifndef (A && B)", ("A", "B"), [_U]),
        # Both-branches mode: the side of a compile without defines leads.
        ("`ifdef (A && B)", (), [_U, _W_ALT]),
        ("`ifdef (A)", (), [_U, _W_ALT]),
        ("`ifdef (!A)", (), [_U_ALT, _W]),
        ("`ifndef (A && B)", (), [_U_ALT, _W]),
        ("`ifdef ((A || B) && !(C <-> D))", ("A", "C"), [_W]),
        ("`ifdef ((A || B) && !(C <-> D))", ("A", "C", "D"), [_U]),
    ],
)
def test_expression_picks_the_branch(
    tmp_path: Path,
    fixtures_dir: Path,
    condition: str,
    defines: tuple[str, ...],
    expected: list[tuple[str, bool]],
) -> None:
    text = (fixtures_dir / _DIR / "pick.sv").read_text()
    assert "`ifdef (A && B)" in text
    (tmp_path / "pick.sv").write_text(text.replace("`ifdef (A && B)", condition))
    assert _instances(tmp_path, defines) == (expected, [], 0)


@pytest.mark.parametrize(
    ("design", "defines", "expected"),
    [
        ("elsif", ("A",), [_U]),
        ("elsif", ("A", "B"), [_W]),
        ("elsif", (), [_U, _W_ALT, _Z_ALT]),
        *(
            (design, defines, sorted([picked, *more]))
            for design, more in (("comment", []), ("lines", []), ("trailing", [_V]), ("body", [_V]))
            for defines, picked in ((("A", "B"), _W), (("A",), _U), (("B",), _U))
        ),
        ("comment", (), [_U, _W_ALT]),
        ("lines", (), [_U, _W_ALT]),
        ("trailing", (), [_U, _V, _W_ALT]),
        ("body", (), [_U, _V, _W_ALT]),
        ("guard", (), [_W]),
        ("guard", ("A",), [_W]),
        ("guard", ("NO_BODY",), []),
    ],
    ids=lambda value: "+".join(value) if value and isinstance(value, tuple) else None,
)
def test_expression_in_every_place(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    defines: tuple[str, ...],
    expected: list[tuple[str, bool]],
) -> None:
    """In an `elsif, among comments, over several lines, between code on one
    line, in a macro's text, and as an include guard."""
    for name in (f"{design}.sv", *(["guard.svh"] if design == "guard" else [])):
        shutil.copy(fixtures_dir / _DIR / name, tmp_path / name)
    assert _instances(tmp_path, defines) == (expected, [], 0)


def test_expression_in_the_cdc_report(tmp_path: Path, fixtures_dir: Path) -> None:
    shutil.copy(fixtures_dir / _DIR / "cdc.sv", tmp_path / "cdc.sv")
    for defines, unsynchronized in (
        ({}, 1),
        ({"SYNC": ""}, 0),
        ({"SYNC": "", "BYPASS": ""}, 1),
    ):
        run_build(tmp_path, options=BuildOptions(defines=defines))
        db = default_db_path(tmp_path)
        graph, _f, _m = SqliteStore(db).load()
        payload = summary.clock_summary(graph)
        with closing(sqlite3.connect(db)) as conn:
            assert clock_summary_sql(conn) == payload
        assert payload["unsynchronized_count"] == unsynchronized


# -- the preprocessor output --------------------------------------------------------


def _preprocess(tmp_path: Path, text: str, *defines: str, mode: str = "select") -> PreprocessedFile:
    path = tmp_path / "unit.sv"
    path.write_text(text)
    pre = Preprocessor(
        base=tmp_path,
        macros=MacroTable(dict.fromkeys(defines, "1")),
        branch_mode="both" if mode == "both" else "select",
    )
    return pre.preprocess(path)


def _tokens(pp: PreprocessedFile) -> list[tuple[str, int, bool]]:
    """Every word of the output, with its source line and ambiguity."""
    return [
        (word, origin.line, origin.ambiguous)
        for origin, text in zip(pp.line_map, pp.text.splitlines(), strict=True)
        for word in text.split()
    ]


_Value = Callable[[bool, bool, bool], bool]


@pytest.mark.parametrize(
    ("expression", "value"),
    [
        # ! binds tightest, then &&, then ||, then -> and <-> (Table 11-2).
        ("(!A && B)", lambda a, b, c: (not a) and b),
        ("(!A || B)", lambda a, b, c: (not a) or b),
        ("(A || B && C)", lambda a, b, c: a or (b and c)),
        ("(A && B || C)", lambda a, b, c: (a and b) or c),
        ("(A || B -> C)", lambda a, b, c: not (a or b) or c),
        ("(A -> B || C)", lambda a, b, c: not a or b or c),
        ("(A <-> B && C)", lambda a, b, c: a == (b and c)),
        # -> and <-> associate to the right.
        ("(A -> B -> C)", lambda a, b, c: not a or (not b or c)),
        ("(A <-> B -> C)", lambda a, b, c: a == (not b or c)),
        ("(A -> B <-> C)", lambda a, b, c: not a or (b == c)),
        # Parentheses, nested and redundant, and repeated negation.
        ("((A || B) && C)", lambda a, b, c: (a or b) and c),
        ("((A -> B) -> C)", lambda a, b, c: not (not a or b) or c),
        ("(!(A && (B || !(C))))", lambda a, b, c: not (a and (b or not c))),
        ("(((A)))", lambda a, b, c: a),
        ("(!!A&&!B||!!!C)", lambda a, b, c: (a and not b) or not c),
    ],
)
def test_precedence_and_associativity(tmp_path: Path, expression: str, value: _Value) -> None:
    """Checked against slang, which reads each of them the same way."""
    text = f"`ifdef {expression}\nw\n`else\nu\n`endif\n"
    for row in itertools.product((False, True), repeat=3):
        defines = [name for name, defined in zip("ABC", row, strict=True) if defined]
        pp = _preprocess(tmp_path, text, *defines)
        assert (pp.text.split(), pp.warnings) == (["w" if value(*row) else "u"], []), row


def test_every_name_is_recorded(tmp_path: Path) -> None:
    """#446: also the names the others already decide without."""
    text = "`ifdef (A || B && !C)\nw\n`elsif (D -> (E))\nv\n`endif\n"
    pp = _preprocess(tmp_path, text, "A", "D")
    assert pp.macro_tests == {"A": True, "B": False, "C": False, "D": True, "E": False}
    # Not one the file set itself, and none of a conditional in skipped code.
    pp = _preprocess(
        tmp_path, "`define A\n`ifdef (!A)\n`ifdef (B)\n`endif\n`elsif (A && C)\n`endif"
    )
    assert pp.macro_tests == {"C": False}


def test_code_and_directives_around_the_expression(tmp_path: Path) -> None:
    text = "a; `ifdef (A&&B)w; `elsif(A)v;`else u; `endif b;"
    pp = _preprocess(tmp_path, text, "A")
    assert pp.text.split() == ["a;", "v;", "b;"]
    assert [pp.text.index(word) for word in "avb"] == [text.index(f"{word};") for word in "avb"]
    assert pp.warnings == []


def test_expression_over_several_lines(tmp_path: Path) -> None:
    """Code behind it keeps its line and column, directives on its last line
    are read, and it may start on the line after the directive."""
    text = "a; `ifdef // why\n  (A &&\n\n  !B\n  ) w; `else u;\n`endif\nb;\n"
    pp = _preprocess(tmp_path, text, "A")
    assert _tokens(pp) == [("a;", 1, False), ("w;", 5, False), ("b;", 7, False)]
    assert pp.text.splitlines()[4] == "    w;"
    pp = _preprocess(tmp_path, text, "A", "B")
    assert _tokens(pp) == [("a;", 1, False), ("u;", 5, False), ("b;", 7, False)]
    # In a skipped branch too, where a comment in it hides a directive.
    text = "`ifdef Z\n`ifdef (A && /*\n`endif */ B)\nw\n`endif\n`else\nu\n`endif\n"
    pp = _preprocess(tmp_path, text, "A", "B")
    assert (_tokens(pp), pp.warnings) == ([("u", 7, False)], [])


def test_macro_arguments_are_substituted_first(tmp_path: Path) -> None:
    """An argument is text, so its operators bind as if written there; the
    expression tests the name the argument gives."""
    body = "`define PICK(X, Y) `ifdef (X``_ON && Y) w `else u `endif\n"
    pp = _preprocess(tmp_path, body + "`PICK(A, B || C)\n", "C")
    assert pp.text.split() == ["w"]
    assert pp.macro_tests == {"A_ON": False, "B": False, "C": True}
    pp = _preprocess(tmp_path, body + "`PICK(A, (B || C))\n", "C")
    assert pp.text.split() == ["u"]
    # A macro's text may open an expression that its line goes on with.
    pp = _preprocess(tmp_path, "`define OPEN `ifdef (A &&\n`OPEN B) w `else u `endif\n", "A", "B")
    assert (pp.text.split(), pp.warnings) == (["w"], [])


# -- both-branches mode -------------------------------------------------------------


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        # K is defined, A and B are not. Decided by K, as a defined name is:
        ("(K || A)", ["w"]),
        ("(A -> K)", ["w"]),
        ("(K)", ["w"]),
        ("(!K && A)", ["u"]),
        ("(!K)", ["u"]),
        # Open, as an undefined name is; "?" marks the alternative:
        ("(K && A)", ["w?", "u"]),
        ("(K && !A)", ["w", "u?"]),
        ("(K <-> A)", ["w?", "u"]),
        ("(A <-> B)", ["w", "u?"]),
    ],
)
def test_ambiguous_only_while_a_name_is_open(
    tmp_path: Path, expression: str, expected: list[str]
) -> None:
    for directive, branches in (("ifdef", ("w", "u")), ("ifndef", ("u", "w"))):
        text = "`define K\n`{} {}\n{}\n`else\n{}\n`endif\n".format(directive, expression, *branches)
        pp = _preprocess(tmp_path, text, mode="both")
        found = {word + "?" * ambiguous for word, _, ambiguous in _tokens(pp)}
        assert (found, pp.warnings) == (set(expected), [])


def test_elsif_that_is_false_whatever_is_defined_is_not_kept(tmp_path: Path) -> None:
    text = (
        "`define K\n`ifdef Z\nz\n`elsif (!K)\nnever\n`ifdef Q\nq\n`endif\n"
        "`elsif (K && A)\na\n`else\nu\n`endif\n"
    )
    pp = _preprocess(tmp_path, text, mode="both")
    assert _tokens(pp) == [("z", 3, True), ("a", 10, True), ("u", 12, False)]
    assert pp.macro_tests == {"Z": False, "A": False}


def test_warnings_name_the_expression(tmp_path: Path) -> None:
    """#408: a design unit that crosses a branch names the conditional."""
    text = (
        "`ifdef (A &&  B)\nmodule m(input a);\n`elsif (C)\nmodule m;\n`else\nmodule m(input b);\n"
    )
    pp = _preprocess(tmp_path, f"{text}`endif\nendmodule\n", mode="both")
    assert pp.structural_conditionals == [("unit.sv", 1, "`ifdef (A && B)")] * 2
    assert "keeps the `ifdef branch, " in pp.warnings[0]
    assert "keeps the `elsif (C) branch (line 3), " in pp.warnings[1]


# -- expressions that cannot be read --------------------------------------------------


@pytest.mark.parametrize(
    ("condition", "shown", "problem"),
    [
        ("(A &&)", "(A &&)", "expected a macro name before ')'"),
        ("()", "()", "expected a macro name before ')'"),
        ("(A B)", "(A B)", "expected an operator before 'B'"),
        ("(A + B)", "(A + B)", "expected an operator before '+'"),
        ("(A !B)", "(A !B)", "expected an operator before '!'"),
        ("(A (B))", "(A (B))", "expected an operator before '('"),
        ("(1)", "(1)", "expected a macro name before '1'"),
        ("(`A && B)", "(`A && B)", "expected a macro name before '`A'"),
        ('(A == ")")', '(A == ")")', "expected an operator before '='"),
        ("(A && B", "(A && B", "no ')' closes it"),
        ("(A && B // )", "(A && B", "no ')' closes it"),
        ("(A &&\n  B", "(A && B", "no ')' closes it"),
        ("(A &&\n + // c\n B)", "(A && + B)", "expected a macro name before '+'"),
        ("!A", "!A", "an expression must stand in parentheses"),
        ("! (A && B)", "! (A && B)", "an expression must stand in parentheses"),
        ("!", "!", "an expression must stand in parentheses"),
    ],
)
def test_unreadable_expression_warns(
    tmp_path: Path, condition: str, shown: str, problem: str
) -> None:
    """It counts as false; the warning says so and names the branch, and none
    of it is taken for code."""
    start = "unit.sv:{}: `{} " + shown + f": cannot read the condition ({problem}); it counts as "
    for mode, alternative, skipped, used in (
        ("select", [], "is skipped", "is used"),
        (
            "both",
            ["w?"],
            "is kept only as an alternative",
            "is used, the others are kept only as alternatives",
        ),
    ):
        for directive, before in (("ifdef", ""), ("ifndef", ""), ("elsif", "`ifdef Z\n")):
            negated = directive == "ifndef"
            true, false = ("u", "w") if negated else ("w", "u")
            text = f"{before}`{directive} {condition}\n{true}\n`else\n{false}\n`endif\n"
            pp = _preprocess(tmp_path, text, "A", mode=mode)
            found = sorted(word + "?" * ambiguous for word, _, ambiguous in _tokens(pp))
            assert found == sorted(["u", *alternative])
            line = 2 if before else 1
            branch = f"false, so the `{directive} branch {used if negated else skipped}"
            assert pp.warnings == [start.format(line, directive) + branch]
            assert set(pp.macro_tests) <= {"Z"}


def test_unreadable_expression_keeps_the_code_behind_it(tmp_path: Path) -> None:
    """Up to its `)`; without one it ends with its line or at a directive."""
    pp = _preprocess(tmp_path, "`ifndef (A +) w; `else u; `endif b;\n")
    assert pp.text.split() == ["w;", "b;"]
    pp = _preprocess(tmp_path, "`ifndef !A w; `else u; `endif b;\n")
    assert pp.text.split() == ["w;", "b;"]
    pp = _preprocess(tmp_path, "`ifndef (A &&\n  B\n  sub w (.a(a));\n`endif\n")
    assert _tokens(pp) == [("sub", 3, False), ("w", 3, False), ("(.a(a));", 3, False)]
    pp = _preprocess(tmp_path, "`ifndef (A && B `else u; `endif b;\n")
    assert pp.text.split() == ["b;"]
    assert len(pp.warnings) == 1


def test_unreadable_expression_in_skipped_code_is_silent(tmp_path: Path) -> None:
    pp = _preprocess(tmp_path, "`ifdef Z\n`ifdef (A +)\n`elsif (B +)\n`endif\n`endif\nb;\n")
    assert (pp.text.split(), pp.warnings) == (["b;"], [])


def test_elsif_without_a_name_warns(tmp_path: Path) -> None:
    """As `ifdef and `ifndef do."""
    pp = _preprocess(tmp_path, "`ifdef Z\n`elsif\nw\n`else\nu\n`endif\n")
    assert (pp.text.split(), pp.warnings) == (["u"], ["unit.sv:2: `elsif without a macro name"])


def test_expression_nested_deeper_than_the_stack(tmp_path: Path) -> None:
    deep = 50_000
    pp = _preprocess(tmp_path, f"`ifdef {'(!' * deep}A{')' * deep}\nw\n`endif\n", "A")
    assert (pp.text.split(), pp.warnings) == (["w"], [])


# -- plain names --------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["select", "both"])
def test_plain_name_reads_as_before(tmp_path: Path, mode: str) -> None:
    """What follows the name is code, whatever it is; `` `define `` keeps an
    open expression in its text."""
    pp = _preprocess(tmp_path, "`ifdef A (x) && y\n-> z;\n`endif\n", "A", mode=mode)
    assert pp.text.splitlines() == ["         (x) && y", "-> z;", ""]
    pp = _preprocess(tmp_path, "`ifdef A\n(x);\n`endif\n`define M `ifdef (A\nb;\n", "A", mode=mode)
    assert (pp.text.split(), pp.warnings) == (["(x);", "b;"], [])
    assert pp.macro_defs[0].body == "`ifdef (A"
