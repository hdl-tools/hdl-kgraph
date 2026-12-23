"""#422: conditional directives that share a line with code or with each other.

The preprocessor used to read one directive at the start of a line and blank
the line, and pass every directive after code through to tree-sitter. A whole
`` `ifdef `` / `` `else `` / `` `endif `` on one line then either lost both
branches and left the frame open to the end of the file (own line), or kept
every branch at full confidence in every mode (module header line). Each line
is now read as code and directive segments, evaluated in order.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.parser.preprocessor import MacroTable, PreprocessedFile, Preprocessor
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "preproc_inline"

# (name, conditional): a conditional instance is the 0.6 both-branches
# alternative; the others are at full confidence.
_U, _V, _W, _X = ("u", False), ("v", False), ("w", False), ("x", False)
_W_ALT, _X_ALT = ("w", True), ("x", True)

_CASES = [
    # The multi-line control, unchanged by the fix.
    ("multi.sv", [], [_U, _V, _W_ALT]),
    ("multi.sv", ["A"], [_V, _W]),
    ("multi.sv", ["B"], [_U, _V]),
    # The whole conditional on its own line.
    ("own.sv", [], [_U, _V, _W_ALT]),
    ("own.sv", ["A"], [_V, _W]),
    ("own.sv", ["B"], [_U, _V]),
    # The whole conditional after the module header on the same line.
    ("hdr.sv", [], [_U, _V, _W_ALT]),
    ("hdr.sv", ["A"], [_V, _W]),
    ("hdr.sv", ["B"], [_U, _V]),
    # `elsif on the header line.
    ("elsif.sv", [], [_U, _V, _W_ALT, _X_ALT]),
    ("elsif.sv", ["A"], [_V, _W]),
    ("elsif.sv", ["B"], [_V, _X]),
    ("elsif.sv", ["C"], [_U, _V]),
    # `ifndef: the branch normal evaluation picks is the first one.
    ("ifndef.sv", [], [_U, _V, _W_ALT]),
    ("ifndef.sv", ["A"], [_V, _W]),
    ("ifndef.sv", ["B"], [_U, _V]),
    # A one-line conditional nested in another on the same line.
    ("nested.sv", [], [_U, _V, _W_ALT, _X_ALT]),
    ("nested.sv", ["A"], [_V, _X]),
    ("nested.sv", ["B"], [_U, _V]),
    ("nested.sv", ["A", "B"], [_V, _W]),
    # Directive text inside a string literal is not a directive.
    ("string.sv", [], [_U, _V, _W_ALT]),
    ("string.sv", ["A"], [_V, _W]),
    ("string.sv", ["B"], [_U, _V]),
    # ... nor inside a comment, one-line or spanning lines.
    ("comment.sv", [], [_U, _V, _W_ALT]),
    ("comment.sv", ["A"], [_V, _W]),
    ("comment.sv", ["B"], [_U, _V]),
]


def _instances(
    tmp_path: Path, fixtures_dir: Path, design: str, defines: list[str]
) -> tuple[list[tuple[str, bool]], list[str]]:
    shutil.copy(fixtures_dir / _DIR / design, tmp_path / design)
    options = BuildOptions(defines=dict.fromkeys(defines, "")) if defines else BuildOptions()
    report = run_build(tmp_path, options=options)
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    found = sorted(
        (data["name"], bool(data["attrs"].get("conditional")))
        for _, data in graph.nodes(data=True)
        if data["kind"] is NodeKind.INSTANCE
    )
    return found, list(report.preproc_warnings)


@pytest.mark.parametrize(
    ("design", "defines", "expected"),
    _CASES,
    ids=[f"{d.removesuffix('.sv')}-{'+'.join(ds) or 'none'}" for d, ds, _ in _CASES],
)
def test_one_line_conditionals_select_their_branches(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    defines: list[str],
    expected: list[tuple[str, bool]],
) -> None:
    instances, warnings = _instances(tmp_path, fixtures_dir, design, defines)
    assert instances == expected
    assert warnings == []  # before: "own.sv: unterminated `ifdef at end of file"


# -- the preprocessor output -------------------------------------------------------


def _preprocess(
    tmp_path: Path, text: str, defines: dict[str, str | None] | None = None
) -> PreprocessedFile:
    path = tmp_path / "unit.sv"
    path.write_text(text)
    pre = Preprocessor(
        base=tmp_path, macros=MacroTable(defines), branch_mode="select" if defines else "both"
    )
    return pre.preprocess(path)


def _rows(pp: PreprocessedFile) -> list[tuple[int, bool, str]]:
    return [
        (origin.line, origin.ambiguous, text)
        for origin, text in zip(pp.line_map, pp.text.splitlines(), strict=True)
    ]


def _at(source: str, *tokens: str) -> str:
    """*tokens* placed at their columns in *source*, spaces between."""
    out = ""
    for token in tokens:
        out += " " * (source.index(token) - len(out)) + token
    return out


def test_header_line_splits_by_confidence_and_keeps_columns(tmp_path: Path) -> None:
    """Each run of kept code with one ``ambiguous`` flag is its own output
    line, mapped to the source line and padded to its source column."""
    line = "m; `ifdef A a; `else b; `endif c;"
    text = f"{line}\nd;\n"
    assert _rows(_preprocess(tmp_path, text)) == [
        (1, False, "m;"),
        (1, True, _at(line, "a;")),
        (1, False, _at(line, "b;", "c;")),
        (2, False, "d;"),
    ]
    assert _rows(_preprocess(tmp_path, text, {"A": None})) == [
        (1, False, _at(line, "m;", "a;", "c;")),
        (2, False, "d;"),
    ]


def test_all_dropped_line_is_one_blank(tmp_path: Path) -> None:
    pp = _preprocess(tmp_path, "`ifdef A a; `endif\nb;\n", {"B": None})
    assert _rows(pp) == [(1, False, ""), (2, False, "b;")]
    assert pp.warnings == []


def test_code_after_a_line_start_conditional_is_kept(tmp_path: Path) -> None:
    """Before: the text after `` `ifdef A `` was blanked with the directive."""
    lines = ["`ifdef A a;", "`else b;", "`endif c;"]
    text = "\n".join(lines) + "\n"
    assert _rows(_preprocess(tmp_path, text, {"A": None})) == [
        (1, False, _at(lines[0], "a;")),
        (2, False, ""),
        (3, False, _at(lines[2], "c;")),
    ]
    assert _rows(_preprocess(tmp_path, text, {"B": None})) == [
        (1, False, ""),
        (2, False, _at(lines[1], "b;")),
        (3, False, _at(lines[2], "c;")),
    ]


