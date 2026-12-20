"""#279: SDC clocks naming one instance of a module that makes its own clocks.

``btop`` (``tests/fixtures/sdc_instance_clocks``) derives two clocks from an
MMCM inside it and is instantiated twice. Its clock nets are internal, so no
port binding collapses and #180 alone analyses it once for both instances;
#262 then cannot apply ``create_clock [get_pins u0/u_mmcm/CLKOUT0]`` to that
single copy. The SDC object now makes ``btop`` expand per instance path
(``clocks.sdc_expansion_roots``), so each instance carries its own clocks.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hdl_kgraph.graph import clocks
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore

_DIR = "sdc_instance_clocks"


def _build(tmp_path: Path, fixtures_dir: Path, *files: str) -> dict[str, Any]:
    for name in files:
        (tmp_path / name).write_text((fixtures_dir / _DIR / name).read_text())
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    payload: dict[str, Any] = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    return payload


def _dq(payload: dict[str, Any]) -> list[tuple[tuple[str, ...], int, bool]]:
    """``(instances, occurrence_count, declared_async)`` of each listed ``dq``."""
    return sorted(
        (
            tuple(e.get("instances") or ()),
            e.get("occurrence_count", 1),
            bool(e.get("declared_async")),
        )
        for e in payload.get("cdc_suspects", [])
        if e["signal_name"] == "dq"
    )


def _contexts(payload: dict[str, Any]) -> list[str]:
    return [row["module"] for row in payload.get("instance_contexts", [])]


def test_without_sdc_the_module_is_analysed_once(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _build(tmp_path, fixtures_dir, "inst_clk.sv")
    assert _dq(payload) == [((), 1, False)]
    assert _contexts(payload) == []


def test_every_instance_constrained_is_declared_async(tmp_path: Path, fixtures_dir: Path) -> None:
    """The issue's repro: each instance's clocks are grouped asynchronous."""
    payload = _build(tmp_path, fixtures_dir, "inst_clk.sv", "both.sdc")
    assert _dq(payload) == [(("t2.u0", "t2.u1"), 2, True)]
    assert _contexts(payload) == ["btop"]


def test_one_instance_constrained_marks_only_that_instance(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    payload = _build(tmp_path, fixtures_dir, "inst_clk.sv", "u0.sdc")
    assert _dq(payload) == [(("t2.u0",), 1, True), (("t2.u1",), 1, False)]


def test_a_parsed_clock_module(tmp_path: Path, fixtures_dir: Path) -> None:
    """The same with the MMCM parsed (its outputs are registers)."""
    payload = _build(tmp_path, fixtures_dir, "inst_clk.sv", "mmcm_model.sv", "both.sdc")
    assert _dq(payload) == [(("t2.u0", "t2.u1"), 2, True)]


def test_clocks_named_by_net_paths(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _build(tmp_path, fixtures_dir, "inst_clk.sv", "nets.sdc")
    assert _dq(payload) == [(("t2.u0", "t2.u1"), 2, True)]


def test_a_glob_naming_every_instance_needs_no_expansion(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """``u*/clk_out0`` names both instances: applied to the single copy, the
    module still analysed once."""
    payload = _build(tmp_path, fixtures_dir, "inst_clk.sv", "glob.sdc")
    assert _dq(payload) == [((), 1, True)]
    assert _contexts(payload) == []


def test_the_expansion_starts_where_the_path_is_unique(tmp_path: Path, fixtures_dir: Path) -> None:
    """``m0/u0``: btop is instantiated twice under nmid, itself instantiated
    once, so btop alone is expanded. ``p0/u0``: npair (holding one btop) is
    instantiated twice, so npair is expanded."""
    payload = _build(tmp_path, fixtures_dir, "inst_clk.sv", "nest.sv", "nest.sdc")
    assert _contexts(payload) == ["btop", "npair"]
    marked = [e for e in payload["cdc_suspects"] if e.get("declared_async")]
    assert [(e["instances"], e["occurrence_count"]) for e in marked] == [
        (["nmid.u0", "ntop.p0.u0"], 2)
    ]
    listed = [e for e in payload["cdc_suspects"] if not e.get("declared_async")]
    assert [e["occurrence_count"] for e in listed] == [4]


def test_expansion_roots_only_for_ambiguous_objects(tmp_path: Path, fixtures_dir: Path) -> None:
    """The decision itself, on the stored graph: an object naming every
    instance, or none, or a net with no path, expands nothing."""
    _build(tmp_path, fixtures_dir, "inst_clk.sv")
    g, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    net = "inst_clk.sv::signal:btop.clk_out0"
    hierarchy = clocks.GraphHierarchy(g)

    def roots(pattern: str) -> list[str]:
        paths = clocks.sdc_paths([(net, "nets", pattern)], lambda n: str(g.nodes[n]["name"]))
        return [] if paths is None else clocks.sdc_expansion_roots(paths, hierarchy, None)

    assert roots("u0/clk_out0") == ["inst_clk.sv::module:btop"]
    assert roots("u[01]/clk_out0") == []
    assert roots("u9/clk_out0") == []
    assert roots("clk_out0") == []


def test_instances_under_other_tops_expand_nothing(tmp_path: Path, fixtures_dir: Path) -> None:
    """``u0`` of ``tb_a`` and ``v0`` of ``tb_b`` never coexist: the object
    names the only copy in its elaboration and #262 applies it to the single
    copy (another top's instance is no counter-evidence), as before."""
    for name in ("inst_clk.sv", "tbs.sv"):
        (tmp_path / name).write_text((fixtures_dir / _DIR / name).read_text())
    # Only the testbenches: t2 (two btop in one elaboration) left out.
    text = (tmp_path / "inst_clk.sv").read_text()
    (tmp_path / "inst_clk.sv").write_text(text[: text.index("module t2")])
    (tmp_path / "c.sdc").write_text(
        "create_clock -name a0 -period 5 [get_nets u0/clk_out0]\n"
        "create_clock -name a1 -period 7 [get_nets u0/clk_out1]\n"
        "set_clock_groups -asynchronous -group a0 -group a1\n"
    )
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    assert _contexts(payload) == []
    assert _dq(payload) == [((), 1, True)]
