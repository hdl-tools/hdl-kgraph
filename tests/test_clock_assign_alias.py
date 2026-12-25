"""A clock copied by a plain continuous assign is one net (#198).

``assign a = b;`` — both sides bare identifiers, no operator, select or
condition — aliases ``a`` with ``b`` when either is on a clock path. Copies in
an ``if``/``case`` generate branch or an `` `ifdef `` alternative are not
followed; data copies never merge two data nets.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.graph.builder import build_graph
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.parser.tcl import SdcParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import (
    _assign_copies,
    clock_summary_sql,
    sdc_backed_clocks_sql,
)


def _graph(fixtures_dir: Path, *names: str):
    sv = SystemVerilogParser()
    return build_graph([sv.parse(Path(n), (fixtures_dir / n).read_text()) for n in names])


def _parse(text: str):
    return SystemVerilogParser().parse(Path("t.sv"), text)


def _domain_of(domains: list[clocks.ClockDomain], name: str) -> list[str]:
    """Header names of every domain *name* is an alias of."""
    return [d.clock_names[0] for d in domains if name in d.clock_names]


# --------------------------------------------------------------------------- #
# parser facts
# --------------------------------------------------------------------------- #
def test_parser_records_whole_net_copies_only() -> None:
    ir = _parse(
        "module m #(parameter P = 1)(input logic a, input logic [1:0] v, input logic e,\n"
        "  output logic b, output logic c, output logic d, output logic f, output logic g,\n"
        "  output logic h, output logic [1:0] k, output logic l);\n"
        "  wire w = a;\n"  # 4: decl init, plain
        "  assign b = (a);\n"  # 5: parentheses are transparent
        "  assign c = a & e;\n"  # 6: operator
        "  assign d = v[0];\n"  # 7: select on the rhs
        "  assign k[0] = a;\n"  # 8: select on the lhs
        "  assign {f, g} = v;\n"  # 9: concatenation
        "  assign h = e ? a : 1'b0;\n"  # 10: condition
        "  assign l = a, b = e;\n"  # 11: two copies in one statement
        "  if (P == 1) begin : g1\n"
        "    assign c = e;\n"  # 13: conditional generate
        "  end\n"
        "  for (genvar i = 0; i < 1; i++) begin : gl\n"
        "    assign d = e;\n"  # 16: loop generate: not conditional
        "  end\n"
        "endmodule\n"
    )
    facts = {
        n.name: (n.attrs.get("net_aliases"), n.attrs.get("cond_generate"))
        for n in ir.nodes
        if n.kind is NodeKind.PROCESS
    }
    assert facts == {
        "assign@4": ([["w", "a"]], None),
        "assign@5": ([["b", "a"]], None),
        "assign@6": (None, None),
        "assign@7": (None, None),
        "assign@8": (None, None),
        "assign@9": (None, None),
        "assign@10": (None, None),
        "assign@11": ([["l", "a"], ["b", "e"]], None),
        "assign@13": ([["c", "e"]], True),
        "assign@16": ([["d", "e"]], None),
    }


# --------------------------------------------------------------------------- #
# the issue's reproduction
# --------------------------------------------------------------------------- #
def test_reproduction_is_one_domain_without_suspects(fixtures_dir: Path) -> None:
    g = _graph(fixtures_dir, "clock_assign_alias.sv")
    domains = clocks.clock_domains(g)
    assert len(domains) == 1
    assert domains[0].min_confidence == 1.0
    assert not domains[0].collapsed
    assert clocks.cdc_suspects(g) == []


def test_reproduction_without_copy_facts_keeps_the_old_split(fixtures_dir: Path) -> None:
    """A pre-#198 IR has no ``net_aliases``: two domains, as before — the
    stale answer errs towards reporting a crossing, never hiding one."""
    g = _graph(fixtures_dir, "clock_assign_alias.sv")
    for _n, data in g.nodes(data=True):
        data["attrs"].pop("net_aliases", None)
    assert len(clocks.clock_domains(g)) == 2
    assert [s.signal_name for s in clocks.cdc_suspects(g)] == ["q"]


# --------------------------------------------------------------------------- #
# negatives
# --------------------------------------------------------------------------- #
def test_operator_select_generate_and_data_copies_do_not_alias(fixtures_dir: Path) -> None:
    g = _graph(fixtures_dir, "clock_assign_negative.sv")
    domains = clocks.clock_domains(g)
    # cn_top.clk, each derived clock on its own, and the bit of `clks` on u_data (#661).
    assert sorted(d.clock_names[0] for d in domains) == [
        "case_clk",
        "clk",
        "clks[1]",
        "gated",
        "gen_clk",
        "sel",
    ]
    for clock in ("gated", "sel", "gen_clk", "case_clk"):
        assert _domain_of(domains, clock) == [clock], clock
    suspects = {(s.signal_name, s.reader_domain) for s in clocks.cdc_suspects(g)}
    assert suspects == {
        ("x0", "gated"),
        ("x0", "sel"),
        ("x0", "gen_clk"),
        ("x0", "case_clk"),
        # The data copy is reported on the net its reader reads, not on x0:
        # data copies are never followed.
        ("data_cp", "clks[1]"),
    }


def test_stub_pll_generate_branch_keeps_core_clock_apart(fixtures_dir: Path) -> None:
    """The SoC shape: the stub's own passthrough is followed, the generate
    branch ``assign core_clk = pll_clk_w;`` is not."""
    g = _graph(fixtures_dir, "clock_assign_pll_stub.sv")
    view = clocks.clock_view(g)
    net = {
        g.nodes[n]["qualified_name"]: n
        for n, d in g.nodes(data=True)
        if d["kind"] in (NodeKind.PORT, NodeKind.SIGNAL)
    }
    assert view.find(net["ps_top.ref_clk_w"]) == view.find(net["ps_top.clk_i"])
    assert view.find(net["ps_top.ref_clk_o"]) == view.find(net["ps_top.clk_i"])
    assert view.find(net["ps_top.pll_clk_w"]) == view.find(net["ps_top.clk_i"])  # the stub
    assert view.find(net["ps_top.core_clk"]) != view.find(net["ps_top.clk_i"])
    assert len(clocks.clock_domains(g, view)) == 2
    assert [
        (s.signal_name, s.driver_instance, s.reader_instance) for s in clocks.cdc_suspects(g)
    ] == [("x", "ps_top.u_ref", "ps_top.u_core")]


def test_ifdef_alternative_copy_is_not_followed(tmp_path: Path, fixtures_dir: Path) -> None:
    """Both-branches mode (no defines) keeps both arms; only the selected
    ``else`` arm's copy aliases, so ``clk_a`` stays its own domain."""
    shutil.copy(fixtures_dir / "clock_assign_ifdef.sv", tmp_path / "t.sv")
    run_build(tmp_path)
    payload = json.loads(SqliteStore(default_db_path(tmp_path)).load_summary("clock_domains") or "")
    # Named after the alias-root: ``clk_sel`` joined ``clk_b`` (else it would
    # head its own domain), and ``clk_a`` did not (else one domain, no suspect).
    assert sorted(d["clock"] for d in payload["domains"]) == ["clk_a", "clk_b"]
    assert [s["signal_name"] for s in payload["cdc_suspects"]] == ["x"]


