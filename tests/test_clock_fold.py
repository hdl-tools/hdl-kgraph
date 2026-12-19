"""Per-top copies of one clock folded into one ``domains`` entry (#210).

A design instantiated by several tops has its clock declared once per top;
since #180 each copy is a domain of its own. Copies are folded only on
structural evidence (:func:`hdl_kgraph.graph.summary.fold_domains`): they clock
exactly the same process declarations, reach exactly the same declarations of
the expanded design through alias tracing, never coexist in one elaboration,
and report identically. The name is never evidence. A folded entry keeps every
declaration, and every count stays exact.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.query import GraphQuery

_COUNTS = (
    "cdc_suspect_count",
    "unsynchronized_count",
    "cdc_suppressed_count",
    "cdc_site_count",
    "cdc_group_count",
    "unsynchronized_group_count",
    "conditional_excluded_count",
    "domain_instance_count",
)


def _no_fold(merged: list[tuple[dict[str, Any], Any]], tops_of: Any) -> list[dict[str, Any]]:
    return [entry for entry, _evidence in merged]


@pytest.fixture
def fold_project(tmp_path: Path, fixtures_dir: Path) -> Path:
    for name in ("clock_fold_tops.sv", "clock_fold_tops_tb.sv"):
        shutil.copy(fixtures_dir / name, tmp_path / name)
    run_build(tmp_path)
    return tmp_path


def _payload(root: Path) -> dict[str, Any]:
    return GraphQuery(default_db_path(root)).clock_domains()


def _unfolded(root: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The same design's payload with folding turned off (the #207 shape)."""
    with monkeypatch.context() as m:
        m.setattr(summary, "fold_domains", _no_fold)
        run_build(root)
    payload = _payload(root)
    run_build(root)
    return payload


