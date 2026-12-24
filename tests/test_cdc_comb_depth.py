"""Crossings behind several combinational processes (#213).

Register-launch domains are carried through combinational processes to a
fixpoint: the depth of the logic between the launching register and the
capturing one no longer decides whether a crossing is reported. A loop
terminates, the result does not depend on edge order, a clocked process
(ambiguous ones included) never passes a domain on, and a reset net takes one
through one combinational process at most, but hands it on into logic (#641).
"""

from __future__ import annotations

import random
from pathlib import Path

from hdl_kgraph.graph import clocks
from hdl_kgraph.graph.builder import build_graph
from hdl_kgraph.graph.synchronizers import Unsynchronized
from hdl_kgraph.parser.systemverilog import SystemVerilogParser

FIXTURE = "cdc_comb_depth.sv"
TWO_ASSIGNS = "  assign masked = src_q & mask;\n  assign irq = |masked;\n"
ONE_ASSIGN = "  assign irq = |(src_q & mask);\n"


def _suspects(text: str) -> list[clocks.CdcSuspect]:
    g = build_graph([SystemVerilogParser().parse(Path("cd.sv"), text)])
    return clocks.cdc_suspects(g)


def _line_of(text: str, needle: str) -> int:
    return next(i for i, line in enumerate(text.splitlines(), 1) if line.startswith(needle))


def _by_name(suspects: list[clocks.CdcSuspect]) -> dict[str, clocks.CdcSuspect]:
    out = {s.signal_name: s for s in suspects}
    assert len(out) == len(suspects)
    return out


def test_both_forms_of_the_reproduction_report_the_same_crossing(fixtures_dir: Path) -> None:
    two = (fixtures_dir / FIXTURE).read_text()
    assert TWO_ASSIGNS in two
    one = two.replace(TWO_ASSIGNS, ONE_ASSIGN)
    seen = []
    for text in (two, one):
        irq = _by_name(_suspects(text))["irq"]
        line = _line_of(text, "  assign irq =")
        assert irq.unsynchronized == Unsynchronized("logic_before_sync", f"cd_two.assign@{line}")
        assert irq.synchronizer is None
        seen.append((irq.driver_domain, irq.reader_domain, irq.driver_id, irq.confidence))
    assert seen[0] == seen[1] == ("clk_a", "clk_b", seen[0][2], 1.0)
    assert seen[0][2].endswith("process:cd_two.always@10")  # the launching register


def test_three_deep_and_a_loop_are_reported(fixtures_dir: Path) -> None:
    text = (fixtures_dir / FIXTURE).read_text()
    got = {
        name: (s.driver_domain, s.reader_domain, s.unsynchronized)
        for name, s in _by_name(_suspects(text)).items()
    }
    assert got == {
        "irq": (
            "clk_a",
            "clk_b",
            Unsynchronized(
                "logic_before_sync", f"cd_two.assign@{_line_of(text, '  assign irq =')}"
            ),
        ),
        "irq3": (
            "clk_a",
            "clk_b",
            Unsynchronized(
                "logic_before_sync", f"cd_three.assign@{_line_of(text, '  assign irq3 =')}"
            ),
        ),
        "lb": (
            "clk_a",
            "clk_b",
            Unsynchronized(
                "logic_before_sync", f"cd_loop.assign@{_line_of(text, '  assign lb =')}"
            ),
        ),
        # cd_reset: nothing — `rst_n` is two processes from its register, and
        # hands no domain to `valid`/`v1`. cd_rdc: a register reset is reported.
        "soft_rst_q": ("clk_a", "clk_b", Unsynchronized("no_synchronizer")),
        # cd_clkmux: the clock mux `mclk` is two processes deep in the clock
        # network, so no crossing; its select `sel_n`, one deep, still is one.
        "sel_n": (
            "clk_a",
            "clk_b",
            Unsynchronized("no_synchronizer"),  # one inverter, no logic (#606)
        ),
    }


