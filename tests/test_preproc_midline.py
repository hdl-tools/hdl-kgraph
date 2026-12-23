"""#432: `` `define `` / `` `undef `` / `` `include `` after code on a line.

Only a line that also held a conditional was read as code and directive
segments (#422). On any other line a directive behind code, behind a comment
or behind another directive was passed through unread: the macro was not
defined or undefined, the file not included, with no warning. Any directive is
now read where it stands, and code behind a line-start one is kept.
"""

from __future__ import annotations

import json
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

_DIR = "preproc_midline"

# (name, conditional): a conditional instance is the 0.6 both-branches one.
_U, _V, _W = ("u", False), ("v", False), ("w", False)
_W_ALT = ("w", True)

_CASES = [
    # The control: the `define on its own line, unchanged by the fix.
    ("ctl.sv", [], [_W]),
    ("ctl.sv", ["A"], [_W]),
    # A `define behind the module header, plain and continued with `\`.
    ("def.sv", [], [_W]),
    ("def.sv", ["A"], [_W]),
    ("def_cont.sv", [], [_W]),
    ("def_cont.sv", ["A"], [_W]),
    # ... behind a comment, and behind another directive.
    ("def_comment.sv", [], [_W]),
    ("def_comment.sv", ["A"], [_W]),
    ("def_second.sv", [], [_W]),
    ("def_second.sv", ["A"], [_W]),
    # An `undef behind the module header.
    ("undef.sv", [], [_U, _W_ALT]),
    ("undef.sv", ["USE_W"], [_U]),
    # Code behind a line-start `undef (before: dropped).
    ("undef_after.sv", [], [_U, _V, _W_ALT]),
    ("undef_after.sv", ["USE_W"], [_U, _V]),
    # An `include behind the module header, without and with code after it,
    # and a line-start one with code after it (before: dropped).
    ("inc.sv", [], [_W]),
    ("inc.sv", ["A"], [_W]),
    ("inc_code.sv", [], [_V, _W]),
    ("inc_code.sv", ["A"], [_V, _W]),
    ("inc_start.sv", [], [_V, _W]),
    ("inc_start.sv", ["A"], [_V, _W]),
    # Directive words behind `//`, in /* */, in a string and in an escaped
    # identifier are not directives.
    ("words.sv", [], [_U, _W_ALT]),
    ("words.sv", ["A"], [_U]),
    ("words.sv", ["USE_W"], [_W]),
]


@pytest.mark.parametrize(
    ("design", "defines", "expected"),
    _CASES,
    ids=[f"{d.removesuffix('.sv')}-{'+'.join(ds) or 'none'}" for d, ds, _ in _CASES],
)
def test_midline_directives_are_read(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    defines: list[str],
    expected: list[tuple[str, bool]],
) -> None:
    for name in (design, "body.svh"):
        shutil.copy(fixtures_dir / _DIR / name, tmp_path / name)
    options = BuildOptions(defines=dict.fromkeys(defines, "")) if defines else BuildOptions()
    report = run_build(tmp_path, options=options)
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    instances = {
        data["name"]: (data["file"], bool(data["attrs"].get("conditional")))
        for _, data in graph.nodes(data=True)
        if data["kind"] is NodeKind.INSTANCE and data["qualified_name"].startswith("top.")
    }
    assert sorted((name, cond) for name, (_, cond) in instances.items()) == expected
    assert (report.preproc_warnings, report.parse_error_count) == ([], 0)
    # The header is spliced into the design that includes it, and only there.
    included = design.startswith("inc")
    assert report.skipped == ({"included": 1} if included else {})
    if included:
        assert instances["w"][0] == "body.svh"


def test_midline_directives_in_the_cdc_report(tmp_path: Path, fixtures_dir: Path) -> None:
    """``leaf`` crosses unsynchronized because of a `` `define `` behind a
    declaration (before: read as synchronized, the crossing only a skipped
    alternative); one of its instances comes from a mid-line `` `include ``."""
    for name in ("cdc.sv", "cdc_body.svh"):
        shutil.copy(fixtures_dir / _DIR / name, tmp_path / name)
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    with closing(sqlite3.connect(db)) as conn:
        assert clock_summary_sql(conn) == payload
    (suspect,) = payload["cdc_suspects"]
    assert (suspect["signal_name"], suspect["synchronizer"]) == ("s", None)
    assert "conditional" not in suspect
    assert (payload["unsynchronized_count"], payload["conditional_excluded_count"]) == (1, 0)
    assert {"cdc_body.svh::instance:top.u", "cdc.sv::instance:top.v"} <= set(graph)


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


def _events(pp: PreprocessedFile) -> list[tuple[str, str]]:
    return [(e.op, e.name) for e in pp.macro_events]


_X_SET: dict[str, str | None] = {"X": "1"}


