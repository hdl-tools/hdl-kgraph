"""Compact ``clock_domains`` output (#193).

Two things made the report on a real SoC larger than grepping the RTL:

* a module analysed per instance path (#180) reported every crossing and every
  internal clock once per path, so one SoC under four tops was listed four
  times — now one entry per site, listing the paths it occurs at;
* with no defines, both `` `ifdef `` branches are kept, so a synchronizer with
  a simulation-only alternative also produced unsynchronized crossings — those
  are now marked ``conditional`` and, when the selected branch synchronizes the
  same crossing, not counted.
"""

from __future__ import annotations

import json
import random
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import clocks, summary, synchronizers
from hdl_kgraph.graph.synchronizers import Synchronizer
from hdl_kgraph.pipeline import BuildOptions, default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore


def _payload(
    tmp_path: Path,
    fixtures_dir: Path,
    names: list[str],
    defines: list[str] | None = None,
    tops: list[str] | None = None,
) -> dict[str, Any]:
    for name in names:
        shutil.copy(fixtures_dir / name, tmp_path / name)
    options = BuildOptions(defines=dict.fromkeys(defines or [], None), top=list(tops or []))
    run_build(tmp_path, options=options)
    stored = SqliteStore(default_db_path(tmp_path)).load_summary("clock_domains")
    assert stored is not None
    return dict(json.loads(stored))


def _entries(payload: dict[str, Any]) -> list[tuple[Any, ...]]:
    return [
        (
            s["signal_name"],
            s.get("scope"),
            s["driver_domain"],
            s["reader_domain"],
            s["occurrence_count"],
            s["instances"],
        )
        for s in payload["cdc_suspects"]
    ]


# -- cause 1: one SoC under several tops ---------------------------------------


