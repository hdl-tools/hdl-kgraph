"""Clock-domain / reset-tree / CDC tests (M5)."""

from pathlib import Path

import pytest

from hdl_kgraph.graph import clocks
from hdl_kgraph.graph.builder import build_graph
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.parser.vhdl import VhdlParser
from hdl_kgraph.schema import EdgeKind


@pytest.fixture(scope="module")
def graph(fixtures_dir: Path):
    sv = SystemVerilogParser()
    irs = [
        sv.parse(Path("two_clock_cdc.sv"), (fixtures_dir / "two_clock_cdc.sv").read_text()),
        VhdlParser().parse(Path("dataflow.vhd"), (fixtures_dir / "dataflow.vhd").read_text()),
    ]
    return build_graph(irs)


def _edges(g, kind):
    return [(u, v, d) for u, v, d in g.edges(data=True) if d["kind"] is kind]


def test_single_edge_sensitivity_is_definitive_clock(graph) -> None:
    edge = next(
        d
        for u, v, d in _edges(graph, EdgeKind.CLOCKED_BY)
        if u.endswith("two_clock_top.always@28") and v.endswith("two_clock_top.clk_b")
    )
    assert edge["confidence"] == 1.0
    assert edge["attrs"]["evidence"] == "sensitivity"
    assert edge["attrs"]["edge"] == "posedge"


def test_async_reset_from_sensitivity_at_full_confidence(graph) -> None:
    edge = next(
        d
        for u, v, d in _edges(graph, EdgeKind.RESETS)
        if u.endswith("two_clock_top.always@22") and v.endswith("two_clock_top.rst_n")
    )
    assert edge["confidence"] == 1.0
    assert edge["attrs"]["is_async"] is True


def test_vhdl_rising_edge_is_definitive_clock(graph) -> None:
    edge = next(d for u, v, d in _edges(graph, EdgeKind.CLOCKED_BY) if u.endswith("rtl.reg_p"))
    assert edge["confidence"] == 1.0
    assert edge["attrs"]["evidence"] == "edge_function"


def test_vhdl_reset_name_heuristic(graph) -> None:
    edge = next(d for u, v, d in _edges(graph, EdgeKind.RESETS) if u.endswith("rtl.reg_p"))
    assert edge["confidence"] == 0.4
    assert edge["attrs"]["evidence"] == "name"


def test_child_clock_port_aliases_with_top_clock(graph) -> None:
    domains = clocks.clock_domains(graph)
    sv_domains = [d for d in domains if any("clk" in n for n in d.clock_names)]
    # clk_a and clk_b only — cdc_child.clk merged into clk_b's domain.
    by_names = {tuple(d.clock_names) for d in sv_domains}
    assert ("clk", "clk_b") in by_names
    assert ("clk_a",) in by_names
    assert len([d for d in sv_domains if "clk_b" in d.clock_names]) == 1


def test_two_domains_and_exactly_one_cdc_suspect(graph) -> None:
    suspects = [s for s in clocks.cdc_suspects(graph) if s.signal_name == "data_a"]
    assert len(suspects) == 1
    suspect = suspects[0]
    assert suspect.driver_domain == "clk_a"
    assert suspect.reader_domain in ("clk_b", "clk")  # representative name
    assert suspect.confidence == 1.0
    # ...and nothing else in the fixture crosses domains.
    assert all(s.signal_name == "data_a" for s in clocks.cdc_suspects(graph))


def test_reset_tree_groups_by_net(graph) -> None:
    groups = clocks.reset_tree(graph)
    rst = next(g for g in groups if "rst_n" in g.reset_names and g.is_async)
    assert rst.process_ids  # the clk_a flop
    assert rst.min_confidence == 1.0


# --------------------------------------------------------------------------- #
# #176: multi-instance clock aliasing collapses distinct domains
# --------------------------------------------------------------------------- #
def _sv_graph(fixtures_dir: Path, *names: str):
    sv = SystemVerilogParser()
    return build_graph([sv.parse(Path(n), (fixtures_dir / n).read_text()) for n in names])


