"""#442: the structural-branch scan reads what the macros of a branch stand for.

With no defines, a branch that a compile skips gets a warning when it opens or
closes a design unit it does not close or open (#408). The scan read the
source text of its lines, so a branch that closed its module through a macro
(`` `END_STUB `` for ``endmodule``) got no warning, and the search for the
conditionals that break a file (#440) did not start from it; one that passed
the keyword to a macro (`` `CLOSE(module, top) ``) got the wrong warning. Now
it reads the expanded text, where the parser finds the keywords.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.parser.base import FileIR
from hdl_kgraph.parser.preprocessor import (
    LineOrigin,
    MacroTable,
    PreprocessedFile,
    Preprocessor,
)
from hdl_kgraph.pipeline import _parse_sv_task, default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore

_DIR = "preproc_structural_macro"
_DEFINES = "pass the compile's defines (-D NAME or +define+NAME)"


def _but_signals(warning: str) -> str:
    """*warning* without the signals of the dropped branches (#737), which
    test_branch_in_statement.py covers."""
    return re.sub(r"crossings over signals of the skipped .*?; (?=pass the)", "", warning)


def _warning(file: str, line: int, directive: str, what: str) -> str:
    return (
        f"{file}:{line}: {directive}: both-branches mode keeps the `ifdef branch, which a "
        f"compile without defines skips, and it {what}; {_DEFINES} to pick one branch"
    )


def _closes(file: str, line: int, directive: str, closer: str = "endmodule") -> str:
    opener = closer.removeprefix("end")
    what = f"closes a design unit it does not open (`{closer}` without `{opener}`)"
    return _warning(file, line, directive, what)


def _opens(file: str, line: int, directive: str) -> str:
    what = "opens a design unit it does not close (`module` without `endmodule`)"
    return _warning(file, line, directive, what)


def _fallback(file: str, errors: str, conditional: str, after: str = "") -> str:
    return (
        f"{file}: both-branches text does not parse ({errors}); parsed the branches a compile "
        f"without defines selects instead ({conditional}); {after}{_DEFINES} to choose the "
        "branches"
    )


def _stub(file: str, line: int, error: int) -> list[str]:
    return [
        _closes(file, line, "`ifdef TB_STUB"),
        _fallback(
            file,
            f"1 error(s): {file}:{error}: syntax error near `endmodule`",
            f"`ifdef TB_STUB at {file}:{line}",
        ),
    ]


# design -> (instances, warnings, parse errors)
_CASES: dict[str, tuple[list[str], list[str], int]] = {
    "stub.sv": (["top.u"], _stub("stub.sv", 4, 9), 0),
    "broken.sv": (
        ["top.u"],
        [
            _closes("broken.sv", 4, "`ifdef TB_STUB"),
            _fallback(
                "broken.sv",
                "2 error(s): broken.sv:9: syntax error near `endmodule`",
                "`ifdef TB_STUB at broken.sv:4",
                "1 error(s) remain: broken.sv:12: syntax error near `assign =`; ",
            ),
        ],
        1,
    ),
    # Before: "opens a design unit it does not close".
    "args.sv": (["top.u"], _stub("args.sv", 5, 10), 0),
    "header.sv": (["top.u"], _stub("header.sv", 4, 9), 0),
    # Before: the outer conditional was resolved too, and `top.v` was lost.
    "nested.sv": (["top.u", "top.v"], _stub("nested.sv", 7, 15), 0),
    "body.sv": (
        ["top.u"],
        [
            _closes("body.sv", 8, "`ifdef LABELS"),
            _closes("body.sv", 6, "`ifdef TB_STUB"),
            _fallback(
                "body.sv",
                "2 error(s): body.sv:8: syntax error near `endmodule`",
                "`ifdef TB_STUB at body.sv:6",
            ),
        ],
        0,
    ),
    "balanced.sv": (["top.u"], [], 0),
}


def _copy(fixtures_dir: Path, root: Path, design: str) -> None:
    for name in ("leaf.sv", "fast_leaf.sv"):
        shutil.copy(fixtures_dir / "preproc_fallback" / name, root / name)
    shutil.copy(fixtures_dir / _DIR / design, root / design)
    if design == "header.sv":
        shutil.copy(fixtures_dir / _DIR / "stub_macros.svh", root / "stub_macros.svh")


@pytest.mark.parametrize("design", _CASES, ids=lambda d: d.removesuffix(".sv"))
def test_a_branch_that_closes_its_module_through_a_macro_warns(
    tmp_path: Path, fixtures_dir: Path, design: str
) -> None:
    _copy(fixtures_dir, tmp_path, design)
    report = run_build(tmp_path)
    instances, warnings, errors = _CASES[design]
    assert [_but_signals(w) for w in report.preproc_warnings] == warnings
    assert report.parse_error_count == errors
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    assert instances == sorted(
        data["qualified_name"]
        for _, data in graph.nodes(data=True)
        if data["kind"] is NodeKind.INSTANCE
    )


def test_the_search_starts_from_that_branch(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#440: the first guess is the conditional that a design unit crosses, so
    it need not be found among those near the error."""
    parsed: list[str] = []

    def parse(relpath: str, text: str, line_map: list[LineOrigin]) -> FileIR:
        parsed.append(relpath)
        return _parse_sv_task(relpath, text, line_map)

    monkeypatch.setattr("hdl_kgraph.pipeline._parse_sv_task", parse)
    text = (fixtures_dir / "preproc_fallback" / "guard_pair.sv").read_text()
    stub = "  assign q = d;\nendmodule\n"
    assert stub in text
    text = text.replace(stub, "  assign q = d;\n`END_STUB\n")
    (tmp_path / "top.sv").write_text("`define END_STUB endmodule\n" + text)
    report = run_build(tmp_path, options=BuildOptions(jobs=1))
    assert "selects instead (`ifdef TB_STUB at top.sv:14); pass" in _but_signals(
        report.preproc_warnings[-1]
    )
    assert parsed.count("top.sv") == 3


# -- the preprocessor --------------------------------------------------------------


def _preprocess(tmp_path: Path, text: str, macros: MacroTable | None = None) -> PreprocessedFile:
    path = tmp_path / "unit.sv"
    path.write_text(text)
    return Preprocessor(base=tmp_path, macros=macros, branch_mode="both").preprocess(path)


@pytest.mark.parametrize(
    ("defines", "branch", "closer"),
    [
        ("`define E endmodule\n", "`E", "endmodule"),
        ("`define E endclass // endclass\n", "`E", "endclass"),
        ("`define E(kw) end``kw\n", "`E(package)", "endpackage"),
        ("`define E(kw = endmodule) kw\n", "`E()", "endmodule"),
        ("`define ID(x) x\n", "`ID(`ID(endmodule))", "endmodule"),
        ("`define A `B\n`define B wire w; \\\nendmodule\n", "`A", "endmodule"),
        # As the macro is at each use.
        ("`define E\n", "`E\n`define E endmodule\n`E\n`undef E\n`define E\n`E", "endmodule"),
        # The macro's text holds a conditional (#433).
        ("`define E endmodule\n`define F `ifndef X `E `endif\n", "`F", "endmodule"),
        # On a line read in segments (#422, #432).
        ("`define E endmodule\n", "wire w; `E `define LATER module", "endmodule"),
        # Counted once: a keyword and a macro on one line, a keyword passed to
        # a macro.
        ("`define L : m\n", "endmodule `L", "endmodule"),
        ("`define ID(x) x\n", "module n; `ID(endmodule) endmodule", "endmodule"),
        # The rest of the line behind a comment or string that ends on it.
        ("`define E endmodule\n", "/* `E\n `E */ `E", "endmodule"),
        ("`define E endmodule\n", 'x = "`E \\\n `E"; `E', "endmodule"),
    ],
)
def test_a_macro_that_closes_a_unit_warns_once(
    tmp_path: Path, defines: str, branch: str, closer: str
) -> None:
    pp = _preprocess(tmp_path, f"{defines}`ifdef T\n{branch}\n`endif\n")
    line = defines.count("\n") + 1
    assert pp.warnings == [_closes("unit.sv", line, "`ifdef T", closer)]
    assert pp.structural_conditionals == [("unit.sv", line, "`ifdef T")]


def test_a_macro_that_opens_a_unit_warns(tmp_path: Path) -> None:
    pp = _preprocess(
        tmp_path, "`define M(n) module n;\n`ifdef T\n`M(a)\n`M(b)\nendmodule\n`endif\n"
    )
    assert pp.warnings == [_opens("unit.sv", 2, "`ifdef T")]


@pytest.mark.parametrize(
    ("defines", "branch"),
    [
        # Whole units: from one macro, from two, from a macro and the source.
        ("`define U(n) module n; \\\nendmodule\n", "`U(a) `U(b)"),
        ("`define B(n) module n;\n`define E endmodule\n", "`B(a)\nwire w;\n`E"),
        ("`define E endmodule\n", "module a;\n`E"),
        # A keyword the macro drops, or names a macro, is not in the text.
        ("`define DROP(x)\n", "`DROP(endmodule)"),
        ("`define endmodule // nothing\n", "`endmodule"),
        ("", "`endmodule"),
        # In comments and strings.
        ("`define E endmodule\n", "// `E\n/* `E\n`E */ wire w;"),
        ("`define E endmodule\n", 'x = "`E"; // endmodule `E'),
        ("`define E endmodule\n", 'x = "a \\\n`E";'),
        ('`define S "endmodule"\n', "x = `S;"),
        ('`define S(x) `"x endmodule`"\n', "x = `S(module);"),
        # A quote in the macro's text does not end the string it stands in.
        ('`define NAME "n"\n', 'x = "`NAME module";'),
        ('`define NAME "n"\n`define S(x) $display("`NAME module")\n', "`S(1);"),
        # Keywords that open nothing, in one text or across two.
        ("`define V virtual interface\n", "`V bus v;"),
        ("`define V virtual\n", "`V interface bus v;"),
        ("`define C class\n", "typedef `C c;"),
        ("`define X(m) extern module m;\n", "`X(e)"),
        ("`define IC interface class\n", "`IC ic; endclass"),
    ],
)
def test_a_macro_that_crosses_no_unit_does_not_warn(
    tmp_path: Path, defines: str, branch: str
) -> None:
    pp = _preprocess(tmp_path, f"{defines}`ifdef T\n{branch}\n`endif\n")
    assert pp.warnings == []
    assert pp.structural_conditionals == []
    assert pp.ambiguous_conditionals == [("unit.sv", defines.count("\n") + 1, "`ifdef T")]


def test_a_macro_of_the_command_line_counts(tmp_path: Path) -> None:
    table = MacroTable({"E": "endmodule"})
    pp = _preprocess(tmp_path, "`ifdef T\n`E\n`endif\n", table)
    assert pp.warnings == [_closes("unit.sv", 1, "`ifdef T")]


def test_unreadable_and_endless_uses_do_not_count(tmp_path: Path) -> None:
    """Arguments that go on past the line leave the use as written; a macro
    that uses itself is expanded once. The scan adds no use and no warning."""
    text = (
        "`define E(x) endmodule\n`define R `R endclass class c;\n`ifdef T\n`E(a,\nb)\n`R\n`endif\n"
    )
    pp = _preprocess(tmp_path, text)
    assert pp.structural_conditionals == []
    assert pp.warnings == [
        "unit.sv:4: `E arguments must open and close on the invocation line; left unexpanded"
    ]
    assert [(use.name, use.line) for use in pp.macro_uses] == [("E", 4), ("R", 6)]