def test_lone_directive_lines_are_unchanged(tmp_path: Path) -> None:
    """A conditional alone at the start of its line, with only a comment
    after it, still goes the line-start way: same text, same line map."""
    text = "`ifdef A // x `else\na;\n`else /* `endif */\nb;\n`endif // A\n"
    assert _rows(_preprocess(tmp_path, text)) == [
        (1, False, ""),
        (2, True, "a;"),
        (3, False, ""),
        (4, False, "b;"),
        (5, False, ""),
    ]


def test_macros_expand_where_they_stand(tmp_path: Path) -> None:
    """A macro use is expanded with the table in force at its segment: an
    `` `undef `` later on the line does not reach back."""
    line = "x = `W; `ifdef A `undef W `endif y = `W;"
    pp = _preprocess(tmp_path, f"`define W 4\n{line}\n", {"A": None})
    # The expansion is shorter than `W, so the next segment keeps its column.
    assert pp.text.splitlines()[1] == "x = 4;" + _at(line, "y = `W;")[6:]
    assert [(u.name, u.macro is not None) for u in pp.macro_uses] == [("W", True), ("W", False)]
    assert [(e.op, e.name) for e in pp.macro_events] == [("define", "W"), ("undef", "W")]


def test_define_after_a_conditional_takes_the_rest_of_the_line(tmp_path: Path) -> None:
    """IEEE 1800 22.5.1: the macro text runs to the end of the line, so a
    later `` `endif `` there is part of it; the frame closes on the next line."""
    text = "`ifdef A `define W 4 \\\n  + 1\n`endif\n`ifndef A `define W 2\n`endif\nw = `W;\n"
    pp = _preprocess(tmp_path, text, {"A": None})
    # The two-line body maps both of its output lines to the use, line 6.
    assert _rows(pp) == [
        (1, False, ""),
        (2, False, ""),
        (3, False, ""),
        (4, False, ""),
        (5, False, ""),
        (6, False, "w = 4 "),
        (6, False, "  + 1;"),
    ]
    assert [(d.name, d.body, d.line) for d in pp.macro_defs] == [("W", "4 \n  + 1", 1)]
    assert pp.warnings == []


