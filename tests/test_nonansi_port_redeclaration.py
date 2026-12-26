"""A non-ANSI port redeclared as a net or variable is one PORT (#450).

``output [7:0] q; reg [7:0] q;`` (LRM §23.2.2.1) declares one object twice.
Pass 1 made a PORT, without type or width, and a SIGNAL beside it. The
linker sent dataflow on the name to the PORT (#54), so the SIGNAL was linted
as undriven and unread, SDC net and register names bound the wrong node or
both, and a multi-bit crossing read as one bit wide, so a 2-flop on it passed.

The ANSI spelling of each design is the control.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import analysis, lint, summary
from hdl_kgraph.parser.systemverilog import SystemVerilogParser, _merged_type
from hdl_kgraph.pipeline import (
    PORT_DECLS_META,
    PORT_DECLS_READING,
    BuildOptions,
    default_db_path,
    run_build,
    run_update,
)
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "nonansi_redecl"
_NETS = (NodeKind.PORT, NodeKind.SIGNAL)
_TYPE_ATTRS = ("type_text", "net_type", "unpacked_dims", "is_net", "attributes")


def _parse(text: str) -> Any:
    ir = SystemVerilogParser().parse(Path("t.sv"), text)
    assert ir.parse_error_count == 0
    return ir


def _nets(nodes: Any) -> list[tuple[str, str, dict[str, object]]]:
    """``(kind, name, type attrs)`` of each PORT and SIGNAL, in node order."""
    return [
        (n.kind.value, n.name, {k: n.attrs[k] for k in _TYPE_ATTRS if k in n.attrs})
        for n in nodes
        if n.kind in _NETS
    ]


def _build(tmp_path: Path, src: Path, **options: Any) -> Any:
    """Build a copy of *src* and check both summary builders agree on it."""
    root = tmp_path / src.name
    shutil.copytree(src, root)
    run_build(root, options=BuildOptions(**options))
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    with store._connect() as conn:
        assert clock_summary_sql(conn) == summary.clock_summary(graph)
    return graph


def _cli(root: Path, *args: str) -> str:
    result = CliRunner().invoke(main, [*args, "--db", str(default_db_path(root))])
    assert result.exit_code == 0, result.output
    return result.output


# -- the parser ------------------------------------------------------------------

_REG = {"is_net": False, "type_text": "reg"}

#: forms.sv: each port's type attrs, in header order.
_FORMS: dict[str, dict[str, object]] = {
    "clk": {},
    "d": {"is_net": True, "net_type": "wire"},
    "a": _REG,
    "b": {"is_net": False, "type_text": "logic"},
    "c": {"is_net": False, "type_text": "reg [7:0]"},
    "e": {"is_net": True, "net_type": "wire"},
    "f": {"is_net": False, "type_text": "reg [1:0]"},
    "g": {"is_net": False, "type_text": "reg [3:0]"},
    "h": {"is_net": False, "type_text": "reg [7:0]"},
    "i": {"is_net": False, "type_text": "reg signed [7:0]"},
    "j": {"is_net": False, "type_text": "integer"},
    "k": {"type_text": "reg [7:0]"},
    "l": {"net_type": "wire", "type_text": "[3:0]"},
    "m": {"type_text": "logic", "unpacked_dims": "[0:3]"},
    "o": {"type_text": "logic"},
    "p": {"type_text": "logic [2:0]"},
    "r": {"type_text": "[1:0]"},
    "s": {**_REG, "attributes": {"ASYNC_REG": "TRUE"}},
    "t": {"is_net": False, "type_text": "reg [7:0]", "unpacked_dims": "[0:3]"},
    "u": {"type_text": "my_type"},
}


def test_each_form_is_one_typed_port(fixtures_dir: Path) -> None:
    ir = _parse((fixtures_dir / _DIR / "forms.sv").read_text())
    assert _nets(ir.nodes) == [
        *(("port", name, attrs) for name, attrs in _FORMS.items()),
        ("signal", "n1", _REG),
        ("signal", "n2", {"is_net": True, "net_type": "wire", "type_text": "[7:0]"}),
    ]
    ports = [n for n in ir.nodes if n.kind is NodeKind.PORT]
    assert [p.attrs["index"] for p in ports] == list(range(len(_FORMS)))
    assert {p.line_span[0] for p in ports} == {3}  # the header line, as before
    # One DECLARES edge per node: none dangles from a dropped SIGNAL.
    declared = [e.dst for e in ir.local_edges if e.kind is EdgeKind.DECLARES]
    assert sorted(declared) == sorted({n.id for n in ir.nodes if n.kind is not NodeKind.FILE})


def test_an_initializer_keeps_its_dataflow(fixtures_dir: Path) -> None:
    ir = _parse((fixtures_dir / _DIR / "forms.sv").read_text())
    inits = {n.id: n for n in ir.nodes if n.attrs.get("decl_init")}
    refs = [
        (inits[r.src_id].line_span[0], r.edge_kind.value, r.target_name)
        for r in ir.unresolved_refs
        if r.src_id in inits
    ]
    assert refs == [(14, "drives", "e"), (14, "reads", "d"), (35, "drives", "s")]


def test_a_name_of_an_inner_scope_stays_its_own_signal(fixtures_dir: Path) -> None:
    ir = _parse((fixtures_dir / _DIR / "scopes.sv").read_text())
    scopes = [n for n in ir.nodes if n.qualified_name.startswith("scopes.")]
    assert _nets(scopes) == [
        ("port", "clk", {}),
        ("port", "sel", {}),
        ("port", "q", _REG),  # `generate reg q; endgenerate` is no scope
        ("signal", "sel", {"is_net": False, "type_text": "reg [7:0]"}),
        ("signal", "sel", {"is_net": True, "net_type": "wire", "type_text": "[3:0]"}),
        ("signal", "sel", {"is_net": True, "net_type": "wire", "type_text": "[1:0]"}),
        ("signal", "sel", {"is_net": False, "type_text": "reg [8:0]"}),
    ]
    # Another unit's `sel` is not the port `sel` of the first.
    other = [n for n in ir.nodes if n.qualified_name.startswith("other.")]
    assert _nets(other) == [
        ("port", "q", {}),
        ("signal", "sel", {"is_net": True, "net_type": "wire"}),
    ]


@pytest.mark.parametrize("unit", ["interface", "program"])
def test_other_design_units_merge_too(unit: str) -> None:
    ir = _parse(f"{unit} u (q);\n  output [1:0] q;\n  reg [1:0] q;\nend{unit}\n")
    assert _nets(ir.nodes) == [("port", "q", {"is_net": False, "type_text": "reg [1:0]"})]


@pytest.mark.parametrize(
    "body",
    ["output [7:0] q;\n  reg q = 0;", "reg q = 0;\n  output [7:0] q;"],
    ids=["after", "before"],
)
def test_a_port_missing_from_the_header_merges_in_either_order(body: str) -> None:
    ir = _parse(f"module m (clk);\n  input clk;\n  {body}\nendmodule\n")
    assert _nets(ir.nodes) == [
        ("port", "clk", {}),
        ("port", "q", {"is_net": False, "type_text": "reg [7:0]"}),
    ]
    assert [r.target_name for r in ir.unresolved_refs] == ["q"]  # the initializer
    assert not [e for e in ir.local_edges if "signal:" in e.dst]


def test_an_ansi_port_keeps_the_type_its_header_gives() -> None:
    """Redeclaring an ANSI port is illegal, but tools take it: still one net."""
    ir = _parse("module m (output [7:0] q);\n  reg [7:0] q;\nendmodule\n")
    assert _nets(ir.nodes) == [("port", "q", {"is_net": False, "type_text": "output [7:0]"})]


@pytest.mark.parametrize(
    ("port", "body", "merged"),
    [
        ("", "", ""),
        ("[7:0]", "", "[7:0]"),
        ("", "reg", "reg"),
        ("[7:0]", "reg", "reg [7:0]"),
        ("signed", "reg [7:0]", "reg signed [7:0]"),
        ("signed [7:0]", "reg", "reg signed [7:0]"),
        ("[7:0]", "reg  signed [7:0]", "reg  signed [7:0]"),  # complete: verbatim
        ("reg [3:0]", "[3:0]", "reg [3:0]"),
        ("[W-1:0][3:0]", "logic", "logic [W-1:0][3:0]"),
        ("[31:0]", "integer", "integer"),
        ("[3:0]", "pkg::t", "pkg::t"),
        ("my_t", "reg", "my_t"),
    ],
)
def test_merged_type(port: str, body: str, merged: str) -> None:
    assert _merged_type(port, body) == merged


# -- `ifdef branches ----------------------------------------------------------------


def _branches(tmp_path: Path, fixtures_dir: Path, *defines: str) -> list[Any]:
    tmp_path.joinpath("src").mkdir()
    shutil.copy(fixtures_dir / _DIR / "branches.sv", tmp_path / "src")
    graph = _build(tmp_path / "build", tmp_path / "src", defines=dict.fromkeys(defines, ""))
    return sorted(
        (
            d["kind"].value,
            d["name"],
            bool(d["attrs"].get("conditional")),
            d["attrs"].get("type_text"),
            d["attrs"].get("attributes"),
        )
        for _n, d in graph.nodes(data=True)
        if d["kind"] in _NETS and d["name"] != "clk"
    )


def test_a_skipped_branch_does_not_override_the_port(tmp_path: Path, fixtures_dir: Path) -> None:
    assert _branches(tmp_path, fixtures_dir) == [
        ("port", "a", False, "reg", None),
        ("port", "b", False, "reg", None),  # nor does its ASYNC_REG count
        ("port", "c", False, None, None),
        ("port", "d", False, "reg [1:0]", None),
        ("port", "dbg", True, None, None),
        ("port", "dbg2", True, "reg [1:0]", None),
        ("port", "e", False, "reg [7:0]", None),  # no other declaration
        # Without DEBUG `dbg` is no port but a plain net: it keeps its node.
        ("signal", "dbg", False, "reg", None),
    ]


def test_the_selected_branch_types_the_port(tmp_path: Path, fixtures_dir: Path) -> None:
    assert _branches(tmp_path, fixtures_dir, "WIDE", "DEBUG") == [
        ("port", "a", False, "reg [7:0]", None),
        ("port", "b", False, "reg [7:0]", {"ASYNC_REG": "TRUE"}),
        ("port", "c", False, "reg [7:0]", None),
        ("port", "d", False, "reg [7:0]", None),
        ("port", "dbg", False, "reg", None),
        ("port", "dbg2", False, "reg [1:0]", None),
        ("port", "e", False, "reg [7:0]", None),
    ]


# -- lint, counts, search, port map ---------------------------------------------------


def test_lint_reports_only_the_undriven_ports(tmp_path: Path, fixtures_dir: Path) -> None:
    graph = _build(tmp_path, fixtures_dir / _DIR / "hier")
    findings = [f for f in lint.run_checks(graph) if f.check != "dead-module"]
    assert [(f.check, f.name, f.message, f.line) for f in findings] == [
        ("undriven-signal", "undriven.y", "output port 'y' is never driven", 1),
        ("undriven-signal", "undriven.z", "output port 'z' is never driven", 1),
    ]
    out = _cli(tmp_path / "hier", "lint")
    assert out.count("undriven-signal") == 2
    assert "unread-signal" not in out


def test_counts_search_and_drivers_show_one_node(tmp_path: Path, fixtures_dir: Path) -> None:
    graph = _build(tmp_path, fixtures_dir / _DIR / "hier")
    root = tmp_path / "hier"
    assert re.search(r"^\s*1 signal$", _cli(root, "status"), re.MULTILINE)
    found = json.loads(_cli(root, "tools", "search-nodes", "q"))
    assert re.findall(r'"id": "([^"]*)"', json.dumps(found)) == ["child.v::port:child.q"]
    assert [r["signal_id"] for r in analysis.signal_drivers(graph, "q")] == [
        "child.v::port:child.q"
    ]


def test_port_map_gives_the_declared_type(tmp_path: Path, fixtures_dir: Path) -> None:
    graph = _build(tmp_path, fixtures_dir / _DIR / "multibit")
    (unit,) = analysis.port_map(graph, "m")
    expected = [
        ("clk_a", "input", None),
        ("clk_b", "input", None),
        ("d", "input", "[7:0]"),
        ("q", "output", "reg [7:0]"),
        ("y", "output", "reg [7:0]"),
    ]
    assert [(p["name"], p["direction"], p["attrs"].get("type_text")) for p in unit["ports"]] == (
        expected
    )
    (stored,) = json.loads(_cli(tmp_path / "multibit", "tools", "port-map", "m", "--verbose"))[
        "units"
    ]
    assert [
        (p["name"], p["direction"], p["attrs"].get("type_text")) for p in stored["ports"]
    ] == expected


# -- SDC objects and CDC -------------------------------------------------------------


def _constrained(graph: Any) -> list[tuple[str, float]]:
    return sorted(
        (dst, data["confidence"])
        for _s, dst, data in graph.edges(data=True)
        if data["kind"] is EdgeKind.CONSTRAINS
    )


def test_get_nets_binds_the_port_alone(tmp_path: Path, fixtures_dir: Path) -> None:
    graph = _build(tmp_path, fixtures_dir / _DIR / "sdc")
    assert _constrained(graph) == [("m.v::port:m.clk", 1.0), ("m.v::port:m.q", 1.0)]


def test_hierarchical_get_nets_binds_the_port_alone(tmp_path: Path, fixtures_dir: Path) -> None:
    graph = _build(tmp_path, fixtures_dir / _DIR / "hier")
    assert _constrained(graph) == [
        ("child.v::port:child.q", 1.0),
        ("top.v::port:top.clk_a", 1.0),
        ("top.v::port:top.clk_b", 1.0),
    ]
    assert summary.clock_summary(graph)["cdc_suspects"] == []  # waived


_ANSI = (
    "module m (input clk_a, input clk_b, input [7:0] d, output reg [7:0] q,\n"
    "          output reg [7:0] y);\n"
    "  reg [7:0] s1;\n"
    "  always @(posedge clk_a) q <= d;\n"
    "  always @(posedge clk_b) begin s1 <= q; y <= s1; end\n"
    "endmodule\n"
)


def _multibit(tmp_path: Path, fixtures_dir: Path, form: str, sdc: str = "") -> Any:
    src = tmp_path / "src"
    shutil.copytree(fixtures_dir / _DIR / "multibit", src)
    text = (src / "m.v").read_text()
    redeclared = "  output [7:0] q;\n  reg [7:0] q;\n"
    assert redeclared in text
    if form == "typed":
        text = text.replace(redeclared, "  output reg [7:0] q;\n")
    elif form == "reversed":
        text = text.replace(redeclared, "  reg [7:0] q;\n  output [7:0] q;\n")
    elif form == "ansi":
        text = _ANSI
    (src / "m.v").write_text(text)
    (src / "c.sdc").write_text((src / "c.sdc").read_text() + sdc)
    return _build(tmp_path / "build", src)


_SPELLINGS = ["redeclared", "reversed", "typed", "ansi"]


@pytest.mark.parametrize("form", _SPELLINGS)
def test_a_multi_bit_crossing_through_a_2_flop_is_unsynchronized(
    tmp_path: Path, fixtures_dir: Path, form: str
) -> None:
    payload = summary.clock_summary(_multibit(tmp_path, fixtures_dir, form))
    assert [(e["signal_name"], e["synchronizer"]["kind"]) for e in payload["cdc_suspects"]] == [
        ("q", "multi_bit_n_flop")
    ]
    assert payload["unsynchronized_count"] == 1
    assert "UNSYNCHRONIZED (multi_bit_n_flop)" in _cli(tmp_path / "build" / "src", "query", "cdc")


@pytest.mark.parametrize("form", _SPELLINGS)
def test_a_register_bit_name_waives_the_crossing(
    tmp_path: Path, fixtures_dir: Path, form: str
) -> None:
    bits = " ".join(f"q_reg_{bit}_" for bit in range(8))  # one is not enough (#692)
    sdc = f"set_false_path -from [get_cells {{{bits}}}]\n"
    graph = _multibit(tmp_path, fixtures_dir, form, sdc=sdc)
    assert ("m.v::port:m.q", 1.0) in _constrained(graph)
    payload = summary.clock_summary(graph)
    assert payload["cdc_suspects"] == []
    assert payload.get("unmatched_names", []) == []


# -- update of a database built before ------------------------------------------------


def _forget_marker(db: Path) -> None:
    conn = sqlite3.connect(db)
    with conn:
        conn.execute("DELETE FROM meta WHERE key = ?", (PORT_DECLS_META,))
    conn.close()


_REBUILT = "database predates typed non-ANSI ports"


@pytest.mark.parametrize(
    "text",
    [
        "module a (q);\n  output q;\nendmodule\n",
        "module a (output q);\n  if (1) begin : g\n    wire q;\n  end\nendmodule\n",
    ],
    ids=["untyped-port", "port-and-signal"],
)
def test_update_of_an_older_database_rebuilds_once(tmp_path: Path, text: str) -> None:
    """Its stored parse results may lack a port's width, which hides a
    multi-bit crossing: rebuild, though no file changed."""
    (tmp_path / "a.sv").write_text(text)
    db = run_build(tmp_path).db_path
    assert run_update(tmp_path).up_to_date
    _forget_marker(db)
    assert run_update(tmp_path).full_rebuild_reason == _REBUILT
    assert run_update(tmp_path).up_to_date


def test_update_of_an_older_ansi_database_stays_incremental(tmp_path: Path) -> None:
    ansi = "module {0} (input logic clk, output logic q);\n  logic s;\nendmodule\n"
    (tmp_path / "a.sv").write_text(ansi.format("a"))
    (tmp_path / "b.sv").write_text(ansi.format("b"))
    # A black box's port stub has no type either, and is not a stored parse's.
    (tmp_path / "c.sv").write_text("module c;\n  ip u (.x(1'b0));\nendmodule\n")
    db = run_build(tmp_path).db_path
    _forget_marker(db)
    assert run_update(tmp_path).up_to_date
    (tmp_path / "a.sv").write_text(ansi.format("a").replace("s;", "s2;"))
    update = run_update(tmp_path)
    assert update.full_rebuild_reason is None
    assert update.reparsed == {"a.sv": "changed"}
    assert SqliteStore(db).load_meta()[PORT_DECLS_META] == PORT_DECLS_READING
