"""CDC: data read out of a gray-pointer async FIFO's memory (#218).

The read data is recognized from the memory, not from the reader: written at
an index from the write domain, read at an index from the read domain, the
write pointer gray-synchronized into the read domain and the read pointer
back. The verdict (``async_fifo``) must not depend on a registered ``empty``
flag or on logic after the read, and the pointers keep their ``gray`` verdict.
Memories not protected that way stay unsynchronized. The fixtures live in
``fixtures/async_fifo/`` so the shared fixture corpus keeps its CDC list.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.graph.builder import build_graph
from hdl_kgraph.graph.synchronizers import Synchronizer, is_unsynchronized
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

FIFO = Synchronizer("async_fifo", None, 1.0, "structure")
GRAY = Synchronizer("gray", 2, 1.0, "structure")


def _suspects(fixtures_dir: Path, *names: str) -> list[clocks.CdcSuspect]:
    irs = [
        SystemVerilogParser().parse(Path(name), (fixtures_dir / "async_fifo" / name).read_text())
        for name in names
    ]
    return clocks.cdc_suspects(build_graph(irs))


def _by_name(suspects: list[clocks.CdcSuspect]) -> dict[str, Synchronizer | None]:
    """Verdicts by ``module.signal`` (one crossing each in these fixtures)."""
    out: dict[str, Synchronizer | None] = {}
    for s in suspects:
        key = s.signal_id.rsplit(":", 1)[-1]
        assert key not in out, f"one crossing per signal expected: {key}"
        out[key] = s.synchronizer
    return out


def test_issue_variants_are_recognized(fixtures_dir: Path) -> None:
    got = _by_name(_suspects(fixtures_dir, "sync_async_fifo.sv"))
    for module in (
        "afifo_comb_empty",  # was `handshake`
        "afifo_reg_empty",  # was UNSYNCHRONIZED(logic_before_sync)
        "afifo_logic",  # was UNSYNCHRONIZED(logic_in_chain)
        "afifo_reg_empty_logic",  # was UNSYNCHRONIZED(logic_in_chain)
    ):
        assert got[f"{module}.rdata"] == FIFO, module
    # A registered read: the crossing is on the memory itself.
    assert got["afifo_reg_read.mem"] == FIFO
    # Both pointers keep their verdict in every module.
    modules = {key.split(".")[0] for key in got}
    for module in modules:
        assert got[f"{module}.wgray_q"] == GRAY, module
        assert got[f"{module}.rgray_q"] == GRAY, module


def test_every_crossing_launched_by_the_memory_is_recognized(fixtures_dir: Path) -> None:
    """However deep the logic behind the read is followed (#213), a crossing
    launched by the memory's write process is ``async_fifo``."""
    suspects = _suspects(fixtures_dir, "sync_async_fifo.sv")
    launched = [s for s in suspects if "gray" not in s.signal_name]  # all but the pointers
    assert launched
    assert all(s.synchronizer == FIFO for s in launched), [
        (s.signal_id, s.synchronizer) for s in launched
    ]
    assert all(not is_unsynchronized(s.synchronizer) for s in suspects)


def test_unprotected_memories_stay_unsynchronized(fixtures_dir: Path) -> None:
    got = _by_name(_suspects(fixtures_dir, "sync_async_fifo_negative.sv"))
    # The binary pointers cross: the pointers are unsafe, the data too.
    assert got["afifo_bin_ptr.wbin_q"] == Synchronizer("multi_bit_n_flop", 2, 1.0, "structure")
    assert got["afifo_bin_ptr.rbin_q"] == Synchronizer("multi_bit_n_flop", 2, 1.0, "structure")
    assert got["afifo_bin_ptr.rdata"] is None
    # The pointers are not synchronized at all.
    assert got["afifo_raw_ptr.rdata"] is None
    # Read with the write-domain pointer, while both pointers are gray.
    assert got["afifo_wr_index.rdata"] is None
    assert got["afifo_wr_index.wgray_q"] == GRAY
    assert got["afifo_wr_index.rgray_q"] == GRAY
    # Read with a read-domain register no synchronized pointer belongs to.
    assert got["afifo_other_index.rdata"] is None
    assert got["afifo_other_index.rgray_q"] == GRAY


def test_soc_shape_per_instance(fixtures_dir: Path) -> None:
    """cdc_gray_fifo's shape: binary index registers next to the gray ones,
    the gray code from the next-state logic, a synchronizer module per
    direction, registered flags, used both ways on two clocks."""
    suspects = _suspects(fixtures_dir, "sync_async_fifo_soc.sv", "sync_async_fifo_sync.sv")
    got = {(s.signal_name, s.reader_instance): s.synchronizer for s in suspects}
    data = {k: v for k, v in got.items() if k[0] in ("fwd_data", "rev_data")}
    assert set(data) == {("fwd_data", None), ("rev_data", None)}
    assert all(v is not None and v.kind == "async_fifo" for v in data.values())
    pointers = {k: v for k, v in got.items() if k not in data}
    assert len(pointers) == 4
    assert all(v is not None and v.kind == "gray" for v in pointers.values())


def test_broken_pointer_synchronizer_unprotects_the_memory(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """One stage left in the synchronizer module: the pointers lose ``gray``
    and the memory read is unsynchronized again."""
    text = (fixtures_dir / "async_fifo" / "sync_async_fifo_sync.sv").read_text()
    broken = text.replace("parameter int STAGES = 2", "parameter int STAGES = 1").replace(
        "for (int i = 1; i < STAGES; i++) sync_q[i] <= sync_q[i-1];", ""
    )
    (tmp_path / "sync.sv").write_text(broken)
    irs = [
        SystemVerilogParser().parse(
            Path("soc.sv"), (fixtures_dir / "async_fifo" / "sync_async_fifo_soc.sv").read_text()
        ),
        SystemVerilogParser().parse(Path("sync.sv"), broken),
    ]
    suspects = clocks.cdc_suspects(build_graph(irs))
    assert suspects
    assert not any(
        s.synchronizer is not None and s.synchronizer.kind in ("async_fifo", "gray")
        for s in suspects
    )


@pytest.mark.parametrize(
    "names",
    [
        ["sync_async_fifo.sv"],
        ["sync_async_fifo_negative.sv"],
        ["sync_async_fifo_soc.sv", "sync_async_fifo_sync.sv"],
    ],
    ids=lambda n: "+".join(n),
)
def test_sql_parity(tmp_path: Path, fixtures_dir: Path, names: list[str]) -> None:
    for name in names:
        (tmp_path / name).write_text((fixtures_dir / "async_fifo" / name).read_text())
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == summary.clock_summary(graph)
