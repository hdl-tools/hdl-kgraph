"""Reset-domain crossings (#225).

An asynchronous reset launched by registers of one domain, through any depth
of logic, that resets flops of another domain without a reset synchronizer
there, is reported in its own view (``rdc_*`` keys of the clock payload),
never in ``cdc_suspect_count``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import rdc, summary
from hdl_kgraph.graph.builder import build_graph
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build

FIXTURE = "rdc/rdc_sync.sv"


def _payload(fixtures_dir: Path, *names: str) -> dict[str, Any]:
    parser = SystemVerilogParser()
    irs = [parser.parse(Path(n), (fixtures_dir / n).read_text()) for n in names]
    return summary.clock_summary(build_graph(irs))


def _by_module(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Entries keyed by the module of their (single) launcher."""
    out: dict[str, dict[str, Any]] = {}
    for entry in payload.get("rdc_crossings", []):
        assert entry["launcher_count"] == len(entry["launchers"]) == 1
        out[entry["launchers"][0].split(".")[0]] = entry
    return out


def test_reset_synchronized_into_the_flops_domain_is_not_reported(fixtures_dir: Path) -> None:
    got = _by_module(_payload(fixtures_dir, FIXTURE))
    # Generated in clk_a, synchronized into clk_b and used there; synchronized
    # by two instances of one synchronizer into clk_b and clk_c; synchronized
    # inline by a shift register.
    assert "rd_synced" not in got
    assert "rd_inline" in got  # ... but only for its one-stage "synchronizer"
    assert got["rd_inline"]["flop_count"] == 1


def test_the_same_reset_used_raw_is_reported_once_for_the_raw_flop(
    fixtures_dir: Path,
) -> None:
    entry = _by_module(_payload(fixtures_dir, FIXTURE))["rd_raw"]
    assert entry["why"] == "no_synchronizer"
    assert entry["launch_domains"] == ["clk_a"]
    assert entry["reset_domains"] == ["clk_b"]
    assert entry["resets"] == ["rd_raw.soft_rst_q"]
    # The synchronizer's own flops are reset by it too, on purpose.
    assert entry["flop_count"] == 1
    assert entry["depth"] == 0
    assert "via" not in entry


def test_reset_behind_several_processes_of_logic(fixtures_dir: Path) -> None:
    entry = _by_module(_payload(fixtures_dir, FIXTURE))["rd_deep"]
    assert entry["why"] == "no_synchronizer"
    # AND, scan mux, always_comb: three processes; a counter is no synchronizer.
    assert entry["depth"] == 3
    assert entry["via"].startswith("rd_deep.always@")
    assert entry["flop_count"] == 2


def test_reasons(fixtures_dir: Path) -> None:
    got = _by_module(_payload(fixtures_dir, FIXTURE))
    assert got["rd_after_sync"]["why"] == "logic_after_sync"
    assert got["rd_after_sync"]["via"] == "rd_after_sync.assign@63"
    assert got["rd_wrong_domain"]["why"] == "sync_in_other_domain"
    # rd_two_inst: clk_b's synchronized reset used in clk_c.
    two = got["rd_rst_sync"]
    assert two["why"] == "sync_in_other_domain"
    assert (two["launch_domains"], two["reset_domains"]) == (["clk_b"], ["clk_c"])
    assert two["resets"] == ["rd_two_inst.rst_b_n"]
    assert two["flop_count"] == 1
    ordered = [e["why"] for e in _payload(fixtures_dir, FIXTURE)["rdc_crossings"]]
    assert ordered == sorted(ordered, key=rdc.RDC_REASONS.index)


def test_soft_reset_register_driving_an_async_reset(fixtures_dir: Path) -> None:
    """``bad_cdc``'s deliberate ``soft_rst_q`` (mirrored by cdc_comb_depth's
    ``cd_rdc``), and the reset two processes from its register (``cd_reset``)
    that the CDC bridge's one-process cap leaves out of the CDC report."""
    payload = _payload(fixtures_dir, "cdc_comb_depth.sv")
    got = _by_module(payload)
    assert got["cd_rdc"]["resets"] == ["cd_rdc.soft_rst_q"]
    assert got["cd_rdc"]["why"] == "no_synchronizer"
    assert got["cd_reset"]["resets"] == ["cd_reset.rst_n"]
    assert got["cd_reset"]["depth"] == 2
    assert payload["rdc_count"] == 2
    # Not counted as CDC: cd_reset's reset is still not a CDC suspect.
    assert not [s for s in payload["cdc_suspects"] if s["signal_name"] == "rst_n"]


def test_no_crossing_leaves_the_payload_unchanged(fixtures_dir: Path) -> None:
    payload = _payload(fixtures_dir, "two_clock_cdc.sv")
    assert not [k for k in payload if k.startswith("rdc_")]