def _detected_collapses(g):
    """The #176 detector on the *name-level* aliasing, before #180's expansion."""
    pairs = clocks.alias_pairs(g)
    uf = clocks.alias_uf(pairs)
    roots = {uf.find(v) for _u, v, _d in _edges(g, EdgeKind.CLOCKED_BY)}
    return [site for sites in clocks.alias_collapses(pairs, uf, roots).values() for site in sites]


def test_swapped_instantiation_is_resolved_per_instance(fixtures_dir: Path) -> None:
    """The motivating bug (#176), now recovered (#180): one dual-clock module,
    two instances, actuals swapped. Analysed per instance, the two clocks are
    two domains again and each instance's internal crossing is reported with
    the instance path it occurs in.

    (Previously pinned: one merged domain, zero suspects, ``collapsed``.)
    """
    g = _sv_graph(fixtures_dir, "multi_instance_clock.sv")
    domains = clocks.clock_domains(g)

    assert [d.collapsed for d in domains] == [False, False]
    by_net = {g.nodes[d.clock_id]["name"]: d for d in domains}
    assert set(by_net) == {"s_clk_i", "m_clk_i"}
    # The resolved net leads; the per-instance formal names follow.
    assert by_net["s_clk_i"].clock_names == ["s_clk_i", "rd_clk_i", "wr_clk_i"]
    assert by_net["m_clk_i"].clock_names == ["m_clk_i", "rd_clk_i", "wr_clk_i"]

    suspects = clocks.cdc_suspects(g)
    got = {
        (s.signal_name, s.driver_domain, s.reader_domain, s.driver_instance, s.reader_instance)
        for s in suspects
    }
    assert got == {
        ("wr_q", "s_clk_i", "m_clk_i", "async_axi_fifo.u_fwd", "async_axi_fifo.u_fwd"),
        ("wr_q", "m_clk_i", "s_clk_i", "async_axi_fifo.u_rev", "async_axi_fifo.u_rev"),
    }
    # Suspect ids stay real graph nodes, never per-instance copies.
    assert all(s.signal_id in g and s.driver_id in g and s.reader_id in g for s in suspects)


def test_no_false_crossing_through_the_shared_data_ports(fixtures_dir: Path) -> None:
    """``a2b`` is written by u_fwd's read side and read by u_rev's write side —
    both on m_clk_i. Name-level aliasing of the shared ``d_i``/``q_o`` formals
    would make it look like a crossing; per-instance aliasing must not."""
    g = _sv_graph(fixtures_dir, "multi_instance_clock.sv")
    assert {s.signal_name for s in clocks.cdc_suspects(g)} == {"wr_q"}


def test_collapse_names_the_conflicting_nets(fixtures_dir: Path) -> None:
    """The #176 detector still finds the sites; they are what #180 expands."""
    g = _sv_graph(fixtures_dir, "multi_instance_clock.sv")
    sites = _detected_collapses(g)

    ports = {g.nodes[s.formal_id]["name"] for s in sites}
    assert ports == {"wr_clk_i", "rd_clk_i"}
    for site in sites:
        assert {g.nodes[n]["name"] for n in site.net_ids} == {"s_clk_i", "m_clk_i"}


def test_collapse_ignores_data_ports(fixtures_dir: Path) -> None:
    """`d_i`/`q_o` also bind two actuals; only clock-domain roots may be flagged.

    Without that gate the predicate fires on every data port of every multiply
    instantiated leaf — i.e. on every design.
    """
    g = _sv_graph(fixtures_dir, "multi_instance_clock.sv")
    flagged = {g.nodes[s.formal_id]["name"] for s in _detected_collapses(g)}
    assert flagged == {"wr_clk_i", "rd_clk_i"}
    assert not flagged & {"d_i", "q_o"}


