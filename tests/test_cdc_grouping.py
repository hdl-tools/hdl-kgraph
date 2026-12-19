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

from hdl_kgraph.graph import summary, synchronizers
from hdl_kgraph.graph.synchronizers import Synchronizer
from hdl_kgraph.pipeline import BuildOptions, default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore


def _payload(
    tmp_path: Path, fixtures_dir: Path, names: list[str], defines: list[str] | None = None
) -> dict[str, Any]:
    for name in names:
        shutil.copy(fixtures_dir / name, tmp_path / name)
    options = BuildOptions(defines=dict.fromkeys(defines, None)) if defines else BuildOptions()
    run_build(tmp_path, options=options)
    stored = SqliteStore(default_db_path(tmp_path)).load_summary("clock_domains")
    assert stored is not None
    return dict(json.loads(stored))


def _entries(payload: dict[str, Any]) -> list[tuple[Any, ...]]:
    return [
        (
            s["signal_name"],
            s["scope"],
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
    # (named by the smaller) and stays its own entry.
    assert _entries(payload) == [
        ("a_q", "mt_soc", "core_clk_i", "cpu_clk_i", 2, ["mt_top_a.u_soc", "mt_top_b.u_soc"]),
        ("b_q", "mt_soc", "core_clk_i", "gclk", 1, ["mt_tb_tied.u_soc"]),
        ("b_q", "mt_soc", "cpu_clk_i", "gclk", 2, ["mt_top_a.u_soc", "mt_top_b.u_soc"]),
    ]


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
    assert "mt_top_c.u_soc" in more["cdc_suspects"][0]["instances"]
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


# -- cause 2: an `ifdef alternative next to a recognized synchronizer -----------


def test_ifdef_alternative_of_a_synchronizer_is_not_counted(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    payload = _payload(tmp_path, fixtures_dir, ["cdc_branch_sync.sv"])
    rows = {
        (s["signal_name"], s["reader_id"].rsplit(".", 1)[-1]): (
            None if s["synchronizer"] is None else s["synchronizer"]["kind"],
            s["conditional"],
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
    assert all(s["conditional"] is None for s in payload["cdc_suspects"])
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
