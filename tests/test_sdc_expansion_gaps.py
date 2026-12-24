"""#296: which SDC objects expand a module instantiated more than once.

#279 expands a module per instance path when an SDC clock or false-path
object names one of its instances (``clocks.SdcPaths``). Three gaps:

* an object under a failed #283 guard is not read, so it expands nothing;
* a ``set_case_analysis`` object with an instance path expands the module
  too, and ties only the copy it names (``SdcObjects.tied``);
* the #223 CLOCKED_BY promotion reads the same expansion: a clock on one
  instance's net no longer promotes the module-level edge.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql, sdc_backed_clocks_sql

_DIR = "sdc_expansion_gaps"


def _build(tmp_path: Path, fixtures_dir: Path, *files: str) -> dict[str, Any]:
    """The stored clock payload, checked against the SQL and NetworkX ones."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    for name in files:
        (tmp_path / name).write_text((fixtures_dir / _DIR / name).read_text())
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    payload: dict[str, Any] = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    g, _f, _m = SqliteStore(db).load()
    assert summary.clock_summary(g) == payload
    return payload


def _listed(payload: dict[str, Any], signal: str) -> list[tuple[tuple[str, ...], int]]:
    """``(instances, occurrence_count)`` of each listed crossing on *signal*."""
    return sorted(
        (tuple(e.get("instances") or ()), e.get("occurrence_count", 1))
        for e in payload.get("cdc_suspects", [])
        if e["signal_name"] == signal
    )


def _contexts(payload: dict[str, Any]) -> list[str]:
    return [row["module"] for row in payload.get("instance_contexts", [])]


def _without_guard(payload: dict[str, Any]) -> dict[str, Any]:
    """*payload* less its ``unmatched_names`` keys."""
    return {k: v for k, v in payload.items() if not k.startswith("unmatched_name")}


# -- 1. objects under a failed guard expand nothing ---------------------------


def test_a_failed_guard_expands_nothing(tmp_path: Path, fixtures_dir: Path) -> None:
    """The issue's repro: the no-SDC payload, plus the ``sdc_guard`` entry."""
    plain = _build(tmp_path / "plain", fixtures_dir, "inst_clk.sv")
    payload = _build(tmp_path / "guard", fixtures_dir, "inst_clk.sv", "guard.sdc")
    assert _without_guard(payload) == plain
    assert _contexts(payload) == []
    assert _listed(payload, "dq") == [((), 1)]
    assert payload["unmatched_names"] == [
        {"source": "sdc_guard", "name": "nosuch", "query": "ports", "file": "guard.sdc", "line": 3}
    ]