def test_same_module_on_the_same_clock_has_no_false_crossing(fixtures_dir: Path) -> None:
    """Negative case (#180): `u_same` ties both sides of the dual-clock module to
    one clock, `u_cross` does not. Only u_cross may report a crossing; the
    single-clock leaf instantiated twice on one clock is not even a collapse."""
    g = _sv_graph(fixtures_dir, "multi_instance_same_clock.sv")
    assert not any(d.collapsed for d in clocks.clock_domains(g))

    suspects = clocks.cdc_suspects(g)
    assert [(s.signal_name, s.reader_instance) for s in suspects] == [
        ("wr_q", "same_clock_top.u_cross")
    ]
    assert (suspects[0].driver_domain, suspects[0].reader_domain) == ("a_clk", "b_clk")


def test_expansion_reaches_the_sub_hierarchy(fixtures_dir: Path) -> None:
    """The synchronizer inside the multi-clock FIFO takes its clock per path;
    the same synchronizer used at the top level keeps its real nodes."""
    g = _sv_graph(fixtures_dir, "multi_instance_nested.sv")
    domains = clocks.clock_domains(g)
    assert [d.collapsed for d in domains] == [False, False]
    a_clk = next(d for d in domains if "a_clk" in d.clock_names)
    assert a_clk.clock_names[0] == "a_clk"
    assert "clk" in a_clk.clock_names  # sync_2ff's formal, via u_ba.u_sync and u_top_sync

    got = {(s.driver_instance, s.reader_instance) for s in clocks.cdc_suspects(g)}
    assert got == {
        ("nested_top.u_ab", "nested_top.u_ab.u_sync"),
        ("nested_top.u_ba", "nested_top.u_ba.u_sync"),
    }


def test_unresolvable_collapse_stays_degraded(fixtures_dir: Path) -> None:
    """A recursive instantiation never bottoms out syntactically: the expansion
    hits its depth bound, and the collapse is reported rather than guessed."""
    from hdl_kgraph.graph.summary import clock_summary

    g = _sv_graph(fixtures_dir, "multi_instance_recursive.sv")
    payload = clock_summary(g)
    assert payload["cdc_analysis"] == "degraded"
    assert payload["instance_contexts"] == []
    assert {c["port"] for c in payload["alias_collapses"]} == {"rec_swap.lclk", "rec_swap.rclk"}


def test_one_unresolvable_root_does_not_cancel_the_others(fixtures_dir: Path) -> None:
    from hdl_kgraph.graph.summary import clock_summary

    g = _sv_graph(fixtures_dir, "multi_instance_recursive.sv", "multi_instance_clock.sv")
    payload = clock_summary(g)
    assert payload["cdc_analysis"] == "degraded"  # the recursive one remains
    assert {c["port"] for c in payload["alias_collapses"]} == {"rec_swap.lclk", "rec_swap.rclk"}
    assert [c["module"] for c in payload["instance_contexts"]] == ["cdc_gray_fifo"]
    assert payload["cdc_suspect_count"] == 2


def test_merge_across_testbench_tops_is_benign(fixtures_dir: Path) -> None:
    """Two testbenches drive one DUT from their own clocks: the formal binds
    distinct nets, but never two in one elaboration. No degradation, no
    per-testbench expansion — and the DUT's own crossing is still found."""
    from hdl_kgraph.graph.summary import clock_summary

    g = _sv_graph(fixtures_dir, "multi_top_same_dut.sv")
    assert {g.nodes[s.formal_id]["name"] for s in _detected_collapses(g)} == {
        "wr_clk_i",
        "rd_clk_i",
    }
    payload = clock_summary(g)
    assert payload["cdc_analysis"] == "complete"
    assert payload["alias_collapses"] == []
    assert payload["instance_contexts"] == []
    # Not per-instance, so the entry names no instance and no scope (#193).
    assert [
        (s["signal_name"], s.get("scope"), s["occurrence_count"], s["instances"])
        for s in payload["cdc_suspects"]
    ] == [("wr_q", None, 1, [])]


