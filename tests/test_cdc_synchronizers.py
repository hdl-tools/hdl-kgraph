"""CDC synchronizer recognition (#190).

Each CDC suspect is classified, never dropped: ``synchronizer`` is a
``{kind, stages, confidence, evidence}`` record or ``None``. The negatives
(raw crossing, combinational logic between the flops, a first stage read by
other logic, a binary bus synchronized bit by bit) must stay unsynchronized.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.graph.builder import build_graph
from hdl_kgraph.graph.synchronizers import (
    SYNC_HINT_CAP,
    Synchronizer,
    is_unsynchronized,
    multi_bit,
)
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.parser.vhdl import VhdlParser
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.query import GraphQuery
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

SYNC_FIXTURES = [
    "sync_2ff.sv",
    "sync_3ff.sv",
    "sync_gray_fifo.sv",
    "sync_negative.sv",
    "sync_async_reg.sv",
    "sync_handshake.sv",
    "sync_vhdl.vhd",
]


def _graph(fixtures_dir: Path, *names: str):
    irs = []
    for name in names:
        parser = VhdlParser() if name.endswith(".vhd") else SystemVerilogParser()
        irs.append(parser.parse(Path(name), (fixtures_dir / name).read_text()))
    return build_graph(irs)


def _by_signal(g) -> dict[str, Synchronizer | None]:
    out: dict[str, Synchronizer | None] = {}
    for s in clocks.cdc_suspects(g):
        assert s.signal_name not in out, f"one crossing per signal expected: {s.signal_name}"
        out[s.signal_name] = s.synchronizer
    return out


# --------------------------------------------------------------------------- #
# classification
# --------------------------------------------------------------------------- #
def test_two_flop_synchronizer(fixtures_dir: Path) -> None:
    got = _by_signal(_graph(fixtures_dir, "sync_2ff.sv"))
    assert got == {"a_q": Synchronizer("n_flop", 2, 1.0, "structure")}


def test_three_flop_synchronizer_through_a_buffer(fixtures_dir: Path) -> None:
    got = _by_signal(_graph(fixtures_dir, "sync_3ff.sv"))
    assert got == {"a_q": Synchronizer("n_flop", 3, 1.0, "structure")}


def test_gray_pointer_fifo(fixtures_dir: Path) -> None:
    got = _by_signal(_graph(fixtures_dir, "sync_gray_fifo.sv"))
    # The pointer is reported on the synchronizer's formal (the lex-min alias).
    assert got["d"] == Synchronizer("gray", 2, 1.0, "structure")
    # The memory is read at a port, with no read pointer crossing back: not an
    # async FIFO (#218), so the read stays unsynchronized.
    assert got["mem_q"] is None


def test_negative_cases_stay_unsynchronized(fixtures_dir: Path) -> None:
    got = _by_signal(_graph(fixtures_dir, "sync_negative.sv"))
    assert got == {
        "a_bin_q": None,  # raw multi-bit crossing into logic
        "a_bus_q": Synchronizer("multi_bit_n_flop", 2, 1.0, "structure"),
        "a_comb_q": None,  # combinational logic between the flops (two processes)
        "a_inproc_q": None,  # combinational logic between the flops (one process)
        "a_fan_q": None,  # first stage also read by other logic
    }
    assert all(is_unsynchronized(s) for s in got.values())


def test_async_reg_attribute(fixtures_dir: Path) -> None:
    got = _by_signal(_graph(fixtures_dir, "sync_async_reg.sv"))
    # Clean structure wins; the attribute is corroboration only.
    assert got["a_ok_q"] == Synchronizer("n_flop", 2, 1.0, "structure")
    # Fan-out after the first stage is inconclusive structure: attribute evidence, capped.
    assert got["a_fan_q"] == Synchronizer("n_flop", None, SYNC_HINT_CAP, "attribute")


def test_handshake_payload(fixtures_dir: Path) -> None:
    got = _by_signal(_graph(fixtures_dir, "sync_handshake.sv"))
    assert got["req_q"] == Synchronizer("n_flop", 2, 1.0, "structure")
    assert got["ack_q"] == Synchronizer("n_flop", 2, 1.0, "structure")
    # ``via`` (#235): the req synchronizer's first stage, by declaration.
    assert got["data_q"] == Synchronizer(
        "handshake", None, 1.0, "structure", "sync_handshake_top.always@26"
    )


def test_vhdl_synchronizer(fixtures_dir: Path) -> None:
    got = _by_signal(_graph(fixtures_dir, "sync_vhdl.vhd"))
    assert got == {"a_q": Synchronizer("n_flop", 2, 1.0, "structure")}


def test_a_vhdl_process_that_is_not_understood_uses_name_hints(fixtures_dir: Path) -> None:
    text = (fixtures_dir / "sync_vhdl.vhd").read_text()
    text = text.replace("d_sync <= d_meta;", "load(d_sync, d_meta);\n      d_sync <= d_meta;")
    got = _by_signal(build_graph([VhdlParser().parse(Path("sync_vhdl.vhd"), text)]))
    assert got == {"a_q": Synchronizer("n_flop", None, SYNC_HINT_CAP, "name")}


def test_stale_ir_without_transfer_facts_is_conservative(fixtures_dir: Path) -> None:
    """A pre-#190 SV IR has no ``assigns``: no verdict, never a hint."""
    g = _graph(fixtures_dir, "sync_2ff.sv", "sync_async_reg.sv")
    for _n, data in g.nodes(data=True):
        if data["kind"] is NodeKind.PROCESS:
            data["attrs"].pop("assigns", None)
            data["attrs"].pop("cond_reads", None)
    assert all(s.synchronizer is None for s in clocks.cdc_suspects(g))


