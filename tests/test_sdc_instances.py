"""#223: SDC ``create_clock`` evidence resolved per instance path.

A CLOCKED_BY edge is promoted to ``sdc_create_clock`` (1.0) only when its
clock is the constrained net in every instance path under the constraint's
top, in the aliasing the clock domains use (#180 per-instance expansion), not
through a formal shared by several instances.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

from hdl_kgraph.graph import clocks
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import sdc_backed_clocks_sql, sdc_clock_evidence_sql

_DIR = "sdc_instances"


def _build(tmp_path: Path, fixtures_dir: Path, *names: str, edits: dict | None = None) -> Path:
    for name in names:
        text = (fixtures_dir / _DIR / name).read_text()
        for old, new in (edits or {}).get(name, []):
            assert old in text
            text = text.replace(old, new)
        (tmp_path / name).write_text(text)
    run_build(tmp_path)
    return default_db_path(tmp_path)


def _evidence(db: Path) -> dict[tuple[str, str], tuple[float, object]]:
    """``(process module, clock name) -> (confidence, evidence)`` of CLOCKED_BY."""
    g, _f, _m = SqliteStore(db).load()
    return {
        (g.nodes[u]["qualified_name"].split(".")[0], g.nodes[v]["name"]): (
            d["confidence"],
            d["attrs"].get("evidence"),
        )
        for u, v, d in g.edges(data=True)
        if d["kind"] is EdgeKind.CLOCKED_BY
    }


def _promoted(db: Path) -> set[tuple[str, str]]:
    return {k for k, (_c, ev) in _evidence(db).items() if ev == clocks.SDC_CLOCK_EVIDENCE}


def _domains(db: Path) -> dict[str, float]:
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    return {d["clock"]: d["min_confidence"] for d in payload["domains"]}


SHARED = ("sdc_shared_formal.sv", "sdc_shared_formal.sdc")


def test_constraint_does_not_cross_a_shared_formal(tmp_path: Path, fixtures_dir: Path) -> None:
    """The issue's shape: the clock pin's pad buffer and a data pin's share
    ``pad_buf.I``/``O``, and the data reaches ``tick`` through ``sync2.d_i``."""
    db = _build(tmp_path, fixtures_dir, *SHARED)
    evidence = _evidence(db)
    assert _promoted(db) == {("sync2", "clk"), ("sdc_shared_top", "clk")}
    # tick (through the data port) and stage's formal (sck in one instance)
    # keep the two-edge heuristic.
    assert evidence[("sdc_shared_top", "tick")] == (0.4, "ambiguous_sensitivity")
    assert evidence[("stage", "c")] == (0.4, "ambiguous_sensitivity")
    domains = _domains(db)
    assert domains["tick"] == domains["sck"] == 0.4


def test_every_instance_on_the_constrained_clock_is_promoted(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """Without the sck instance, stage is clocked by clk in every path."""
    drop = "  stage u_stage_sck (.c(sck), .pre(pre), .d(d), .q(q_sck));\n"
    db = _build(tmp_path, fixtures_dir, *SHARED, edits={SHARED[0]: [(drop, "")]})
    assert ("stage", "c") in _promoted(db)
    assert ("sdc_shared_top", "tick") not in _promoted(db)


def test_no_sdc_promotes_nothing(tmp_path: Path, fixtures_dir: Path) -> None:
    db = _build(tmp_path, fixtures_dir, SHARED[0])
    assert _promoted(db) == set()


def test_a_block_testbench_path_is_not_counter_evidence(tmp_path: Path, fixtures_dir: Path) -> None:
    """tstage is expanded per instance path; the testbench's path is on its own
    clock under another top, which no constraint covers."""
    db = _build(tmp_path, fixtures_dir, "sdc_block_tb.sv", "sdc_block_tb.sdc")
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    assert [c["module"] for c in payload["instance_contexts"]] == ["tstage"]
    assert _promoted(db) == {("tstage", "c")}


def test_sql_twin_matches_the_graph(tmp_path: Path, fixtures_dir: Path) -> None:
    db = _build(tmp_path, fixtures_dir, *SHARED, "sdc_block_tb.sv", "sdc_block_tb.sdc")
    g, _f, _m = SqliteStore(db).load()
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        backed = clocks.graph_sdc_backed_clocks(g)
        assert backed
        assert sdc_backed_clocks_sql(conn) == backed
        assert sdc_clock_evidence_sql(conn) == []  # the build applied it already
    finally:
        conn.close()


def test_an_unresolved_collapse_backs_nothing(tmp_path: Path, fixtures_dir: Path) -> None:
    """A root the expansion could not resolve (``degraded``) backs no edge: its
    nets are only known to share a name-level formal. The recursive fixture
    swaps x_clk and y_clk at every level, past the expansion's depth bound."""
    shutil.copy(fixtures_dir / "multi_instance_recursive.sv", tmp_path / "rec.sv")
    (tmp_path / "c.sdc").write_text("create_clock -name x -period 5 [get_ports x_clk]\n")
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    assert payload["cdc_analysis"] == "degraded"
    g, _f, _m = SqliteStore(db).load()
    assert clocks.graph_sdc_backed_clocks(g) == set()