def test_launchers_with_the_same_reach_are_one_entry() -> None:
    text = """
module m (input logic clk_a, input logic clk_b, input logic d, input logic e,
          output logic q);
  logic lock_q, ok_q, rst_n;
  always_ff @(posedge clk_a) lock_q <= d;
  always_ff @(posedge clk_a) ok_q <= e;
  assign rst_n = lock_q & ok_q;
  always_ff @(posedge clk_b or negedge rst_n) if (!rst_n) q <= 1'b0; else q <= d;
endmodule
"""
    g = build_graph([SystemVerilogParser().parse(Path("m.sv"), text)])
    payload = summary.clock_summary(g)
    assert payload["rdc_count"] == 1
    (entry,) = payload["rdc_crossings"]
    assert entry["launchers"] == ["m.always@5", "m.always@6"]
    assert entry["launcher_count"] == 2
    assert entry["depth"] == 1


def test_list_is_capped_round_robin_over_reasons() -> None:
    crossings = [
        rdc.RdcCrossing(f"r{i:02}", "a", "b", (f"f{i:02}",), f"l{i:02}", 0, None, why)
        for i, why in enumerate(["no_synchronizer"] * 30 + ["logic_after_sync"] * 3)
    ]
    out = rdc.shape_rdc(crossings, lambda n: n, lambda n: n)
    assert out["rdc_count"] == 33
    assert out["rdc_flop_count"] == 33
    assert len(out["rdc_crossings"]) == rdc.MAX_RDC_ENTRIES
    assert out["rdc_crossings_truncated"] is True
    # Every logic_after_sync entry is listed; the rest are cut.
    assert out["rdc_crossings_omitted"] == {"no_synchronizer": 33 - rdc.MAX_RDC_ENTRIES}
    assert [e["why"] for e in out["rdc_crossings"][:3]] == ["logic_after_sync"] * 3
    assert rdc.shape_rdc([], lambda n: n, lambda n: n) == {}


def test_query_rdc_cli(tmp_path: Path, fixtures_dir: Path) -> None:
    (tmp_path / "rdc").mkdir()
    (tmp_path / FIXTURE).write_text((fixtures_dir / FIXTURE).read_text())
    run_build(tmp_path)
    db = ["--db", str(default_db_path(tmp_path))]
    result = CliRunner().invoke(main, ["query", "rdc", *db])
    assert result.exit_code == 0, result.output
    assert "6 reset-domain crossing(s), 7 flop(s)" in result.output
    assert "UNSYNCHRONIZED(no_synchronizer)  clk_a -> clk_b" in result.output
    assert "launched by rd_raw.always@" in result.output
    assert "resets rd_deep.rst_n: 2 flop(s), depth 3 via rd_deep.always@" in result.output
    as_json = CliRunner().invoke(main, ["query", "rdc", "--json", *db])
    assert as_json.exit_code == 0, as_json.output
    keys = json.loads(as_json.output)
    assert set(keys) == {"rdc_count", "rdc_flop_count", "rdc_crossings"}


def test_query_rdc_cli_clean_design(tmp_path: Path, fixtures_dir: Path) -> None:
    (tmp_path / "t.sv").write_text((fixtures_dir / "two_clock_cdc.sv").read_text())
    run_build(tmp_path)
    result = CliRunner().invoke(main, ["query", "rdc", "--db", str(default_db_path(tmp_path))])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "no reset-domain crossings found"


def _built(tmp_path: Path, fixtures_dir: Path, *names: str) -> dict[str, Any]:
    from hdl_kgraph.storage.sqlite_store import SqliteStore
    from hdl_kgraph.storage.summaries import clock_summary_sql

    for name in names:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text((fixtures_dir / name).read_text())
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload


def test_scan_mux_select_launches_a_crossing(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _built(tmp_path, fixtures_dir, "rdc/rdc_scan.sv")
    (entry,) = payload["rdc_crossings"]
    assert entry["why"] == "logic_after_sync"
    assert entry["launchers"] == ["rs_tap.always@5"]
    assert entry["via"] == "rs_top.assign@16"
    assert "rdc_static_suppressed_count" not in payload


def test_case_analysis_tie_hides_the_scan_mux_crossing(tmp_path: Path, fixtures_dir: Path) -> None:
    """#222: a net SDC set_case_analysis ties launches nothing; the hidden
    crossing is counted, never silent."""
    payload = _built(tmp_path, fixtures_dir, "rdc/rdc_scan.sv", "rdc/rdc_scan.sdc")
    assert payload["static_nets"] == ["rs_tap.scan_mode_o"]
    assert not [k for k in payload if k.startswith("rdc_") and k != "rdc_static_suppressed_count"]
    assert payload["rdc_static_suppressed_count"] == 1