def test_a_synchronized_register_behind_deep_logic_stays_synchronized(fixtures_dir: Path) -> None:
    """Registering the deep logic in the launch domain makes the crossing a
    clean 2-flop synchronizer: depth never leaks into the classification."""
    text = (fixtures_dir / FIXTURE).read_text()
    text = text.replace(
        "  assign irq3 = |flipped;", "  always_ff @(posedge clk_a) irq3 <= |flipped;"
    )
    irq3 = _by_name(_suspects(text))["irq3"]
    assert irq3.synchronizer is not None and irq3.synchronizer.kind == "n_flop"
    assert irq3.unsynchronized is None


# --------------------------------------------------------------------------- #
# cdc_analysis directly: order independence, ambiguous processes, resets
# --------------------------------------------------------------------------- #
def _view() -> clocks.AliasView:
    return clocks.AliasView(uf=clocks.alias_uf([]), collapses={})


# Two launching registers on one net at different confidences; the comb chain
# caps both to 0.6, where the smaller id must win however the edges arrive.
# Keeping only the best (confidence, driver) per net while propagating would
# carry r_b (best at 1.0) and report it. c2/c3 form a loop.
_CLOCKED = [("r_a", "ca", 1.0), ("r_b", "ca", 1.0), ("r_x", "ca", 1.0), ("rd", "cb", 1.0)]
_READS = [
    ("c1", "n1", 0.6),
    ("c2", "n2", 1.0),
    ("c2", "n4", 1.0),
    ("c3", "n3", 1.0),
    ("rd", "n3", 1.0),
]
_DRIVES = [
    ("r_a", "n1", 0.6),
    ("r_b", "n1", 1.0),
    ("r_x", "n4", 0.6),
    ("c1", "n2", 1.0),
    ("c2", "n3", 1.0),
    ("c3", "n4", 1.0),
]


def _analyse(clocked, reads, drives, resets=()) -> list[clocks.Crossing]:
    return clocks.cdc_analysis(_view(), clocked, reads, drives, resets)[0]


def test_the_fixpoint_does_not_depend_on_edge_order() -> None:
    expected = _analyse(_CLOCKED, _READS, _DRIVES)
    # n3 <- c2 <- {n2 <- c1 <- n1 (r_a, r_b; capped 0.6), n4 <- r_x (0.6), c3 loop}.
    # At 0.6, r_a and r_b are two deep and r_x one deep: the nearest wins.
    assert expected == [("n3", "r_x", "ca", "rd", "cb", 0.6)]
    rng = random.Random(213)
    for _ in range(50):
        edges = [list(_CLOCKED), list(_READS), list(_DRIVES)]
        for e in edges:
            rng.shuffle(e)
        assert _analyse(*edges) == expected


def test_a_tie_at_equal_depth_goes_to_the_smaller_launcher_id() -> None:
    drives = [d for d in _DRIVES if d[0] != "r_x"]
    reads = [r for r in _READS if r[1] != "n4" or r[0] != "c2"]
    expected = _analyse(_CLOCKED, reads, drives)
    assert expected == [("n3", "r_a", "ca", "rd", "cb", 0.6)]
    rng = random.Random(7)
    for _ in range(50):
        edges = [list(_CLOCKED), list(reads), list(drives)]
        for e in edges:
            rng.shuffle(e)
        assert _analyse(*edges) == expected


def test_an_ambiguous_process_does_not_bridge() -> None:
    """A process clocked by two domains is a register, not logic: its output
    is not launched combinationally from its inputs."""
    clocked = [("r_a", "ca", 1.0), ("amb", "ca", 1.0), ("amb", "cb", 1.0), ("rd", "cb", 1.0)]
    reads = [("amb", "n1", 1.0), ("c1", "n2", 1.0), ("rd", "n3", 1.0)]
    drives = [("r_a", "n1", 1.0), ("amb", "n2", 1.0), ("c1", "n3", 1.0)]
    assert _analyse(clocked, reads, drives) == []


