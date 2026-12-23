"""#435: the ids of three and more same-named declarations on one source line.

The second one's id ends in ``@<line>``. The third one's used to add a row of
the preprocessed text (``top.u@4.7``), which moves with any edit of an included
header, and a fourth one on the same row got the third one's id and replaced
it in the graph. The id now adds the source column (``top.u@4:86``), and a
counter for what one macro use declares more than once (``top.m@8:3#2``).
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.ids import parse_node_id
from hdl_kgraph.parser import fallback
from hdl_kgraph.parser.preprocessor import (
    ColumnMap,
    ColumnSpan,
    LineOrigin,
    MacroTable,
    PreprocessedFile,
    Preprocessor,
)
from hdl_kgraph.parser.sv_normalize import normalize_sv_source, original_column
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore

_DIR = "node_id_column"


def _copy(tmp_path: Path, fixtures_dir: Path, *names: str) -> None:
    for name in names:
        shutil.copy(fixtures_dir / _DIR / name, tmp_path / name)


def _ids(root: Path, name: str, defines: dict[str, str | None] | None = None) -> list[str]:
    """The ids of the nodes *name* after a build, without file and kind."""
    run_build(root, options=BuildOptions(defines=defines or {}))
    graph, _files, _meta = SqliteStore(default_db_path(root)).load()
    found = [n for n, d in graph.nodes(data=True) if d["name"] == name]
    for node_id in found:
        parsed = parse_node_id(node_id)
        assert parsed is not None and parsed[1] == name.split("@")[0]
    return sorted(node_id.split(":", 3)[3] for node_id in found)


def _columns(fixtures_dir: Path, file: str, line: int, text: str) -> list[int]:
    """The 1-based columns *text* starts at on a fixture's line."""
    source = (fixtures_dir / _DIR / file).read_text().splitlines()[line - 1]
    return [m.start() + 1 for m in re.finditer(re.escape(text), source)]


def _expected(name: str, line: int, columns: list[int]) -> list[str]:
    """The ids of *name* declared at *columns* of one line."""
    rest = [f"{name}@{line}:{column}" for column in columns[2:]]
    return sorted([name, f"{name}@{line}", *rest])


# -- alternatives on one line ------------------------------------------------------


@pytest.mark.parametrize(("design", "count"), [("three.sv", 3), ("four.sv", 4)])
def test_alternatives_on_one_line_are_told_apart_by_column(
    tmp_path: Path, fixtures_dir: Path, design: str, count: int
) -> None:
    _copy(tmp_path, fixtures_dir, design, "defs.svh")
    # An instance node starts at the instance's name.
    columns = [c + 4 for c in _columns(fixtures_dir, design, 4, "sub u")]
    assert len(columns) == count
    assert _ids(tmp_path, "u") == _expected("top.u", 4, columns)


@pytest.mark.parametrize("design", ["three.sv", "four.sv"])
@pytest.mark.parametrize(
    "header",
    ["// one\n// two\n`define W 1\n", "`define W 1 \\\n + 1\n", ""],
    ids=["comments", "longer", "empty"],
)
def test_header_edit_renames_no_node(
    tmp_path: Path, fixtures_dir: Path, design: str, header: str
) -> None:
    """The a/b pair of the issue: only the included header differs."""
    _copy(tmp_path, fixtures_dir, design, "defs.svh")
    before = _ids(tmp_path, "u")
    (tmp_path / "defs.svh").write_text(header)
    assert _ids(tmp_path, "u") == before


def test_a_single_branch_keeps_the_plain_id(tmp_path: Path, fixtures_dir: Path) -> None:
    _copy(tmp_path, fixtures_dir, "three.sv", "defs.svh")
    assert _ids(tmp_path, "u", {"A": None}) == ["top.u"]


# -- macros --------------------------------------------------------------------------

_MACRO_IDS = {
    # Three uses of one macro on one line: each at its own column.
    "n": ["uses.n", "uses.n@5", "uses.n@5:13"],
    # One macro that declares four: all at the use's column.
    "m": ["declares.m", "declares.m@8", "declares.m@8:3", "declares.m@8:3#2"],
    # Behind a macro use: at their own columns, whatever its text's length.
    "x": ["behind.x", "behind.x@11", "behind.x@11:29", "behind.x@11:37"],
    # Alternatives in a macro's text (#433), and what follows them.
    "p": [
        "picks.p",
        "picks.p@14",
        "picks.p@14:3",
        "picks_behind.p",
        "picks_behind.p@17",
        "picks_behind.p@17:3",
    ],
    "r": ["picks_behind.r", "picks_behind.r@17", "picks_behind.r@17:43"],
}


