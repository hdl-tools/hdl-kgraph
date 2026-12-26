"""port_map analysis tests (M6): ports/params in order, instance bindings."""

import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.bench import baseline
from hdl_kgraph.bench.corpus import load_corpus
from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import analysis
from hdl_kgraph.graph.builder import build_graph
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.parser.vhdl import VhdlParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import Language, NodeKind
from hdl_kgraph.storage.query import GraphQuery


@pytest.fixture(scope="module")
def graph(fixtures_dir: Path):
    sv = SystemVerilogParser()
    vhdl = VhdlParser()
    names = ["simple_counter.sv", "top_positional.v", "adder.v", "dataflow.sv"]
    irs = [sv.parse(Path(n), (fixtures_dir / n).read_text()) for n in names]
    irs.append(vhdl.parse(Path("alu.vhd"), (fixtures_dir / "alu.vhd").read_text()))
    return build_graph(irs)


def test_ports_in_declaration_order_with_directions(graph) -> None:
    (unit,) = analysis.port_map(graph, "simple_counter")
    assert unit["kind"] is NodeKind.MODULE
    assert [p["name"] for p in unit["ports"]] == ["clk", "rst_n", "en", "count"]
    assert [p["direction"] for p in unit["ports"]] == ["input"] * 3 + ["output"]
    assert [p["name"] for p in unit["parameters"]] == ["WIDTH"]
    assert unit["parameters"][0]["is_localparam"] is False


def test_vhdl_generics_and_case_insensitive_lookup(graph) -> None:
    (unit,) = analysis.port_map(graph, "ALU")
    assert unit["kind"] is NodeKind.ENTITY
    assert unit["language"] is Language.VHDL
    assert [p["name"] for p in unit["ports"]] == ["a", "b", "op", "result"]
    assert [p["name"] for p in unit["parameters"]] == ["width"]


def test_positional_instance_bindings(graph) -> None:
    (unit,) = analysis.port_map(graph, "adder", instance="u_adder")
    (inst,) = unit["instances"]
    assert inst["instance_name"] == "u_adder"
    bindings = inst["bindings"]
    assert [b["position"] for b in bindings] == list(range(len(bindings)))
    assert all(b["port"] for b in bindings)  # positions resolved to port names


def test_named_instance_bindings(graph) -> None:
    (unit,) = analysis.port_map(graph, "df_sub", instance="u_sub")
    (inst,) = unit["instances"]
    by_port = {b["port"]: b for b in inst["bindings"]}
    assert by_port["clk"]["actual"] == "clk"
    assert by_port["i"]["actual"] == "valid"
    assert by_port["o"]["wildcard"] is False


def test_instance_filter_excludes_other_instances(graph) -> None:
    (unit,) = analysis.port_map(graph, "adder", instance="no_such_instance")
    assert unit["instances"] == []


def test_unknown_unit_returns_empty(graph) -> None:
    assert analysis.port_map(graph, "no_such_module") == []


# -- one line for each port, parameter and connection (#182) ---------------------------


@pytest.fixture(scope="module")
def forms(tmp_path_factory: pytest.TempPathFactory, fixtures_dir: Path) -> Path:
    root = tmp_path_factory.mktemp("port_map")
    for source in (fixtures_dir / "port_map").iterdir():
        (root / source.name).write_text(source.read_text())
    run_build(root)
    return default_db_path(root)


def _unit(db: Path, module: str, instance: str | None = None, **options: bool) -> dict[str, Any]:
    (unit,) = GraphQuery(db).port_map(module, instance, **options)["units"]
    return unit


def test_a_line_for_each_port_and_parameter(forms: Path) -> None:
    assert _unit(forms, "forms") == {
        "name": "forms",
        "kind": "module",
        "file": "forms.sv",
        "line": 6,
        "parameters": ["W=8", "type T=logic [3:0]", "X"],
        "localparams": ["DEEP=W + 1"],
        "ports": [
            "input logic clk",
            "output logic [W-1:0] y",
            "output logic [W-1:0] z",
            "bus_if.slave bus",
            "input T t",
            "output logic mem [0:3]",
            "input logic only_fpga (only in an `ifdef branch not taken)",
        ],
    }