def test_include_inside_a_one_line_conditional(tmp_path: Path) -> None:
    (tmp_path / "a.svh").write_text("from_a;\n")
    (tmp_path / "b.svh").write_text("from_b;\n")
    line = '`ifdef A `include "a.svh" `else `include "b.svh" `endif tail;'
    pp = _preprocess(tmp_path, f"{line}\n", {"A": None})
    assert [
        (o.file, o.line, t) for o, t in zip(pp.line_map, pp.text.splitlines(), strict=True)
    ] == [
        ("unit.sv", 1, ""),
        ("a.svh", 1, "from_a;"),
        ("unit.sv", 1, _at(line, "tail;")),
    ]
    assert [(e.path_text, e.resolved) for e in pp.includes] == [("a.svh", "a.svh")]
    assert pp.included_relpaths == {"a.svh"}


def test_unbalanced_one_line_conditionals_still_warn(tmp_path: Path) -> None:
    pp = _preprocess(tmp_path, "a; `endif\nb; `ifdef A c;\n", {"A": None})
    assert pp.warnings == [
        "unit.sv:1: `endif without matching `ifdef",
        "unit.sv: unterminated `ifdef at end of file",
    ]
    assert pp.text.splitlines() == ["a;", "b;          c;"]


def test_conditional_without_a_name_after_code(tmp_path: Path) -> None:
    pp = _preprocess(tmp_path, "a; `ifdef\nb;\n`endif\n", {"A": None})
    assert pp.warnings == ["unit.sv:1: `ifdef without a macro name"]
    assert pp.text.splitlines() == ["a;", "", ""]


def test_directives_inside_a_multi_line_comment_are_not_read(tmp_path: Path) -> None:
    """A ``/* */`` comment opened on an earlier line hides the directives on
    its later lines; a directive after the comment closes is read."""
    text = "/* see\n  the `ifdef B form `else\n*/ `ifdef B b; `endif\nz;\n"
    pp = _preprocess(tmp_path, text, {"A": None})
    assert pp.text.splitlines() == ["/* see", "  the `ifdef B form `else", "*/", "z;"]
    assert pp.warnings == []


@pytest.mark.parametrize(
    "defines", [[], ["ALT"], ["ALT2"], ["X"]], ids=["none", "ALT", "ALT2", "X"]
)
def test_header_line_alternatives_in_the_cdc_report(
    tmp_path: Path, fixtures_dir: Path, defines: list[str]
) -> None:
    """#420's ``sameline`` shape: three alternatives of ``u`` on the module
    header line. A select-mode build keeps one copy (before: all three, so
    the crossing listed ``leaf`` for the clashing copies); both-branches mode
    keeps all three, the two non-selected ones conditional."""
    shutil.copy(fixtures_dir / _DIR / "cdc_sameline.sdc", tmp_path / "c.sdc")
    instances, warnings = _instances(tmp_path, fixtures_dir, "cdc_sameline.sv", defines)
    assert warnings == []
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    if defines:
        assert instances == [("u", False), ("v", False)]
        assert [s.get("instances") for s in payload["cdc_suspects"]] == [["top.u"]]
    else:
        assert instances == [("u", False), ("u", True), ("u", True), ("v", False)]
    assert [s.get("instances") for s in payload["cdc_suppressed"]] == [["top.v"]]