def test_macro_ids_are_source_columns(fixtures_dir: Path) -> None:
    """The columns the expected ids name are those of the fixture's text."""
    assert _columns(fixtures_dir, "macros.sv", 5, "`NET")[2] == 13
    assert _columns(fixtures_dir, "macros.sv", 8, "`NETS") == [3]
    assert [c + 5 for c in _columns(fixtures_dir, "macros.sv", 11, "wire x")][2:] == [29, 37]
    assert _columns(fixtures_dir, "macros.sv", 14, "`PICK") == [3]
    assert _columns(fixtures_dir, "macros.sv", 17, "`PICK") == [3]
    assert [c + 4 for c in _columns(fixtures_dir, "macros.sv", 17, "sub r")][2:] == [43]


@pytest.mark.parametrize("name", sorted(_MACRO_IDS))
def test_declarations_from_macros(tmp_path: Path, fixtures_dir: Path, name: str) -> None:
    _copy(tmp_path, fixtures_dir, "macros.sv", "macros.svh")
    assert _ids(tmp_path, name) == _MACRO_IDS[name]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("`define PAD wire pad;", "`define PAD wire [15:0] a_much_longer_pad;"),
        ("`define PAD wire pad;", "`define PAD wire pad; \\\n  wire pad2;"),
        ("`define PAD wire pad;", "`define PAD"),
        ("`define NET wire n;", "`define NET wire [3:0] \\\n    n;"),
        ("`define NETS wire m;", "`define NETS \\\n   wire m;"),
        ("`define PICK ", "`define PICK wire more; \\\n  "),
    ],
    ids=["longer", "more-rows", "empty", "use-rows", "declares-rows", "pick-rows"],
)
def test_editing_a_macros_text_renames_no_node(
    tmp_path: Path, fixtures_dir: Path, old: str, new: str
) -> None:
    _copy(tmp_path, fixtures_dir, "macros.sv", "macros.svh")
    header = tmp_path / "macros.svh"
    text = header.read_text()
    assert old in text
    header.write_text(text.replace(old, new))
    for name, expected in _MACRO_IDS.items():
        assert _ids(tmp_path, name) == expected


# -- plain text ----------------------------------------------------------------------


def test_no_declaration_is_lost_without_macros(tmp_path: Path, fixtures_dir: Path) -> None:
    """Every one has an id of its own; a fourth had the third one's. Columns
    count characters, and not what the parser adds to a size cast."""
    _copy(tmp_path, fixtures_dir, "plain.sv")
    for name, line in (("p", 4), ("q", 5), ("r", 6)):
        columns = [c + 5 for c in _columns(fixtures_dir, "plain.sv", line, f"wire {name}")]
        assert _ids(tmp_path, name) == _expected(f"plain.{name}", line, columns)
    columns = _columns(fixtures_dir, "plain.sv", 7, "assign ")
    assert _ids(tmp_path, "assign@7") == _expected("plain.assign@7", 7, columns)


def test_parser_without_a_line_map_uses_the_text_itself() -> None:
    ir = SystemVerilogParser().parse(Path("t.sv"), "module t;\n wire a; wire a; wire a;\nendmodule")
    assert [n.id for n in ir.nodes if n.kind is NodeKind.SIGNAL] == [
        "t.sv::signal:t.a",
        "t.sv::signal:t.a@2",
        "t.sv::signal:t.a@2:23",
    ]


def test_header_spliced_four_times(tmp_path: Path, fixtures_dir: Path) -> None:
    _copy(tmp_path, fixtures_dir, "spliced.sv", "spliced.svh")
    expected = ["spliced.s", "spliced.s@1", "spliced.s@1:8", "spliced.s@1:8#2"]
    assert _ids(tmp_path, "s") == expected
    # Before, a line above the first `include renamed the header's nodes.
    source = (tmp_path / "spliced.sv").read_text()
    (tmp_path / "spliced.sv").write_text("// a comment\n" + source)
    assert _ids(tmp_path, "s") == expected


def test_two_includers_share_the_headers_nodes(tmp_path: Path) -> None:
    """The header's third declaration is one node, as its first two are,
    wherever its includers put it in their output."""
    (tmp_path / "h.svh").write_text("module h; wire s; wire s; wire s; endmodule\n")
    (tmp_path / "a.sv").write_text('`include "h.svh"\n')
    (tmp_path / "b.sv").write_text('// moved down\n\n`include "h.svh"\n')
    assert _ids(tmp_path, "s") == ["h.s", "h.s@1", "h.s@1:32"]


# -- the column map --------------------------------------------------------------------


