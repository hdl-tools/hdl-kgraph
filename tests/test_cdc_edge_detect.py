"""CDC: named synchronizer flops in one ``always_ff`` with logic on a later stage (#253).

``m1 <= req_q; m2 <= m1; m3 <= m2;`` in one process, with the capture enable an
edge detect of the second stage (``en = m2 & ~m3``), is a complete 2-flop
synchronizer followed by logic, as when ``m3`` has a process of its own or the
stages are a shift vector: ``req_q`` is ``n_flop/2`` and the data captured
under the enable a ``handshake``. Logic on the first stage, or on the raw
request, is still ``logic_in_chain``. The fixtures live in
``fixtures/edge_detect/`` so the shared fixture corpus keeps its CDC list.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.graph.builder import build_graph
from hdl_kgraph.graph.synchronizers import Synchronizer
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "edge_detect"


def _by_name(fixtures_dir: Path, *names: str) -> dict[str, clocks.CdcSuspect]:
    """Suspects by ``module.signal`` (one crossing each in these fixtures)."""
    irs = [
        SystemVerilogParser().parse(Path(name), (fixtures_dir / _DIR / name).read_text())
        for name in names
    ]
    out: dict[str, clocks.CdcSuspect] = {}
    for s in clocks.cdc_suspects(build_graph(irs)):
        key = s.signal_id.rsplit(":", 1)[-1]
        assert key not in out, f"one crossing per signal expected: {key}"
        out[key] = s
    return out


@pytest.mark.parametrize(
    ("module", "stages", "line"),
    [
        # The issue's rows: one block, the enable on m2 ...
        ("ed_and", 2, 12),  # en = m2 & ~m3
        ("ed_xor", 2, 23),  # en = m2 ^ m3
        ("ed_bare", 2, 34),  # en = m2
        ("ed_reg", 2, 45),  # start_q <= m2 & ~m3
        # ... the edge detect and the capture in the stages' own process ...
        ("ed_inblock", 2, 56),
        # ... four stages, the enable on m3 ...
        ("ed_three", 3, 68),
        # ... and the forms recognised before: m3 in its own block, a vector.
        ("ed_sep", 2, 79),
        ("ed_sep_reg", 2, 90),
        ("ed_vec", 2, 102),
        ("ed_vec_reg", 2, 112),
    ],
)
def test_logic_after_the_second_stage(
    fixtures_dir: Path, module: str, stages: int, line: int
) -> None:
    got = _by_name(fixtures_dir, "edge_single_block.sv")
    assert got[f"{module}.req_q"].synchronizer == Synchronizer("n_flop", stages, 1.0, "structure")
    assert got[f"{module}.req_q"].unsynchronized is None
    # ``via`` is the request's first-stage process.
    assert got[f"{module}.dat_q"].synchronizer == Synchronizer(
        "handshake", None, 1.0, "structure", f"{module}.always@{line}"
    )


def _reason(s: clocks.CdcSuspect) -> str | None:
    assert s.synchronizer is None
    return None if s.unsynchronized is None else s.unsynchronized.reason


@pytest.mark.parametrize("module", ["en_first", "en_two"])
def test_logic_on_the_first_stage_stays_unsynchronized(fixtures_dir: Path, module: str) -> None:
    got = _by_name(fixtures_dir, "edge_single_block_neg.sv")
    assert _reason(got[f"{module}.req_q"]) == "logic_in_chain"
    assert _reason(got[f"{module}.dat_q"]) == "no_synchronizer"


def test_raw_request_enable_stays_unsynchronized(fixtures_dir: Path) -> None:
    got = _by_name(fixtures_dir, "edge_single_block_neg.sv")
    # The stages themselves are a clean 3-flop (no logic reads them) ...
    assert got["en_raw.req_q"].synchronizer == Synchronizer("n_flop", 3, 1.0, "structure")
    # ... but the enable is the raw request, a crossing of its own.
    assert _reason(got["en_raw.en"]) == "logic_in_chain"
    assert _reason(got["en_raw.dat_q"]) == "no_synchronizer"


@pytest.mark.parametrize(
    "names",
    [
        ["edge_single_block.sv"],
        ["edge_single_block_neg.sv"],
        ["edge_single_block.sv", "edge_single_block_neg.sv"],
    ],
    ids=lambda n: "+".join(n),
)
def test_sql_parity(tmp_path: Path, fixtures_dir: Path, names: list[str]) -> None:
    for name in names:
        (tmp_path / name).write_text((fixtures_dir / _DIR / name).read_text())
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == summary.clock_summary(graph)
