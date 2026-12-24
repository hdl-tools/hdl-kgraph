"""A second bit of the register that only enables a gate of another clock does
not reach the capturing one, so one bit crosses (#625). Whatever is not certain
keeps the crossing wide."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import BuildOptions, default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_GATE = "cg c (.ck(ca), .en(g_en), .g(g));"
_PORTS = "module top(input logic ca, cb, cc,"
_CLOCKS = "create_clock -name A -period 5 [get_ports ca]\n"
_SDC = _CLOCKS + "create_clock -name B -period 7 [get_ports cb]\n"


def _verdict(
    root: Path,
    fixtures_dir: Path,
    gate: str,
    *,
    sdc: str = _SDC,
    ports: str = _PORTS,
    declare: str = "",
    same_clock: Sequence[list[str]] = (),
    bounded: bool = True,
) -> str | None:
    """The synchronizer of ``c_en``, ``ca`` to ``cb``, on which both builders
    and the database agree."""
    text = (fixtures_dir / "cdc_element_clock" / "top.sv").read_text()
    assert text.count(_GATE) == text.count(_PORTS) == 1
    text = text.replace(_GATE, gate).replace(_PORTS, ports)
    if declare:  # before its first use
        assert text.count("  pmu u (") == 1
        text = text.replace("  pmu u (", f"  {declare}\n  pmu u (")
    (root / "top.sv").write_text(text)
    (root / "top.sdc").write_text(sdc)
    run_build(root, options=BuildOptions(bounded_link=bounded, same_clock=list(same_clock)))
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload: dict[str, Any] = summary.clock_summary(graph, same_clock=same_clock)
    with store._connect() as conn:
        assert clock_summary_sql(conn, same_clock=same_clock) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    kinds = {
        (e["synchronizer"] or {}).get("kind")
        for e in payload["cdc_suspects"]
        if e["signal_name"] == "c_en"
    }
    assert len(kinds) == 1
    return kinds.pop()


#: The second bit stays out of ``cb``.
_APART = {
    "gate": _GATE,
    "and": "assign g = ca & g_en;",
    "third-clock": "cg c (.ck(cc), .en(g_en), .g(g));",
    "third-clock-and": "assign g = cc & g_en;",
    "third-clock-used": "cg c (.ck(cc), .en(g_en), .g(g)); always_ff @(posedge cc) h <= d;",
    "nested": "cgw c (.ck(ca), .en(g_en), .g(g));",
    "third-clock-nested": "cgw c (.ck(cc), .en(g_en), .g(g));",
    "gate-of-gate": "cg c (.ck(ca), .en(g_en), .g(h)); cg c2 (.ck(h), .en(e2), .g(g));",
    "black-box-on-clock": f"{_GATE} RAM r (.CK(ca));",
}

#: The second bit gets into ``cb``, or may.
_REACHES = {
    "gate": "cg c (.ck(cb), .en(g_en), .g(g));",
    "and": "assign g = cb & g_en;",
    "or": "assign g = cb | ~g_en;",
    "nested": "cgw c (.ck(cb), .en(g_en), .g(g));",
    "gate-of-gate": "cg c (.ck(cb), .en(e2), .g(h)); cg c2 (.ck(h), .en(g_en), .g(g));",
    "divided": "dv2 v (.ck(cb), .o(h)); cg c (.ck(h), .en(g_en), .g(g));",
    "divided-twice": (
        "logic k; dv2 v (.ck(cb), .o(k)); dv2 w (.ck(k), .o(h)); cg c (.ck(h), .en(g_en), .g(g));"
    ),
    "divided-by-latches": (
        "logic l; always_latch if (cb) l = ~h; always_latch if (!cb) h = l;"
        " cg c (.ck(h), .en(g_en), .g(g));"
    ),
    "inverted": "assign h = ~cb; cg c (.ck(h), .en(g_en), .g(g));",
    "inverted-port": "cg c (.ck(~cb), .en(g_en), .g(g));",
    "mux": "assign h = d ? cc : cb; cg c (.ck(h), .en(g_en), .g(g));",
    "mux-of-gates": "assign g = (ca & g_en) | (cc & ~g_en);",
    "clock-as-select": "assign h = cb ? d : e2; cg c (.ck(h), .en(g_en), .g(g));",
    "black-box-clock": "PLL v (.i(cb), .o(h)); cg c (.ck(h), .en(g_en), .g(g));",
    "black-box-gate": "ICG c (.ck(ca), .en(g_en), .g(g));",
    "black-box-reads-gate": f"{_GATE} RAM r (.CK(g));",
    "undriven": "cg c (.ck(h), .en(g_en), .g(g));",
    "open-port": "cg c (.ck(), .en(g_en), .g(g));",
    "vector": "logic [1:0] v; assign v = {ca, cb}; cg c (.ck(v[0]), .en(g_en), .g(g));",
    "ifdef": (
        "\n`ifdef X\n  cg c (.ck(ca), .en(g_en), .g(g));\n"
        "`else\n  cg c (.ck(cb), .en(g_en), .g(g));\n`endif\n"
    ),
    "gated-clock-as-data": f"{_GATE} always_ff @(posedge cb) h <= g;",
    "gated-clock-as-logic": f"{_GATE} logic k; assign k = ~g | d; always_ff @(posedge cb) h <= k;",
    "third-gated-clock-as-data": (
        "cg c (.ck(cc), .en(g_en), .g(g)); always_ff @(posedge cb) h <= g;"
    ),
    "two-drivers": "cg c (.ck(cc), .en(g_en), .g(g)); assign g = cb & g_en;",
    "and-of-two-inputs": "assign g = cc & g_en & e2;",
    "gate-of-data": "always_ff @(posedge ca) h <= d; assign g = h & g_en;",
    "synchronized": "sy y2 (.ck(cb), .d(g_en), .q(g));",
    "flop": "always_ff @(posedge cb) h <= g_en;",
    "clock-itself": "assign g = g_en;",
}


@pytest.mark.parametrize("gate", _APART.values(), ids=_APART)
def test_a_gate_of_another_clock_does_not_arrive(
    tmp_path: Path, fixtures_dir: Path, gate: str
) -> None:
    assert _verdict(tmp_path, fixtures_dir, gate) == "n_flop"


@pytest.mark.parametrize("gate", _REACHES.values(), ids=_REACHES)
def test_what_may_arrive_keeps_it_wide(tmp_path: Path, fixtures_dir: Path, gate: str) -> None:
    assert _verdict(tmp_path, fixtures_dir, gate) == "multi_bit_n_flop"


@pytest.mark.parametrize("bounded", [True, False], ids=["bounded", "unbounded"])
@pytest.mark.parametrize(
    ("gate", "kind"),
    [
        (_GATE, "n_flop"),
        (_APART["third-clock-nested"], "n_flop"),
        (_REACHES["gate"], "multi_bit_n_flop"),
        (_REACHES["divided"], "multi_bit_n_flop"),
    ],
    ids=["launch", "third", "capture", "divided"],
)
def test_both_link_paths(
    tmp_path: Path, fixtures_dir: Path, gate: str, kind: str, bounded: bool
) -> None:
    assert _verdict(tmp_path, fixtures_dir, gate, bounded=bounded) == kind


_THIRD = _APART["third-clock"]


@pytest.mark.parametrize(
    ("generated", "kind"),
    [
        # Of the launching clock; of the capturing one, by port and by pin.
        ("-source [get_ports ca] -divide_by 2 [get_ports cc]", "n_flop"),
        ("-source [get_ports cb] -divide_by 2 [get_ports cc]", "multi_bit_n_flop"),
        ("-source [get_pins y/ck] -divide_by 2 [get_pins c/ck]", "multi_bit_n_flop"),
        # A source that names nothing.
        ("-source [get_ports nope] -divide_by 2 [get_ports cc]", "multi_bit_n_flop"),
        ("-source [list [get_ports ca] [get_ports nope]] [get_ports cc]", "multi_bit_n_flop"),
    ],
    ids=["launch", "capture", "capture-pin", "unknown", "partly-unknown"],
)
def test_a_generated_clock_is_made_of_its_source(
    tmp_path: Path, fixtures_dir: Path, generated: str, kind: str
) -> None:
    sdc = f"{_SDC}create_generated_clock -name G {generated}\n"
    assert _verdict(tmp_path, fixtures_dir, _THIRD, sdc=sdc) == kind


def test_a_capture_clock_generated_from_the_gated_one(tmp_path: Path, fixtures_dir: Path) -> None:
    sdc = _CLOCKS + (
        "create_generated_clock -name G -source [get_ports cc] -divide_by 2 [get_ports cb]\n"
    )
    assert _verdict(tmp_path, fixtures_dir, _THIRD, sdc=sdc) == "multi_bit_n_flop"


@pytest.mark.parametrize(
    ("clock", "declare", "gate"),
    [
        ("ca", "logic ca;", f"dv2 v (.ck(cb), .o(ca)); {_GATE}"),
        ("cb", "logic cb;", f"dv2 v (.ck(g), .o(cb)); {_GATE}"),
        ("cb", "logic cb;", f"dv2 v (.ck(g), .o(cb)); {_THIRD}"),
        ("", "", "logic k; assign k = d ? cb : cc; cg c (.ck(k), .en(g_en), .g(g));"),
        # The capturing clock is the source of the launching one, inverted.
        ("cb", "logic cb;", f"assign cb = ~cc; {_GATE}"),
    ],
    ids=["launch-of-capture", "capture-of-gate", "capture-of-third", "common", "inverse"],
)
def test_clocks_made_of_each_other(
    tmp_path: Path, fixtures_dir: Path, clock: str, declare: str, gate: str
) -> None:
    ports = _PORTS.replace(f" {clock},", "") if clock else _PORTS
    sdc = "".join(f"{line}\n" for line in _SDC.splitlines() if f"ports {clock}]" not in line)
    if "~cc" in gate:  # `ca` is a gate of `cc`
        ports, declare = ports.replace(" ca,", ""), "logic ca, cb;"
        gate, sdc = f"assign ca = cc & e2; {gate}", ""
    verdict = _verdict(tmp_path, fixtures_dir, gate, ports=ports, declare=declare, sdc=sdc)
    assert verdict == "multi_bit_n_flop"


def test_a_configured_same_clock(tmp_path: Path, fixtures_dir: Path) -> None:
    """`cc`, which the second bit gates, is the capturing clock by name."""
    same = [["cb", "cc"]]
    assert _verdict(tmp_path, fixtures_dir, _THIRD, same_clock=same) == "multi_bit_n_flop"
