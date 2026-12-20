"""Reset-domain crossings, continued (#238).

Synchronous resets the CDC report does not follow, multi-clock launchers and
flops, SDC exceptions and instance paths in the RDC view.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import rdc, summary
from hdl_kgraph.parser.tcl import SdcParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

#: The comment's example of #238, as a template: *body* drives ``core_rst_n``
#: from ``soft_q`` through 0 to 3 combinational processes.
_EXAMPLE = """
module t(input logic clk_a, clk_b, req, m1, m2, m3, input logic [7:0] d,
         output logic [7:0] q);
  logic soft_q; always_ff @(posedge clk_a) soft_q <= req;
  logic w1, w2, core_rst_n;
{body}
  always_ff @(posedge clk_b) if ({cond}) q <= 0; else q <= d;
endmodule
"""

_DEPTHS = {
    0: "  always_ff @(posedge clk_a) core_rst_n <= req;",
    1: "  assign core_rst_n = soft_q & m1;",
    2: "  assign w1 = soft_q & m1;\n  assign core_rst_n = w1 & m3;",
    3: "  assign w1 = soft_q & m1;\n  assign w2 = w1 | m2;\n  assign core_rst_n = w2 & m3;",
}


def _built(
    tmp_path: Path, files: dict[str, str], async_groups: str = "synchronized"
) -> dict[str, Any]:
    """The clock payload of *files*, checked NetworkX == SQL."""
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    run_build(tmp_path, options=BuildOptions(async_groups=async_groups))
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph, async_groups=async_groups)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload


def _fixtures(fixtures_dir: Path, *names: str) -> dict[str, str]:
    return {n: (fixtures_dir / n).read_text() for n in names}


def _by_module(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for entry in payload.get("rdc_crossings", []):
        out[entry["launchers"][0].split(".")[0]] = entry
    return out


@pytest.mark.parametrize("depth", sorted(_DEPTHS))
def test_sync_reset_is_reported_in_exactly_one_view(tmp_path: Path, depth: int) -> None:
    """The comment's regression: a synchronous reset behind two or more
    combinational processes was in neither view."""
    text = _EXAMPLE.format(body=_DEPTHS[depth], cond="!core_rst_n")
    payload = _built(tmp_path, {"t.sv": text})
    cdc = [s for s in payload["cdc_suspects"] if s["signal_name"] == "core_rst_n"]
    entries = payload.get("rdc_crossings", [])
    assert len(cdc) + len(entries) == 1
    if depth <= 1:
        assert cdc[0]["driver_domain"] == "clk_a"
        assert cdc[0]["reader_domain"] == "clk_b"
    else:
        (entry,) = entries
        assert entry["why"] == rdc.SYNC_RESET_REASON
        assert (entry["launch_domains"], entry["reset_domains"]) == (["clk_a"], ["clk_b"])
        assert entry["resets"] == ["t.core_rst_n"]
        assert entry["depth"] == depth
        assert entry["flop_count"] == 1
    # The CDC counts never include the RDC view's entries.
    assert payload["cdc_suspect_count"] == len(cdc)


@pytest.mark.parametrize("depth", sorted(_DEPTHS))
def test_async_reset_stays_the_async_view(tmp_path: Path, depth: int) -> None:
    text = _EXAMPLE.format(body=_DEPTHS[depth], cond="!core_rst_n").replace(
        "always_ff @(posedge clk_b) if", "always_ff @(posedge clk_b or negedge core_rst_n) if"
    )
    entries = _built(tmp_path, {"t.sv": text})["rdc_crossings"]
    assert [e["why"] for e in entries] == ["no_synchronizer"]


def test_sync_reset_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _built(tmp_path, _fixtures(fixtures_dir, "rdc_sync/sync_reset.sv"))
    got = _by_module(payload)
    assert set(got) == {"sr_d2", "sr_d3"}  # sr_synced is re-timed into clk_b
    assert got["sr_d3"]["via"] == "sr_d3.assign@38"
    cdc = {
        (s["reader_id"].split(":")[-1].split(".")[0], s["signal_name"])
        for s in payload["cdc_suspects"]
    }
    assert {("sr_d0", "core_rst_n"), ("sr_d1", "core_rst_n")} <= cdc
    assert not {m for m, n in cdc if n == "core_rst_n"} & {"sr_d2", "sr_d3", "sr_synced"}


def test_sync_reset_case_analysis_tie_is_counted(tmp_path: Path) -> None:
    """A tied net stops the walk for synchronous resets too (#222)."""
    text = _EXAMPLE.format(body=_DEPTHS[2], cond="!core_rst_n")
    sdc = "set_case_analysis 0 [get_nets w1]\n"
    payload = _built(tmp_path, {"t.sv": text, "t.sdc": sdc})
    assert "rdc_crossings" not in payload
    assert payload["rdc_static_suppressed_count"] == 1


def test_multi_clock_launchers_and_flops_are_marked(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _built(tmp_path, _fixtures(fixtures_dir, "rdc_sync/multi_clock.sv"))
    got = _by_module(payload)
    assert set(got) == {"mc_launch", "mc_flop"}  # mc_same: the same two clocks
    assert got["mc_launch"]["ambiguous"] is True
    assert got["mc_launch"]["launch_domains"] == ["clk_a", "clk_c"]
    assert got["mc_launch"]["reset_domains"] == ["clk_b"]
    assert got["mc_flop"]["ambiguous"] is True
    assert got["mc_flop"]["reset_domains"] == ["clk_b", "clk_c"]
    assert payload["rdc_ambiguous_count"] == 2
    # The order of the new keys: appended last (#207).
    keys = [k for k in payload if k.startswith("rdc_")]
    assert keys[-1] == "rdc_ambiguous_count"


def test_single_clock_entries_carry_no_mark(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _built(tmp_path, _fixtures(fixtures_dir, "rdc_sync/sync_reset.sv"))
    assert not [e for e in payload["rdc_crossings"] if "ambiguous" in e]
    assert "rdc_ambiguous_count" not in payload


def test_sdc_exceptions_suppress_and_count(tmp_path: Path, fixtures_dir: Path) -> None:
    """Clock groups both ways, a clock false path one way, exclusive groups
    (with ``[cdc] async_groups = "all"``: before #276)."""
    payload = _built(
        tmp_path,
        _fixtures(fixtures_dir, "rdc_sync/sdc_top.sv", "rdc_sync/sdc_top.sdc"),
        async_groups="all",
    )
    (entry,) = payload["rdc_crossings"]
    # u_raw (a -> c) and u_rev (d -> c: the false path is c -> d only).
    assert entry["launch_domains"] == ["clk_a", "clk_d"]
    assert entry["reset_domains"] == ["clk_c"]
    assert entry["launcher_instances"] == ["sd_top.u_raw", "sd_top.u_rev"]
    assert payload["rdc_suppressed_count"] == 3
    # The CDC report applies the same exceptions, exclusive groups included.
    assert payload["cdc_suppressed_count"] == 3
    keys = [k for k in payload if k.startswith("rdc_")]
    assert keys[-1] == "rdc_suppressed_count"


def test_domain_declarations_keep_reset_crossings_listed(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#276: clock groups and a clock false path only declare the clocks
    asynchronous; a reset-domain crossing between them stays listed, marked
    ``declared_async``, apart from the ones no declaration covers."""
    payload = _built(
        tmp_path, _fixtures(fixtures_dir, "rdc_sync/sdc_top.sv", "rdc_sync/sdc_top.sdc")
    )
    plain, marked = payload["rdc_crossings"]
    assert "declared_async" not in plain
    assert plain["reset_domains"] == ["clk_c"]
    assert plain["launcher_instances"] == ["sd_top.u_raw", "sd_top.u_rev"]
    assert marked["declared_async"] is True
    assert list(marked)[-1] == "declared_async"  # appended last (#207)
    assert marked["reset_domains"] == ["clk_b", "clk_d", "clk_f"]
    assert marked["launcher_instance_count"] == 3
    assert "rdc_suppressed_count" not in payload
    # The CDC crossings are unsynchronized too: listed, flagged.
    assert payload["cdc_suppressed_count"] == 0
    flagged = [s for s in payload["cdc_suspects"] if s.get("declared_async")]
    assert sum(s["occurrence_count"] for s in flagged) == 3


def test_without_sdc_every_pair_is_listed(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _built(tmp_path, _fixtures(fixtures_dir, "rdc_sync/sdc_top.sv"))
    (entry,) = payload["rdc_crossings"]
    assert entry["reset_domains"] == ["clk_b", "clk_c", "clk_d", "clk_f"]
    assert entry["launcher_instance_count"] == 5
    assert len(entry["launcher_instances"]) == rdc.MAX_RDC_INSTANCES
    assert "rdc_suppressed_count" not in payload


def test_false_path_on_the_reset_net(tmp_path: Path) -> None:
    text = _EXAMPLE.format(body=_DEPTHS[2], cond="!core_rst_n")
    payload = _built(
        tmp_path, {"t.sv": text, "t.sdc": "set_false_path -to [get_nets core_rst_n]\n"}
    )
    assert "rdc_crossings" not in payload
    assert payload["rdc_suppressed_count"] == 1


def test_exclusive_clock_groups_parse() -> None:
    ir = SdcParser().parse(
        Path("c.sdc"),
        "set_clock_groups -physically_exclusive -group {a} -group {b}\n"
        "set_clock_groups -asynchronous -group {a} -group {b}\n",
    )
    flags = [
        (n.attrs.get("asynchronous"), n.attrs.get("exclusive"))
        for n in ir.nodes
        if n.attrs.get("set_type") == "clock_groups"
    ]
    assert flags == [(False, True), (True, None)]


def test_query_rdc_cli_marks_and_counts(tmp_path: Path, fixtures_dir: Path) -> None:
    for name in ("rdc_sync/multi_clock.sv", "rdc_sync/sdc_top.sv"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text((fixtures_dir / name).read_text())
    (tmp_path / "rdc_sync" / "fp.sdc").write_text(
        "create_clock -name clk_c -period 10.0 [get_ports clk_c]\n"
        "create_clock -name clk_d -period 7.0 [get_ports clk_d]\n"
        "set_false_path -from [get_clocks clk_c] -to [get_clocks clk_d]\n"
    )
    run_build(tmp_path, options=BuildOptions(async_groups="all"))
    db = ["--db", str(default_db_path(tmp_path))]
    out = CliRunner().invoke(main, ["query", "rdc", *db])
    assert out.exit_code == 0, out.output
    lines = out.output.splitlines()
    assert "UNSYNCHRONIZED(no_synchronizer) AMBIGUOUS(multi-clock)  clk_a, clk_c -> clk_b" in lines
    assert "2 involve a multi-clock launcher or flop (marked AMBIGUOUS)" in lines
    assert "1 declared safe by SDC (set_false_path / set_clock_groups), not listed" in lines
    assert (
        "    launched by sd_cross.always@6 in sd_top.u_ex, sd_top.u_grp, sd_top.u_raw (+1 more)"
        in (lines)
    )
