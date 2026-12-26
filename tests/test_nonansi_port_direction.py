"""A non-ANSI ``output`` body declaration with a variable type (#447).

tree-sitter-systemverilog puts the names of ``output reg q;`` / ``output
logic q;`` / ``output var logic q;`` / ``output integer q;`` /
``output int q;`` (LRM A.2.3: ``list_of_variable_port_identifiers``, which
allows ``= constant_expression`` per name) under a different child than a
net-typed or implicit declaration (``list_of_port_identifiers``) or an
``input`` variable (``list_of_variable_identifiers``). The port handler only
knew the latter two, so such a port got no ``direction``. Downstream, the
instance dataflow across it was dropped (no ``DRIVES`` from the instance to
the actual: ``query drivers``, hierarchical CDC), an undriven one was not
linted while its actual was linted as undriven, and #342's ``-from
[get_ports …]`` direction check read it as its net, so a misdirected false
path waived the crossing behind it silently.

Every case is checked against its "control" spelling, ``output q; <type>
q;``, which always worked.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import analysis, lint, summary
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "nonansi_ports"

#: ports.v, in header order: the direction of each body declaration.
_FORMS = {
    "a": "input",  # input a;
    "b": "output",  # output b;
    "c": "output",  # output logic c;
    "d": "input",  # input logic [3:0] d;
    "e": "output",  # output reg e;
    "f": "inout",  # inout wire f;
    "g": "output",  # output var logic g;
    "h": "output",  # output logic h, i;
    "i": "output",
    "j": "output",  # output reg [7:0] j;
    "k": "input",  # input wire k;
    "l": "output",  # output integer l;
    "n": "input",  # input bit n;
    "s": "output",  # output int s;
    "u": "output",  # output int unsigned u;
    "q": "output",  # output reg q = 1'b0;
    "r": "output",  # output logic [1:0] r [0:3];
    "w": "output",  # output wire w;
    "v": "output",  # output [3:0] v;
    "sg": "output",  # output signed [3:0] sg;
    "io": "inout",  # inout logic io;
    "iv": "input",  # input var logic iv;
    "p0": "output",  # output reg p0 = 1'b0, p1 = 1'b1;
    "p1": "output",
    "z": "output",  # output var z;
}

#: ``output <type> name;`` (one name, no initializer), for the control form.
_TYPED_OUTPUT = re.compile(r"^(\s*)output (reg|logic) (\w+);$", re.MULTILINE)


def _control(text: str) -> str:
    """*text* with each ``output <type> q;`` spelled ``output q; <type> q;``."""
    return _TYPED_OUTPUT.sub(r"\1output \3;\n\1\2 \3;", text)


def _copy(src: Path, root: Path, control: bool) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for f in sorted(src.iterdir()):
        text = f.read_text()
        (root / f.name).write_text(_control(text) if control and f.suffix == ".v" else text)


# -- the parser ----------------------------------------------------------------


def test_every_nonansi_declaration_form_sets_its_direction(fixtures_dir: Path) -> None:
    path = fixtures_dir / _DIR / "ports.v"
    ir = SystemVerilogParser().parse(Path("ports.v"), path.read_text())
    assert ir.parse_error_count == 0
    ports = [n for n in ir.nodes if n.kind is NodeKind.PORT]
    assert [(p.name, p.attrs.get("direction"), p.attrs["index"]) for p in ports] == [
        (name, direction, index) for index, (name, direction) in enumerate(_FORMS.items())
    ]
    # An initializer or an unpacked dimension names no port and no signal.
    assert not [n.name for n in ir.nodes if n.kind is NodeKind.SIGNAL]


def test_control_form_is_unchanged(fixtures_dir: Path) -> None:
    text = _control((fixtures_dir / _DIR / "hier" / "child.v").read_text())
    assert "  output q;\n  reg q;\n" in text
    ir = SystemVerilogParser().parse(Path("child.v"), text)
    ports = {n.name: n.attrs.get("direction") for n in ir.nodes if n.kind is NodeKind.PORT}
    assert ports == {"clk": "input", "d": "input", "q": "output"}


# -- hierarchy: port map, instance dataflow, CDC, lint --------------------------


@pytest.fixture(params=[False, True], ids=["typed", "control"])
def hier(request: pytest.FixtureRequest, tmp_path: Path, fixtures_dir: Path) -> Path:
    root = tmp_path / "hier"
    _copy(fixtures_dir / _DIR / "hier", root, control=request.param)
    run_build(root)
    return root


def _graph(root: Path) -> Any:
    graph, _f, _m = SqliteStore(default_db_path(root)).load()
    return graph


_DIRECTIONS = {
    "child": [("clk", "input"), ("d", "input"), ("q", "output")],
    "top": [("clk_a", "input"), ("clk_b", "input"), ("din", "input"), ("dout", "output")],
    "undriven": [("a", "input"), ("y", "output"), ("z", "output")],
}


@pytest.mark.parametrize("module", sorted(_DIRECTIONS))
def test_port_map_directions(hier: Path, module: str) -> None:
    (unit,) = analysis.port_map(_graph(hier), module)
    assert [(p["name"], p["direction"]) for p in unit["ports"]] == _DIRECTIONS[module]
    # The stored-graph path (MCP port_map, `tools port-map`) agrees.
    result = CliRunner().invoke(
        main, ["tools", "port-map", module, "--verbose", "--db", str(default_db_path(hier))]
    )
    assert result.exit_code == 0, result.output
    (stored,) = json.loads(result.output)["units"]
    assert [(p["name"], p["direction"]) for p in stored["ports"]] == _DIRECTIONS[module]


def test_instance_drives_the_actual_of_an_output_reg(hier: Path) -> None:
    graph = _graph(hier)
    (x,) = (n for n, a in graph.nodes(data=True) if a.get("qualified_name") == "top.x")
    drivers = [
        graph.nodes[s]["qualified_name"]
        for s, _d, data in graph.in_edges(x, data=True)
        if data["kind"] is EdgeKind.DRIVES
    ]
    assert drivers == ["top.u_child"]
    result = CliRunner().invoke(main, ["query", "drivers", "x", "--db", str(default_db_path(hier))])
    assert result.exit_code == 0, result.output
    assert "top.x" in result.output
    assert "<- instance top.u_child" in result.output
    assert "nothing drives" not in result.output


def test_hierarchical_crossing_through_an_output_reg(hier: Path) -> None:
    graph = _graph(hier)
    payload = summary.clock_summary(graph)
    with SqliteStore(default_db_path(hier))._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert [
        (e["signal_name"], e["driver_domain"], e["reader_domain"], e["why"])
        for e in payload["cdc_suspects"]
    ] == [("q", "clk", "clk_b", "no_synchronizer")]


def test_undriven_output_reg_is_linted_and_its_actual_is_not(hier: Path) -> None:
    findings = lint.run_checks(_graph(hier))
    undriven = {(f.name, f.message) for f in findings if f.check == "undriven-signal"}
    assert ("undriven.y", "output port 'y' is never driven") in undriven
    assert ("undriven.z", "output port 'z' is never driven") in undriven
    assert not [name for name, _m in undriven if name == "top.x"]


# -- #342: a -from get_ports on an output reg port ------------------------------


@pytest.mark.parametrize("control", [False, True], ids=["typed", "control"])
def test_from_output_reg_port_is_noted_not_waived(
    tmp_path: Path, fixtures_dir: Path, control: bool
) -> None:
    root = tmp_path / "sdc"
    _copy(fixtures_dir / _DIR / "sdc", root, control=control)
    report = run_build(root)
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert [
        (e["signal_name"], e["driver_domain"], e["reader_domain"], bool(e.get("declared_safe")))
        for e in payload["cdc_suspects"]
    ] == [("dout", "clk_a", "clk_b", False)]
    assert [
        (r["source"], r["name"], r.get("role")) for r in payload.get("unmatched_names", [])
    ] == [("sdc_port_direction", "dout", "from")]
    assert [w for w in report.warnings if "set_false_path" in w] == [
        "SDC set_false_path -from object 'dout' (t.sdc:3) matches an output port, "
        "which is no path startpoint; as in a timing tool, that match waives nothing"
    ]