def test_the_direction_of_a_non_ansi_port_is_added(forms: Path) -> None:
    unit = _unit(forms, "plain")
    assert unit["ports"] == ["input [3:0] a", "output reg b"]
    assert "localparams" not in unit  # present only when there are some
    assert "instances" not in unit  # not asked for


def test_vhdl_ports_and_generics(forms: Path) -> None:
    unit = _unit(forms, "ent")
    assert unit["parameters"] == ["integer w=8", "natural n"]
    assert unit["ports"] == [
        "in std_logic clk",
        "in std_logic_vector(W-1 downto 0) d",
        "out std_logic q",
    ]


@pytest.mark.parametrize(
    ("module", "instance", "connections"),
    [
        ("forms", "u_named", [".clk(clk)", ".nope(clk) (confidence 0.6)", ".y(y)", ".z()"]),
        ("forms", "u_wild", [".y(y)", ".* (bus, clk, mem, only_fpga, t, z)"]),
        ("plain", "u_pos", [".a(4'd1)", ".b()"]),
    ],
)
def test_a_line_for_each_connection(
    module: str, instance: str, connections: list[str], forms: Path
) -> None:
    (found,) = _unit(forms, module, instance)["instances"]
    assert found["name"] == f"top.{instance}"
    assert found["file"] == "forms.sv"
    assert found["connections"] == connections


def test_a_default_that_an_ifdef_branch_changes(tmp_path: Path) -> None:
    (tmp_path / "m.sv").write_text(
        "module m #(\n`ifdef WIDE\n  parameter W = 16\n`else\n  parameter W = 8\n`endif\n"
        ") (input [W-1:0] d);\nendmodule\n"
    )
    run_build(tmp_path)
    full = _unit(default_db_path(tmp_path), "m", verbose=True)["parameters"]
    lines = _unit(default_db_path(tmp_path), "m")["parameters"]
    assert len(lines) == len(full)
    assert any(line.startswith("W=8") for line in lines)
    assert any("`ifdef branch" in line for line in lines)


def test_a_cut_list_of_instances_says_so(tmp_path: Path) -> None:
    uses = "\n".join(f"module t{i}; logic d; m u(.d(d)); endmodule" for i in range(23))
    (tmp_path / "m.sv").write_text(f"module m(input d); endmodule\n{uses}\n")
    run_build(tmp_path)
    for verbose in (False, True):
        unit = _unit(default_db_path(tmp_path), "m", "u", verbose=verbose)
        assert len(unit["instances"]) == 20
        assert unit["instances_truncated"] == 3


def test_verbose_gives_the_records(forms: Path) -> None:
    """The JSON that was the only form before, key by key."""
    unit = _unit(forms, "forms", "u_named", verbose=True)
    assert set(unit) == {
        *("unit_id", "name", "kind", "file", "line", "language", "ports", "parameters"),
        "instances",
    }
    assert unit["ports"][1] == {
        "id": "forms.sv::port:forms.y",
        "name": "y",
        "index": 1,
        "line": 12,
        "attrs": {"direction": "output", "index": 1, "type_text": "output logic [W-1:0]"},
        "direction": "output",
    }
    assert unit["instances"][0]["bindings"][0]["actual"] == "clk"


def test_the_command_has_both_forms(forms: Path) -> None:
    def run(*options: str) -> dict[str, Any]:
        args = ["tools", "port-map", "plain", "--db", str(forms), *options]
        result = CliRunner().invoke(main, args)
        assert result.exit_code == 0, result.output
        payload: dict[str, Any] = json.loads(result.output)
        return payload

    assert run() == GraphQuery(forms).port_map("plain", None)
    assert run("--verbose") == GraphQuery(forms).port_map("plain", None, verbose=True)
    assert run() != run("--verbose")


@pytest.mark.parametrize("name", ["forms", "plain", "ent"])
def test_it_costs_less_than_the_file(name: str, forms: Path) -> None:
    """What `bench context` compares: the answer, and the file that grep leads to. The
    records cost more than a file of this size (#182)."""
    query = GraphQuery(forms)
    source = baseline.port_map(load_corpus(forms), name).text
    assert len(json.dumps(query.port_map(name, None))) < len(source)
    records = json.dumps(query.port_map(name, None, verbose=True))
    assert len(records) > 3 * len(json.dumps(query.port_map(name, None)))