def test_parser_stamps_instances_in_conditional_generates() -> None:
    ir = _parse(
        "module m #(parameter P = 1)(input logic a);\n"
        "  leaf u_plain(.i(a));\n"
        "  if (P == 1) begin : g_if\n    leaf u_if(.i(a));\n  end\n"
        "  case (P)\n    1: begin : g_case leaf u_case(.i(a)); end\n    default: ;\n  endcase\n"
        "  for (genvar k = 0; k < 2; k++) begin : g_for\n    leaf u_for(.i(a));\n  end\n"
        "endmodule\n"
    )
    stamped = {
        n.name: n.attrs.get("cond_generate") for n in ir.nodes if n.kind is NodeKind.INSTANCE
    }
    assert stamped == {"u_plain": None, "u_if": True, "u_case": True, "u_for": None}


def _root(g, view: clocks.AliasView, qualified: str) -> str:
    (node,) = (n for n, d in g.nodes(data=True) if d["qualified_name"] == qualified)
    return view.find(node)


def test_copy_in_a_module_instantiated_only_in_a_generate_branch_is_not_followed(
    fixtures_dir: Path,
) -> None:
    """The SoC's stub PLL: its passthrough exists only in ``g_stub``, next to a
    real PLL in ``g_rnm``. The flop clocked by the PLL output stays apart from
    the reference, through a module (``gs_wire``) instantiated unconditionally
    *inside* the conditional one."""
    g = _graph(fixtures_dir, "clock_assign_cond_inst.sv")
    view = clocks.clock_view(g)
    assert _root(g, view, "gs_top.pll_clk") != _root(g, view, "gs_top.clk_i")
    assert len(clocks.clock_domains(g, view)) == 2
    assert [
        (s.signal_name, s.driver_instance, s.reader_instance) for s in clocks.cdc_suspects(g)
    ] == [("x", "gs_top.u_ref", "gs_top.u_core")]
    # Port bindings are still followed: the stub's ports alias the clkgen's.
    assert _root(g, view, "gs_stub.out_clk_o") == _root(g, view, "gs_top.pll_clk")


