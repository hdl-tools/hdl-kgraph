"""#485: a macro name inside a string literal is text, not a use of the macro.

IEEE 1800 22.5.1: no macro substitution in a string literal. It was expanded, so
a quote in the macro's text ended the string and the rest of it was read as code;
with a ``//`` in it (a URL) the code behind the string became a comment, and a
crossing there was not listed. A string in macro quotes (`` `" ``) is not a
literal: arguments and macros are substituted in it, as before.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from hdl_kgraph import pipeline
from hdl_kgraph.parser import preprocessor
from hdl_kgraph.parser.preprocessor import MacroTable, PreprocessedFile, Preprocessor
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore

_DIR = "preproc_strings"
_URL = '`define URL "http://example.com/errata"\n'


def _preprocess(tmp_path: Path, text: str) -> PreprocessedFile:
    path = tmp_path / "unit.sv"
    path.write_text(text)
    return Preprocessor(base=tmp_path, macros=MacroTable()).preprocess(path)


def _code(pp: PreprocessedFile) -> str:
    return "\n".join(line for line in pp.text.split("\n") if line.strip())


def _uses(pp: PreprocessedFile) -> list[str]:
    return [use.name for use in pp.macro_uses]


def _suspects(root: Path) -> list[tuple[str, str, str, str]]:
    with SqliteStore(default_db_path(root))._connect() as conn:
        rows = dict(conn.execute("SELECT * FROM summaries").fetchall())
    return [
        (s["signal_name"], s["driver_domain"], s["reader_domain"], s["why"])
        for s in json.loads(rows["clock_domains"])["cdc_suspects"]
    ]


def _expanded(root: Path) -> list[str]:
    graph, _files, _meta = SqliteStore(default_db_path(root)).load()
    return sorted(
        str(dst).rsplit(":", 1)[-1]
        for _src, dst, data in graph.edges(data=True)
        if data["kind"] is EdgeKind.USES_MACRO
    )


@pytest.mark.parametrize("name", ["`URL", "URL"], ids=["macro", "control"])
def test_crossing_behind_a_string_is_listed(tmp_path: Path, fixtures_dir: Path, name: str) -> None:
    text = (fixtures_dir / _DIR / "cdc.sv").read_text()
    (tmp_path / "cdc.sv").write_text(text.replace("see `URL", f"see {name}"))
    assert run_build(tmp_path).parse_error_count == 0
    assert _suspects(tmp_path) == [("a_q", "clk_a", "clk_b", "no_synchronizer")]
    assert _expanded(tmp_path) == []


def test_update_of_a_database_with_a_cut_string(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One that the version before wrote: no file changed, but it is read again (#526)."""
    shutil.copy(fixtures_dir / _DIR / "cdc.sv", tmp_path)
    with monkeypatch.context() as old:
        old.setattr(preprocessor, "_literals", lambda _text, _scan: [])
        old.setattr(pipeline, "_tool_fingerprint", lambda: "the version before")
        assert run_build(tmp_path).parse_error_count == 1
    assert _suspects(tmp_path) == []
    assert run_update(tmp_path).full_rebuild_reason is not None
    assert _suspects(tmp_path) == [("a_q", "clk_a", "clk_b", "no_synchronizer")]


def test_strings_of_all_kinds(tmp_path: Path, fixtures_dir: Path) -> None:
    shutil.copy(fixtures_dir / _DIR / "tokens.sv", tmp_path)
    assert run_build(tmp_path).parse_error_count == 0
    assert [s[:3] for s in _suspects(tmp_path)] == [("a_q", "clk_a", "clk_b")]
    # `URL only by `SHOW, outside its string.
    assert set(_expanded(tmp_path)) == {"N", "SEE", "SHOW", "URL"}
    text = _code(_preprocess(tmp_path, (tmp_path / "tokens.sv").read_text()))
    assert '$display("\\"see\\" `URL"); q[0] <= a_q;' in text
    assert '      `URL"); q[1] <= a_q;' in text
    assert '$display("see `URL"); q[2] <= a_q;' in text
    assert '$display("a_q is 3", "http://example.com/errata"); q[3] <= a_q;' in text


