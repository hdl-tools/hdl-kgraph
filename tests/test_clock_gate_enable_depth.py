"""Crossings into a clock-gate enable, at any depth (#227).

The clock network (#213) caps a net that carries a clock to a clock pin at one
combinational process, so nothing rides a gated clock, a clock mux or a PLL
pass-through. A gate's enable does not carry the clock: the #216 ``gate_terms``
facts tell its clock term from the rest, so an enable (one clock term) or an
AND-OR clock mux's select (several) and their fan-in take domains at any depth
like any data. A ``?:`` mux's select cannot be told from its data inputs and
stays capped; whatever the cap still cuts is counted (``clock_capped_count``).
"""

from __future__ import annotations

import json
import random
import shutil
from pathlib import Path

import pytest

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.graph.builder import build_graph
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

FIXTURE = "clocks/clock_gate_enable_depth.sv"

_ICG = """module icg(input logic clk_i, en_i, output logic gclk_o);
  logic en_l; always_latch if (!clk_i) en_l = en_i;
  assign gclk_o = clk_i & en_l;
endmodule
"""


def _reproduction(depth: int, gated: bool) -> str:
    """The issue's example with *depth* combinational processes before the
    net `seen` reads, its gate enable tied to that net or to `m1`."""
    chain = ["  logic w1; assign w1 = req_q & m1;"]
    chain += [f"  logic w{i}; assign w{i} = w{i - 1} & m2;" for i in range(2, depth + 1)]
    return (
        _ICG
        + "module t(input logic clk_a, clk_b, req, m1, m2, d, output logic q, seen);\n"
        + "  logic req_q; always_ff @(posedge clk_a) req_q <= req;\n"
        + "\n".join(chain)
        + f"\n  always_ff @(posedge clk_b) seen <= w{depth};\n"
        + "  logic gclk;\n"
        + f"  icg u_cg(.clk_i(clk_b), .en_i({f'w{depth}' if gated else 'm1'}), .gclk_o(gclk));\n"
        + "  always_ff @(posedge gclk) q <= d;\n"
        + "endmodule\n"
    )


def _graph(text: str):
    return build_graph([SystemVerilogParser().parse(Path("t.sv"), text)])


def _line_of(text: str, needle: str) -> int:
    return next(i for i, line in enumerate(text.splitlines(), 1) if needle in line)


def _build(tmp_path: Path, fixtures_dir: Path, *names: str):
    for name in names:
        shutil.copy(fixtures_dir / name, tmp_path / Path(name).name)
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    return db, graph


# --------------------------------------------------------------------------- #
# the issue's acceptance
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("gated", [True, False], ids=["enable", "no-enable"])
@pytest.mark.parametrize("depth", [1, 2, 3])
def test_the_reproduction_reports_clk_a_to_clk_b_at_every_depth(depth: int, gated: bool) -> None:
    text = _reproduction(depth, gated)
    g = _graph(text)
    seen = f"process:t.always@{_line_of(text, 'seen <=')}"
    hits = [s for s in clocks.cdc_suspects(g) if s.reader_id.endswith(seen)]
    assert len(hits) == 1
    assert hits[0].driver_domain == "clk_a"
    assert hits[0].driver_id.endswith(f"process:t.always@{_line_of(text, 'req_q <=')}")
    payload = summary.clock_summary(g)
    assert "clock_capped_count" not in payload  # omitted when zero (#207)
    # #216: the gated clock stays a member of clk_b's domain.
    gated_rows = [row for d in payload["domains"] for row in d.get("gated", [])]
    assert gated_rows == [{"clock": "gclk_o", "from": "clk_i", "via": "icg.assign@3"}]
    assert len(payload["domains"]) == 2


def test_the_fixture_reports_enables_and_and_or_selects_at_depth(fixtures_dir: Path) -> None:
    text = (fixtures_dir / FIXTURE).read_text()
    got = sorted(
        (s.reader_id.split("process:")[1], s.signal_name, s.driver_domain, s.reader_domain)
        for s in clocks.cdc_suspects(_graph(text))
    )
    assert got == [
        ("ge_andor.always@" + str(_line_of(text, "s <= sel;")), "sel", "clk_a", "clk_b"),
        ("ge_muxed_gate.always@" + str(_line_of(text, "seen <= en;")), "en", "clk_a", "clk_b"),
        # clk_b's domain is named after its root, the ICG's own clock port.
        ("ge_two.always@" + str(_line_of(text, "seen <= w2;")), "en_i", "clk_a", "clk_i"),
    ]


def test_a_ternary_mux_select_stays_capped_and_is_counted(fixtures_dir: Path) -> None:
    """`ge_ternary.s` reads a `?:` clock mux's select two processes from its
    launch: not listed, but counted, so the payload is never a silent clean."""
    text = (fixtures_dir / FIXTURE).read_text()
    g = _graph(text)
    _suspects, index = clocks.cdc_report(g)
    reader = _line_of(text[text.index("module ge_ternary") :], "s <= sel;")
    reader += text[: text.index("module ge_ternary")].count("\n")
    assert [(clocks.base_id(sig), rd) for sig, _r, rd, _rr in index.capped] == [
        ("t.sv::signal:ge_ternary.sel", f"t.sv::process:ge_ternary.always@{reader}")
    ]
    assert summary.clock_summary(g)["clock_capped_count"] == 1


