"""Reset groups resolved per instance and through whole-net copies (#201).

Resets run through the clocks' alias resolution: collapse detection (#176),
the per-top coexistence check and the per-instance expansion (#180), and the
whole-net assigns that lie on a *reset* path (#198), with the same generate /
`` `ifdef `` exclusions. ``subsystems`` classifies shared nets by those views.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import clocks, subsystems, summary
from hdl_kgraph.graph.builder import build_graph
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.query import GraphQuery
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.subsystems_sql import subsystem_summary_sql
from hdl_kgraph.storage.summaries import reset_summary_sql


def _graph(fixtures_dir: Path, *names: str):
    sv = SystemVerilogParser()
    return build_graph([sv.parse(Path(n), (fixtures_dir / n).read_text()) for n in names])


def _groups(fixtures_dir: Path, *names: str) -> list[dict[str, Any]]:
    return summary.reset_summary(_graph(fixtures_dir, *names))


def _by_head(groups: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    heads = [g["reset_names"][0] for g in groups]
    assert len(heads) == len(set(heads)), heads
    return {g["reset_names"][0]: g for g in groups}


def _procs(group: dict[str, Any]) -> list[str]:
    """Process ids by their ``module.always@line`` tail."""
    return [p.split(":")[-1] for p in group["process_ids"]]


def test_swapped_resets_are_resolved_per_instance(fixtures_dir: Path) -> None:
    """A dual-reset module instantiated twice with the resets swapped: the
    name-level aliasing merges both top resets (#176); per instance, each top
    reset resets the process of the formal *its* instance binds it to."""
    g = _graph(fixtures_dir, "multi_instance_reset.sv")
    pairs = clocks.alias_pairs(g)
    uf = clocks.alias_uf(pairs)
    roots = {uf.find(v) for _u, v, d in g.edges(data=True) if d["kind"] is EdgeKind.RESETS}
    assert clocks.alias_collapses(pairs, uf, roots)  # the name-level fault is there

    groups = _by_head(summary.reset_summary(g))
    assert set(groups) == {"por_rst_n", "soft_rst_n"}
    for head, group in groups.items():
        assert group["reset_names"] == [head, "a_rst_n_i", "b_rst_n_i"]
        assert group["collapsed"] is False
        assert group["instance_count"] == 0  # the top's own net, not a copy
        # u_fwd's a-flop and u_rev's b-flop (or the reverse): real node ids.
        assert _procs(group) == ["reset_leaf.always@15", "reset_leaf.always@19"]
        assert all(clocks.ctx_path(p) is None for p in group["process_ids"])


def test_a_reset_inside_an_expanded_module_is_one_entry(fixtures_dir: Path) -> None:
    """A reset generated inside a module analysed per instance exists once per
    instance path; identical copies are one entry naming both paths."""
    groups = _by_head(_groups(fixtures_dir, "multi_instance_reset_sync.sv"))
    assert set(groups) == {"por_rst_n", "soft_rst_n", "sync_rst_n"}
    local = groups["sync_rst_n"]
    assert local["reset_id"].endswith("signal:rsync_leaf.sync_rst_n")
    assert (local["instance_count"], local["instances"]) == (
        2,
        ["rsync_top.u_fwd", "rsync_top.u_rev"],
    )
    assert _procs(local) == ["rsync_leaf.always@22"]
    assert not any(g["collapsed"] for g in groups.values())


def test_a_reset_buffered_through_assign_is_one_group(fixtures_dir: Path) -> None:
    (group,) = _groups(fixtures_dir, "reset_assign_buffer.sv")
    assert group["reset_names"] == ["rst_n", "rst_ni"]
    assert _procs(group) == ["rab_leaf.always@10", "rab_top.always@25"]
    assert group["min_confidence"] == 1.0


def test_conditional_reset_copies_are_not_followed(fixtures_dir: Path) -> None:
    """A copy in an if-generate branch, and one in a module only instantiated
    in a generate branch, join no reset groups."""
    groups = summary.reset_summary(_graph(fixtures_dir, "reset_assign_cond.sv"))
    ids = {g["reset_id"].split(":")[-1] for g in groups}
    assert {"rac_top.por_rst_n", "rac_top.soft_rst_n", "rac_top.core_rst_n"} <= ids
    # dbg_rst_n (rooted at the passthrough's input formal) and the
    # passthrough's output stay two groups.
    assert {"rac_pass.i", "rac_pass.o"} <= ids
    assert len(groups) == 5
    assert all(len(g["process_ids"]) == 1 for g in groups)


def test_a_testbench_tying_two_resets_does_not_merge_the_top(fixtures_dir: Path) -> None:
    """#192's tied-clock shape for resets: the testbench's one reset chains the
    real top's two resets through the DUT's two formals by name; they stay
    apart, and the testbench's reset is its own group."""
    groups = {
        g["reset_id"].split(":")[-1]: g for g in _groups(fixtures_dir, "multi_top_tied_resets.sv")
    }
    assert set(groups) == {
        "trd_soc_top.core_rst_n",
        "trd_soc_top.cpu_core_rst_n",
        "tb_trd_dut.rst_n",
    }
    assert _procs(groups["trd_soc_top.core_rst_n"]) == ["trd_dut.always@14"]
    assert _procs(groups["trd_soc_top.cpu_core_rst_n"]) == ["trd_dut.always@18"]
    assert len(groups["tb_trd_dut.rst_n"]["process_ids"]) == 2
    assert not any(g["collapsed"] for g in groups.values())


def test_reset_copies_do_not_merge_clocks(fixtures_dir: Path) -> None:
    """The reset view follows copies on reset paths only; the clock report is
    unchanged by a reset buffer."""
    g = _graph(fixtures_dir, "reset_assign_buffer.sv")
    assert [d.clock_names for d in clocks.clock_domains(g)] == [["clk_i"]]


def test_reset_tree_cli_names_the_declaration(tmp_path: Path, fixtures_dir: Path) -> None:
    for name in ("multi_instance_reset_sync.sv", "multi_top_tied_resets.sv"):
        shutil.copy(fixtures_dir / name, tmp_path / name)
    run_build(tmp_path)
    db = str(default_db_path(tmp_path))
    out = CliRunner().invoke(main, ["query", "reset-tree", "--db", db])
    assert out.exit_code == 0, out.output
    lines = out.output.splitlines()
    i = lines.index("sync_rst_n  async")
    assert lines[i + 1 : i + 3] == [
        "    declared: rsync_leaf.sync_rst_n",
        "    in: rsync_top.u_fwd, rsync_top.u_rev",
    ]
    assert "    declared: tb_trd_dut.rst_n" not in lines  # a unique header needs none
    assert not any("[collapsed]" in line for line in lines)
    payload = json.loads(
        CliRunner().invoke(main, ["query", "reset-tree", "--db", db, "--json"]).output
    )
    assert payload == GraphQuery(default_db_path(tmp_path)).reset_tree()
    assert list(payload[0]) == [
        "reset_id",
        "reset_names",
        "is_async",
        "process_ids",
        "min_confidence",
        "collapsed",
        "instance_count",
        "instances",
    ]


def test_mental_model_reports_instance_counts(tmp_path: Path, fixtures_dir: Path) -> None:
    shutil.copy(fixtures_dir / "multi_instance_reset_sync.sv", tmp_path / "r.sv")
    run_build(tmp_path)
    from hdl_kgraph.storage.mental_model import build_mental_model

    resets = build_mental_model(GraphQuery(default_db_path(tmp_path)))["resets"]
    assert resets["reset_count"] == 3 and resets["collapsed_count"] == 0
    counts = {tuple(r["names"]): r["instance_count"] for r in resets["resets"]["items"]}
    assert counts[("sync_rst_n",)] == 2


# --------------------------------------------------------------------------- #
# subsystems: shared nets classified by the resolved views
# --------------------------------------------------------------------------- #
def _rel(payload: dict[str, Any], a: str, b: str, kind: str) -> dict[str, Any] | None:
    for r in payload["relations"]:
        if {r["a"].split("/")[-1], r["b"].split("/")[-1]} == {a, b} and r["kind"] == kind:
            return r
    return None


def test_a_pad_buffer_on_clock_and_reset_keeps_the_reset_a_reset(fixtures_dir: Path) -> None:
    """One input-buffer cell on the clock pad and on the reset pad merged the
    two nets by name, so the reset was reported as a shared clock."""
    payload = subsystems.subsystem_summary(_graph(fixtures_dir, "subsystems_pad_buffers.sv"))
    clock = _rel(payload, "u_core", "u_mon", "shared_clock")
    reset = _rel(payload, "u_core", "u_mon", "shared_reset")
    assert clock is not None and clock["via"] == ["clk"]
    assert reset is not None and reset["via"] == ["rst_n"]
    assert _rel(payload, "u_core", "u_rst_ibuf", "shared_reset") is not None
    assert _rel(payload, "u_core", "u_rst_ibuf", "shared_clock") is None
    assert payload["by_kind"] == {
        "connected": 1,
        "shared_clock": 3,
        "shared_reset": 3,
        "shared_protocol": 0,
    }


def test_subsystems_sql_matches_networkx_on_reset_fixtures(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    for name in ("subsystems_pad_buffers.sv", "multi_top_tied_resets.sv", "reset_assign_cond.sv"):
        shutil.copy(fixtures_dir / name, tmp_path / name)
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    oracle = subsystems.subsystem_summary(graph)
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
        assert json.dumps(subsystem_summary_sql(conn)) == json.dumps(oracle)
        assert reset_summary_sql(conn) == summary.reset_summary(graph)


# --------------------------------------------------------------------------- #
# update == build
# --------------------------------------------------------------------------- #
def _reports(root: Path) -> tuple[list[dict[str, Any]], str | None]:
    db = default_db_path(root)
    return GraphQuery(db).reset_tree(), SqliteStore(db).load_summary("subsystems")


def test_update_matches_build_when_a_testbench_ties_two_resets(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    text = (fixtures_dir / "multi_top_tied_resets.sv").read_text()
    head, sep, tb = text.partition("module tb_trd_dut")
    (tmp_path / "top.sv").write_text(head)
    shutil.copy(fixtures_dir / "subsystems_pad_buffers.sv", tmp_path / "pads.sv")
    run_build(tmp_path)
    assert len(_reports(tmp_path)[0]) == 2 + 1  # two top resets + the pad reset

    for bounded in (False, True):
        (tmp_path / "tb.sv").write_text(sep + tb)
        run_update(tmp_path, options=BuildOptions(bounded_link=bounded))
        incremental = _reports(tmp_path)
        run_build(tmp_path)
        assert incremental == _reports(tmp_path)
        groups = incremental[0]
        assert len(groups) == 3 + 1 and not any(g["collapsed"] for g in groups)
        (tmp_path / "tb.sv").unlink()
        run_build(tmp_path)
