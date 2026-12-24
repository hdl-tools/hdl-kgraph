"""Blank positional connections, ``cap u(, clk_b, a_q, q);`` (#508).

A blank leaves its port open. It was dropped, so every signal behind it bound to
the port before its own, and the crossing into the instance was not listed. A
leading blank was a parse error as well, though the code is valid.
"""

from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.graph.lint import run_checks
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import (
    POSITIONAL_META,
    POSITIONAL_READING,
    BuildOptions,
    default_db_path,
    run_build,
    run_update,
)
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_Defines = dict[str, str | None]
#: An unrelated define: only the branches a compile without defines selects.
_SELECT: _Defines = {"UNRELATED": ""}

_RIGHT = {"clk": "clk_b", "d": "a_q", "q": "q"}


def _build(tmp_path: Path, source: Path, defines: _Defines | None = None) -> Any:
    """Build a copy of the fixture (a file or a folder), which has no parse
    error, and check that both summary builders agree on it."""
    root = tmp_path / "root"
    if source.is_dir():
        shutil.copytree(source, root)
    else:
        root.mkdir()
        shutil.copy(source, root)
    report = run_build(root, options=BuildOptions(defines=defines or {}))
    assert (report.parse_error_count, report.preproc_warnings) == (0, [])
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    with store._connect() as conn:
        assert clock_summary_sql(conn) == summary.clock_summary(graph)
    return graph


def _bindings(graph: Any, instance: str = "u_cap") -> dict[str, str]:
    """``port -> actual`` of *instance*; the module's name for no port."""
    edges = [
        (graph.nodes[v]["name"], d["attrs"]["expr_text"])
        for u, v, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CONNECTS and graph.nodes[u]["name"] == instance
    ]
    assert len(edges) == len(dict(edges))
    return dict(edges)


def _crossings(graph: Any) -> list[tuple[str, str, str, bool]]:
    return [
        (s["signal_name"], s["driver_domain"], s["reader_domain"], s["synchronizer"] is None)
        for s in summary.clock_summary(graph)["cdc_suspects"]
    ]


def _lint(graph: Any) -> list[tuple[str, str]]:
    found = run_checks(graph, ["open-port", "unconnected-port", "undriven-signal"])
    return [(f.check, f.message) for f in found]


@pytest.mark.parametrize("defines", [None, _SELECT], ids=["both", "select"])
@pytest.mark.parametrize(
    ("name", "opened"),
    [
        ("leading.sv", ["en"]),
        ("comment.sv", ["en"]),
        ("generate.sv", ["en"]),
        ("array.sv", ["en"]),
        ("vhdl", ["en"]),
        ("middle.sv", ["en"]),
        ("two.sv", ["en", "en2"]),
        ("trailing.sv", ["o"]),
        # Controls, right before.
        ("named.sv", ["en"]),
        ("full.sv", []),
    ],
)
def test_a_blank_leaves_its_port_open(
    tmp_path: Path, fixtures_dir: Path, name: str, opened: list[str], defines: _Defines | None
) -> None:
    graph = _build(tmp_path, fixtures_dir / "blank_connections" / name, defines)
    bound = _bindings(graph)
    assert [port for port, actual in bound.items() if not actual] == opened
    assert {port: actual for port, actual in bound.items() if port in _RIGHT} == _RIGHT
    assert _crossings(graph) == [("d", "clk_a", "clk", True)]
    assert _lint(graph) == [("open-port", f"port '{p}' is explicitly left open") for p in opened]


@pytest.mark.parametrize("defines", [None, _SELECT], ids=["both", "select"])
def test_a_blank_of_the_selected_branch(
    tmp_path: Path, fixtures_dir: Path, defines: _Defines | None
) -> None:
    """The skipped branch has ``1'b1`` in its place, on the same port (#579)."""
    graph = _build(tmp_path, fixtures_dir / "blank_connections" / "conditional.sv", defines)
    bound = sorted(
        (graph.nodes[v]["name"], d["attrs"]["expr_text"], d["confidence"])
        for _u, v, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CONNECTS
    )
    skipped = [("en", "1'b1", 0.6)] if defines is None else []
    selected = [(port, actual, 1.0) for port, actual in {**_RIGHT, "en": ""}.items()]
    assert bound == sorted([*selected, *skipped])
    assert _crossings(graph) == [("d", "clk_a", "clk", True)]


@pytest.mark.parametrize(
    ("defines", "opened"), [(None, {"en": ""}), (_SELECT, {}), ({"X": ""}, {"en": ""})]
)
def test_a_blank_of_a_skipped_branch(
    tmp_path: Path, fixtures_dir: Path, defines: _Defines | None, opened: dict[str, str]
) -> None:
    """It takes no place in the list a compile without defines reads (#487)."""
    graph = _build(tmp_path, fixtures_dir / "blank_connections" / "skipped_comma.sv", defines)
    assert _bindings(graph) == {**_RIGHT, **opened}
    assert _crossings(graph) == [("d", "clk_a", "clk", True)]


@pytest.mark.parametrize("defines", [None, _SELECT], ids=["both", "select"])
def test_a_comma_too_many_shifts_nothing(
    tmp_path: Path, fixtures_dir: Path, defines: _Defines | None
) -> None:
    """The blank behind it has no port: neither the skipped ``scan_en`` nor the
    module gets a connection for it."""
    graph = _build(tmp_path, fixtures_dir / "blank_connections" / "extra_comma.sv", defines)
    assert _bindings(graph) == _RIGHT
    assert _crossings(graph) == [("d", "clk_a", "clk", True)]