def test_existing_fixtures_unchanged(fixtures_dir: Path) -> None:
    """``two_clock_cdc.sv``: a single-flop capture, so still unsynchronized."""
    got = _by_signal(_graph(fixtures_dir, "two_clock_cdc.sv"))
    assert got == {"data_a": None}


def test_multi_instance_fixture_classified_per_instance(fixtures_dir: Path) -> None:
    g = _graph(fixtures_dir, "multi_instance_clock.sv")
    suspects = clocks.cdc_suspects(g)
    assert {s.reader_instance for s in suspects} == {
        "async_axi_fifo.u_fwd",
        "async_axi_fifo.u_rev",
    }
    by_instance = {s.reader_instance: s.synchronizer for s in suspects}
    # u_fwd's capture flop (m_clk_i) feeds only u_rev's write flop, also on
    # m_clk_i: structurally a 2-FF synchronizer, found across the instances.
    assert by_instance["async_axi_fifo.u_fwd"] == Synchronizer("n_flop", 2, 1.0, "structure")
    # u_rev's capture flop drives the output: a single flop, unsynchronized.
    assert by_instance["async_axi_fifo.u_rev"] is None


@pytest.mark.parametrize(
    ("text", "wide"),
    [
        ("logic", False),
        ("input logic", False),
        ("wire [0:0]", False),
        ("logic [3:0]", True),
        ("logic [W-1:0]", True),
        ("std_logic", False),
        ("std_logic_vector(7 downto 0)", True),
        ("state_t", True),
        ("", False),
    ],
)
def test_multi_bit(text: str, wide: bool) -> None:
    assert multi_bit(text) is wide


# --------------------------------------------------------------------------- #
# parser facts
# --------------------------------------------------------------------------- #
def test_parser_records_transfer_facts_and_attributes(fixtures_dir: Path) -> None:
    ir = SystemVerilogParser().parse(
        Path("sync_gray_fifo.sv"), (fixtures_dir / "sync_gray_fifo.sv").read_text()
    )
    nodes = {n.qualified_name: n for n in ir.nodes}
    gray = next(
        n
        for n in ir.nodes
        if n.kind is NodeKind.PROCESS
        and any(a[0] == "wr_gray_d" for a in n.attrs.get("assigns", []))
    )
    assert gray.attrs["assigns"] == [["wr_gray_d", "gray", ["wr_bin_d"], []]]
    shift = next(
        n
        for n in ir.nodes
        if n.kind is NodeKind.PROCESS and n.qualified_name.startswith("sync_shift.always")
    )
    # ``i`` is a loop local, ``STAGES`` a condition; both copies are plain.
    assert shift.attrs["assigns"] == [["sq", "copy", ["d"], []], ["sq", "copy", ["sq"], []]]
    assert shift.attrs["cond_reads"] == ["STAGES"]
    # A non-constant index is recorded apart from the data (a mux, not a copy).
    rd = next(
        n
        for n in ir.nodes
        if n.kind is NodeKind.PROCESS
        and any(a[0] == "rd_data_q" for a in n.attrs.get("assigns", []))
    )
    assert rd.attrs["assigns"] == [["rd_data_q", "copy", ["mem_q"], ["rd_addr"]]]
    assert "attributes" not in nodes["gray_fifo_top.wr_bin_q"].attrs

    attr_ir = SystemVerilogParser().parse(
        Path("sync_async_reg.sv"), (fixtures_dir / "sync_async_reg.sv").read_text()
    )
    by_name = {n.qualified_name: n for n in attr_ir.nodes}
    assert by_name["sync_async_reg_top.ok_m"].attrs["attributes"] == {"ASYNC_REG": "TRUE"}
    assert by_name["sync_async_reg_top.ok_s"].attrs["attributes"] == {"ASYNC_REG": "TRUE"}
    assert "attributes" not in by_name["sync_async_reg_top.fan_x"].attrs


# --------------------------------------------------------------------------- #
# payload, parity, update == build
# --------------------------------------------------------------------------- #
def _build(tmp_path: Path, fixtures_dir: Path, names: list[str]) -> Path:
    for name in names:
        (tmp_path / name).write_text((fixtures_dir / name).read_text())
    run_build(tmp_path)
    return default_db_path(tmp_path)