def _by_decl(domains: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {d["qualified_name"]: d for d in summary.unfold_domains(domains)}


def test_only_the_real_copies_fold(fold_project: Path) -> None:
    domains = _payload(fold_project)["domains"]
    folded = {
        d["clock"]: [decl["qualified_name"] for decl in d["declarations"]]
        for d in domains
        if "declarations" in d
    }
    assert folded == {
        # The SoC's own port is the root under cf_fpga, which ties it off.
        "io_clk_i": ["cf_soc.io_clk_i", "cf_tb_a.io_clk_i", "cf_tb_b.io_clk_i"],
        "sys_clk": ["cf_tb_a.sys_clk", "cf_tb_b.sys_clk"],
    }
    alone = {d["qualified_name"] for d in domains if "declarations" not in d}
    assert alone == {
        # Two testbenches' unrelated `clk`s: same name and counts.
        "cf_tb_x.clk",
        "cf_tb_y.clk",
        # Same name, counts and processes, but both in every elaboration.
        "cf_cache_a.gclk",
        "cf_cache_b.gclk",
        # Named like the real copies and clocking the same process
        # declarations, but wired to the SoC's other port.
        "cf_tb_swap.sys_clk",
        "cf_tb_swap.io_clk_i",
        # The real sys clock under cf_fpga, by another name.
        "cf_fpga.fpga_clk",
    }


def test_a_folded_entry_keeps_every_declaration(fold_project: Path) -> None:
    domains = _payload(fold_project)["domains"]
    io = next(d for d in domains if d["clock"] == "io_clk_i" and "declarations" in d)
    assert not set(summary.DECLARATION_KEYS) & set(io)
    assert io["declarations"] == [
        {
            "qualified_name": "cf_soc.io_clk_i",
            "file": "clock_fold_tops.sv",
            "line": 68,
            "instance_count": 1,
            "instances": ["cf_fpga.u_soc"],
            "min_confidence": 1.0,
        },
        {
            "qualified_name": "cf_tb_a.io_clk_i",
            "file": "clock_fold_tops.sv",
            "line": 83,
            "min_confidence": 1.0,
        },
        # A top in another file caps its copy's confidence: the entry's.
        {"qualified_name": "cf_tb_b.io_clk_i", "file": "clock_fold_tops_tb.sv", "line": 5},
    ]
    assert io["min_confidence"] == 0.8


def test_folding_changes_no_count_and_loses_no_entry(
    fold_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folded = _payload(fold_project)
    unfolded = _unfolded(fold_project, monkeypatch)
    assert not any("declarations" in d for d in unfolded["domains"])
    assert len(unfolded["domains"]) == len(folded["domains"]) + 3
    for key in _COUNTS:
        assert folded[key] == unfolded[key], key
    for key in ("cdc_suspects", "cdc_suppressed", "alias_collapses", "instance_contexts"):
        assert folded[key] == unfolded[key], key
    # Unfolded, each folded entry is exactly the entries it replaced.
    assert _by_decl(folded["domains"]) == _by_decl(unfolded["domains"])
    # ... key order included.
    assert sorted(map(json.dumps, summary.unfold_domains(folded["domains"]))) == sorted(
        map(json.dumps, unfolded["domains"])
    )


def test_readers_accept_both_shapes(fold_project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`query cdc`, the review digest and the mental model read the same from
    either shape; `query clock-domains` lists every declaration either way."""
    from hdl_kgraph.review import _clock_counts
    from hdl_kgraph.storage.mental_model import _clock_section

    db = ["--db", str(default_db_path(fold_project))]
    folded = _payload(fold_project)
    unfolded = _unfolded(fold_project, monkeypatch)

    def run(args: list[str], payload: dict[str, Any]) -> str:
        with monkeypatch.context() as m:
            m.setattr(GraphQuery, "clock_domains", lambda self: json.loads(json.dumps(payload)))
            result = CliRunner().invoke(main, ["query", *args, *db])
        assert result.exit_code == 0, result.output
        return result.output

    assert run(["cdc"], folded) == run(["cdc"], unfolded)
    assert _clock_counts(folded) == _clock_counts(unfolded)
    assert _clock_section(folded, 50) == _clock_section(unfolded, 50)

    text = run(["clock-domains"], folded)
    # Every declaration of a folded entry is listed (an ordinary net's text
    # names no declaration, as before).
    for d in folded["domains"]:
        for decl in d.get("declarations", []):
            assert f"      {decl['qualified_name']}" in text
    assert "declared under several tops (3):" in text
    assert "      cf_soc.io_clk_i  in: cf_fpga.u_soc" in text
    # Unfolded, the copies are separate entries again: one header each.
    flat = run(["clock-domains"], unfolded)
    assert flat.count("\nio_clk_i (= ") == 3 + 1  # cf_tb_swap's too
    assert text.count("\nio_clk_i (= ") == 1 + 1  # the folded entry + cf_tb_swap's
    # The JSON is the stored payload, unchanged.
    assert json.loads(run(["clock-domains", "--json"], folded)) == folded


def _entry(name: str, **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "clock": "clk",
        "aliases": ["clk", "clk_i"],
        "qualified_name": name,
        "file": f"{name.split('.')[0]}.sv",
        "line": 3,
        "process_count": 1,
        "signal_count": 1,
        "min_confidence": 1.0,
        "collapsed": False,
        "instance_count": 0,
        "instances": [],
    }
    return base | overrides


def _ev(root: str, procs: set[str], copies: set[str]) -> tuple[set[str], set[str], set[str]]:
    return ({root}, procs, copies)


_TOPS = {"r_a": frozenset({"ta"}), "r_b": frozenset({"tb"}), "r_ab": frozenset({"ta", "tb"})}


def test_the_fold_needs_every_piece_of_evidence() -> None:
    procs, copies = {"dut.always@4"}, {"dut.clk_i"}
    a, b = _entry("ta.clk"), _entry("tb.clk", min_confidence=0.8)
    pair = [(a, _ev("r_a", procs, copies)), (b, _ev("r_b", procs, copies))]
    [folded] = summary.fold_domains(pair, _TOPS.__getitem__)
    assert folded == {
        "clock": "clk",
        "aliases": ["clk", "clk_i"],
        "declarations": [
            {"qualified_name": "ta.clk", "file": "ta.sv", "line": 3, "min_confidence": 1.0},
            {"qualified_name": "tb.clk", "file": "tb.sv", "line": 3},
        ],
        "process_count": 1,
        "signal_count": 1,
        "min_confidence": 0.8,
        "collapsed": False,
    }
    cases = {
        "other processes": [(a, _ev("r_a", procs, copies)), (b, _ev("r_b", {"x"}, copies))],
        "other ports": [(a, _ev("r_a", procs, copies)), (b, _ev("r_b", procs, {"dut.d"}))],
        "no copies": [(a, _ev("r_a", procs, set())), (b, _ev("r_b", procs, set()))],
        "coexisting": [(a, _ev("r_a", procs, copies)), (b, _ev("r_ab", procs, copies))],
        "other counts": [
            (a, _ev("r_a", procs, copies)),
            (_entry("tb.clk", signal_count=2), _ev("r_b", procs, copies)),
        ],
        "collapsed": [
            (_entry("ta.clk", collapsed=True), _ev("r_a", procs, copies)),
            (_entry("tb.clk", collapsed=True), _ev("r_b", procs, copies)),
        ],
    }
    for why, rows in cases.items():
        assert len(summary.fold_domains(rows, _TOPS.__getitem__)) == 2, why


def test_unfold_restores_the_compact_entries() -> None:
    rows = [
        _entry("ta.clk", min_confidence=0.6),
        _entry("soc.clk", instance_count=5, instances=["a.u", "b.u", "c.u", "d.u"]),
        _entry("tb.clk"),
    ]
    procs, copies = {"p"}, {"soc.clk"}
    tops = {"r0": frozenset({"t0"}), "r1": frozenset({"t1", "t2"}), "r2": frozenset({"t3"})}
    for aliases in (["clk", "clk_i"], ["clk"]):
        entries = [{**e, "aliases": aliases} for e in rows]
        merged = [(e, _ev(f"r{n}", procs, copies)) for n, e in enumerate(entries)]
        [folded] = summary.fold_domains(merged, tops.__getitem__)
        compact = summary.compact_domain(folded)
        assert summary.unfold_domain(compact) == sorted(
            (summary.compact_domain(e) for e in entries), key=lambda e: e["qualified_name"]
        )
        assert summary.domain_instance_count(compact) == 5
    plain = summary.compact_domain(rows[0])
    assert summary.unfold_domain(plain) == [plain]