def test_the_same_passthrough_instantiated_unconditionally_is_followed(
    fixtures_dir: Path,
) -> None:
    g = _graph(fixtures_dir, "clock_assign_uncond_inst.sv")
    view = clocks.clock_view(g)
    assert _root(g, view, "gu_top.pll_clk") == _root(g, view, "gu_top.clk_i")
    assert len(clocks.clock_domains(g, view)) == 1
    assert clocks.cdc_suspects(g) == []


class _FakeHierarchy:
    """Just enough :class:`clocks.Hierarchy` for :class:`clocks._ConditionalUnits`."""

    def __init__(self, declares: dict[str, str], instantiates: dict[str, str], flagged: set[str]):
        self._declarer = declares  # child -> declaring unit
        self._inst = instantiates  # instance -> target unit
        self._flagged = flagged

    def declarers(self, ids):
        return {i: [self._declarer[i]] for i in ids if i in self._declarer}

    def instances_of(self, ids):
        out: dict[str, list[str]] = {}
        for inst, unit in sorted(self._inst.items()):
            if unit in ids:
                out.setdefault(unit, []).append(inst)
        return out

    def kinds(self, ids):
        return {i: "module" for i in ids if "." not in i}

    def conditional(self, ids):
        return set(ids) & self._flagged

    def scoped(self, ids):
        return set()

    def vhdl(self, ids):
        return set()

    def step_infos(self, ids):
        return {}


def test_conditional_units_climb_is_bounded() -> None:
    # T instantiates A in a generate branch, A instantiates B plainly, and R
    # instantiates itself.
    declares = {"T.u_a": "T", "A.u_b": "A", "R.u_r": "R", "A.p": "A"}
    units = clocks._ConditionalUnits(
        _FakeHierarchy(declares, {"T.u_a": "A", "A.u_b": "B", "R.u_r": "R"}, {"T.u_a"})
    )
    assert units.only_conditional("A") is True
    assert units.only_conditional("B") is True  # transitively, through A
    assert units.only_conditional("T") is False  # a top
    assert units.only_conditional("R") is False  # recursion: answered "unconditional"
    assert units.of_node("A.p") is True
    deep = {f"M{i}.u": f"M{i + 1}" for i in range(clocks.MAX_CONTEXT_DEPTH + 2)}
    chain = clocks._ConditionalUnits(
        _FakeHierarchy({k: k.split(".")[0] for k in deep}, deep, {"M0.u"})
    )
    assert chain.only_conditional("M1") is True
    # Too deep to climb back to the conditional instance: followed, as before.
    assert chain.only_conditional(f"M{clocks.MAX_CONTEXT_DEPTH + 2}") is False


# --------------------------------------------------------------------------- #
# per-instance expansion (#180) and collapse detection (#176)
# --------------------------------------------------------------------------- #
def test_assign_buffer_on_two_clocks_is_localised_per_instance(fixtures_dir: Path) -> None:
    g = _graph(fixtures_dir, "clock_assign_multi.sv")
    view = clocks.clock_view(g)
    assert view.contexts is not None and view.contexts.roots  # cm_buf was expanded
    assert view.collapses == {}
    domains = clocks.clock_domains(g, view)
    assert sorted(d.clock_names[0] for d in domains) == ["a", "b"]
    assert [(s.signal_name, s.driver_domain, s.reader_domain) for s in clocks.cdc_suspects(g)] == [
        ("x", "a", "b")
    ]


