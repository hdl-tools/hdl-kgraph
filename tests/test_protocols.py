"""Protocol recognition (#170): PROTOCOL nodes, SPEAKS_PROTOCOL edges, report.

Pins the documented confidence tiers (0.4 partial, 0.6 complete, 0.8 confirmed
by a declared modport), roles from directions, the negative cases, determinism,
SQL-fallback parity, incremental-update parity and the read surfaces (MCP tool,
``tools``/``query`` CLI, ``mental_model`` section).
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import protocols, summary
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.query import GraphQuery
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import protocol_summary_sql


@pytest.fixture(scope="module")
def project(tmp_path_factory: pytest.TempPathFactory, fixtures_dir: Path) -> Path:
    root = tmp_path_factory.mktemp("protocols")
    for path in (fixtures_dir / "protocols").iterdir():
        shutil.copy(path, root / path.name)
    shutil.copy(fixtures_dir / "bus_if.sv", root / "bus_if.sv")
    run_build(root)
    return root


@pytest.fixture(scope="module")
def db(project: Path) -> Path:
    return default_db_path(project)


@pytest.fixture(scope="module")
def by_label(db: Path) -> dict[str, dict[str, Any]]:
    payload = GraphQuery(db).protocols()
    return {f"{p['unit']}.{p['name']}": p for p in payload["protocols"]}


# -- the pure recogniser ---------------------------------------------------------


def test_lone_valid_is_not_a_group() -> None:
    assert protocols.recognise([("clk", "input"), ("valid", "output")]) == []


def test_same_direction_pair_is_not_a_group() -> None:
    assert protocols.recognise([("req_valid", "output"), ("req_ready", "output")]) == []


def test_prdata_is_apb_not_axi_rdata() -> None:
    groups = protocols.recognise(
        [("psel", "input"), ("penable", "input"), ("paddr", "input"), ("prdata", "output")]
    )
    assert [(g.family, g.role, g.prefix) for g in groups] == [("apb", "slave", "")]
    assert "rdata" not in {k for g in groups for k in g.members}


def test_two_axi_ports_yield_two_groups() -> None:
    ports: list[tuple[str, object]] = []
    for prefix, out_dir, in_dir in (("s_axi_", "input", "output"), ("m_axi_", "output", "input")):
        for ch in ("ar", "r"):
            valid_dir = out_dir if ch == "ar" else in_dir
            ready_dir = in_dir if ch == "ar" else out_dir
            ports += [(f"{prefix}{ch}valid", valid_dir), (f"{prefix}{ch}ready", ready_dir)]
        ports += [(f"{prefix}araddr", out_dir), (f"{prefix}rdata", in_dir)]
    groups = protocols.recognise(ports)
    assert [(g.family, g.prefix, g.role) for g in groups] == [
        ("axi-lite", "m_axi_", "master"),
        ("axi-lite", "s_axi_", "slave"),
    ]
    assert all(not g.complete and g.confidence == 0.4 for g in groups)


def test_prefix_direction_convention_pairs_up() -> None:
    """``i_valid``/``o_ready`` (ZipCPU-style) pair once the i_/o_ is stripped."""
    groups = protocols.recognise([("i_valid", "input"), ("o_ready", "output")])
    assert [(g.family, g.role, g.confidence) for g in groups] == [("valid-ready", "sink", 0.6)]


# -- fixtures: confidences and roles ------------------------------------------------


@pytest.mark.parametrize(
    ("label", "family", "role", "confidence"),
    [
        # valid/ready: suffix-collapsed pass-through splits into sink + source.
        ("vr_stage.valid-ready_sink", "valid-ready", "sink", 0.6),
        ("vr_stage.valid-ready_source", "valid-ready", "source", 0.6),
        ("vr_router.in", "valid-ready", "sink", 0.6),
        ("vr_router.out", "valid-ready", "source", 0.6),
        ("vr_router.m_axis_t", "valid-ready", "source", 0.6),
        # AXI-Lite master + slave: complete required set.
        ("axil_master.m_axi", "axi-lite", "master", 0.6),
        ("axil_regs.s_axi", "axi-lite", "slave", 0.6),
        # read-only AXI-Lite: partial.
        ("axil_rom.s_axi", "axi-lite", "slave", 0.4),
        # burst/ID markers make it full AXI.
        ("axi_dma.m_axi", "axi", "master", 0.6),
        # APB in SV (prefixed) and VHDL (uppercase names).
        ("apb_bridge.apb", "apb", "master", 0.6),
        ("apb_timer.apb", "apb", "slave", 0.6),
        # declared modports confirm: 0.8; the same bundle without them: 0.4.
        ("stream_if.t", "valid-ready", "interface", 0.8),
        ("bus_if.valid-ready", "valid-ready", "interface", 0.8),
        ("bare_stream_if.t", "valid-ready", "interface", 0.4),
    ],
)
def test_fixture_groups(
    by_label: dict[str, dict[str, Any]], label: str, family: str, role: str, confidence: float
) -> None:
    p = by_label[label]
    assert (p["family"], p["role"], p["confidence"]) == (family, role, confidence)


def test_exact_set_of_groups(by_label: dict[str, dict[str, Any]]) -> None:
    """No stray groups — in particular nothing from ``vr_negative``."""
    assert not any(label.startswith("vr_negative.") for label in by_label)
    assert len(by_label) == 14


def test_members_and_missing(by_label: dict[str, dict[str, Any]]) -> None:
    sink = by_label["vr_router.in"]
    assert sink["ports"] == ["in_valid", "in_ready", "in_data", "in_last"]
    assert by_label["vr_stage.valid-ready_sink"]["ports"] == ["valid_i", "ready_o", "data_i"]
    rom = by_label["axil_rom.s_axi"]
    assert not rom["complete"]
    assert rom["missing"] == [
        "awvalid",
        "awready",
        "awaddr",
        "wvalid",
        "wready",
        "wdata",
        "bvalid",
        "bready",
        "bresp",
    ]
    assert by_label["axil_master.m_axi"]["missing"] == []


def test_modport_roles_and_evidence(by_label: dict[str, dict[str, Any]]) -> None:
    confirmed = by_label["stream_if.t"]
    assert confirmed["evidence"] == "modport"
    assert confirmed["modports"] == {"sink": "sink", "source": "source"}
    bare = by_label["bare_stream_if.t"]
    assert bare["evidence"] == "name"
    assert bare["modports"] == {}
    assert bare["missing"] == ["direction"]


def test_nodes_and_edges_in_graph(db: Path) -> None:
    graph, _, _ = SqliteStore(db).load()
    pid = "axil_master.sv::protocol:axil_master.m_axi"
    data = graph.nodes[pid]
    assert data["kind"] is NodeKind.PROTOCOL
    assert data["attrs"]["port_count"] == 18
    edges = [
        (u, d)
        for u, _v, d in graph.in_edges(pid, data=True)
        if d["kind"] is EdgeKind.SPEAKS_PROTOCOL
    ]
    assert [(u, d["confidence"], d["attrs"]) for u, d in edges] == [
        ("axil_master.sv::module:axil_master", 0.6, {"evidence": "name"})
    ]
    modport = graph.nodes["stream_if.sv::modport:stream_if.source"]
    assert modport["kind"] is NodeKind.MODPORT
    assert modport["attrs"]["ports"] == [
        {"name": "tvalid", "direction": "output"},
        {"name": "tdata", "direction": "output"},
        {"name": "tready", "direction": "input"},
    ]


def test_counts(db: Path) -> None:
    payload = GraphQuery(db).protocols()
    assert payload["protocol_count"] == 14
    assert payload["by_family"] == {
        "apb": 2,
        "axi": 1,
        "axi-lite": 3,
        "valid-ready": 8,
    }
    assert payload["by_confidence"] == {"0.4": 2, "0.6": 10, "0.8": 2}
    assert payload["truncated"] is False


# -- determinism, SQL parity, incremental parity ----------------------------------


def test_annotation_is_deterministic(fixtures_dir: Path) -> None:
    text = (fixtures_dir / "protocols" / "vr_stage.sv").read_text()
    runs = [SystemVerilogParser().parse(Path("vr_stage.sv"), text) for _ in range(2)]
    a, b = ([(n.id, n.attrs) for n in ir.nodes] for ir in runs)
    assert a == b


def test_sql_summary_matches_oracle(db: Path) -> None:
    graph, _, _ = SqliteStore(db).load()
    oracle = summary.protocol_summary(graph)
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
        sql = protocol_summary_sql(conn)
    assert json.dumps(sql, sort_keys=True) == json.dumps(oracle, sort_keys=True)
    assert json.dumps(GraphQuery(db).protocols(), sort_keys=True) == json.dumps(
        summary.jsonable(oracle), sort_keys=True
    )


def test_graphquery_falls_back_to_sql(tmp_path: Path, project: Path) -> None:
    root = tmp_path / "copy"
    shutil.copytree(project, root)
    db = default_db_path(root)
    graph, _, _ = SqliteStore(db).load()
    oracle = summary.jsonable(summary.protocol_summary(graph))
    conn = sqlite3.connect(db)
    with conn:
        conn.execute("DELETE FROM summaries WHERE name = 'protocols'")
    conn.close()
    assert SqliteStore(db).load_summary("protocols") is None
    assert GraphQuery(db).protocols() == oracle


@pytest.mark.parametrize("bounded", [False, True], ids=["inmem", "bounded"])
def test_update_matches_full_build(tmp_path: Path, fixtures_dir: Path, bounded: bool) -> None:
    """Protocols after ``update`` equal a fresh build — graph rows and summary."""
    for path in (fixtures_dir / "protocols").iterdir():
        shutil.copy(path, tmp_path / path.name)
    run_build(tmp_path)
    # Give vr_negative a `ready` (creates a group), drop the APB VHDL file, and
    # add a modport to the bare interface (0.4 -> 0.8).
    neg = tmp_path / "vr_stage.sv"
    neg.write_text(neg.read_text().replace("output logic done,", "input  logic ready,"))
    (tmp_path / "apb_slave.vhd").unlink()
    sif = tmp_path / "stream_if.sv"
    sif.write_text(
        sif.read_text().replace(
            "  logic [7:0] tdata;\nendinterface",
            "  logic [7:0] tdata;\n  modport tx(output tvalid, tdata, input tready);\nendinterface",
        )
    )
    run_update(tmp_path, options=BuildOptions(bounded_link=bounded))
    db = default_db_path(tmp_path)
    inc_summary = GraphQuery(db).protocols()
    inc_graph, _, _ = SqliteStore(db).load()
    run_build(tmp_path)
    full_summary = GraphQuery(db).protocols()
    full_graph, _, _ = SqliteStore(db).load()

    def rows(g: Any) -> list[tuple[str, str]]:
        return sorted(
            (n, json.dumps(d["attrs"], sort_keys=True))
            for n, d in g.nodes(data=True)
            if d["kind"] in (NodeKind.PROTOCOL, NodeKind.MODPORT)
        )

    assert rows(inc_graph) == rows(full_graph)
    assert inc_summary == full_summary
    labels = {f"{p['unit']}.{p['name']}": p for p in full_summary["protocols"]}
    assert labels["vr_negative.valid-ready"]["role"] == "source"
    assert labels["bare_stream_if.t"]["confidence"] == 0.8
    assert not any(p["unit"] == "apb_timer" for p in full_summary["protocols"])


# -- read surfaces -------------------------------------------------------------------


def test_mcp_tool(db: Path) -> None:
    from fastmcp import Client

    from hdl_kgraph.mcp.server import create_server

    async def go() -> Any:
        async with Client(create_server(db)) as client:
            return (await client.call_tool("protocols", {})).data

    assert asyncio.run(go()) == GraphQuery(db).protocols()


def test_tools_cli_mirrors_query(db: Path) -> None:
    result = CliRunner().invoke(main, ["tools", "protocols", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == GraphQuery(db).protocols()


def test_query_cli_text_and_json(db: Path) -> None:
    text = CliRunner().invoke(main, ["query", "protocols", "--db", str(db)])
    assert text.exit_code == 0, text.output
    assert "axil_master.m_axi" in text.output
    assert "missing: awvalid" in text.output
    as_json = CliRunner().invoke(main, ["query", "protocols", "--db", str(db), "--json"])
    assert as_json.exit_code == 0, as_json.output
    assert json.loads(as_json.output)["protocol_count"] == 14


def test_mental_model_section(db: Path) -> None:
    bundle = GraphQuery(db).mental_model(max_items=3)
    section = bundle["protocols"]
    assert section["protocol_count"] == 14
    assert section["by_family"]["valid-ready"] == 8
    assert section["protocols"]["count"] == 3
    assert section["protocols"]["truncated"] is True
    assert set(section["protocols"]["items"][0]) == {"unit", "name", "family", "role", "confidence"}


# -- #541: a name of a modport continues no direction of a skipped `ifdef branch ------


_TAIL = "tvalid, tdata, input tready);"


def _modport(root: Path, ports: str, defines: tuple[str, ...]) -> tuple[Any, list[Any], str]:
    """The roles of the modport in ``query protocols``, its ``ports`` as ``(name, direction)``
    and those that are ``conditional``."""
    text = (
        "interface axis_if;\n logic tvalid, tready, tlast, dbg;\n logic [7:0] tdata;\n"
        f" modport master ({ports}\nendinterface\n"
    )
    (root / "t.sv").write_text(text)
    report = run_build(root, options=BuildOptions(defines=dict.fromkeys(defines)))
    assert report.parse_error_count == 0
    graph, _files, _meta = SqliteStore(default_db_path(root)).load()
    (held,) = (
        data["attrs"]["ports"]
        for _id, data in graph.nodes(data=True)
        if data["kind"] is NodeKind.MODPORT
    )
    (group,) = summary.protocol_summary(graph)["protocols"]
    return (
        group["modports"],
        [(port["name"], port["direction"][:3]) for port in held],
        " ".join(port["name"] for port in held if port.get("conditional")),
    )


@pytest.mark.parametrize("defines", [(), ("OTHER",)])
@pytest.mark.parametrize(
    "ports",
    [
        "output tlast,\n`ifdef S\n input dbg,\n`endif\n",
        "output tlast,\n`ifndef S\n`else\n input dbg,\n`endif\n",
        "output tlast, `ifdef S input dbg, `endif ",
        "`ifdef S\n input dbg,\n`endif\n output tlast, ",
        "output tlast,\n`ifdef S\n input dbg,\n`else\n output dbg,\n`endif\n",
        "output tlast,\n`ifdef S\n input dbg,\n`ifdef T\n tlast,\n`endif\n`endif\n",
    ],
    ids=["ifdef", "else", "line", "first", "both", "nested"],
)
def test_a_modport_name_behind_a_skipped_branch(
    tmp_path: Path, ports: str, defines: tuple[str, ...]
) -> None:
    roles, held, _conditional = _modport(tmp_path, ports + _TAIL, defines)
    assert roles == {"master": "source"}
    ways = dict(held)
    assert len(ways) == len(held)  # no name twice
    assert (ways["tvalid"], ways["tdata"], ways["tready"]) == ("out", "out", "inp")


def test_a_modport_name_continues_what_its_compile_reads(tmp_path: Path) -> None:
    ports = "output tlast,\n`ifdef S\n input dbg,\n`endif\n" + _TAIL
    assert _modport(tmp_path, ports, ("S",)) == (
        {},
        [("tlast", "out"), ("dbg", "inp"), ("tvalid", "inp"), ("tdata", "inp"), ("tready", "inp")],
        "",
    )
    assert _modport(tmp_path, ports, ())[2] == "dbg"
    assert "dbg" not in dict(_modport(tmp_path, ports, ("OTHER",))[1])


@pytest.mark.parametrize(("defines", "way"), [((), "out"), (("S",), "inp"), (("OTHER",), "out")])
def test_a_modport_name_in_both_branches(
    tmp_path: Path, defines: tuple[str, ...], way: str
) -> None:
    ports = "output tlast,\n`ifdef S\n input tvalid,\n`else\n output tvalid,\n`endif\n"
    _roles, held, conditional = _modport(tmp_path, f"{ports} tdata, input tready);", defines)
    assert held == [("tlast", "out"), ("tvalid", way), ("tdata", way), ("tready", "inp")]
    assert not conditional


def test_a_modport_in_a_skipped_branch_is_as_written(tmp_path: Path) -> None:
    """Its names are read together, so none of them is ``conditional``."""
    text = "interface i; logic a, b, c;\n`ifdef S\nmodport m(output a, b, input c);\n`endif\n"
    (tmp_path / "t.sv").write_text(text + "endinterface\n")
    run_build(tmp_path)
    graph, _files, _meta = SqliteStore(default_db_path(tmp_path)).load()
    nodes = [data for _id, data in graph.nodes(data=True) if data["kind"] is NodeKind.MODPORT]
    (ports,) = (data["attrs"]["ports"] for data in nodes)
    assert ports == [
        {"name": "a", "direction": "output"},
        {"name": "b", "direction": "output"},
        {"name": "c", "direction": "input"},
    ]


@pytest.mark.parametrize(("defines", "net"), [((), "b"), (("S",), "a")])
def test_the_net_of_a_modport_name_in_both_branches(
    tmp_path: Path, defines: tuple[str, ...], net: str
) -> None:
    """``.x(a)`` of the skipped branch is not the net that ``b.x`` reads."""
    (tmp_path / "t.sv").write_text(
        "interface bif; logic a, b;\n modport m(\n`ifdef S\n input .x(a),\n`else\n input .x(b),\n"
        "`endif\n input a);\nendinterface\n"
        "module rx(bif.m p, input c, output logic q); always_ff @(posedge c) q <= p.x; endmodule\n"
        "module top(input ca, cb, d, output logic q); bif i(); rx u(.p(i), .c(cb), .q);\n"
        " always_ff @(posedge ca) i.b <= d; always_ff @(posedge cb) i.a <= d;\nendmodule\n"
    )
    run_build(tmp_path, options=BuildOptions(defines=dict.fromkeys(defines)))
    graph, _files, _meta = SqliteStore(default_db_path(tmp_path)).load()
    assert len(summary.clock_summary(graph)["cdc_suspects"]) == (net == "b")