def test_testbench_tying_two_clock_formals_does_not_merge_the_top(fixtures_dir: Path) -> None:
    """#180: a testbench ties a DUT's two clock formals to one clock while the
    real top drives them from two. No single formal binds two nets of one
    top, but the testbench net chains the top's clocks into one root through
    the two formals. Judged per root, the site is harmful and resolved per
    instance: the top keeps two domains and its crossing."""
    from hdl_kgraph.graph.summary import clock_summary

    g = _sv_graph(fixtures_dir, "multi_top_tied_clocks.sv")
    payload = clock_summary(g)
    assert payload["cdc_analysis"] == "complete"
    assert payload["alias_collapses"] == []
    assert [d["qualified_name"] for d in payload["domains"]] == [
        "tb_tied_dut.clk_i",
        "tied_soc_top.core_clk",
        "tied_soc_top.cpu_core_clk",
    ]
    assert [(c["module"], c["instances"]) for c in payload["instance_contexts"]] == [
        ("tied_dut", ["tb_tied_dut.u_dut", "tied_soc_top.u_dut"])
    ]
    # The crossing is named by the DUT's own clock ports (#193): it occurs in
    # `tied_dut`, whichever top-level nets drive those ports.
    got = [
        (s["signal_name"], s["scope"], s["driver_domain"], s["reader_domain"], s["instances"])
        for s in payload["cdc_suspects"]
    ]
    assert got == [("a_q", "tied_dut", "core_clk_i", "cpu_clk_i", ["tied_soc_top.u_dut"])]