def test_a_crossing_under_several_tops_is_one_entry(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _payload(tmp_path, fixtures_dir, ["cdc_multi_top.sv"])
    assert payload["cdc_analysis"] == "complete"
    assert payload["cdc_suspect_count"] == 5  # per instance path, as before
    assert payload["cdc_site_count"] == 2
    assert payload["cdc_group_count"] == 3
    # Named by the SoC's own ports, whichever top-level clocks drive them. The
    # testbench ties both ports to one clock, so its copy of the b_q crossing
    # launches from a domain the SoC sees as both core_clk_i and cpu_clk_i
    # (named by the smaller) and stays its own entry. The SoC under two tops
    # is one use, listed relative to the SoC (#197); under one top, its path.
    assert _entries(payload) == [
        ("a_q", "mt_soc", "core_clk_i", "cpu_clk_i", 2, ["mt_soc"]),
        ("b_q", "mt_soc", "core_clk_i", "gclk", 1, ["mt_tb_tied.u_soc"]),
        ("b_q", "mt_soc", "cpu_clk_i", "gclk", 2, ["mt_soc"]),
    ]
    # The crossing's scope is the module the tops instantiate, so the only
    # resolution left is each top's own clocks (#196).
    assert payload["cdc_suspects"][0]["clock_pairs"] == {
        "mt_top_a.clk_x -> mt_top_a.clk_y": 1,
        "mt_top_b.sys_clk -> mt_top_b.cpu_clk": 1,
    }
    # A clock the SoC derives itself is its own declaration under every top.
    assert payload["cdc_suspects"][2]["clock_pairs"] == {
        "mt_top_a.clk_y -> mt_soc.gclk": 1,
        "mt_top_b.cpu_clk -> mt_soc.gclk": 1,
    }


def test_adding_a_top_adds_occurrences_not_entries(tmp_path: Path, fixtures_dir: Path) -> None:
    base_dir, more_dir = tmp_path / "base", tmp_path / "more"
    base_dir.mkdir()
    more_dir.mkdir()
    base = _payload(base_dir, fixtures_dir, ["cdc_multi_top.sv"])
    more = _payload(more_dir, fixtures_dir, ["cdc_multi_top.sv", "cdc_multi_top_extra.sv"])

    assert more["cdc_suspect_count"] == base["cdc_suspect_count"] + 2
    assert more["cdc_group_count"] == base["cdc_group_count"] == len(more["cdc_suspects"])
    assert more["unsynchronized_group_count"] == base["unsynchronized_group_count"]
    assert [s["occurrence_count"] for s in more["cdc_suspects"]] == [3, 1, 3]
    assert more["cdc_suspects"][0]["instances"] == base["cdc_suspects"][0]["instances"]
    # The occurrence counts add up to the per-instance count.
    assert sum(s["occurrence_count"] for s in more["cdc_suspects"]) == more["cdc_suspect_count"]

    # The SoC's internal clock is one domain entry, however many tops use it —
    # even though the new top is in another file (a 0.8 binding).
    gclk = [d for d in more["domains"] if d["clock"] == "gclk"]
    assert len(gclk) == 1
    assert gclk[0]["qualified_name"] == "mt_soc.gclk"
    assert gclk[0]["instance_count"] == 4
    assert gclk[0]["instances"] == [
        "mt_tb_tied.u_soc",
        "mt_top_a.u_soc",
        "mt_top_b.u_soc",
        "mt_top_c.u_soc",
    ]
    assert gclk[0]["min_confidence"] == 0.8
    assert len(more["domains"]) == len(base["domains"]) + 2  # the new top's own two clocks
    assert more["domain_instance_count"] == base["domain_instance_count"] + 1


def test_instance_lists_are_capped_counts_are_exact(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(summary, "MAX_GROUP_INSTANCES", 2)
    occurrences = [_occurrence(reader_instance=f"top{i}.u_soc") for i in range(5)]
    (group,) = summary.group_suspects(occurrences)
    assert group["occurrence_count"] == 5
    assert group["instances"] == ["top0.u_soc", "top1.u_soc"]
    assert group["instances_truncated"] is True
    # Not truncated: the flag is left out rather than spent on every entry.
    (whole,) = summary.group_suspects(occurrences[:2])
    assert "instances_truncated" not in whole


# -- #196: the real clocks of a crossing in a shared module ---------------------


def _fifo_entry(payload: dict[str, Any]) -> dict[str, Any]:
    (entry,) = [s for s in payload["cdc_suspects"] if s.get("scope") == "rp_fifo"]
    return entry


def test_a_shared_module_lists_the_clock_pairs_it_connects(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    payload = _payload(tmp_path, fixtures_dir, ["cdc_reuse.sv"])
    assert payload["cdc_analysis"] == "complete"
    assert payload["cdc_group_count"] == 1  # one crossing of the design
    entry = _fifo_entry(payload)
    assert (entry["driver_domain"], entry["reader_domain"]) == ("wr_clk_i", "rd_clk_i")
    assert entry["occurrence_count"] == 14  # 7 uses x 2 tops (the tied one has none)
    # The SoC's own clocks, by declaration: one pair per clock pair of the
    # design, not one per top, most frequent first.
    assert entry["clock_pairs"] == {
        "rp_soc.x_clk -> rp_soc.y_clk": 6,
        "rp_soc.y_clk -> rp_soc.z_clk": 6,
        "rp_soc.z_clk -> rp_soc.x_clk": 2,
    }
    assert sum(entry["clock_pairs"].values()) == entry["occurrence_count"]
    assert "clock_pairs_truncated" not in entry


def test_another_top_adds_no_clock_pairs(tmp_path: Path, fixtures_dir: Path) -> None:
    base_dir, more_dir = tmp_path / "base", tmp_path / "more"
    base_dir.mkdir()
    more_dir.mkdir()
    base = _fifo_entry(_payload(base_dir, fixtures_dir, ["cdc_reuse.sv"]))
    more = _fifo_entry(_payload(more_dir, fixtures_dir, ["cdc_reuse.sv", "cdc_reuse_extra.sv"]))
    assert more["occurrence_count"] == base["occurrence_count"] + 7
    assert list(more["clock_pairs"]) == list(base["clock_pairs"])
    assert list(more["clock_pairs"].values()) == [9, 9, 3]
    assert more["instances"] == base["instances"]


def test_clock_pairs_are_capped_and_marked(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(summary, "MAX_CLOCK_PAIRS", 2)
    entry = _fifo_entry(_payload(tmp_path, fixtures_dir, ["cdc_reuse.sv"]))
    assert entry["clock_pairs"] == {
        "rp_soc.x_clk -> rp_soc.y_clk": 6,
        "rp_soc.y_clk -> rp_soc.z_clk": 6,
    }
    assert entry["clock_pairs_truncated"] is True


def test_unscoped_entries_carry_no_clock_pairs() -> None:
    (group,) = summary.group_suspects([_occurrence(reader_instance="t.u")])
    assert "clock_pairs" not in group
    assert "clock_pairs_truncated" not in group


# -- #197: listed paths cover distinct uses -------------------------------------


def test_listed_paths_cover_distinct_parents(tmp_path: Path, fixtures_dir: Path) -> None:
    entry = _fifo_entry(_payload(tmp_path, fixtures_dir, ["cdc_reuse.sv"]))
    # 7 uses (3 per bank, 1 directly in the SoC), each under 2 tops: the tops
    # are collapsed, and the 4 listed cover all 3 parents, not one bank.
    assert entry["instances"] == [
        "rp_soc.u_bank0.u_f0",
        "rp_soc.u_bank0.u_f1",
        "rp_soc.u_bank1.u_f0",
        "rp_soc.u_solo",
    ]
    assert {p.rsplit(".", 1)[0] for p in entry["instances"]} == {
        "rp_soc",
        "rp_soc.u_bank0",
        "rp_soc.u_bank1",
    }
    assert entry["instances_truncated"] is True


def test_a_shared_design_is_listed_before_a_testbench(tmp_path: Path, fixtures_dir: Path) -> None:
    entry = _fifo_entry(_payload(tmp_path, fixtures_dir, ["cdc_reuse.sv", "cdc_reuse_tb.sv"]))
    # The bank's own testbench is one more use, under one top: full path,
    # listed after the uses shared by several tops.
    assert entry["occurrence_count"] == 17
    assert not any(p.startswith("rp_tb_bank.") for p in entry["instances"])
    assert entry["instances_truncated"] is True
    # Its clocks are named by the bank it instantiates.
    assert entry["clock_pairs"]["rp_bank.a_clk -> rp_bank.b_clk"] == 3


def test_the_configured_top_is_preferred(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _payload(
        tmp_path, fixtures_dir, ["cdc_reuse.sv", "cdc_reuse_tb.sv"], tops=["rp_bank"]
    )
    entry = _fifo_entry(payload)
    # Every path through the configured top is listed relative to it: the
    # testbench and both SoC banks are one use per FIFO, so all four uses fit.
    assert entry["instances"] == ["rp_bank.u_f0", "rp_bank.u_f1", "rp_bank.u_f2", "rp_soc.u_solo"]
    assert "instances_truncated" not in entry


def test_configured_top_pairs_are_listed_before_testbench_pairs(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#204: pairs are ranked like ``instances``. A testbench-only pair that
    outnumbers a pair of the configured design must not push it out of the
    capped list; with no configured top the order stays by count."""
    monkeypatch.setattr(summary, "MAX_CLOCK_PAIRS", 3)
    names = ["cdc_reuse.sv", "cdc_reuse_tb_fifo.sv"]
    base_dir, top_dir = tmp_path / "base", tmp_path / "top"
    base_dir.mkdir()
    top_dir.mkdir()

    by_count = _fifo_entry(_payload(base_dir, fixtures_dir, names))["clock_pairs"]
    assert list(by_count.values()) == [6, 6, 5]
    assert "rp_soc.z_clk -> rp_soc.x_clk" not in by_count

    entry = _fifo_entry(_payload(top_dir, fixtures_dir, names, tops=["rp_soc"]))
    assert entry["clock_pairs"] == {
        "rp_soc.x_clk -> rp_soc.y_clk": 6,
        "rp_soc.y_clk -> rp_soc.z_clk": 6,
        "rp_soc.z_clk -> rp_soc.x_clk": 2,
    }
    assert entry["clock_pairs_truncated"] is True


def test_diverse_paths_spread_before_siblings() -> None:
    rank = dict.fromkeys(
        [
            "s.u_cdc.u_ar",
            "s.u_cdc.u_aw",
            "s.u_cdc.u_b",
            "s.u_cdc.u_r",
            "s.u_cdc.u_w",
            "s.u_mbist.u_core.u_fifo",
            "s.u_mbist.u_cpu.u_fifo",
            "tb.u_dut",
        ],
        1,
    )
    rank["tb.u_dut"] = 2  # a testbench: only after the shared design
    assert clocks.diverse_paths(rank, 3) == [
        "s.u_cdc.u_ar",
        "s.u_mbist.u_core.u_fifo",
        "s.u_mbist.u_cpu.u_fifo",
    ]
    assert clocks.diverse_paths(rank, 8) == sorted(rank)
    assert clocks.diverse_paths({}, 4) == []


# -- cause 2: an `ifdef alternative next to a recognized synchronizer -----------


def test_ifdef_alternative_of_a_synchronizer_is_not_counted(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    payload = _payload(tmp_path, fixtures_dir, ["cdc_branch_sync.sv"])
    rows = {
        (s["signal_name"], s["reader_id"].rsplit(".", 1)[-1]): (
            None if s["synchronizer"] is None else s["synchronizer"]["kind"],
            s.get("conditional"),
        )
        for s in payload["cdc_suspects"]
    }
    assert rows == {
        # The selected (`else) branch: a recognized 2-flop synchronizer.
        ("d_i", "always@23"): ("n_flop", None),
        # The delay model's single-flop capture and the mux in front of the
        # first stage: kept, marked, synchronized in the selected branch.
        ("d_i", "always@17"): (None, {"alternative": "n_flop"}),
        ("stage0_d", "always@23"): (None, {"alternative": "n_flop"}),
        # An ordinary raw crossing: still unsynchronized, still counted.
        ("d_i", "always@45"): (None, None),
    }
    assert payload["cdc_suspect_count"] == 4
    assert payload["unsynchronized_count"] == 1
    assert payload["unsynchronized_group_count"] == 1
    assert payload["conditional_excluded_count"] == 2
    # The counted one is listed first.
    assert payload["cdc_suspects"][0]["reader_id"].endswith("br_top.always@45")


@pytest.mark.parametrize("define", ["CDC_DELAY_MODEL", "SYNTHESIS"])
def test_explicit_defines_mark_nothing(tmp_path: Path, fixtures_dir: Path, define: str) -> None:
    """With defines given there is one configuration and no branch evidence:
    nothing is marked, and every unsynchronized crossing counts (as before)."""
    payload = _payload(tmp_path, fixtures_dir, ["cdc_branch_sync.sv"], [define])
    # Absent `conditional` means null (#207).
    assert all("conditional" not in s for s in payload["cdc_suspects"])
    assert payload["conditional_excluded_count"] == 0
    assert payload["unsynchronized_count"] == sum(
        s["occurrence_count"]
        for s in payload["cdc_suspects"]
        if synchronizers.is_unsynchronized(s["synchronizer"])
    )
    # The delay model, when it is the configuration built, is a real crossing.
    expected = 3 if define == "CDC_DELAY_MODEL" else 1
    assert payload["unsynchronized_count"] == expected


# -- the shared rules ----------------------------------------------------------


class _Facts:
    def __init__(self, conditional: set[str]) -> None:
        self._conditional = conditional

    def proc(self, node_id: str) -> synchronizers.ProcFacts:
        return synchronizers.ProcFacts("verilog", None, frozenset(), node_id in self._conditional)

    def net(self, node_id: str) -> synchronizers.NetFacts:
        return synchronizers.NetFacts(node_id, "", (), node_id in self._conditional)


def _sync(kind: str) -> Synchronizer:
    return Synchronizer(kind=kind, stages=2, confidence=1.0, evidence="structure")


def test_branch_alternatives_needs_the_same_crossing() -> None:
    crossings = [
        ("sig", "drv", "A", "main", "B", 1.0),  # selected branch: synchronized
        ("sig", "drv", "A", "model", "B", 0.6),  # alternative reader of the same signal
        ("mux", "drv", "A", "main", "B", 0.6),  # alternative net into the same reader
        ("sig", "drv", "C", "model", "B", 0.6),  # alternative, other launch domain
        ("other", "drv2", "A", "model", "B", 0.6),  # alternative, nothing synchronized
    ]
    syncs = [_sync("n_flop"), None, None, None, None]
    marks = synchronizers.branch_alternatives(
        crossings, syncs, _Facts({"model", "mux"}), lambda n: n
    )
    assert marks == [
        None,
        {"alternative": "n_flop"},
        {"alternative": "n_flop"},
        {"alternative": None},
        {"alternative": None},
    ]
    counted = [synchronizers.counts_unsynchronized(s, m) for s, m in zip(syncs, marks, strict=True)]
    assert counted == [False, False, False, True, True]


def test_an_unsafe_synchronizer_does_not_cover_an_alternative() -> None:
    crossings = [("sig", "drv", "A", "main", "B", 1.0), ("sig", "drv", "A", "model", "B", 0.6)]
    marks = synchronizers.branch_alternatives(
        crossings, [_sync("multi_bit_n_flop"), None], _Facts({"model"}), lambda n: n
    )
    assert marks == [None, {"alternative": None}]


def _occurrence(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "signal_id": "f.sv::signal:m.s",
        "signal_name": "s",
        "file": "f.sv",
        "line": 3,
        "driver_id": "f.sv::process:m.always@4",
        "driver_domain": "u_soc.a_clk",
        "reader_id": "f.sv::process:m.always@5",
        "reader_domain": "u_soc.b_clk",
        "confidence": 1.0,
        "declared_safe": False,
        "driver_instance": None,
        "reader_instance": None,
        "synchronizer": None,
        "conditional": None,
        "site": None,
    }
    return base | overrides


def test_group_order_is_total_and_input_order_free() -> None:
    occurrences = [
        _occurrence(
            signal_name=name,
            signal_id=f"f.sv::signal:m.{name}",
            reader_instance=f"top{i}.u_soc",
            confidence=0.6 + 0.1 * (i % 3),
            synchronizer=None
            if name != "z"
            else {"kind": "n_flop", "stages": 2, "confidence": 0.6 + 0.1 * i, "evidence": "x"},
        )
        for name in ("z", "b", "a")
        for i in range(4)
    ]
    expected = summary.group_suspects(occurrences)
    for seed in range(5):
        shuffled = list(occurrences)
        random.Random(seed).shuffle(shuffled)
        assert summary.group_suspects(shuffled) == expected
    assert [g["signal_name"] for g in expected] == ["a", "b", "z"]  # unsynchronized first
    assert [g["confidence"] for g in expected] == [0.6, 0.6, 0.6]  # the lowest
    assert expected[-1]["synchronizer"]["confidence"] == 0.6


def test_differing_verdicts_are_never_merged() -> None:
    sync = {"kind": "n_flop", "stages": 2, "confidence": 1.0, "evidence": "structure"}
    groups = summary.group_suspects(
        [
            _occurrence(reader_instance="t1.u"),
            _occurrence(reader_instance="t2.u", synchronizer=sync),
            _occurrence(reader_instance="t3.u", conditional={"alternative": "n_flop"}),
            _occurrence(reader_instance="t4.u", reader_domain="u_soc.c_clk"),
        ]
    )
    assert len(groups) == 4