def test_a_reset_net_takes_a_domain_through_one_process_at_most_and_hands_it_on() -> None:
    clocked = [("r_a", "ca", 1.0), ("rd", "cb", 1.0)]
    reads = [("g", "rst_q", 1.0), ("c1", "rst", 1.0), ("c1", "d", 1.0), ("rd", "data", 1.0)]
    reads += [("rd", "rst", 1.0)]
    drives = [("r_a", "rst_q", 1.0), ("g", "rst", 1.0), ("c1", "data", 1.0)]
    resets = [("rd", "rst", 1.0)]
    # Without RESETS facts both are ordinary logic: two crossings.
    assert _analyse(clocked, reads, drives) == [
        ("data", "r_a", "ca", "rd", "cb", 1.0),
        ("rst", "r_a", "ca", "rd", "cb", 1.0),
    ]
    # One process deep (the pre-#213 bridge): `rst` is reported, and so is
    # `data`, unless it is a reset, too (#641).
    assert _analyse(clocked, reads, drives, resets) == [
        ("data", "r_a", "ca", "rd", "cb", 1.0),
        ("rst", "r_a", "ca", "rd", "cb", 1.0),
    ]
    both = [*resets, ("rd", "data", 1.0)]
    assert _analyse(clocked, reads, drives, both) == [("rst", "r_a", "ca", "rd", "cb", 1.0)]
    # Two processes deep: the fixpoint does not extend into the reset tree.
    reads2 = [("g", "rst_q", 1.0), ("g2", "mid", 1.0), *reads[1:]]
    drives2 = [("r_a", "rst_q", 1.0), ("g", "mid", 1.0), ("g2", "rst", 1.0), drives[2]]
    assert _analyse(clocked, reads2, drives2, resets) == []


def test_a_reset_net_keeps_the_domain_of_a_register_driving_it() -> None:
    clocked = [("r_a", "ca", 1.0), ("rd", "cb", 1.0)]
    reads = [("rd", "rst", 1.0), ("c1", "rst", 1.0), ("rd", "data", 1.0)]
    drives = [("r_a", "rst", 1.0), ("c1", "data", 1.0)]
    # The reset-domain crossing on `rst` is reported, and the data's (#641).
    assert _analyse(clocked, reads, drives, [("rd", "rst", 1.0)]) == [
        ("data", "r_a", "ca", "rd", "cb", 1.0),
        ("rst", "r_a", "ca", "rd", "cb", 1.0),
    ]


def test_the_clock_network_takes_a_domain_through_one_process_at_most() -> None:
    """A net reaching a clock pin through logic (a clock mux, a PLL
    pass-through) is not a data launch path beyond one process, but what it
    takes it passes on: a select read as data keeps its one-step crossing."""
    clocked = [("r_a", "ca", 1.0), ("ff", "gclk", 1.0), ("rd", "cb", 1.0), ("rs", "cb", 1.0)]
    reads = [("inv", "sel_q", 1.0), ("mux", "sel_n", 1.0), ("gate", "mclk", 1.0)]
    reads += [("rd", "mclk", 1.0), ("rs", "sel_n", 1.0), ("use", "sel_n", 1.0), ("rs", "x", 1.0)]
    drives = [("r_a", "sel_q", 1.0), ("inv", "sel_n", 1.0), ("mux", "mclk", 1.0)]
    drives += [("gate", "gclk", 1.0), ("use", "x", 1.0)]
    assert _analyse(clocked, reads, drives) == [
        ("sel_n", "r_a", "ca", "rs", "cb", 1.0),
        ("x", "r_a", "ca", "rs", "cb", 1.0),
    ]
    # Without the clock pin, `mclk` is ordinary logic two processes deep.
    no_pin = [c for c in clocked if c[0] != "ff"]
    assert ("mclk", "r_a", "ca", "rd", "cb", 1.0) in _analyse(no_pin, reads, drives)