def test_midline_define_keeps_line_numbers(tmp_path: Path) -> None:
    """The macro text runs to the end of the line and of its ``\\``
    continuations, which stay blank lines; the lines behind keep their number."""
    pp = _preprocess(tmp_path, "a; `define F(p) p \\\n  + `X \\\n  + 2\nb = `F(3);\n", _X_SET)
    assert _rows(pp) == [
        ("unit.sv", 1, "a;"),
        ("unit.sv", 2, ""),
        ("unit.sv", 3, ""),
        # One output line per line of the macro text, all from the use's line.
        ("unit.sv", 4, "b = 3 "),
        ("unit.sv", 4, "  + 1 "),
        ("unit.sv", 4, "  + 2;"),
    ]
    assert [(d.name, d.line) for d in pp.macro_defs] == [("F", 1)]
    assert pp.warnings == []


def test_midline_define_in_a_skipped_branch(tmp_path: Path) -> None:
    """Not defined, and its continuation lines are still its text."""
    pp = _preprocess(tmp_path, "`ifdef Q\na; `define M \\\n`endif\n`endif\nb;\n", _X_SET)
    assert _rows(pp) == [("unit.sv", n, "") for n in range(1, 5)] + [("unit.sv", 5, "b;")]
    assert (pp.macro_events, pp.warnings) == ([], [])


def test_midline_undef_does_not_reach_back(tmp_path: Path) -> None:
    line = "a = `X; `undef X b = `X;"
    pp = _preprocess(tmp_path, f"{line}\n", _X_SET)
    assert pp.text.splitlines() == ["a = 1;" + " " * (line.index("b") - 6) + "b = `X;"]
    assert _events(pp) == [("undef", "X")]


def test_midline_include_splits_its_line(tmp_path: Path) -> None:
    """The code before the header, the header, then the code behind it at its
    source column, which already sees the header's macros."""
    (tmp_path / "h.svh").write_text("`define H 7\nfrom_h;\n")
    line = 'a = `H; `include "h.svh" b = `H; // c'
    pp = _preprocess(tmp_path, f"{line}\nd;\n", _X_SET)
    column = line.index("b =")
    assert _rows(pp) == [
        ("unit.sv", 1, "a = `H;"),
        ("h.svh", 1, ""),
        ("h.svh", 2, "from_h;"),
        ("unit.sv", 1, " " * column + "b = 7; // c"),
        ("unit.sv", 2, "d;"),
    ]
    assert [(e.path_text, e.line, e.resolved) for e in pp.includes] == [("h.svh", 1, "h.svh")]
    assert pp.included_relpaths == {"h.svh"}


def test_several_directives_on_one_line(tmp_path: Path) -> None:
    for name in ("a", "b"):
        (tmp_path / f"{name}.svh").write_text(f"from_{name};\n")
    pp = _preprocess(
        tmp_path, '`include "a.svh" `include <b.svh> `undef X `define Y `undef Z\n', _X_SET
    )
    assert [text for *_, text in _rows(pp) if text] == ["from_a;", "from_b;"]
    assert _events(pp) == [("undef", "X"), ("define", "Y")]
    assert pp.macro_defs[0].body == "`undef Z"  # the macro's text, not a directive


def test_midline_include_that_does_not_resolve_warns(tmp_path: Path) -> None:
    pp = _preprocess(tmp_path, 'a; `include "none.svh"\nb; `include nothing\n', _X_SET)
    assert pp.warnings == [
        'unit.sv:1: cannot resolve `include "none.svh"',
        "unit.sv:2: malformed `include ignored",
    ]


@pytest.mark.parametrize("before", ["", "a; "], ids=["line-start", "mid-line"])
def test_include_named_by_a_macro_with_arguments(tmp_path: Path, before: str) -> None:
    """The arguments belong to the `` `include ``, not to the code behind it."""
    (tmp_path / "h1.svh").write_text("from_h1;\n")
    text = f'`define HDR(a) "h1.svh"\n{before}`include `HDR (1) // c\n'
    pp = _preprocess(tmp_path, text, _X_SET)
    assert ("h1.svh", 1, "from_h1;") in _rows(pp)
    assert "(1)" not in pp.text
    assert pp.warnings == []


def test_unread_argument_of_a_line_start_directive(tmp_path: Path) -> None:
    """Nothing says where the directive ends, so its line stays blank."""
    pp = _preprocess(tmp_path, "`undef `X\n`include h.svh\na;\n", _X_SET)
    assert pp.text.splitlines() == ["", "", "a;"]
    assert _events(pp) == [("undef", "X")]
    assert pp.warnings == ["unit.sv:2: malformed `include ignored"]


