"""#434: directives inside a ``/* */`` comment are not read.

The preprocessor took a directive at the start of a line whatever the comment
state, so commented-out code opened conditionals that never closed (blanking
the rest of the module, or stamping it ambiguous) and defined macros. One
comment state now runs through each file and every reader follows it.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.parser.preprocessor import MacroTable, PreprocessedFile, Preprocessor
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore

_DIR = "preproc_comments"

# (name, conditional): a conditional instance is the 0.6 both-branches one.
_U, _V, _W, _X = ("u", False), ("v", False), ("w", False), ("x", False)
_W_ALT, _X_ALT = ("w", True), ("x", True)

_CASES = [
    # A commented-out `ifdef.
    ("cm.sv", [], [_V, _W]),
    ("cm.sv", ["A"], [_V, _W]),
    ("cm.sv", ["B"], [_V, _W]),  # before: no instance, and a parse error
    # A commented-out `define.
    ("cdef.sv", [], [_U, _W_ALT]),
    ("cdef.sv", ["A"], [_U]),
    # `else / `endif / `undef in a comment that opens inside a branch, taken
    # or skipped; a comment that closes before an `ifdef on its line.
    ("branches.sv", [], [_U, _V, _W_ALT, _X_ALT]),
    ("branches.sv", ["A"], [_V, _W, _X]),
    ("branches.sv", ["B"], [_U, _V]),
    # A comment that opens behind a directive and closes lines later.
    ("tail.sv", [], [_V, _W]),
    ("tail.sv", ["A"], [_V, _W]),
    ("tail.sv", ["B"], [_V, _W]),
    # `/*` behind `//`, in a string (also a continued one) and in an escaped
    # identifier opens no comment: the conditional after them is read.
    ("tokens.sv", [], [_U, _V, _W_ALT]),
    ("tokens.sv", ["A"], [_V, _W]),
    ("tokens.sv", ["B"], [_U, _V]),
]


def _build(
    tmp_path: Path, fixtures_dir: Path, names: list[str], defines: list[str]
) -> tuple[list[tuple[str, bool]], list[str], int]:
    for name in names:
        shutil.copy(fixtures_dir / _DIR / name, tmp_path / name)
    options = BuildOptions(defines=dict.fromkeys(defines, "")) if defines else BuildOptions()
    report = run_build(tmp_path, options=options)
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    found = sorted(
        (data["name"], bool(data["attrs"].get("conditional")))
        for _, data in graph.nodes(data=True)
        if data["kind"] is NodeKind.INSTANCE
    )
    return found, list(report.preproc_warnings), report.parse_error_count


@pytest.mark.parametrize(
    ("design", "defines", "expected"),
    _CASES,
    ids=[f"{d.removesuffix('.sv')}-{'+'.join(ds) or 'none'}" for d, ds, _ in _CASES],
)
def test_directives_in_comments_do_not_select_branches(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    defines: list[str],
    expected: list[tuple[str, bool]],
) -> None:
    assert _build(tmp_path, fixtures_dir, [design], defines) == (expected, [], 0)


@pytest.mark.parametrize("defines", [[], ["B"]], ids=["none", "B"])
def test_comment_left_open_by_a_header_ends_with_it(
    tmp_path: Path, fixtures_dir: Path, defines: list[str]
) -> None:
    """The includer's text after the `` `include `` is code, for the
    preprocessor and the parser alike, and the header is named."""
    assert _build(tmp_path, fixtures_dir, ["header.sv", "open.svh"], defines) == (
        [_V, _W],
        ["open.svh:2: unterminated /* comment at end of file"],
        0,
    )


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


def _rows(pp: PreprocessedFile) -> list[tuple[str, int, str]]:
    return [
        (origin.file, origin.line, text)
        for origin, text in zip(pp.line_map, pp.text.splitlines(), strict=True)
    ]


_X_SET: dict[str, str | None] = {"X": None}


@pytest.mark.parametrize(
    "directive",
    [
        "`ifdef A",
        "`ifndef X",
        "`elsif A",
        "`else",
        "`endif",
        "`define A 1",
        "`define A 1 \\",
        "`undef X",
        '`include "h.svh"',
    ],
)
def test_no_directive_is_read_inside_a_comment(tmp_path: Path, directive: str) -> None:
    (tmp_path / "h.svh").write_text("from_h;\n")
    text = f"`ifdef X\n/*\n{directive}\n  {directive}\n*/\na;\n`endif\nb;\n"
    pp = _preprocess(tmp_path, text, _X_SET)
    # The comment is copied as it is, every line keeps its number.
    assert _rows(pp) == [
        ("unit.sv", n, "" if line in ("`ifdef X", "`endif") and n in (1, 7) else line)
        for n, line in enumerate(text.splitlines(), start=1)
    ]
    assert pp.warnings == []
    assert (pp.macro_events, pp.includes, pp.macro_uses) == ([], [], [])


def test_directive_behind_the_end_of_a_comment_is_read(tmp_path: Path) -> None:
    """The first thing behind the `*/` may be any directive; the `*/` itself
    stays in the output, or the parser would see the comment go on."""
    (tmp_path / "h.svh").write_text("from_h;\n")
    text = (
        '/*\n*/ `include "h.svh"\n/*\n*/ /* x */ `define A 1 \\\n  + 2\n'
        "/*\n*/ `undef X\n/*\n*/ `ifdef X\nx;\n/*\n*/ `else\ny = `A;\n/*\n*/ `endif\n"
    )
    pp = _preprocess(tmp_path, text, _X_SET)
    assert [row for row in _rows(pp) if row[2]] == [
        ("unit.sv", 1, "/*"),
        ("unit.sv", 2, "*/"),
        ("h.svh", 1, "from_h;"),
        ("unit.sv", 3, "/*"),
        ("unit.sv", 4, "*/ /* x */"),
        ("unit.sv", 6, "/*"),
        ("unit.sv", 7, "*/"),
        ("unit.sv", 8, "/*"),
        ("unit.sv", 9, "*/"),
        ("unit.sv", 13, "y = 1 "),
        ("unit.sv", 13, "  + 2;"),
        ("unit.sv", 14, "/*"),
        ("unit.sv", 15, "*/"),
    ]
    assert [(e.op, e.name) for e in pp.macro_events] == [("define", "A"), ("undef", "X")]
    assert pp.warnings == []


@pytest.mark.parametrize(
    "directive",
    ["`ifdef X", "`define A 1", "`define A 1 \\\n + 2", "`undef Q", '`include "h.svh"'],
    ids=["ifdef", "define", "define-continued", "undef", "include"],
)
def test_comment_opened_behind_a_directive(tmp_path: Path, directive: str) -> None:
    """The directive's line is blank in the output, so the rest of the
    comment is blanked too (before: a stray `*/`); code behind it keeps its
    column. A `` `define `` ends at its own line, not at the comment's end."""
    (tmp_path / "h.svh").write_text("from_h;\n")
    pp = _preprocess(tmp_path, f"{directive} /* one\n`undef X\n*/ b;\n`ifdef X\nc;\n", _X_SET)
    line = 3 + directive.count("\n")
    assert [row for row in _rows(pp) if row[2].strip() and row[0] != "h.svh"] == [
        ("unit.sv", line, "   b;"),
        ("unit.sv", line + 2, "c;"),
    ]
    bodies = [d.body for d in pp.macro_defs]
    assert bodies == (
        [] if "define" not in directive else ["1"] if "\n" not in directive else ["1 \n + 2"]
    )


def test_comment_opened_in_a_skipped_branch_hides_its_end(tmp_path: Path) -> None:
    """IEEE 1800 22.6: a skipped branch still follows the lexical rules for
    comments, so the `` `endif `` in one does not end the branch."""
    text = "`ifdef A\nx; /* old\n`endif\n*/ y;\n`else\nz;\n`endif\nw;\n"
    pp = _preprocess(tmp_path, text, _X_SET)
    assert [row[1:] for row in _rows(pp) if row[2]] == [(6, "z;"), (8, "w;")]
    assert pp.warnings == []


@pytest.mark.parametrize(
    ("line", "read"),
    [
        ("a; // /* not open", True),
        ('s = "/*";', True),
        ('s = "\\"/*";', True),
        ('s = "one \\\n two /*";', True),
        ("wire \\a/*b ;", True),
        ('a; /* " */', True),
        ('a; /* "*/ s = "/*";', True),
        ("a; /* open", False),
        ('s = "x"; /* "', False),
        ("a; /* x */ /* open", False),
        ("a; /* // */ /* open", False),
    ],
)
def test_what_opens_a_comment(tmp_path: Path, line: str, read: bool) -> None:
    pp = _preprocess(tmp_path, f"{line}\n`undef X\n", _X_SET)
    assert [e.name for e in pp.macro_events] == (["X"] if read else [])


def test_quote_inside_a_comment_opens_no_string(tmp_path: Path) -> None:
    pp = _preprocess(tmp_path, '/* it"s\n "*/ `undef X\n', _X_SET)
    assert [e.name for e in pp.macro_events] == ["X"]


def test_directive_text_in_a_continued_string_is_not_read(tmp_path: Path) -> None:
    text = 's = "one \\\n`undef X \\\n two";\n`undef Y\n'
    pp = _preprocess(tmp_path, text, _X_SET)
    assert [e.name for e in pp.macro_events] == ["Y"]
    assert pp.text.splitlines() == [*text.splitlines()[:3], ""]


def test_define_text_that_holds_a_comment(tmp_path: Path) -> None:
    """Continued by backslashes, the comment and the text behind it are the
    macro's: nothing after the definition is hidden, nothing in it is read."""
    text = (
        "`define F(a, /* , ( */ b) a /* \\\n`undef X \\\n*/ + b\n`ifdef X\ny = `F(1, 2);\n`endif\n"
    )
    pp = _preprocess(tmp_path, text, _X_SET)
    assert [(d.name, d.params, d.body) for d in pp.macro_defs] == [
        ("F", [("a", None), ("b", None)], "a   + b")
    ]
    assert [row for row in _rows(pp) if row[2]] == [("unit.sv", 5, "y = 1   + 2;")]
    assert pp.warnings == []


