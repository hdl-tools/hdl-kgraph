"""A clock gated from a single source clock shares that source's domain (#216).

The evidence is structural only: a net driven by AND/OR/NOT gates of bare
identifiers (``clk & en``, ``clk | ~en``, ``~(~clk | en)``, an ICG module's
``assign gclk = clk & en_latch;`` reached through its ports) with exactly one
clock term, every driving gate naming the same source. A mux of two clocks, a
divider, a blackbox cell and disagreeing generate alternatives stay separate.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.graph.builder import build_graph
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import _assign_gates, clock_summary_sql


def _parse(text: str):
    return SystemVerilogParser().parse(Path("t.sv"), text)


def _graph(*texts: str):
    return build_graph([_parse(t) for t in texts])


def _build(tmp_path: Path, fixtures_dir: Path, *names: str):
    for name in names:
        shutil.copy(fixtures_dir / name, tmp_path / Path(name).name)
    run_build(tmp_path)  # no defines: both-branches mode keeps every `ifdef arm
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    return db, graph


# --------------------------------------------------------------------------- #
# parser facts
# --------------------------------------------------------------------------- #
def test_parser_records_bare_and_or_not_gates_only() -> None:
    ir = _parse(
        "module m(input logic clk, en, sel, input logic [1:0] v, output logic a, b, c, d,\n"
        "  output logic e, f, g, h, k, l, n);\n"
        "  assign a = clk & en;\n"  # 3: AND
        "  assign b = clk | ~en;\n"  # 4: OR with an inversion
        "  assign c = ~(~clk | en) && sel;\n"  # 5: nested, logical AND
        "  assign d = ~clk;\n"  # 6: an inversion alone
        "  assign e = clk;\n"  # 7: a whole-net copy (#198), not a gate
        "  assign f = sel ? clk : en;\n"  # 8: a mux
        "  assign g = clk ^ en;\n"  # 9: another operator
        "  assign h = clk & v[0];\n"  # 10: a select
        "  assign k = clk & 1'b1;\n"  # 11: a literal
        "  assign l = l & clk;\n"  # 12: feedback through its own LHS
        "  wire w = clk & en, x = clk;\n"  # 13: declaration initialisers
        "  assign n = clk & en, a = en | sel;\n"  # 14: two gates in one statement
        "endmodule\n"
    )
    facts = {
        n.name: n.attrs.get("gate_terms")
        for n in ir.nodes
        if n.kind is NodeKind.PROCESS and n.attrs.get("gate_terms")
    }
    assert facts == {
        "assign@3": [["a", ["clk", "en"]]],
        "assign@4": [["b", ["clk", "en"]]],
        "assign@5": [["c", ["clk", "en", "sel"]]],
        "assign@6": [["d", ["clk"]]],
        "assign@13": [["w", ["clk", "en"]]],
        "assign@14": [["n", ["clk", "en"]], ["a", ["en", "sel"]]],
    }


# --------------------------------------------------------------------------- #
# the fixture: gated vs not gated
# --------------------------------------------------------------------------- #
def test_gated_clocks_join_their_source_domain(tmp_path: Path, fixtures_dir: Path) -> None:
    db, g = _build(tmp_path, fixtures_dir, "clocks/clock_gated.sv")
    payload = summary.clock_summary(g)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    domains = {d["clock"]: d for d in payload["domains"]}
    # Not gated: each its own domain. GCLK is the blackbox cell's output port.
    assert sorted(domains) == ["GCLK", "andor", "clk_a", "clk_b", "div", "g_alt", "mux"]
    assert domains["clk_a"]["gated"] == [
        {"clock": "g2", "from": "g_and", "via": "gt_top.assign@45"},  # gated from gated
        {"clock": "g_and", "from": "clk_a", "via": "gt_top.assign@40"},
        # The `ifdef arms agree; `via` is the gate nearest the net.
        {"clock": "g_ifdef", "from": "clk_a", "via": "gt_top.assign@87"},
        {"clock": "g_not", "from": "clk_a", "via": "gt_top.assign@42"},
        {"clock": "g_or", "from": "clk_a", "via": "gt_top.assign@41"},
        # The ICG module, per instance: gclk_a here, gclk_b under clk_b.
        {"clock": "gclk_a", "from": "clk_a", "via": "gt_icg.assign@12"},
    ]
    assert domains["clk_b"]["gated"] == [
        {"clock": "gclk_b", "from": "clk_b", "via": "gt_icg.assign@12"}
    ]
    # A gated clock is listed as such, never as an alias of its source.
    assert "g_and" not in domains["clk_a"].get("aliases", [])
    for name in ("GCLK", "andor", "div", "g_alt", "mux"):
        assert "gated" not in domains[name], name
    readers = sorted(e["reader_domain"] for e in payload["cdc_suspects"])
    assert readers == ["GCLK", "andor", "clk_b", "div", "g_alt", "mux"]
    # u_b and u_icg_b both read x_a on clk_b: two occurrences, still counted.
    assert payload["cdc_suspect_count"] == 7
    assert payload["unsynchronized_count"] == 7


def test_gate_facts_match_between_graph_and_sql(tmp_path: Path, fixtures_dir: Path) -> None:
    db, g = _build(tmp_path, fixtures_dir, "clocks/clock_gated.sv")
    with SqliteStore(db)._connect() as conn:
        assert _assign_gates(conn) == clocks.assign_gates(g)
    assert clocks.assign_gates(g)


def test_view_records_how_each_clock_was_gated(tmp_path: Path, fixtures_dir: Path) -> None:
    _db, g = _build(tmp_path, fixtures_dir, "clocks/clock_gated.sv")
    view = clocks.clock_view(g)
    by_name = {g.nodes[clocks.base_id(k)]["name"]: v for k, v in view.gated.items()}
    assert {"g_and", "g_or", "g_not", "g2", "gclk_a", "gclk_b", "g_ifdef"} <= set(by_name)
    assert g.nodes[by_name["g2"].source_id]["name"] == "g_and"
    # Every net of a gated clock maps back to it; its root is the source's.
    g2 = next(n for n, d in g.nodes(data=True) if d["name"] == "g2")
    assert view.gated_of(g2) == by_name["g2"]
    clk_a = next(n for n, d in g.nodes(data=True) if d.get("qualified_name") == "gt_top.clk_a")
    assert view.find(g2) == view.find(clk_a)
    assert view.gated_of(clk_a) is None


# --------------------------------------------------------------------------- #
# small shapes
# --------------------------------------------------------------------------- #
_REGS = (
    "module r(input logic c, input logic d, output logic q);\n"
    "  always_ff @(posedge c) q <= d;\nendmodule\n"
)


def _top(body: str) -> str:
    return (
        "module t(input logic clk, clk2, en, d, output logic q1, q2);\n"
        "  logic x, e;\n"
        "  r u_src(.c(clk), .d(d), .q(x));\n"
        "  always_ff @(posedge clk) e <= en;\n" + body + "endmodule\n"
    )


def test_two_unrelated_clocks_still_cross() -> None:
    g = _graph(_REGS, _top("  r u_b(.c(clk2), .d(x), .q(q1));\n"))
    assert [s.reader_domain for s in clocks.cdc_suspects(g)] == ["clk2"]


def test_gate_of_two_clocks_is_not_gated() -> None:
    g = _graph(
        _REGS,
        _top(
            "  wire gx = clk & clk2;\n  r u_g(.c(gx), .d(x), .q(q1));\n"
            "  r u_b(.c(clk2), .d(d), .q(q2));\n"
        ),
    )
    assert [s.reader_domain for s in clocks.cdc_suspects(g)] == ["gx"]
    assert all(not d.gated for d in clocks.clock_domains(g))


def test_gate_with_an_undriven_term_is_not_gated() -> None:
    """``clk2`` clocks nothing, so it is not known as a clock; an undriven
    input is not trusted as an enable either: the gate stays separate."""
    g = _graph(_REGS, _top("  wire gx = clk & clk2;\n  r u_g(.c(gx), .d(x), .q(q1));\n"))
    assert [s.reader_domain for s in clocks.cdc_suspects(g)] == ["gx"]
    assert clocks.clock_view(g).gated == {}


def test_gate_output_that_clocks_nothing_is_not_joined() -> None:
    """A gate of a clock read only as data is not a clock: it is not joined,
    so a read of it stays a data read, never exempted as a clock-net read."""
    g = _graph(_REGS, _top("  wire dx = clk & e;\n  r u_b(.c(clk2), .d(dx), .q(q1));\n"))
    assert clocks.clock_view(g).gated == {}
    assert all(not d.gated for d in clocks.clock_domains(g))


def test_inverted_clock_is_the_same_domain() -> None:
    """``~clk`` is the other edge of the same clock, as ``negedge clk`` is."""
    g = _graph(_REGS, _top("  wire nclk = ~clk;\n  r u_n(.c(nclk), .d(x), .q(q1));\n"))
    assert clocks.cdc_suspects(g) == []
    (domain,) = clocks.clock_domains(g)
    assert [g.nodes[clocks.base_id(x.clock_id)]["name"] for x in domain.gated] == ["nclk"]


def test_without_gate_facts_the_old_split_stays() -> None:
    """A pre-#216 IR has no ``gate_terms``: the gated clock is its own domain
    and the crossing is reported — stale errs towards reporting, never hiding."""
    g = _graph(_REGS, _top("  wire gx = clk & e;\n  r u_g(.c(gx), .d(x), .q(q1));\n"))
    assert clocks.cdc_suspects(g) == []
    for _n, data in g.nodes(data=True):
        data["attrs"].pop("gate_terms", None)
    assert [s.reader_domain for s in clocks.cdc_suspects(g)] == ["gx"]


def test_gate_confidence_caps_the_domain() -> None:
    """A gate through an implicit net (an ambiguous stub) caps the domain it
    joins, like a whole-net copy (#198)."""
    g = _graph(_REGS, _top("  assign gx = clk & e;\n  r u_g(.c(gx), .d(x), .q(q1));\n"))
    (domain,) = clocks.clock_domains(g)
    assert domain.gated
    assert domain.min_confidence < 1.0


@pytest.mark.parametrize(
    "body",
    [
        "  always_ff @(posedge clk) div <= ~div;\n  r u_d(.c(div), .d(x), .q(q1));\n",
        "  wire m = en ? clk : clk2;\n  r u_m(.c(m), .d(x), .q(q1));\n",
    ],
    ids=["divider", "mux"],
)
def test_divider_and_mux_stay_separate(body: str) -> None:
    g = _graph(_REGS, _top("  logic div;\n" + body))
    assert len(clocks.cdc_suspects(g)) == 1
    assert all(not d.gated for d in clocks.clock_domains(g))


def test_payload_omits_an_empty_gated_list(tmp_path: Path, fixtures_dir: Path) -> None:
    _db, g = _build(tmp_path, fixtures_dir, "clocks/clock_gated.sv")
    text = json.dumps(summary.clock_summary(g))
    assert '"gated": []' not in text


def test_query_clock_domains_prints_the_gated_members(tmp_path: Path, fixtures_dir: Path) -> None:
    from click.testing import CliRunner

    from hdl_kgraph.cli.main import main

    db, _g = _build(tmp_path, fixtures_dir, "clocks/clock_gated.sv")
    result = CliRunner().invoke(main, ["query", "clock-domains", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert "    gated: g2 from g_and via gt_top.assign@45\n" in result.output
    assert "    gated: gclk_b from clk_b via gt_icg.assign@12\n" in result.output