@pytest.mark.parametrize(
    "define",
    [
        '`define M "hello"\n',
        "`define M if (!(x)) begin \\\n  y = 1; \\\n end\n",
        "`define M hello\n",
        "`define M(a) a\n",
        "",
    ],
    ids=["quoted", "lines", "word", "function", "undefined"],
)
def test_macro_named_in_a_string(tmp_path: Path, define: str) -> None:
    """The string is as written, whatever the macro is, and there is no use of it."""
    line = '    $display("use `M here");'
    source = f"{define}module top;\n  initial begin\n{line}\n  end\nendmodule\n"
    pp = _preprocess(tmp_path, source)
    assert line in pp.text.split("\n")
    assert (_uses(pp), pp.warnings) == ([], [])
    assert run_build(tmp_path).parse_error_count == 0
    assert _expanded(tmp_path) == []


@pytest.mark.parametrize(
    ("line", "expected", "uses"),
    [
        # In a literal: an escaped quote or backslash before, several, predefined ones.
        (r'"\"`N"', r'"\"`N"', []),
        (r'"\\" `N "`N"', r'"\\" 3 "`N"', ["N"]),
        ('"`N" `N "`N"', '"`N" 3 "`N"', ["N"]),
        ('"`__FILE__ `__LINE__"', '"`__FILE__ `__LINE__"', []),
        ('"/* `N" `N', '"/* `N" 3', ["N"]),
        ('/* " */ `N /* " */', '/* " */ 3 /* " */', ["N"]),
        # An escaped identifier ends at a quote.
        ('\\a"`N"', '\\a"`N"', []),
        # Outside, a macro whose text is a string.
        ("f(`MSG)", 'f("hi `N")', ["MSG"]),
        # A literal in an argument.
        ('`ID("`N") `ID(`N)', '"`N" 3', ["ID", "ID", "N"]),
        # Macro quotes: arguments and macros, nested ones too.
        ("`Q", '"n 3"', ["Q", "N"]),
        ("`STR(a `N)", '"a 3"', ["STR", "N"]),
        ('`STR(a "`N" b)', '"a "3" b"', ["STR", "N"]),
        ("`OUT(b)", '"b 3" "`N"', ["OUT", "ID", "N"]),
        ("`ESC(x)", r'"\"x\" 3"', ["ESC", "N"]),
        ("`PASTE(x)", 'x_q "x_q"', ["PASTE"]),
        # No end: nothing says what is in the string.
        ('"a `N', '"a 3', ["N"]),
    ],
)
def test_what_is_a_string_literal(
    tmp_path: Path, line: str, expected: str, uses: list[str]
) -> None:
    defines = (
        '`define N 3\n`define MSG "hi `N"\n`define ID(x) x\n`define Q `"n `N`"\n'
        '`define STR(x) `"x`"\n`define OUT(x) `ID(`"x `N`") "`N"\n'
        '`define ESC(x) `"`\\`"x`\\`" `N`"\n`define PASTE(x) x``_q `"x``_q`"\n'
    )
    pp = _preprocess(tmp_path, f"{defines}{line}\n")
    assert _code(pp) == expected
    assert _uses(pp) == uses


def test_macro_quotes_in_a_text_with_a_directive(tmp_path: Path) -> None:
    """Such a text is read piece by piece (#433); its strings are the same."""
    pp = _preprocess(
        tmp_path,
        '`define SET(x) `define N x \\\n f(`"x `N`", "`N");\n`SET(4)\ng(`N);\n',
    )
    assert _code(pp).split() == ['f("4', '4",', '"`N");', "g(4);"]


@pytest.mark.parametrize(
    "use",
    [
        '`define INC(f) `include `"f`"\n`INC(body.svh)\n',
        '`define INC(f) `include `"`DIR/f`"\n`define DIR .\n`INC(body.svh)\n',
        '`define DIR .\n`include "`DIR/body.svh"\n',
        '`define DIR .\n`define BODY "`DIR/body.svh"\n`include `BODY\n',
    ],
    ids=["macro-quotes", "macro-in-macro-quotes", "in-the-path", "in-a-path-macro"],
)
def test_include_path_is_still_expanded(tmp_path: Path, use: str) -> None:
    """Not a literal as in an expression: without it the header would be missing."""
    (tmp_path / "body.svh").write_text("wire body;\n")
    pp = _preprocess(tmp_path, use)
    assert (_code(pp), pp.warnings) == ("wire body;", [])


def test_columns_behind_a_string(tmp_path: Path) -> None:
    """The map of a line goes on behind a string with a macro name (#435)."""
    pp = _preprocess(tmp_path, '`define N 345\n"`N" `N x\n')
    origin = pp.line_map[1]
    assert pp.text.split("\n")[1] == '"`N" 345 x'
    assert [origin.source_column(c) for c in (0, 1, 5, 9)] == [0, 1, 5, 8]