def test_comment_between_a_directive_and_its_argument(tmp_path: Path) -> None:
    (tmp_path / "h.svh").write_text("from_h;\n")
    text = (
        "`ifdef /* not Q */ X\n`undef /* Q */ X\n`define /* Q */ A 1\n"
        '`include /* "q.svh" */ "h.svh"\n`endif\na; `ifndef /* Q */ X b; `endif\n'
    )
    pp = _preprocess(tmp_path, text, _X_SET)
    assert [(e.op, e.name) for e in pp.macro_events] == [("undef", "X"), ("define", "A")]
    assert [row for row in _rows(pp) if row[2]] == [
        ("h.svh", 1, "from_h;"),
        ("unit.sv", 6, "a; " + " " * len("`ifndef /* Q */ X ") + "b;"),
    ]
    assert Preprocessor(base=tmp_path).include_targets(tmp_path / "unit.sv") == ["h.svh"]


def test_unterminated_comment_is_named(tmp_path: Path) -> None:
    pp = _preprocess(tmp_path, "a; /* one */ /* two\n`undef X\n`ifdef Y\n", _X_SET)
    assert pp.warnings == ["unit.sv:1: unterminated /* comment at end of file"]
    assert pp.text.splitlines() == ["a; /* one */ /* two", "`undef X", "`ifdef Y"]


