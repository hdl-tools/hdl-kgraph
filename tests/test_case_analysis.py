"""Quasi-static nets tied by SDC ``set_case_analysis`` (#222).

A TCK register drives a scan-mode net into functional logic of the core
clock. Since #213 every net that logic feeds is a crossing; with the scan-mode
net tied by case analysis it hands no domain on, so those crossings are not
listed — and are counted (``static_suppressed_count``), never dropped
silently. A clocked read of the tied net itself is still a crossing.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.parser.tcl import SdcParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "case_analysis"
_SV = "case_scan.sv"
_SDC = "case_scan.sdc"
_NET_SDC = "case_scan_net.sdc"


def _build(
    tmp_path: Path,
    fixtures_dir: Path,
    *names: str,
    sdc: str | None = None,
    options: BuildOptions | None = None,
) -> dict:
    tmp_path.mkdir(exist_ok=True)
    for name in names:
        (tmp_path / name).write_text((fixtures_dir / _DIR / name).read_text())
    if sdc is not None:
        (tmp_path / "extra.sdc").write_text(sdc)
    run_build(tmp_path, options=options)
    db = default_db_path(tmp_path)
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    graph, _f, _m = SqliteStore(db).load()
    assert payload == summary.clock_summary(graph, (options or BuildOptions()).top)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload  # NetworkX / SQL parity
    return payload


def _crossings(payload: dict) -> set[str]:
    return {e["signal_name"] for e in payload["cdc_suspects"]}


def test_without_constraint_every_crossing_is_listed(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _build(tmp_path, fixtures_dir, _SV)
    # key_eff: two processes behind the TCK register (#213); scan_mode_i: the
    # direct read of the scan-mode net; dbg_eff: the decoy.
    assert _crossings(payload) == {"key_eff", "scan_mode_i", "dbg_eff"}
    assert payload["cdc_suspect_count"] == 3
    assert not any(k.startswith("static_") for k in payload)  # omitted (#207)


def test_case_analysis_hides_the_fan_out_and_counts_it(tmp_path: Path, fixtures_dir: Path) -> None:
    """``set_case_analysis 0 [get_pins u_dft/scan_mode_o]``: the masked key is
    no longer a crossing; the direct read of the scan-mode net stays listed,
    and the decoy's same-named ``scan_mode_o`` (``u_dbg``) is not tied."""
    payload = _build(tmp_path, fixtures_dir, _SV, _SDC)
    assert _crossings(payload) == {"scan_mode_i", "dbg_eff"}
    assert payload["cdc_suspect_count"] == 2
    assert payload["static_net_count"] == 1
    assert payload["static_nets"] == ["ca_dft.scan_mode_o"]
    assert payload["static_suppressed_count"] == 1
    assert payload["static_suppressed"] == ["ca_core.key_eff"]
    # Appended after the established keys, in this order.
    assert list(payload)[-4:] == [
        "static_net_count",
        "static_nets",
        "static_suppressed_count",
        "static_suppressed",
    ]