def test_payload_counts_and_order(tmp_path: Path, fixtures_dir: Path) -> None:
    db = _build(tmp_path, fixtures_dir, ["sync_negative.sv", "sync_2ff.sv", "sync_3ff.sv"])
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    keys = list(payload)
    assert keys.index("unsynchronized_count") == keys.index("cdc_suspect_count") + 1
    assert payload["cdc_suspect_count"] == 7
    assert payload["unsynchronized_count"] == 5
    flags = [is_unsynchronized(s["synchronizer"]) for s in payload["cdc_suspects"]]
    assert flags == sorted(flags, reverse=True), "unsynchronized first"
    assert payload["cdc_suspects"][-1]["synchronizer"] == {
        "kind": "n_flop",
        "stages": 3,
        "confidence": 1.0,
        "evidence": "structure",
    }
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    # The persisted summary is the same payload.
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload


@pytest.mark.parametrize("names", [[n] for n in SYNC_FIXTURES] + [SYNC_FIXTURES])
def test_sql_parity(tmp_path: Path, fixtures_dir: Path, names: list[str]) -> None:
    db = _build(tmp_path, fixtures_dir, names)
    graph, _f, _m = SqliteStore(db).load()
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == summary.clock_summary(graph)


def _edit(root: Path, name: str, old: str, new: str) -> None:
    path = root / name
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        # Break the chain: logic between the flops.
        ("sync_2ff.sv", "s_q <= m_q;", "s_q <= m_q ^ d;"),
        # Repair a negative: the bus becomes gray coded.
        ("sync_negative.sv", "a_bus_q    <= bus;", "a_bus_q    <= (bus >> 1) ^ bus;"),
        # Drop the attribute: the fan-out case loses its only evidence.
        ("sync_async_reg.sv", '(* ASYNC_REG = "TRUE" *) logic fan_m;', "logic fan_m;"),
    ],
)
@pytest.mark.parametrize("bounded", [False, True], ids=["inmem", "bounded"])
def test_update_matches_build(
    tmp_path: Path, fixtures_dir: Path, name: str, old: str, new: str, bounded: bool
) -> None:
    from hdl_kgraph.pipeline import BuildOptions

    _build(tmp_path, fixtures_dir, SYNC_FIXTURES)
    before = SqliteStore(default_db_path(tmp_path)).load_summary("clock_domains")
    _edit(tmp_path, name, old, new)
    run_update(tmp_path, options=BuildOptions(bounded_link=bounded))
    incremental = SqliteStore(default_db_path(tmp_path)).load_summary("clock_domains")
    assert incremental != before
    run_build(tmp_path)
    assert incremental == SqliteStore(default_db_path(tmp_path)).load_summary("clock_domains")


# --------------------------------------------------------------------------- #
# consumers: mental_model, CLI, MCP
# --------------------------------------------------------------------------- #
def test_mental_model_uses_the_unsynchronized_count(tmp_path: Path, fixtures_dir: Path) -> None:
    db = _build(tmp_path, fixtures_dir, ["sync_negative.sv", "sync_2ff.sv"])
    bundle = GraphQuery(db).mental_model()
    assert bundle["clocks"]["cdc_suspect_count"] == 6
    assert bundle["clocks"]["unsynchronized_count"] == 5
    assert any(
        "5 of 6 CDC suspect(s) have no recognized synchronizer" in w
        for w in bundle["trust"]["warnings"]
    )


def test_mental_model_without_unsynchronized_has_no_warning(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    db = _build(tmp_path, fixtures_dir, ["sync_2ff.sv"])
    bundle = GraphQuery(db).mental_model()
    assert bundle["clocks"]["unsynchronized_count"] == 0
    assert not any("synchronizer" in w for w in bundle["trust"]["warnings"])


def test_cli_query_cdc_labels_each_crossing(tmp_path: Path, fixtures_dir: Path) -> None:
    db = _build(tmp_path, fixtures_dir, ["sync_negative.sv", "sync_gray_fifo.sv"])
    result = CliRunner().invoke(main, ["query", "cdc", "--db", str(db)])
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    # sync_negative's five crossings and the FIFO memory read; the pointer is gray.
    assert lines[0] == "6 of 7 suspect(s) have no recognized synchronizer"
    # Nothing here is per-instance, so every occurrence is its own entry (#193).
    assert lines[1] == "7 distinct crossing(s), 6 unsynchronized"
    # The crossings, without the `registers:` lines under them (#824).
    body = [line for line in lines[2:] if not line.startswith("    registers: ")]
    assert all("UNSYNCHRONIZED" in line for line in body[:6])
    assert any("UNSYNCHRONIZED (multi_bit_n_flop)" in line for line in body)
    assert "sync=gray/2@1.0" in body[6]


def test_mcp_docstring_and_setup_block_describe_the_field() -> None:
    from hdl_kgraph.mcp import server, setup

    source = Path(server.__file__).read_text()
    assert "unsynchronized_count" in source and "multi_bit_n_flop" in source
    block = Path(setup.__file__).read_text()
    assert "unsynchronized_count" in block and "`synchronizer`" in block