def test_header_comment_state_does_not_leak(tmp_path: Path) -> None:
    """Neither way: an open comment in the header is closed at its end in
    the output, and one opened behind the `` `include `` starts after it."""
    (tmp_path / "h.svh").write_text("h; /* open\n`undef X")
    pp = _preprocess(tmp_path, '`include "h.svh" /* b\n*/ c;\n`undef Y\n', _X_SET)
    assert _rows(pp) == [
        ("unit.sv", 1, ""),
        ("h.svh", 1, "h; /* open"),
        ("h.svh", 2, "`undef X */"),
        ("unit.sv", 2, "   c;"),
        ("unit.sv", 3, ""),
    ]
    assert [e.name for e in pp.macro_events] == ["Y"]


def test_header_ending_in_a_dropped_comment_adds_nothing(tmp_path: Path) -> None:
    """The opener is not in the output (a directive's line, a skipped
    branch), so there is nothing to close."""
    for header in ("`define A 1 /* open\n", "`ifdef Q\nq; /* open\n"):
        (tmp_path / "h.svh").write_text(header)
        pp = _preprocess(tmp_path, '`include "h.svh"\n', _X_SET)
        assert "*/" not in pp.text
        assert f"h.svh:{header.count(chr(10))}: unterminated /* comment at end of file" in (
            pp.warnings
        )


def test_macro_state_read_in_a_comment_is_no_dependency(tmp_path: Path) -> None:
    """#446: only what the unit really tests or expands is recorded, and a
    macro named in a block comment is no use of it. A ``//`` comment reads
    as before."""
    text = "/* `ifdef T\n`ifndef T\n`M */ `N /* `M */\n`ifdef S // `P\n`endif\nx; // `P\n"
    pp = _preprocess(tmp_path, text)
    assert json.loads(pp.macro_deps_json()) == {
        "expanded": {"N": None, "P": None},
        "tested": {"S": False},
    }
    assert [use.name for use in pp.macro_uses] == ["N", "P"]


def test_macro_argument_keeps_its_comment(tmp_path: Path) -> None:
    pp = _preprocess(tmp_path, "`define F(a) a\n`F(1 /* `M */ + `N)\n")
    assert pp.text.splitlines()[1] == "1 /* `M */ + `N"
    assert [use.name for use in pp.macro_uses] == ["F", "N"]


def test_unit_keywords_in_a_comment_do_not_unbalance_a_branch(tmp_path: Path) -> None:
    """#408's scan: neither a commented-out `endmodule`, nor the commented-out
    `` `else `` before it, makes the skipped branch structural."""
    text = "module m;\n`ifdef A\n/*\n`else\nendmodule\n*/ a;\n`endif\nendmodule\n"
    pp = _preprocess(tmp_path, text)
    assert pp.structural_conditionals == []
    assert pp.ambiguous_conditionals == [("unit.sv", 2, "`ifdef A")]
    assert pp.warnings == []


def test_include_scan_follows_the_same_comment_state(tmp_path: Path) -> None:
    """#443: `include_targets` and `preprocess` agree on what is a directive."""
    for name in ("h1.svh", "h2.svh"):
        (tmp_path / name).write_text("\n")
    text = (
        's = "a \\\n /*";\n`include "h1.svh" /* x\n`include "missing.svh"\n'
        '*/ `include "h2.svh"\nwire \\e/*f ;\n// /*\n'
    )
    pp = _preprocess(tmp_path, text)
    scanned = Preprocessor(base=tmp_path).include_targets(tmp_path / "unit.sv")
    assert scanned == [e.resolved for e in pp.includes] == ["h1.svh", "h2.svh"]
