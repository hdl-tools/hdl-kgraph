"""CDC: a req/ack bridge's payload captured under the synchronized request (#235).

A bus bridge (the validation SoC's ``apb_cdc_bridge`` shape) carries only
the req and ack levels through synchronizer modules; the command is captured
in the destination under an enable derived from the synchronized request, the
response back under the synchronized ack. Those captures are ``handshake``,
with ``via`` naming the request's synchronizer, also when the enable is a
registered edge detect of the request. Data captured without such an enable
stays unsynchronized. The fixtures live in ``fixtures/handshake_bridge/`` so
the shared fixture corpus keeps its CDC list.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.graph.builder import build_graph
from hdl_kgraph.graph.synchronizers import Synchronizer
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

N_FLOP = Synchronizer("n_flop", 2, 1.0, "structure")


def _handshake(via: str) -> Synchronizer:
    return Synchronizer("handshake", None, 1.0, "structure", via)


def _suspects(fixtures_dir: Path, *names: str) -> list[clocks.CdcSuspect]:
    irs = [
        SystemVerilogParser().parse(
            Path(name), (fixtures_dir / "handshake_bridge" / name).read_text()
        )
        for name in names
    ]
    return clocks.cdc_suspects(build_graph(irs))


def _by_name(suspects: list[clocks.CdcSuspect]) -> dict[str, clocks.CdcSuspect]:
    """Suspects by ``module.signal`` (one crossing each in these fixtures)."""
    out: dict[str, clocks.CdcSuspect] = {}
    for s in suspects:
        key = s.signal_id.rsplit(":", 1)[-1]
        assert key not in out, f"one crossing per signal expected: {key}"
        out[key] = s
    return out


def test_bridge_payload_is_handshake_via_its_request_synchronizer(fixtures_dir: Path) -> None:
    got = _by_name(_suspects(fixtures_dir, "hs_bridge.sv"))
    # The req and ack levels: a 2-flop in a synchronizer module each.
    assert got["hs_bridge.req_q"].synchronizer == N_FLOP
    assert got["hs_bridge.ack_q"].synchronizer == N_FLOP
    # The command, under ``d_start = !busy_q && armed_q && req_m``, and the
    # response, under the synchronized ack; ``via`` is the synchronizer
    # module's stage process, named by declaration.
    sync = _handshake("hs_sync.always@13")
    assert got["hs_bridge.cmd_addr_q"].synchronizer == sync
    assert got["hs_bridge.cmd_wdata_q"].synchronizer == sync
    assert got["hs_bridge.resp_rdata_q"].synchronizer == sync


def test_edge_detected_request(fixtures_dir: Path) -> None:
    got = _by_name(_suspects(fixtures_dir, "hs_bridge.sv"))
    sync = _handshake("hs_edge.always@104")
    assert got["hs_edge.tog_q"].synchronizer == N_FLOP
    # A combinational edge detect (already #190) ...
    assert got["hs_edge.edge_comb_q"].synchronizer == sync
    # ... a registered one (``pulse_q <= tog_m2 ^ tog_m3``; was
    # ``no_synchronizer``), and that register gated combinationally (was
    # ``logic_in_chain``: the payload's first stage feeds logic).
    assert got["hs_edge.edge_reg_q"].synchronizer == sync
    assert got["hs_edge.edge_gated_q"].synchronizer == sync


def test_captures_without_a_synchronized_enable_stay_unsynchronized(
    fixtures_dir: Path,
) -> None:
    got = _by_name(_suspects(fixtures_dir, "hs_bridge_negative.sv"))
    assert got["hs_neg.req_q"].synchronizer == N_FLOP
    for name in ("free_q", "front_q", "dec_data_q"):
        s = got[f"hs_neg.{name}"]
        assert s.synchronizer is None, name
        assert s.unsynchronized is not None and s.unsynchronized.reason == "no_synchronizer"
    # The raw select the front face is captured under is a crossing itself.
    sel = got["hs_neg.sel_q"]
    assert sel.synchronizer is None
    assert sel.unsynchronized is not None and sel.unsynchronized.reason == "logic_in_chain"


def _payload(tmp_path: Path, fixtures_dir: Path, *names: str) -> tuple[dict, dict]:
    for name in names:
        (tmp_path / name).write_text((fixtures_dir / "handshake_bridge" / name).read_text())
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    with SqliteStore(db)._connect() as conn:
        return summary.clock_summary(graph), clock_summary_sql(conn)


def test_payload_names_via_only_on_a_handshake(tmp_path: Path, fixtures_dir: Path) -> None:
    oracle, sql = _payload(tmp_path, fixtures_dir, "hs_bridge.sv", "hs_bridge_negative.sv")
    assert sql == oracle
    syncs = {
        e["signal_name"]: e["synchronizer"]
        for e in oracle["cdc_suspects"]
        if e["synchronizer"] is not None
    }
    assert syncs["cmd_addr_q"] == {
        "kind": "handshake",
        "stages": None,
        "confidence": 1.0,
        "evidence": "structure",
        "via": "hs_sync.always@13",
    }
    # Appended last, and absent from every other verdict.
    assert list(syncs["cmd_addr_q"])[-1] == "via"
    assert all(("via" in s) == (s["kind"] == "handshake") for s in syncs.values())
    assert "via" not in json.dumps(syncs["req_q"])


@pytest.mark.parametrize(
    "names",
    [["hs_bridge.sv"], ["hs_bridge_negative.sv"], ["hs_bridge.sv", "hs_bridge_negative.sv"]],
    ids=lambda n: "+".join(n),
)
def test_sql_parity(tmp_path: Path, fixtures_dir: Path, names: list[str]) -> None:
    oracle, sql = _payload(tmp_path, fixtures_dir, *names)
    assert sql == oracle


def test_query_cdc_label_shows_via() -> None:
    from hdl_kgraph.cli.query import _sync_label

    sync = {
        "kind": "handshake",
        "stages": None,
        "confidence": 0.8,
        "evidence": "structure",
        "via": "cdc_sync.always@114",
    }
    assert _sync_label({"synchronizer": sync}) == "sync=handshake@0.8 (via cdc_sync.always@114)"
    del sync["via"]  # a summary written before #235
    assert _sync_label({"synchronizer": sync}) == "sync=handshake@0.8"