@pytest.mark.parametrize(
    ("line", "read"),
    [
        ("a; `undef X", True),
        ("/* c */ `undef X", True),
        ("a; /* c */ `undef /* d */ X", True),
        ("`FOO `undef X", True),
        ("`timescale 1ns/1ps `undef X", True),
        ('s = "a"; `undef X', True),
        ('s = "a \\\n b"; `undef X', True),
        ("/* c\n*/ a; `undef X", True),
        ("wire \\a ; `undef X", True),
        ("a; // `undef X", False),
        ("a; /* `undef X */ b;", False),
        ("a; /* c\n `undef X */ b;", False),
        ('s = "`undef X";', False),
        ('s = "\\"`undef X";', False),
        ('s = "a \\\n b `undef X";', False),
        ("wire \\`undef X ;", False),
        ("wire \\a`undef X ;", False),
        ("a; `undef_X X", False),
    ],
)
def test_where_a_midline_directive_is_read(tmp_path: Path, line: str, read: bool) -> None:
    pp = _preprocess(tmp_path, f"{line}\n", _X_SET)
    assert _events(pp) == ([("undef", "X")] if read else [])
    if not read:
        assert pp.text == f"{line}\n"


def test_conditional_word_in_an_escaped_identifier(tmp_path: Path) -> None:
    """Before: opened a conditional, unterminated at the end of the file."""
    text = "wire \\`ifdef X ;\nwire \\a`endif ;\n"
    pp = _preprocess(tmp_path, text, _X_SET)
    assert (pp.text, pp.warnings) == (text, [])


def test_comment_opened_behind_a_midline_directive(tmp_path: Path) -> None:
    """Behind a `` `define `` it is dropped with the macro's line; behind the
    others it is code, and stays in the output with its end."""
    text = "a; `define M 1 /* c\n`undef X */ b;\nc; `undef Y /* d\n*/ e = `M;\n"
    pp = _preprocess(tmp_path, text, _X_SET)
    assert [text for *_, text in _rows(pp)] == [
        "a;",
        "            b;",
        "c;          /* d",
        "*/ e = 1;",
    ]
    assert _events(pp) == [("define", "M"), ("undef", "Y")]


def test_directives_passed_through_are_not_split(tmp_path: Path) -> None:
    """`` `resetall `` and the like are the parser's, and `` `undefineall ``
    is a name the preprocessor does not know, at the start of a line or not:
    the line is copied and the macro table is untouched."""
    text = "a; `resetall\n`resetall\nb; `undefineall\n`undefineall\nx = `X;\n"
    pp = _preprocess(tmp_path, text, _X_SET)
    assert pp.text == text.replace("`X", "1")
    assert pp.macro_events == []


# -- the other readers of directives ----------------------------------------------


def test_include_scan_agrees_with_the_preprocessor(tmp_path: Path) -> None:
    """#443: the scan that orders headers finds the mid-line ones, and those in
    the text of a `` `define ``, which a use of the macro includes (#433)."""
    for n in range(1, 6):
        (tmp_path / f"h{n}.svh").write_text("\n")
    text = (
        'a; `include "h1.svh" b; `include "h2.svh"\n'
        '`define M1 `include "h3.svh"\n'
        'c; `define M2 x \\\n`include "h4.svh"\n'
        'd; /* `include "h4.svh" */ `include "h5.svh" // `include "h4.svh"\n'
        "`M1 `M2\n"
    )
    pp = _preprocess(tmp_path, text, _X_SET)
    scanned = Preprocessor(base=tmp_path).include_targets(tmp_path / "unit.sv")
    assert scanned == [f"h{n}.svh" for n in range(1, 6)]
    assert [e.resolved for e in pp.includes] == [f"h{n}.svh" for n in (1, 2, 5, 3, 4)]


def test_macro_state_behind_midline_directives(tmp_path: Path) -> None:
    """#446: a name the unit set mid-line is its own, one it reads first or
    names a header by is a dependency."""
    (tmp_path / "h.svh").write_text("`ifdef T\n`endif\n")
    text = "a = `P; `undef P\nb; `define Q 1\n`ifdef Q\n`endif\nc = `P + `Q; `include `HDR\n"
    pp = _preprocess(tmp_path, text, {"HDR": '"h.svh"'})
    deps = json.loads(pp.macro_deps_json())
    assert sorted(deps["expanded"]) == ["HDR", "P"]
    assert deps["tested"] == {"T": False}


def test_design_unit_scan_reads_only_the_code(tmp_path: Path) -> None:
    """#408: `endmodule` in the text of a mid-line `` `define `` closes
    nothing; one a mid-line `` `include `` brings in does."""
    (tmp_path / "end.svh").write_text("endmodule\n")
    macro = _preprocess(
        tmp_path, "module m;\n`ifdef A\na; `define E endmodule\n`endif\nendmodule\n"
    )
    assert (macro.structural_conditionals, macro.warnings) == ([], [])
    header = _preprocess(
        tmp_path, 'module m;\n`ifdef A\na; `include "end.svh"\n`else\nendmodule\n`endif\n'
    )
    assert header.structural_conditionals == [("unit.sv", 2, "`ifdef A")]