def test_over_budget_expansion_stays_degraded(
    fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hdl_kgraph.graph.summary import clock_summary

    monkeypatch.setattr(clocks, "MAX_CONTEXTS", 1)
    payload = clock_summary(_sv_graph(fixtures_dir, "multi_instance_clock.sv"))
    assert payload["cdc_analysis"] == "degraded"
    assert payload["cdc_suspect_count"] == 0
    assert payload["instance_contexts"] == []


class _DictHierarchy:
    """A :class:`clocks.Hierarchy` over literal edge lists, for unit tests."""

    def __init__(self, declares, instantiates):
        self._declares = declares
        self._inst = instantiates

    @staticmethod
    def _map(pairs, ids, outgoing):
        ids = set(ids)
        out: dict[str, set[str]] = {}
        for a, b in pairs:
            key, val = (a, b) if outgoing else (b, a)
            if key in ids:
                out.setdefault(key, set()).add(val)
        return {k: sorted(v) for k, v in out.items()}

    def declarers(self, ids):
        return self._map(self._declares, ids, outgoing=False)

    def children(self, ids):
        return self._map(self._declares, ids, outgoing=True)

    def implementers(self, ids):
        return {}

    def instances_of(self, ids):
        return self._map(self._inst, ids, outgoing=False)

    def targets(self, ids):
        return self._map(self._inst, ids, outgoing=True)

    def implemented(self, ids):
        return {}

    def kinds(self, ids):
        return {n: ("module" if n in {"M", "T"} else "instance") for n in ids}

    def conditional(self, ids):
        return set()

    def scoped(self, ids):
        return set()

    def vhdl(self, ids):
        return set()

    def step_infos(self, ids):
        return {}


def test_context_confidence_is_capped_by_its_bindings() -> None:
    """A per-instance domain rests on that instance's CONNECTS bindings, so a
    copy's CLOCKED_BY confidence can be no higher than they are."""
    declares = [("M", "M.wr"), ("M", "M.rd"), ("M", "M.p"), ("T", "T.u1"), ("T", "T.u2")]
    instantiates = [("T.u1", "M"), ("T.u2", "M")]
    bindings = [
        ("T.u1", "M.wr", "T.a", 1.0),
        ("T.u1", "M.rd", "T.b", 0.8),
        ("T.u2", "M.wr", "T.b", 1.0),
        ("T.u2", "M.rd", "T.a", 1.0),
    ]
    view = clocks.alias_view(
        bindings, [("M.p", "M.wr")], lambda: _DictHierarchy(declares, instantiates)
    )
    assert view.collapses == {}
    assert view.contexts is not None
    copies = list(view.expand_edges([("M.p", "M.wr", 1.0)], cap=True))
    assert [(view.find(d), c) for _s, d, c in copies] == [("T.a", 0.8), ("T.b", 1.0)]


def test_shared_leaf_across_parents_is_not_flagged(fixtures_dir: Path) -> None:
    """A leaf instantiated under two parents binds one formal to two distinct
    actuals — but both trace to one grandparent clock through single-actual
    bindings, so the merge is corroborated and must not be reported."""
    g = _sv_graph(fixtures_dir, "shared_leaf_clock.sv")
    assert [d.collapsed for d in clocks.clock_domains(g)] == [False]


def test_ordinary_hierarchy_is_not_flagged(graph) -> None:
    """The canonical fixture instantiates its child once: nothing to collapse."""
    assert not any(d.collapsed for d in clocks.clock_domains(graph))


def test_reset_groups_resolve_the_same_way(fixtures_dir: Path) -> None:
    """Resets alias through the same shared formals, so they collapse too —
    and are resolved per instance like clocks (#201, ``test_reset_tree.py``).

    The clock in this fixture is bound to the same actual by both instances,
    so it must stay unflagged — the marking is per net, not per module.
    """
    g = _sv_graph(fixtures_dir, "multi_instance_reset.sv")

    groups = clocks.reset_tree(g)
    assert [r.reset_names[0] for r in groups] == ["por_rst_n", "soft_rst_n"]
    assert [r.collapsed for r in groups] == [False, False]
    assert [d.collapsed for d in clocks.clock_domains(g)] == [False]


def test_ordinary_reset_tree_is_not_flagged(graph) -> None:
    assert not any(r.collapsed for r in clocks.reset_tree(graph))


def test_alias_collapses_detects_the_swapped_binding_cycle() -> None:
    """Swapped bindings make the formals and actuals a 4-cycle (K2,2).

    Neither formal is then a cut vertex, so an articulation-point test reports
    nothing here — the whole point of corroborating with single-actual edges.
    """
    pairs = [("F_wr", "clk_a"), ("F_rd", "clk_b"), ("F_wr", "clk_b"), ("F_rd", "clk_a")]
    uf = clocks.alias_uf(pairs)
    root = uf.find("F_wr")

    collapses = clocks.alias_collapses(pairs, uf, {root})

    assert {s.formal_id for s in collapses[root]} == {"F_wr", "F_rd"}
    assert collapses[root][0].net_ids == ("clk_a", "clk_b")


def test_alias_collapses_stays_silent_on_corroborated_and_single_bindings() -> None:
    # Same leaf, same actual net twice: nothing was aggregated.
    same = [("F", "clk"), ("F", "clk")]
    uf = clocks.alias_uf(same)
    assert clocks.alias_collapses(same, uf, {uf.find("F")}) == {}

    # The leaf's formal F binds two distinct actuals (the two parents' clock
    # ports), but each parent port is itself bound singly to one grandparent
    # clock — unaggregated evidence that they are the same net after all.
    corroborated = [("F", "pa_clk"), ("F", "pb_clk"), ("pa_clk", "top_clk"), ("pb_clk", "top_clk")]
    uf = clocks.alias_uf(corroborated)
    assert clocks.alias_collapses(corroborated, uf, {uf.find("F")}) == {}


def test_alias_collapses_respects_the_domain_root_gate() -> None:
    pairs = [("F", "a"), ("F", "b")]
    uf = clocks.alias_uf(pairs)
    assert clocks.alias_collapses(pairs, uf, set()) == {}  # not a clock root
    assert clocks.alias_collapses(pairs, uf, {uf.find("F")})  # is one


@pytest.mark.parametrize(
    "name",
    [
        "rst",
        "RST",
        "rst_n",
        "rstn",
        "reset",
        "resetn",
        "reset_b",
        "clr",
        "clear",
        "sys_rst",
        "cpu_rst_n",
    ],
)
def test_reset_name_re_matches_control_names(name: str) -> None:
    from hdl_kgraph.parser.base import RESET_NAME_RE

    assert RESET_NAME_RE.search(name), name


@pytest.mark.parametrize(
    "name", ["clear_count", "reset_value", "restart_addr", "cluster", "data", "rst_count"]
)
def test_reset_name_re_rejects_data_names(name: str) -> None:
    from hdl_kgraph.parser.base import RESET_NAME_RE
    from hdl_kgraph.parser.systemverilog import RESET_NAME_RE as SV_RESET_RE
    from hdl_kgraph.parser.vhdl import RESET_NAME_RE as VHDL_RESET_RE

    # The substring patterns used to misfire on these data names (#76). The
    # pattern now accepts trailing qualifiers so that `rst_n_i` reads as a
    # reset, but those qualifiers are a whitelist rather than `.*` — precisely
    # so these stay rejected. Both backends share one object, so they cannot
    # drift back apart.
    assert not RESET_NAME_RE.search(name), name
    assert SV_RESET_RE is RESET_NAME_RE
    assert VHDL_RESET_RE is RESET_NAME_RE


@pytest.mark.parametrize(
    "name,hit",
    [
        ("clk", True),
        ("clock", True),
        ("sys_clk", True),
        ("clk_b", True),
        ("clock_div", False),
        ("clk_enable", False),
        ("blockram", False),
    ],
)
def test_vhdl_clock_name_re(name: str, hit: bool) -> None:
    from hdl_kgraph.parser.vhdl import _CLOCK_NAME_RE

    assert bool(_CLOCK_NAME_RE.search(name)) is hit, name


def test_clock_summary_reports_where_each_domain_is_declared(fixtures_dir: Path) -> None:
    """Domains are keyed by alias-root but reported by *name*, and a design
    routinely has several unrelated nets called ``clk`` that were never aliased
    together. Without a declaring scope the payload shows several entries all
    headed ``"clk"`` with nothing to tell them apart — unusable to a reader and
    to an assistant."""
    from hdl_kgraph.graph.summary import clock_summary

    sv = SystemVerilogParser()
    names = ["two_clock_cdc.sv", "simple_counter.sv", "dataflow.sv"]
    graph = build_graph([sv.parse(Path(n), (fixtures_dir / n).read_text()) for n in names])
    domains = clock_summary(graph)["domains"]
    assert domains

    for domain in domains:
        assert set(domain) >= {"clock", "qualified_name", "file", "line"}
        # The scope must actually locate the net, not just be present.
        assert domain["file"] in names
        assert isinstance(domain["line"], int)
        assert domain["qualified_name"]

    # The property that matters: no two domains are indistinguishable.
    identities = [(d["qualified_name"], d["file"]) for d in domains]
    assert len(set(identities)) == len(identities), identities


def test_clock_summary_scope_survives_a_missing_node(fixtures_dir: Path) -> None:
    """A domain whose alias-root is absent from the graph must degrade to nulls
    rather than raise — the summary is precomputed at build time and must never
    be the thing that fails a build."""
    from hdl_kgraph.graph.summary import _domain_scope

    sv = SystemVerilogParser()
    graph = build_graph(
        [sv.parse(Path("two_clock_cdc.sv"), (fixtures_dir / "two_clock_cdc.sv").read_text())]
    )
    assert _domain_scope(graph, "no-such-node") == {
        "qualified_name": None,
        "file": None,
        "line": None,
    }