@pytest.mark.parametrize("defines", [None, _SELECT], ids=["both", "select"])
def test_one_letter_names_behind_a_leading_blank(
    tmp_path: Path, fixtures_dir: Path, defines: _Defines | None
) -> None:
    graph = _build(tmp_path, fixtures_dir / "blank_connections" / "letters.sv", defines)
    assert _bindings(graph, "u_gap") == {"en": "", "d": "x", "clk": "", "q": "q[0]"}
    assert _bindings(graph, "u_cap") == {"en": "", "d": "x", "clk": "b", "q": "q[1]"}
    assert _bindings(graph, "u_bit") == {"en": "", "d": "1", "clk": "b", "q": "q[2]"}
    assert _bindings(graph, "u_call") == {"en": "", "d": "f(x, d)", "clk": "b", "q": "q[3]"}
    assert _bindings(graph, "u_end") == {"en": "", "d": "x"}
    assert _crossings(graph) == [("d", "clk_a", "clk", True)]


@pytest.mark.parametrize(
    ("statement", "expected", "errors"),
    [
        ("cap u(,);", ["", ""], 0),
        ("cap u(, , a);", ["", "", "a"], 0),
        ("cap u(, a, , b, , c, );", ["", "a", "", "b", "", "c", ""], 0),
        ('cap u(, "(,", \\e,s , c);', ["", '"(,"', "\\e,s", "c"], 0),
        ("cap u(, f(, b), c);", ["", "f(, b)", "c"], 0),
        ("cap u();", [], 0),
        ("cap u(/* none */);", [], 0),
        # A syntax error still takes its place, and is still counted.
        ("cap u(a, if, d);", ["a", "if", "d"], 1),
        ("cap u(a b, c);", ["b", "c"], 1),
        # Lists by name have no blanks: as before, commas are errors there.
        ("cap u(.a(x), );", ["x"], 1),
        ("cap u(, .a(x));", ["x"], 1),
        # Blank arguments of a call are no connections.
        ("initial t(, a);", [], 0),
    ],
)
def test_connections_of_a_list(statement: str, expected: list[str], errors: int) -> None:
    ir = SystemVerilogParser().parse(Path("t.sv"), f"module t;\n  {statement}\nendmodule\n")
    refs = [r for r in ir.unresolved_refs if r.edge_kind is EdgeKind.CONNECTS]
    assert [r.attrs["expr_text"] for r in refs] == expected
    assert ir.parse_error_count == errors


def test_columns_behind_a_leading_blank() -> None:
    """The name put in the blank does not move the columns of node ids (#435)."""
    line = "  cap u(, a); cap u(, b); cap u(, c);"
    ir = SystemVerilogParser().parse(Path("t.sv"), f"module t;\n{line}\nendmodule\n")
    ids = [n.id.rpartition("::")[2] for n in ir.nodes if n.name == "u"]
    column = line.rindex("u(") + 1
    assert ids[-1].endswith(f"@2:{column}")


# -- update of a database built before ------------------------------------------------

_REBUILT = "database predates blank positional connections"


def _set_marker(root: Path, value: str) -> None:
    with closing(sqlite3.connect(default_db_path(root))) as conn, conn:
        conn.execute("UPDATE meta SET value = ? WHERE key = ?", (value, POSITIONAL_META))


@pytest.mark.parametrize("defines", [None, _SELECT], ids=["both", "select"])
def test_update_of_an_older_database_rebuilds_once(
    tmp_path: Path, fixtures_dir: Path, defines: _Defines | None
) -> None:
    options = BuildOptions(defines=defines or {})
    shutil.copy(fixtures_dir / "blank_connections" / "middle.sv", tmp_path)
    run_build(tmp_path, options=options)
    _set_marker(tmp_path, "per-branch")
    assert run_update(tmp_path, options=options).full_rebuild_reason == _REBUILT
    assert run_update(tmp_path, options=options).up_to_date


def test_update_rebuilds_for_a_list_lost_to_a_parse_error(tmp_path: Path) -> None:
    """``u(, x)`` had no connection at all: only the parse error tells."""
    (tmp_path / "t.sv").write_text(
        "module m(input logic a, b);\nendmodule\n"
        "module t(input logic x);\n  m u();\n  initial if;\nendmodule\n"
    )
    assert run_build(tmp_path).parse_error_count > 0
    _set_marker(tmp_path, "per-branch")
    assert run_update(tmp_path).full_rebuild_reason == _REBUILT


@pytest.mark.parametrize("name", ["named.sv", "vhdl_only"])
def test_update_of_an_unaffected_database_stays_incremental(
    tmp_path: Path, fixtures_dir: Path, name: str
) -> None:
    if name == "vhdl_only":
        text = (fixtures_dir / "blank_connections" / "vhdl" / "cap.vhd").read_text()
        (tmp_path / "t.vhd").write_text(
            text + "library ieee;\nuse ieee.std_logic_1164.all;\n"
            "entity top is\n  port (c, d : in std_logic; q : out std_logic);\nend;\n"
            "architecture rtl of top is\nbegin\n"
            "  u : entity work.cap port map (open, c, d, q);\nend;\n"
        )
    else:
        shutil.copy(fixtures_dir / "blank_connections" / name, tmp_path)
    run_build(tmp_path)
    _set_marker(tmp_path, "per-branch")
    assert run_update(tmp_path).up_to_date
    (tmp_path / "new.sv").write_text("module n;\nendmodule\n")
    assert run_update(tmp_path).full_rebuild_reason is None
    meta = SqliteStore(default_db_path(tmp_path)).load_meta()
    assert meta[POSITIONAL_META] == POSITIONAL_READING