def _preprocess(
    tmp_path: Path, text: str, defines: dict[str, str | None] | None = None
) -> PreprocessedFile:
    path = tmp_path / "unit.sv"
    path.write_text(text)
    pre = Preprocessor(
        base=tmp_path, macros=MacroTable(defines), branch_mode="select" if defines else "both"
    )
    return pre.preprocess(path)


_DEFINES = (
    "`define E\n"
    "`define S m0\n"
    "`define L m0 m0 m0 m0 m0 m0 m0\n"
    "`define R m0 \\\n m0 \\\n m0\n"
    "`define ARG(x) m0 x m0 m0\n"
    "`define IN `L `S\n"
    "`define D `ifdef A m0 `else m0 m0 `endif m0\n"
    "`define O m0 `ifdef A m0\n"
    "`define T `D `ARG(m0)\n"
)


@pytest.mark.parametrize(
    "line",
    [
        "t0 t1",
        "t0 `S t1 `L t2 `E t3",
        "`L t0 `R t1 `S t2",
        "`R `R t0",
        "`ARG(m0) t0 `ARG (`L) t1",
        "`IN t0 `UNDEFINED t1 `__LINE__ t2 `__FILE__ t3",
        "t0 `ifdef A t1 `L t2 `else `L t3 `R t4 `endif t5",
        "`L t0 `ifdef A t1 `endif `L t2 `undef L t3 `L t4",
        "`L t0 `D t1 `L t2",
        "t0 `O t1 `else t2 `L t3 `endif t4",
        "`T t0 `D t1",
        "/* `L */ `L /* t0 */ t1",
        "`L t0 `define X t9",
        "t0 `D `D t1",
    ],
)
@pytest.mark.parametrize("defines", [None, {"A": None}, {"B": None}], ids=["both", "A", "B"])
def test_every_output_character_knows_its_source_column(
    tmp_path: Path, line: str, defines: dict[str, str | None] | None
) -> None:
    """A word of the line itself (``t0``) is at its own column; a word of a
    macro's text (``m0``) is at the column of a use on the line."""
    pp = _preprocess(tmp_path, f"{_DEFINES}{line}\n", defines)
    uses = {m.start() for m in re.finditer("`", line)}
    seen = 0
    for origin, text in zip(pp.line_map, pp.text.split("\n"), strict=False):
        for word in re.finditer(r"\b[tm]\d\b", text):
            column = origin.source_column(word.start())
            seen += 1
            if word[0] == "m0":
                assert column in uses
            else:
                assert line[column:].startswith(word[0])
    assert seen


def test_column_map_of_a_line(tmp_path: Path) -> None:
    """A line without a macro use or a directive carries no map, and the map
    is no part of a line origin's identity."""
    pp = _preprocess(tmp_path, "`define W 12\\\n34\na b\nx `W y\n")
    assert pp.text.splitlines()[3:] == ["x 12", "34 y"]
    assert [origin.columns for origin in pp.line_map[:3]] == [None] * 3
    first, second = pp.line_map[3:]
    assert first == second == LineOrigin("unit.sv", 4)
    assert [first.source_column(c) for c in range(4)] == [0, 1, 2, 2]
    assert [second.source_column(c) for c in range(4)] == [2, 2, 4, 5]


def test_original_column_skips_inserted_parentheses() -> None:
    line = "a = f(b)'(1) + g((c))'(2); d"
    parsed = normalize_sv_source(line)
    assert parsed == "a = (f(b))'(1) + (g((c)))'(2); d"
    assert original_column(line, parsed[: parsed.index("d")]) == line.index("d")
    assert original_column(line, parsed[: parsed.index("g")]) == line.index("g")
    assert original_column(line, "a =") == 3


def test_fallback_does_not_reuse_a_text_with_other_columns() -> None:
    """Equal texts from other columns give other ids, so the search parses
    both; equal ones are parsed once."""
    moved = ColumnMap([ColumnSpan(0, 5, False)], 0)
    texts = [
        PreprocessedFile("t.sv", text="x\n", line_map=[LineOrigin("t.sv", 1, columns=columns)])
        for columns in (None, moved, moved)
    ]
    parsed: list[PreprocessedFile] = []

    def parse(pp: PreprocessedFile):
        parsed.append(pp)
        return SystemVerilogParser().parse(Path("t.sv"), pp.text, line_map=pp.line_map)

    both = fallback.Reading(texts[0], parse(texts[0]))
    pending = iter(texts[1:])
    search = fallback._Search(both, lambda _conditionals: next(pending), parse)
    search.read(None)
    search.read(None)
    assert parsed == texts[:2]