def test_copy_corroborates_but_is_not_a_formal_binding() -> None:
    """An output port assigned inside its module also has outside actuals; the
    assign must not count as one more actual of that formal (#176)."""
    pairs = [("sub.ref_o", "top.rc")]
    uf = clocks.alias_uf(pairs)
    taken = clocks.clock_copies(uf, [("sub.ref_o", "sub.w")], ["sub.w"])
    assert taken == [("sub.ref_o", "sub.w")]
    assert clocks.alias_collapses(pairs, uf, {uf.find("sub.w")}, taken) == {}


def test_clock_copies_follow_chains_only_from_a_clock() -> None:
    uf = clocks.alias_uf([])
    copies = [("a", "b"), ("clk", "a"), ("d1", "d0")]
    assert clocks.clock_copies(uf, copies, ["clk"]) == [("a", "b"), ("clk", "a")]
    assert uf.find("b") == uf.find("clk")
    assert uf.find("d1") != uf.find("d0")


# --------------------------------------------------------------------------- #
# confidence and SDC
# --------------------------------------------------------------------------- #
def test_domain_confidence_reflects_the_copy_evidence() -> None:
    """A copy through an implicit net (a 0.6 stub) caps the domain it joins."""
    g = build_graph(
        [
            _parse(
                "module m(input logic clk, input logic d, output logic q);\n"
                "  assign clk_imp = clk;\n"
                "  always_ff @(posedge clk_imp) q <= d;\n"
                "endmodule\n"
            )
        ]
    )
    (domain,) = clocks.clock_domains(g)
    assert set(domain.clock_names) == {"clk_imp"}
    assert domain.min_confidence == pytest.approx(0.6)


_GATED_BUF = (
    "module gated(input logic gclk, input logic altclk, input logic d, output logic q);\n"
    "  logic gbuf;\n"
    "  assign gbuf = gclk;\n"
    "  always @(posedge gbuf or posedge altclk) q <= d;\n"
    "endmodule\n"
)
_SDC = "create_clock -name gclk -period 5.0 [get_ports gclk]\n"


def test_sdc_create_clock_reaches_through_a_copy() -> None:
    g = build_graph([_parse(_GATED_BUF), SdcParser().parse(Path("c.sdc"), _SDC)])
    by_clock = {
        g.nodes[v]["name"]: (d["confidence"], d["attrs"].get("evidence"))
        for _u, v, d in g.edges(data=True)
        if d["kind"] is EdgeKind.CLOCKED_BY
    }
    assert by_clock["gbuf"] == (pytest.approx(1.0), clocks.SDC_CLOCK_EVIDENCE)
    assert by_clock["altclk"][0] == pytest.approx(0.4)


# --------------------------------------------------------------------------- #
# SQL parity of the pieces (the full payload is pinned in test_summaries_sql)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "names",
    [
        ["clock_assign_alias.sv"],
        ["clock_assign_negative.sv", "clock_assign_multi.sv", "clock_assign_pll_stub.sv"],
        ["clock_assign_cond_inst.sv", "clock_assign_uncond_inst.sv"],
    ],
    ids=lambda n: "+".join(n),
)
def test_sql_copies_and_aliases_match_the_graph(
    tmp_path: Path, fixtures_dir: Path, names: list[str]
) -> None:
    for name in names:
        shutil.copy(fixtures_dir / name, tmp_path / name)
    (tmp_path / "c.sdc").write_text("create_clock -name c -period 5 [get_ports clk]\n")
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    g, _f, _m = SqliteStore(db).load()
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        assert _assign_copies(conn) == (
            clocks.assign_copies(g),
            clocks.assign_copies(g, skipped=True),
        )
        assert clocks.assign_copies(g)
        backed = clocks.graph_sdc_backed_clocks(g)
        assert backed
        assert sdc_backed_clocks_sql(conn) == backed
        assert clock_summary_sql(conn) == summary.clock_summary(g)
    finally:
        conn.close()
