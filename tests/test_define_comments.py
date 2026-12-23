"""A comment after a `` `define `` is not part of the macro text (IEEE 1800 22.5.1).

Kept in the body, a trailing ``// ...`` swallowed the rest of every line the
macro was used on: ``localparam P = `M ;`` lost its ``;`` and failed to parse,
while VCS and Xcelium compile it cleanly.
"""

import shutil
from pathlib import Path

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.parser.preprocessor import MacroTable, PreprocessedFile, Preprocessor
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore


def preprocess(tmp_path: Path, text: str) -> PreprocessedFile:
    path = tmp_path / "unit.sv"
    path.write_text(text)
    return Preprocessor(base=tmp_path, macros=MacroTable()).preprocess(path)


def body(tmp_path: Path, define: str) -> str:
    return preprocess(tmp_path, define + "\n").macro_defs[0].body


@pytest.mark.parametrize(
    ("define", "expected"),
    [
        ("`define A 5'b0 // trailing", "5'b0"),
        ("`define A 5'b0 /* block */", "5'b0"),
        ("`define A x /* mid */ + y", "x   + y"),
        ("`define A // only a comment", ""),
        ("`define A x /* unterminated", "x"),
        ('`define A "http://h/p" // c', '"http://h/p"'),
        ('`define A "a\\"//b" // c', '"a\\"//b"'),
        ('`define A "/* kept */"', '"/* kept */"'),
        ("`define F(a, b) (a + b) // sum", "(a + b)"),
    ],
)
def test_define_body_drops_comments(tmp_path: Path, define: str, expected: str) -> None:
    assert body(tmp_path, define) == expected


def test_comment_free_body_unchanged(tmp_path: Path) -> None:
    # The nearest case that must stay byte-identical: no comment at all.
    assert body(tmp_path, "`define A  {a, b} / 2") == "{a, b} / 2"


def test_continued_body_keeps_lines_after_a_comment(tmp_path: Path) -> None:
    pp = preprocess(tmp_path, "`define M wire a; // first \\\nwire b;\nmodule m;\n`M\nendmodule\n")
    assert pp.macro_defs[0].body == "wire a; \nwire b;"


def test_nested_use_keeps_the_semicolon(tmp_path: Path) -> None:
    pp = preprocess(
        tmp_path,
        "`define RD 5'b0\n`define LT `RD // no LT read\nlocalparam P = `LT ;\n",
    )
    assert pp.text.splitlines()[2] == "localparam P = 5'b0 ;"


def test_build_reports_no_parse_error(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "proj"
    shutil.copytree(fixtures_dir / "define_comments", root)
    monkeypatch.chdir(root)
    result = CliRunner().invoke(main, ["build", str(root), "-f", "rtl.f", "--no-config", "-v"])
    assert result.exit_code == 0, result.output
    assert "parse errors" not in result.output

    g, _, _ = SqliteStore(root / ".hdl-kgraph" / "graph.db").load()
    params = {d["name"] for _, d in g.nodes(data=True) if d["kind"] is NodeKind.PARAMETER}
    assert {"PTM_RD", "PTM_PGM", "PTM_LT_RD", "PTM_HT_RD"} <= params
    bodies = {
        d["name"]: d["attrs"]["body"] for _, d in g.nodes(data=True) if d["kind"] is NodeKind.MACRO
    }
    assert bodies["MODE_LT_RD"] == "`MODE_RD"
    assert bodies["MODE_URL"] == '"http://example.invalid/a"'
