"""A register that is also an asynchronous reset launches data, too (#641).

A reset net hands the domains it has on into logic. Only no path leads from one
reset net into another, and a reset net takes a domain through one process at
most, as before.
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_LINE = "assign c = a_q & e;"
_RESET = "or negedge a_q)"
_SDC = (
    "create_clock -name A -period 5 [get_ports ca]\ncreate_clock -name B -period 7 [get_ports cb]\n"
)
_Row = tuple[str, str, str, str]


def _build(
    root: Path, text: str, sdc: str = "", name: str = "top.sv"
) -> tuple[list[_Row], dict[str, Any]]:
    """``(net, launch clock, capture clock, verdict)`` per crossing and the
    whole payload, on which both builders and the database agree."""
    root.mkdir(exist_ok=True)
    (root / name).write_text(text)
    (root / "top.sdc").write_text(_SDC + sdc)
    run_build(root)
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload: dict[str, Any] = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return sorted(
        (
            e["signal_name"],
            e["driver_domain"],
            e["reader_domain"],
            e["synchronizer"]["kind"] if e["synchronizer"] else e["why"],
        )
        for e in payload["cdc_suspects"]
    ), payload


def _text(fixtures_dir: Path, line: str = _LINE) -> str:
    text = (fixtures_dir / "cdc_reset_data" / "top.sv").read_text()
    assert text.count(_LINE) == text.count(_RESET) == 1
    return text.replace(_LINE, line)


_FORMS = {
    "copy": ("assign c = a_q;", "no_synchronizer"),
    "and": (_LINE, "logic_before_sync"),
    "comb": ("always_comb c = a_q | e;", "logic_before_sync"),
    "comb-if": ("always_comb if (a_q) c = e; else c = d;", "logic_before_sync"),
    "select": ("assign c = a_q ? d : e;", "logic_before_sync"),
    "three-levels": (
        "logic n, o; assign n = a_q & e; assign o = n ^ d; assign c = o | e;",
        "logic_before_sync",
    ),
    "loop": ("logic n; assign n = a_q & c; assign c = n | e;", "logic_before_sync"),
    "one-bit": ("logic [1:0] w; assign w = {a_q, e}; assign c = w[1];", "no_synchronizer"),
    "n-flop": (
        "assign c = a_q; always_ff @(posedge cb) begin m <= c; y <= m; end",
        "n_flop",
    ),
}


@pytest.mark.parametrize("form", _FORMS)
def test_a_reset_register_read_as_data(tmp_path: Path, fixtures_dir: Path, form: str) -> None:
    line, why = _FORMS[form]
    text = _text(fixtures_dir, line)
    rows, _payload = _build(tmp_path / "reset", text)
    assert ("c", "ca", "cb", why) in rows
    # The same rows as without the reset use.
    assert rows == _build(tmp_path / "plain", text.replace(_RESET, ")"))[0]


@pytest.mark.parametrize("expr", ["a_q", "~a_q", "a_q & e"])
def test_through_a_port(tmp_path: Path, fixtures_dir: Path, expr: str) -> None:
    text = _text(fixtures_dir, f"buff u (.i({expr}), .o(c));")
    rows, _payload = _build(tmp_path / "reset", text)
    assert [row[1:3] for row in rows] == [("ca", "cb")]
    assert rows == _build(tmp_path / "plain", text.replace(_RESET, ")"))[0]


def test_the_reset_on_the_capturing_clock(tmp_path: Path, fixtures_dir: Path) -> None:
    """Beside the reset's own crossings, the data's is listed."""
    text = _text(fixtures_dir).replace("posedge ca or negedge a_q", "posedge cb or negedge a_q")
    rows, payload = _build(tmp_path, text)
    assert ("c", "ca", "cb", "logic_before_sync") in rows
    assert payload["rdc_count"] == 1


def test_in_vhdl(tmp_path: Path, fixtures_dir: Path) -> None:
    text = (fixtures_dir / "cdc_reset_data" / "top.vhd").read_text()
    rows, _payload = _build(tmp_path, text, name="top.vhd")
    assert rows == [("c", "ca", "cb", "logic_before_sync")]


_FLOP2 = " always_ff @(posedge cb or negedge r2) if (!r2) y <= 0; else y <= e;"


@pytest.mark.parametrize(
    "line",
    [
        # The logic drives another reset net, which takes nothing from a reset.
        "assign c = 0; assign r2 = a_q & e;",
        # Nor is there anything to hand on behind it.
        "assign r2 = a_q & e; assign c = r2 & d;",
        # A reset net takes a domain through one process at most.
        "assign m = b_q & e; assign r2 = m & d; assign c = r2 | e;",
    ],
    ids=["into-a-reset", "behind-it", "two-levels"],
)
def test_the_reset_tree_stays_out(tmp_path: Path, fixtures_dir: Path, line: str) -> None:
    rows, payload = _build(tmp_path, _text(fixtures_dir, line + _FLOP2))
    assert rows == []
    assert payload["rdc_count"] == 1  # the reset-domain view has it


def test_a_false_path_from_another_register(tmp_path: Path, fixtures_dir: Path) -> None:
    """`b_q` reaches `c` as well: a false path from it says nothing of `a_q`."""
    text = _text(fixtures_dir, "assign c = b_q ^ a_q;")
    rows, payload = _build(tmp_path, text, "set_false_path -from [get_cells b_q_reg]\n")
    assert rows == [("c", "ca", "cb", "logic_before_sync")]
    assert payload.get("cdc_suppressed_count", 0) == 0
    (entry,) = payload["cdc_suspects"]
    assert entry["waived_launchers"] == ["top.always@10"]


# -- the bridge and its walk back, against every path of random graphs ---------


def _paths(
    launched: dict[str, str], comb: dict[str, tuple[list[str], str]], resets: set[str]
) -> dict[str, dict[str, int]]:
    """net -> each register that reaches it -> the fewest processes between, by
    the rules as they are written: found along every path, nets at most twice."""
    out: dict[str, dict[str, int]] = {}

    def follow(net: str, reg: str, path: list[str]) -> None:
        depth = len(path)
        held = out.setdefault(net, {})
        held[reg] = min(held.get(reg, depth), depth)
        behind = any(n in resets for n in [*path, net])
        for reads, target in comb.values():
            if net not in reads or path.count(target) + (net == target) > 0:
                continue
            if target in resets and (behind or depth + 1 > 1):
                continue
            follow(target, reg, [*path, net])

    for net, reg in launched.items():
        follow(net, reg, [])
    return out


def test_random_graphs() -> None:
    rng = random.Random(641)
    reset_paths = 0
    for _ in range(300):
        nets = [f"n{i}" for i in range(rng.randint(3, 7))]
        launched = {net: f"r{i}" for i, net in enumerate(rng.sample(nets, rng.randint(1, 3)))}
        comb = {
            f"p{i}": (rng.sample(nets, rng.randint(1, 2)), rng.choice(nets))
            for i in range(rng.randint(1, 6))
        }
        resets = set(rng.sample(nets, rng.randint(0, 2)))
        clocked = [(reg, "ca", 1.0) for reg in launched.values()]
        clocked += [(f"f_{net}", "cb", 1.0) for net in nets]
        reads = [(p, net, 1.0) for p, (held, _t) in comb.items() for net in held]
        reads += [(f"f_{net}", net, 1.0) for net in nets]
        drives = [(reg, net, 1.0) for net, reg in launched.items()]
        drives += [(p, target, 1.0) for p, (_held, target) in comb.items()]
        view = clocks.AliasView(uf=clocks.alias_uf([]), collapses={})
        crossings, index = clocks.cdc_analysis(
            view, clocked, reads, drives, [("f_n0", net, 1.0) for net in sorted(resets)]
        )
        want = _paths(launched, comb, resets)
        assert {c[0] for c in crossings} == set(want)
        for net, driver, *_rest in crossings:
            assert driver == min((depth, reg) for reg, depth in want[net].items())[1]
            regs = clocks.bridged_launchers(index, net)["ca"]
            assert {reg: depth for reg, (_c, depth) in regs.items()} == want[net]
        reset_paths += any(reads_[0] in resets for reads_, _t in comb.values())
    assert reset_paths > 50