def test_a_held_guard_still_expands(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _build(tmp_path, fixtures_dir, "inst_clk.sv", "guard_held.sdc")
    assert _contexts(payload) == ["btop"]
    assert _listed(payload, "dq") == [(("t2.u0", "t2.u1"), 2)]
    assert "unmatched_names" not in payload


def test_a_failed_guard_on_a_case_analysis_expands_nothing(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    plain = _build(tmp_path / "plain", fixtures_dir, "case_mux.sv")
    payload = _build(tmp_path / "guard", fixtures_dir, "case_mux.sv", "guard_case.sdc")
    assert _without_guard(payload) == plain
    assert [e["source"] for e in payload["unmatched_names"]] == ["sdc_guard"]


def test_sdc_paths_skip_the_inactive_objects(tmp_path: Path, fixtures_dir: Path) -> None:
    """The plumbing itself, both builders: given the inactive set, the
    guarded object is not an :class:`clocks.SdcPaths` object."""
    _build(tmp_path, fixtures_dir, "inst_clk.sv", "guard.sdc")
    db = default_db_path(tmp_path)
    g, _f, _m = SqliteStore(db).load()
    inactive = clocks.graph_sdc_inactive(g)
    assert inactive.nodes
    assert clocks.graph_sdc_paths(g, inactive) is None
    assert clocks.graph_sdc_paths(g) is None  # decided when not given
    everything = clocks.graph_sdc_paths(g, clocks.NO_INACTIVE)
    assert everything is not None
    assert [p for _n, _q, p in everything.objects] == ["u0/u_mmcm/CLKOUT0"]
    from hdl_kgraph.storage.summaries import _sql_sdc_paths

    with SqliteStore(db)._connect() as conn:
        assert _sql_sdc_paths(conn) is None
        sql_all = _sql_sdc_paths(conn, clocks.NO_INACTIVE)
        assert sql_all is not None
        assert sql_all.objects == everything.objects


# -- 2. set_case_analysis on one instance ties that copy only -----------------


def test_without_sdc_the_mux_crosses_once(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _build(tmp_path, fixtures_dir, "case_mux.sv")
    assert _listed(payload, "m") == [((), 1)]
    assert _contexts(payload) == []


def test_case_analysis_on_one_instance_ties_its_copy_only(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """``set_case_analysis 0 [get_nets u0/sel]``: cmux is expanded, u0's
    select picks ``a_q`` (no crossing), u1's crossing stays listed."""
    payload = _build(tmp_path, fixtures_dir, "case_mux.sv", "case_u0.sdc")
    assert _contexts(payload) == ["cmux"]
    assert _listed(payload, "m") == [(("ctop.u1",), 1)]
    assert payload["static_nets"] == ["ctop.u0.sel"]
    assert payload["static_net_count"] == 1
    assert payload["static_suppressed_count"] == 1
    assert "unmatched_names" not in payload


def test_case_analysis_on_every_instance_needs_no_expansion(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """A glob naming every instance, or a -hierarchical name, ties the single copy."""
    for sdc in ("case_all.sdc", "case_bare.sdc"):
        payload = _build(tmp_path / sdc, fixtures_dir, "case_mux.sv", sdc)
        assert _contexts(payload) == []
        assert _listed(payload, "m") == []
        assert payload["static_nets"] == ["cmux.sel"]
        assert payload["static_suppressed_count"] == 1


def test_tied_resolves_the_named_copies(tmp_path: Path, fixtures_dir: Path) -> None:
    """:meth:`clocks.SdcObjects.tied` on the expanded view: the copy the path
    names; every copy (the real net) for no path or a net not expanded."""
    _build(tmp_path, fixtures_dir, "case_mux.sv", "case_u0.sdc")
    g, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    net = "case_mux.sv::signal:cmux.sel"
    view = clocks.clock_view(g)
    assert view.contexts is not None

    def name_of(n: str) -> str:
        return str(g.nodes[n]["name"])

    objects = clocks.SdcObjects(view, lambda: clocks.GraphHierarchy(g), name_of)
    [u0] = objects.tied(net, "nets", "u0/sel")
    assert clocks.display_name(u0, name_of) == "u0.sel"
    assert len(objects.tied(net, "nets", "u*/sel")) == 2
    assert objects.tied(net, "nets", "sel") == [net]
    unexpanded = clocks.alias_view(clocks.alias_bindings(g), [], lambda: clocks.GraphHierarchy(g))
    plain = clocks.SdcObjects(unexpanded, lambda: clocks.GraphHierarchy(g), name_of)
    assert plain.tied(net, "nets", "u0/sel") == [net]


def test_a_copy_another_view_lacks_reads_its_net(tmp_path: Path, fixtures_dir: Path) -> None:
    """:meth:`clocks.AliasView.roots_of` of a copied id a view does not
    have (another view expanded from elsewhere): the copies whose path ends
    like it, else the real net's."""
    _build(tmp_path, fixtures_dir, "case_mux.sv", "case_u0.sdc")
    g, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    net = "case_mux.sv::signal:cmux.sel"
    view = clocks.clock_view(g)
    assert view.contexts is not None
    u0, u1 = view.contexts.copies(net)
    assert view.roots_of(u0) == {view.find(u0)} != view.roots_of(u1)
    deeper = clocks.ctx_id(net, ("elsewhere", *(clocks.ctx_path(u0) or ())))
    assert view.roots_of(deeper) == view.roots_of(net)
    shallow = clocks.ctx_id(net, (clocks.ctx_path(u0) or ("",))[-1:])
    assert view.roots_of(shallow) == {view.find(u0)}
    no_sdc = clocks.alias_view(clocks.alias_bindings(g), [], lambda: clocks.GraphHierarchy(g))
    assert no_sdc.roots_of(u0) == {no_sdc.find(net)}


# -- 3. the #223 promotion per instance ---------------------------------------


def _clock_evidence(tmp_path: Path) -> dict[str, tuple[float, object]]:
    """``clock name -> (confidence, evidence)`` of the CLOCKED_BY edges, the
    SQL backed set checked against the NetworkX one."""
    db = default_db_path(tmp_path)
    g, _f, _m = SqliteStore(db).load()
    backed = clocks.graph_sdc_backed_clocks(clocks.sdc_active(g, clocks.graph_sdc_inactive(g)))
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        assert sdc_backed_clocks_sql(conn) == backed
    finally:
        conn.close()
    return {
        str(g.nodes[v]["name"]): (d["confidence"], d["attrs"].get("evidence"))
        for _u, v, d in g.edges(data=True)
        if d["kind"] is EdgeKind.CLOCKED_BY
    }


def test_a_clock_on_one_instance_promotes_nothing(tmp_path: Path, fixtures_dir: Path) -> None:
    """u1's copy of ``clk_out0`` is not constrained in the same elaboration,
    so the module-level edge keeps the two-edge heuristic."""
    _build(tmp_path, fixtures_dir, "ev_clk.sv", "ev_u0.sdc")
    assert _clock_evidence(tmp_path)["clk_out0"] == (0.4, "ambiguous_sensitivity")


def test_a_clock_on_every_instance_promotes(tmp_path: Path, fixtures_dir: Path) -> None:
    _build(tmp_path, fixtures_dir, "ev_clk.sv", "ev_both.sdc")
    assert _clock_evidence(tmp_path)["clk_out0"] == (1.0, clocks.SDC_CLOCK_EVIDENCE)


def test_no_clock_promotes_nothing(tmp_path: Path, fixtures_dir: Path) -> None:
    _build(tmp_path, fixtures_dir, "ev_clk.sv")
    assert _clock_evidence(tmp_path)["clk_out0"] == (0.4, "ambiguous_sensitivity")