def test_sql_matches_the_oracle(tmp_path: Path, fixtures_dir: Path) -> None:
    db, g = _build(tmp_path, fixtures_dir, FIXTURE)
    oracle = summary.clock_summary(g)
    assert oracle["clock_capped_count"] == 1
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == oracle
    assert list(oracle)[-1] == "clock_capped_count"  # appended last
    assert '"clock_capped_count": 0' not in json.dumps(summary.clock_summary(_graph(_ICG)))


def test_query_cdc_says_what_the_cap_cut(tmp_path: Path, fixtures_dir: Path) -> None:
    """A design whose only crossing is capped is not "no CDC suspects found"."""
    from click.testing import CliRunner

    from hdl_kgraph.cli.main import main

    text = (fixtures_dir / FIXTURE).read_text()
    start = text.index("module ge_ternary")
    (tmp_path / "only.sv").write_text(text[start : text.index("endmodule", start) + 9] + "\n")
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    result = CliRunner().invoke(main, ["query", "cdc", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert "no CDC suspects found" not in result.output
    assert result.output.startswith("note: 1 crossing(s) NOT listed")


# --------------------------------------------------------------------------- #
# the clock network itself
# --------------------------------------------------------------------------- #
def _view(gates: list[clocks.Gate] = ()) -> clocks.AliasView:
    return clocks.AliasView(uf=clocks.alias_uf([]), collapses={}, gates=list(gates))


# A clk_a register two processes before a gate enable read by a clk_b flop,
# the gated clock passed through a PLL stub to `core` and read as data by a
# PLL model in clk_b: the enable crosses at depth 2; the pass-through output
# never does, and is counted.
_CLOCKED = [("r_a", "ca", 1.0), ("rd", "cb", 1.0), ("model", "cb", 1.0), ("ff", "core", 1.0)]
_READS = [
    ("c1", "en_q", 1.0),
    ("c2", "e1", 1.0),
    ("gate", "cb", 1.0),
    ("gate", "en", 1.0),
    ("pass", "gclk", 1.0),
    ("buf", "pll_out", 1.0),
    ("rd", "en", 1.0),
    ("model", "pll_out", 1.0),
]
_DRIVES = [
    ("r_a", "en_q", 1.0),
    ("c1", "e1", 1.0),
    ("c2", "en", 1.0),
    ("gate", "gclk", 1.0),
    ("pass", "pll_out", 1.0),
    ("buf", "core", 1.0),
]
_GATES = [("gate", "gclk", ("cb", "en"), 1.0)]


def test_an_enable_is_not_clock_carrying_but_the_pass_through_is() -> None:
    crossings, index = clocks.cdc_analysis(_view(_GATES), _CLOCKED, _READS, _DRIVES)
    assert crossings == [("en", "r_a", "ca", "rd", "cb", 1.0)]
    # The PLL model reading its own output is what the cap is for: counted only.
    assert index.capped == [("pll_out", "ca", "model", "cb")]
    # Without the gate facts the enable's fan-in is clock network, as before
    # #227: its crossing is cut too (and counted).
    crossings, index = clocks.cdc_analysis(_view(), _CLOCKED, _READS, _DRIVES)
    assert crossings == []
    assert index.capped == [("en", "ca", "rd", "cb"), ("pll_out", "ca", "model", "cb")]
    # A register driving the enable directly rides into the gated clock one
    # process deep and stops there: `pll_out` is never a crossing.
    reads = [r for r in _READS if r[0] not in ("c1", "c2")]
    drives = [("r_a", "en", 1.0), *(d for d in _DRIVES if d[0] not in ("r_a", "c1", "c2"))]
    crossings, index = clocks.cdc_analysis(_view(_GATES), _CLOCKED, reads, drives)
    assert crossings == [("en", "r_a", "ca", "rd", "cb", 1.0)]
    assert index.capped == [("pll_out", "ca", "model", "cb")]


def test_the_result_does_not_depend_on_edge_order() -> None:
    expected = clocks.cdc_analysis(_view(_GATES), _CLOCKED, _READS, _DRIVES)
    rng = random.Random(227)
    for _ in range(30):
        edges = [list(_CLOCKED), list(_READS), list(_DRIVES)]
        for e in edges:
            rng.shuffle(e)
        got = clocks.cdc_analysis(_view(_GATES), *edges)
        assert got[0] == expected[0] and got[1].capped == expected[1].capped


def test_clock_network_classifies_enables_and_selects() -> None:
    drivers = {"gclk": ["g1"], "mclk": ["mux"], "xclk": ["g3"]}
    reads = {
        "g1": [("ca", 1.0), ("en", 1.0)],
        "mux": [("ca", 1.0), ("cb", 1.0), ("sel", 1.0)],
        "g3": [("y", 1.0), ("z", 1.0)],
    }
    gates = {
        "g1": [("gclk", frozenset({"ca", "en"}))],
        "mux": [("mclk", frozenset({"ca", "cb", "sel"}))],
        "g3": [("xclk", frozenset({"y", "z"}))],  # no clock term: every read followed
    }
    net = clocks.clock_network(
        ["gclk", "mclk", "xclk", "ca", "cb"], set(), drivers, reads, gates=gates
    )
    assert net.carrying == {"gclk", "mclk", "xclk", "ca", "cb", "y", "z"}
    assert net.enables == {"en"}
    assert net.selects == {"sel"}
