"""Why a CDC crossing is unsynchronized (#203).

Every ``synchronizer: null`` verdict carries a reason code
(``logic_before_sync`` / ``logic_in_chain`` / ``no_synchronizer`` /
``unknown``), identical on the NetworkX and SQL paths and through ``update``;
``unsynchronized_count`` does not change.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.graph.builder import build_graph
from hdl_kgraph.graph.synchronizers import UNSYNC_REASONS, Unsynchronized
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.parser.vhdl import VhdlParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

REPRO = "cdc_unsync_reason.sv"
ASSIGN = "  assign irq_o = en & pend;"
REGISTERED = "  always_ff @(posedge clk) irq_o <= en & pend;"
ALL_CDC_FIXTURES = [
    "sync_2ff.sv",
    "sync_3ff.sv",
    "sync_gray_fifo.sv",
    "sync_negative.sv",
    "sync_async_reg.sv",
    "sync_handshake.sv",
    "sync_vhdl.vhd",
    "two_clock_cdc.sv",
    "multi_instance_clock.sv",
    "cdc_branch_sync.sv",
    "cdc_multi_top.sv",
    "cdc_reuse.sv",
    REPRO,
]


def _graph_from(texts: dict[str, str]):
    irs = []
    for name, text in texts.items():
        parser = VhdlParser() if name.endswith(".vhd") else SystemVerilogParser()
        irs.append(parser.parse(Path(name), text))
    return build_graph(irs)


def _graph(fixtures_dir: Path, *names: str, edit: tuple[str, str] | None = None):
    texts = {n: (fixtures_dir / n).read_text() for n in names}
    if edit is not None:
        old, new = edit
        texts = {n: t.replace(old, new) for n, t in texts.items()}
    return _graph_from(texts)


def _reasons(g) -> dict[str, tuple[str | None, Unsynchronized | None]]:
    out = {}
    for s in clocks.cdc_suspects(g):
        assert s.signal_name not in out
        out[s.signal_name] = (s.synchronizer and s.synchronizer.kind, s.unsynchronized)
    return out


# --------------------------------------------------------------------------- #
# the reason codes
# --------------------------------------------------------------------------- #
def test_reproduction_reports_logic_before_sync_naming_the_assign(fixtures_dir: Path) -> None:
    got = _reasons(_graph(fixtures_dir, REPRO))
    assert got == {
        "irq_o": (
            None,
            Unsynchronized("logic_before_sync", "ur_src.assign@15"),
        ),
        "raw_q": (None, Unsynchronized("no_synchronizer")),
    }


def test_registering_the_irq_gives_n_flop(fixtures_dir: Path) -> None:
    got = _reasons(_graph(fixtures_dir, REPRO, edit=(ASSIGN, REGISTERED)))
    assert got["irq_o"] == ("n_flop", None)
    assert got["raw_q"] == (None, Unsynchronized("no_synchronizer"))


def test_logic_in_chain(fixtures_dir: Path) -> None:
    got = _reasons(_graph(fixtures_dir, "sync_negative.sv"))
    assert got == {
        "a_bin_q": (None, Unsynchronized("logic_in_chain")),  # captured into logic
        "a_comb_q": (None, Unsynchronized("logic_in_chain")),  # logic between flops
        "a_inproc_q": (None, Unsynchronized("logic_in_chain")),  # same, one process
        "a_fan_q": (None, Unsynchronized("logic_in_chain")),  # first stage fans out
        # A kind already says why it still counts: no reason.
        "a_bus_q": ("multi_bit_n_flop", None),
    }
    # A single flop whose output also feeds another flop fans out too.
    assert _reasons(_graph(fixtures_dir, "two_clock_cdc.sv")) == {
        "data_a": (None, Unsynchronized("logic_in_chain"))
    }


def test_no_synchronizer_single_flop(fixtures_dir: Path) -> None:
    suspects = clocks.cdc_suspects(_graph(fixtures_dir, "multi_instance_clock.sv"))
    by_instance = {s.reader_instance: s.unsynchronized for s in suspects}
    assert by_instance == {
        "async_axi_fifo.u_fwd": None,  # n_flop
        "async_axi_fifo.u_rev": Unsynchronized("no_synchronizer"),
    }


def test_stale_ir_reports_unknown(fixtures_dir: Path) -> None:
    """An IR without transfer facts (pre-#190) cannot decide: ``unknown``."""
    g = _graph(fixtures_dir, REPRO, "sync_2ff.sv", "sync_negative.sv")
    for _n, data in g.nodes(data=True):
        if data["kind"] is NodeKind.PROCESS:
            data["attrs"].pop("assigns", None)
            data["attrs"].pop("cond_reads", None)
    suspects = clocks.cdc_suspects(g)
    assert suspects
    assert {s.unsynchronized for s in suspects} == {Unsynchronized("unknown")}


def test_every_null_synchronizer_has_a_reason(fixtures_dir: Path) -> None:
    for name in ALL_CDC_FIXTURES:
        for s in clocks.cdc_suspects(_graph(fixtures_dir, name)):
            assert (s.synchronizer is None) == (s.unsynchronized is not None), (name, s)
            if s.unsynchronized is not None:
                assert s.unsynchronized.reason in UNSYNC_REASONS
                via = s.unsynchronized.via
                assert via is None or s.unsynchronized.reason == "logic_before_sync"


# --------------------------------------------------------------------------- #
# payload: counts, SQL parity (update == build: test_incremental_equivalence.py)
# --------------------------------------------------------------------------- #
def _build(tmp_path: Path, fixtures_dir: Path, names: list[str]) -> Path:
    for name in names:
        (tmp_path / name).write_text((fixtures_dir / name).read_text())
    run_build(tmp_path)
    return default_db_path(tmp_path)


def _entries(payload: dict) -> list[dict]:
    return payload["cdc_suspects"] + payload["cdc_suppressed"]


def test_payload_carries_terse_reason_keys(tmp_path: Path, fixtures_dir: Path) -> None:
    db = _build(tmp_path, fixtures_dir, [REPRO])
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    by_signal = {e["signal_name"]: e for e in payload["cdc_suspects"]}
    irq = by_signal["irq_o"]
    assert irq["synchronizer"] is None
    assert irq["why"] == "logic_before_sync"
    assert irq["via"] == "ur_src.assign@15"
    raw = by_signal["raw_q"]
    assert raw["why"] == "no_synchronizer" and "via" not in raw
    assert payload["unsynchronized_count"] == 2


def test_unsynchronized_count_unchanged(tmp_path: Path, fixtures_dir: Path) -> None:
    db = _build(tmp_path, fixtures_dir, ALL_CDC_FIXTURES)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    for entry in _entries(payload):
        assert ("why" in entry) == (entry["synchronizer"] is None), entry
        assert "via" not in entry or entry["why"] == "logic_before_sync"
    # Counted exactly as before: no synchronizer or an unsafe one, minus
    # `ifdef alternatives synchronized in the selected branch.
    suspects = [s for s in clocks.cdc_suspects(graph) if not s.declared_safe]
    assert payload["unsynchronized_count"] == sum(
        1
        for s in suspects
        if (s.synchronizer is None or s.synchronizer.kind == "multi_bit_n_flop")
        and (s.conditional is None or s.conditional.get("alternative") is None)
    )
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload


@pytest.mark.parametrize(
    "names",
    [[REPRO], [REPRO, "sync_negative.sv", "cdc_branch_sync.sv", "cdc_reuse.sv"]],
    ids=["repro", "mixed"],
)
def test_sql_parity(tmp_path: Path, fixtures_dir: Path, names: list[str]) -> None:
    db = _build(tmp_path, fixtures_dir, names)
    graph, _f, _m = SqliteStore(db).load()
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == summary.clock_summary(graph)


# --------------------------------------------------------------------------- #
# consumers
# --------------------------------------------------------------------------- #
def test_cli_query_cdc_prints_the_reason(tmp_path: Path, fixtures_dir: Path) -> None:
    db = _build(tmp_path, fixtures_dir, [REPRO, "sync_negative.sv"])
    result = CliRunner().invoke(main, ["query", "cdc", "--db", str(db)])
    assert result.exit_code == 0, result.output
    lines = {line.split()[0]: line for line in result.output.splitlines()[2:]}
    assert lines["irq_o"].endswith("UNSYNCHRONIZED(logic_before_sync: ur_src.assign@15)")
    assert lines["raw_q"].endswith("UNSYNCHRONIZED(no_synchronizer)")
    assert lines["a_comb_q"].endswith("UNSYNCHRONIZED(logic_in_chain)")
    assert lines["a_bus_q"].endswith("UNSYNCHRONIZED (multi_bit_n_flop)")


def test_cli_query_cdc_tolerates_a_summary_without_reasons() -> None:
    from hdl_kgraph.cli.query import _sync_label

    assert _sync_label({"synchronizer": None}) == "UNSYNCHRONIZED"


def test_mcp_docstring_and_setup_block_name_the_reasons() -> None:
    from hdl_kgraph.mcp import server, setup

    for module in (server, setup):
        text = Path(module.__file__).read_text()
        assert "`why`" in text and "`via`" in text and "logic_before_sync" in text
