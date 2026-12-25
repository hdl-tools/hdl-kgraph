"""Positional connections and `` `ifdef `` branches (#487).

With no defines, a port of a skipped branch took a place in the port list, and
a connection of one a place in the connection list, so the connections behind
it bound to the wrong ports: a clock to a scan enable, data to a clock. The
crossing into the instance was then not listed. A connection now binds as in a
compile without defines; those of skipped branches are matched apart, at 0.6.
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
from hdl_kgraph.parser.base import match_positional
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

#: An unrelated define: only the branches a compile without defines selects.
_SELECT: dict[str, str | None] = {"UNRELATED": ""}

#: ``(port, expression, confidence)``; the module's name for no port.
_Binding = tuple[str, str, float]

_RIGHT: list[_Binding] = [("clk", "clk_b", 1.0), ("d", "a_q", 1.0), ("q", "q", 1.0)]
_CROSSING = [("d", "clk_a", "clk", 1.0)]


def _build(
    tmp_path: Path, fixtures_dir: Path, name: str, defines: dict[str, str | None] | None = None
) -> Any:
    """Build a copy of the fixture and check both summary builders agree on it."""
    root = tmp_path / ("select" if defines else "both")
    root.mkdir()
    shutil.copy(fixtures_dir / "positional_ports" / name, root / name)
    report = run_build(root, options=BuildOptions(defines=defines or {}))
    assert (report.parse_error_count, report.preproc_warnings) == (0, [])  # no fallback
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    with store._connect() as conn:
        assert clock_summary_sql(conn) == summary.clock_summary(graph)
    return graph


def _bindings(
    graph: Any, instance: str = "u_cap", kind: EdgeKind = EdgeKind.CONNECTS
) -> list[_Binding]:
    """What the connections (or overrides) of *instance* bind to, in order."""
    text = "expr_text" if kind is EdgeKind.CONNECTS else "value_text"
    edges = [
        (d["attrs"].get("position", 0), graph.nodes[v]["name"], d["attrs"][text], d["confidence"])
        for u, v, d in graph.edges(data=True)
        if d["kind"] is kind and graph.nodes[u]["name"] == instance
    ]
    return [(port, expr, conf) for _at, port, expr, conf in sorted(edges)]


def _crossings(graph: Any) -> list[tuple[str, str, str, float]]:
    return [
        (s["signal_name"], s["driver_domain"], s["reader_domain"], s["confidence"])
        for s in summary.clock_summary(graph)["cdc_suspects"]
    ]


@pytest.mark.parametrize(
    "name",
    [
        "first.sv",
        "nonansi.v",
        "middle.sv",
        "two.sv",
        "nonansi_two.v",
        "last.sv",
        "connection.sv",
        "both.sv",
    ],
)
def test_unconditional_connections_bind_as_in_the_compile(
    tmp_path: Path, fixtures_dir: Path, name: str
) -> None:
    graph = _build(tmp_path, fixtures_dir, name)
    assert [b for b in _bindings(graph) if b[2] == 1.0] == _RIGHT
    assert _crossings(graph) == _CROSSING
    compiled = _build(tmp_path, fixtures_dir, name, _SELECT)
    assert _bindings(compiled) == _RIGHT
    assert _crossings(compiled) == _CROSSING


@pytest.mark.parametrize(
    ("name", "conditional"),
    [
        ("first.sv", []),
        # It stands in the place of `clk_b` (#579).
        ("connection.sv", [("clk", "clk_a", 0.6)]),
        ("both.sv", [("scan_en", "scan", 0.6)]),
        # `clk_b` is the other copy of `clk`, not the scan clock.
        ("repeated.sv", [("cap", "clk_b", 0.6), ("scan_clk", "s_clk", 0.6)]),
    ],
)
def test_conditional_connections_bind_to_conditional_ports(
    tmp_path: Path, fixtures_dir: Path, name: str, conditional: list[_Binding]
) -> None:
    bindings = _bindings(_build(tmp_path, fixtures_dir, name))
    assert [b for b in bindings if b[2] < 1.0] == conditional
    assert [b for b in bindings if b[2] == 1.0] == _RIGHT


def test_branches_with_different_ports(tmp_path: Path, fixtures_dir: Path) -> None:
    """The skipped branch has two ports, the selected one another one."""
    selected = [("tie", "1'b0", 1.0), *_RIGHT]
    graph = _build(tmp_path, fixtures_dir, "branches.sv")
    assert _bindings(graph) == selected
    assert _bindings(graph, "u_both") == [
        ("scan_en", "s_en", 0.6),
        ("scan_in", "s_in", 0.6),
        *selected[:-1],
        ("q", "q2", 1.0),
    ]
    assert _crossings(graph) == _CROSSING
    compiled = _build(tmp_path, fixtures_dir, "branches.sv", _SELECT)
    assert _bindings(compiled) == selected


def test_named_and_wildcard_connections(tmp_path: Path, fixtures_dir: Path) -> None:
    """The `.*` leaves out `d` and `q`, which the instance connects by name (#720)."""
    graph = _build(tmp_path, fixtures_dir, "named.sv")
    assert sorted(_bindings(graph)) == _RIGHT
    assert sorted(_bindings(graph, "u_star")) == [
        ("clk", ".*", 1.0),
        ("d", "a_q", 1.0),
        ("q", "", 1.0),
        ("scan_en", ".*", 1.0),
    ]
    assert _crossings(graph) == _CROSSING


def test_an_instance_that_needs_a_define_keeps_its_ports(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """A compile without defines rejects it, so a conditional port is there.
    Bound to the unconditional ones, `clk` would be `scan` and the crossing gone."""
    graph = _build(tmp_path, fixtures_dir, "missing_define.sv")
    assert _bindings(graph) == [("scan_en", "scan", 1.0), *_RIGHT]
    assert _crossings(graph) == _CROSSING


def test_an_instance_of_a_skipped_branch(tmp_path: Path, fixtures_dir: Path) -> None:
    """All its connections are conditional: none is set apart."""
    graph = _build(tmp_path, fixtures_dir, "skipped_instance.sv")
    right = [(port, expr, 0.6) for port, expr, _ in _RIGHT]
    assert _bindings(graph, "u_scan") == [("scan_en", "scan", 0.6), *right]
    assert _bindings(graph) == _RIGHT


def test_a_unit_of_a_skipped_branch(tmp_path: Path, fixtures_dir: Path) -> None:
    """All its ports are conditional: none is set apart."""
    graph = _build(tmp_path, fixtures_dir, "skipped_unit.sv")
    assert _bindings(graph) == _RIGHT
    assert _crossings(graph) == [("d", "clk_a", "clk", 0.6)]


def test_positional_parameters(tmp_path: Path, fixtures_dir: Path) -> None:
    graph = _build(tmp_path, fixtures_dir, "params.sv")
    overrides = [_bindings(graph, inst, EdgeKind.PARAMETERIZES) for inst in ("u_port", "u_over")]
    assert overrides == [
        [("W", "8", 1.0)],
        [("W", "16", 0.6), ("W", "8", 1.0), ("D", "4", 1.0)],  # 16 with BIG (#579)
    ]
    compiled = _build(tmp_path, fixtures_dir, "params.sv", _SELECT)
    # W is 8, so each element of the array takes 8 of the 16 bits (#369).
    for g in (graph, compiled):
        sliced = [
            (g.nodes[u]["name"], d["attrs"].get("select"))
            for u, _, d in g.edges(data=True)
            if d["kind"] is EdgeKind.READS and d["attrs"].get("via_port") == "a"
        ]
        assert sorted(sliced) == [("u_over", "static"), ("u_port", "static")]


def test_no_false_lint_on_the_instance(tmp_path: Path, fixtures_dir: Path) -> None:
    graph = _build(tmp_path, fixtures_dir, "first.sv")
    found = run_checks(graph, ["undriven-signal", "unconnected-port"])
    assert [f.message for f in found] == ["port 'scan_en' of cap is not connected"]


_C, _P = True, False


@pytest.mark.parametrize(
    ("connections", "declared", "bound"),
    [
        # No conditional: by position; a connection too many binds to none.
        ("a b", [_P, _P], [0, 1]),
        ("a b c", [_P, _P], [0, 1, None]),
        ("a", [_P, _P], [0]),
        # Conditional ones, by the unconditional ones before them, in order.
        ("?a b ?c ?d e", [_C, _P, _C, _C, _P], [0, 1, 2, 3, 4]),
        ("a ?b c", [_C, _P, _P], [1, None, 2]),
        ("?a ?b c", [_C, _P], [0, None, 1]),
        ("?a b", [_C, _C, _P], [0, 2]),
        # Too many: one that repeats an unconditional connection gives way.
        ("?c ?a c", [_C, _P], [None, 0, 1]),
        ("?c c", [_C, _P], [0, 1]),
        # More unconditional connections than ports: conditional ports fill in.
        ("a b c", [_C, _C, _P, _P], [0, 2, 3]),
        ("a b c ?d e", [_C, _P, _P, _C, _P], [0, 1, 2, 3, 4]),
        ("a b c", [_C, _P], [0, 1, None]),
    ],
)
def test_match_positional(connections: str, declared: list[bool], bound: list[int | None]) -> None:
    pairs = [(c.startswith("?"), c.lstrip("?")) for c in connections.split()]
    assert match_positional(pairs, declared) == bound


# -- update of a database built before ------------------------------------------------

_REBUILT = "database predates positional bindings per `ifdef branch"


def _replace(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


def _forget_marker(root: Path) -> None:
    with closing(sqlite3.connect(default_db_path(root))) as conn, conn:
        conn.execute("DELETE FROM meta WHERE key = ?", (POSITIONAL_META,))


@pytest.mark.parametrize("name", ["first.sv", "connection.sv", "params.sv"])
def test_update_of_an_older_database_rebuilds_once(
    tmp_path: Path, fixtures_dir: Path, name: str
) -> None:
    """A clean caller would keep the wrong bindings, though no file changed."""
    shutil.copy(fixtures_dir / "positional_ports" / name, tmp_path / name)
    run_build(tmp_path)
    assert run_update(tmp_path).up_to_date
    _forget_marker(tmp_path)
    assert run_update(tmp_path).full_rebuild_reason == _REBUILT
    assert run_update(tmp_path).up_to_date


def test_update_of_an_older_unaffected_database_stays_incremental(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """Neither one without conditionals nor one built with defines. Both connect
    by name: any positional connection rebuilds for #508."""
    plain, select = tmp_path / "plain", tmp_path / "select"
    for root in (plain, select):
        root.mkdir()
    (plain / "t.sv").write_text(
        "module m(input logic a);\nendmodule\nmodule t(input logic x);\n  m u(.a(x));\nendmodule\n"
    )
    shutil.copy(fixtures_dir / "positional_ports" / "first.sv", select / "t.sv")
    _replace(select / "t.sv", "u_cap(clk_b, a_q, q)", "u_cap(.clk(clk_b), .d(a_q), .q(q))")
    for root, options in ((plain, BuildOptions()), (select, BuildOptions(defines=_SELECT))):
        run_build(root, options=options)
        _forget_marker(root)
        assert run_update(root, options=options).up_to_date
        with (root / "t.sv").open("a") as f:
            f.write("// edited\n")
        assert run_update(root, options=options).full_rebuild_reason is None
        assert SqliteStore(default_db_path(root)).load_meta()[POSITIONAL_META] == POSITIONAL_READING