def test_tying_the_register_net_hides_the_direct_read_too(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """Tied one process earlier (the TCK register's own net), the scan-mode
    output takes no domain from it, so its direct read is no crossing either.
    The ambiguous bare ``get_ports d`` ties only the top-level port — and
    ``dbg_mode & d`` with ``d`` tied to 0 is constant (#236), so the decoy's
    crossing is hidden and counted too."""
    payload = _build(tmp_path, fixtures_dir, _SV, _NET_SDC)
    assert _crossings(payload) == set()
    assert payload["static_nets"] == ["ca_dft.tap_scan", "ca_top.d"]
    assert payload["static_suppressed_count"] == 3
    assert payload["static_suppressed"] == [
        "ca_core.key_eff",
        "ca_core.scan_mode_i",
        "ca_top.dbg_eff",
    ]


def test_counts_add_up_to_the_unconstrained_run(tmp_path: Path, fixtures_dir: Path) -> None:
    free = _build(tmp_path / "free", fixtures_dir, _SV)
    for sdc in (_SDC, _NET_SDC):
        tied = _build(tmp_path / sdc, fixtures_dir, _SV, sdc)
        assert (
            tied["cdc_suspect_count"] + tied["static_suppressed_count"] == free["cdc_suspect_count"]
        )


@pytest.mark.parametrize(
    ("sdc", "tied"),
    [
        # A bare name matching several nets, none in a top-level unit: none.
        ("set_case_analysis 0 [get_pins scan_mode_o]\n", []),
        # A bare name is one of the top level (#582; before, one net had it, so
        # that net wherever it is); -hierarchical names it at every level.
        ("set_case_analysis 0 [get_nets key_eff]\n", []),
        ("set_case_analysis 0 [get_nets -hierarchical key_eff]\n", ["ca_core.key_eff"]),
        # A glob on the instance path.
        (
            "set_case_analysis 0 [get_pins u_d*/scan_mode_o]\n",
            ["ca_dbg.scan_mode_o", "ca_dft.scan_mode_o"],
        ),
        # A full path from the top, and the bare-object form.
        ("set_case_analysis zero u_dft/scan_mode_o\n", ["ca_dft.scan_mode_o"]),
        # A path that does not exist ties nothing.
        ("set_case_analysis 0 [get_pins u_core/scan_mode_o]\n", []),
        # rise/fall only restrict transitions: not a tie.
        ("set_case_analysis rising [get_pins u_dft/scan_mode_o]\n", []),
    ],
    ids=["ambiguous", "below-top", "unique", "glob", "bare-object", "wrong-path", "rising"],
)
def test_which_nets_a_pattern_ties(
    tmp_path: Path, fixtures_dir: Path, sdc: str, tied: list[str]
) -> None:
    payload = _build(tmp_path, fixtures_dir, _SV, sdc=sdc)
    assert payload.get("static_nets", []) == tied


def test_a_configured_top_decides_an_ambiguous_port(tmp_path: Path, fixtures_dir: Path) -> None:
    """``[build].top`` names the top-level unit an ambiguous port must be on."""
    payload = _build(
        tmp_path,
        fixtures_dir,
        _SV,
        sdc="set_case_analysis 0 [get_ports scan_mode_o]\n",
        options=BuildOptions(top=["ca_dbg"]),
    )
    assert payload["static_nets"] == ["ca_dbg.scan_mode_o"]
    assert _crossings(payload) == {"key_eff", "scan_mode_i"}
    assert payload["static_suppressed"] == ["ca_top.dbg_eff"]


def test_sdc_parser_records_the_tie() -> None:
    ir = SdcParser().parse(
        Path("c.sdc"),
        "set m [get_nets u_dft/tap_scan]\n"
        "set_case_analysis 1 $m\n"
        "set_case_analysis 0 [get_pins {u_a/x u_b/y}]\n",
    )
    constraints = [n for n in ir.nodes if n.kind is NodeKind.TIMING_CONSTRAINT]
    assert [(n.attrs["set_type"], n.attrs["value"]) for n in constraints] == [
        ("case_analysis", "1"),
        ("case_analysis", "0"),
    ]
    refs = [
        (r.attrs["query"], r.target_name)
        for r in ir.unresolved_refs
        if r.edge_kind is EdgeKind.CONSTRAINS
    ]
    assert refs == [("nets", "u_dft/tap_scan"), ("pins", "u_a/x"), ("pins", "u_b/y")]


def test_ties_net_values() -> None:
    for value in ("0", "1", "zero", "one", "ONE"):
        assert clocks.ties_net({"set_type": "case_analysis", "value": value})
    for value in ("rise", "fall", "rising", "falling", ""):
        assert not clocks.ties_net({"set_type": "case_analysis", "value": value})
    assert not clocks.ties_net({"set_type": "false_path", "value": "0"})


def test_query_cdc_says_what_case_analysis_hid(tmp_path: Path, fixtures_dir: Path) -> None:
    from click.testing import CliRunner

    from hdl_kgraph.cli.main import main

    _build(tmp_path, fixtures_dir, _SV, _SDC)
    db = default_db_path(tmp_path)
    result = CliRunner().invoke(main, ["query", "cdc", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert result.output.startswith(
        "note: 1 crossing(s) NOT listed: launched through a net tied by set_case_analysis "
        "or [cdc] static (ca_dft.scan_mode_o)"
    )
    assert "on ca_core.key_eff." in result.output


def test_query_cdc_note_when_every_crossing_is_hidden(tmp_path: Path, fixtures_dir: Path) -> None:
    """Not "no CDC suspects found" when the ties hid the only crossings."""
    from click.testing import CliRunner

    from hdl_kgraph.cli.main import main

    text = (fixtures_dir / _DIR / _SV).read_text()
    text = text.replace("  ca_dbg u_dbg (.tck(tck), .d(d), .scan_mode_o(dbg_mode));\n", "")
    (tmp_path / _SV).write_text(text)
    (tmp_path / "c.sdc").write_text("set_case_analysis 0 [get_nets u_dft/tap_scan]\n")
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    result = CliRunner().invoke(main, ["query", "cdc", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert "no CDC suspects found" not in result.output
    assert result.output.startswith("note: 2 crossing(s) NOT listed")


_REFINED = """module rf_top(input logic tck, input logic clk, input logic d, input logic k,
              output logic qa, output logic qb);
  logic s_q, a, b;
  always_ff @(posedge tck) s_q <= d;
  always_comb begin
    a = k & ~s_q;
    b = k;
  end
  always_ff @(posedge clk) qa <= a;
  always_ff @(posedge clk) qb <= b;
endmodule
"""


@pytest.mark.parametrize("tied", [False, True], ids=["untied", "tied"])
def test_hidden_crossings_are_refined_like_listed_ones(tmp_path: Path, tied: bool) -> None:
    """#224 refinement: the bridge is process-grained, so untied it hands the
    TCK domain to ``b`` too, which the assignment facts refute (``b = k``).
    A crossing hidden by a tie is counted only if the untied run would list
    it, so the counts still add up to the untied run's."""
    (tmp_path / "rf.sv").write_text(_REFINED)
    if tied:
        (tmp_path / "c.sdc").write_text("set_case_analysis 0 [get_nets s_q]\n")
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    graph, _f, _m = SqliteStore(db).load()
    assert payload == summary.clock_summary(graph)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    if tied:
        assert _crossings(payload) == set()
        assert payload["static_suppressed_count"] == 1
        assert payload["static_suppressed"] == ["rf_top.a"]
    else:
        assert _crossings(payload) == {"a"}
        assert payload["cdc_suspect_count"] == 1
