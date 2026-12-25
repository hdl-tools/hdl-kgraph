"""CDC: port actuals that select bits of a net (``.q_o(x[s])``, #224).

A constant or genvar bit/part-select actual is a directed link from the
formal to the net (or back, for an input): a generate loop of synchronizers
writing ``x[s]`` drives ``x`` in the destination domain. A dynamic select is
an expression, followed since #520, and a bit of a clock bus never merges clocks. The fixtures live
in ``fixtures/bitselect/`` so the shared fixture corpus keeps its CDC list.
"""

from __future__ import annotations

from pathlib import Path

from hdl_kgraph.graph import clocks
from hdl_kgraph.graph.builder import build_graph
from hdl_kgraph.graph.synchronizers import Synchronizer, is_unsynchronized
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.schema import EdgeKind, NodeKind

N_FLOP = Synchronizer("n_flop", 2, 1.0, "structure")
FIFO = Synchronizer("async_fifo", None, 1.0, "structure")


def _graph(fixtures_dir: Path, *names: str):  # type: ignore[no-untyped-def]
    irs = [
        SystemVerilogParser().parse(Path(name), (fixtures_dir / "bitselect" / name).read_text())
        for name in names
    ]
    return build_graph(irs)


def _rows(fixtures_dir: Path, *names: str) -> list[tuple[str, str, str, str, str, str]]:
    """``(signal, driver, reader, driver domain, reader domain, verdict)``."""
    out = []
    for s in clocks.cdc_suspects(_graph(fixtures_dir, *names)):
        verdict = (
            s.synchronizer.kind
            if s.synchronizer is not None
            else f"none:{s.unsynchronized.reason if s.unsynchronized else '?'}"
        )
        out.append(
            (
                s.signal_id.rsplit("::", 1)[-1],
                s.driver_id.rsplit("::", 1)[-1],
                s.reader_id.rsplit("::", 1)[-1],
                s.driver_domain,
                s.reader_domain,
                verdict,
            )
        )
    return out


def _selects(g) -> dict[str, str | None]:  # type: ignore[no-untyped-def]
    """expr_text -> ``select`` stamp of the derived edge onto the base net."""
    out: dict[str, str | None] = {}
    for _u, v, d in g.edges(data=True):
        attrs = d["attrs"]
        if d["kind"] in (EdgeKind.READS, EdgeKind.DRIVES) and attrs.get("derived") == "connects":
            if g.nodes[v]["attrs"].get("unresolved"):
                continue
            out[str(attrs["expr_text"])] = attrs.get("select")
    return out


def test_parser_records_loop_genvars_on_connections(fixtures_dir: Path) -> None:
    text = (fixtures_dir / "bitselect" / "bitsel_sync.sv").read_text()
    ir = SystemVerilogParser().parse(Path("bitsel_sync.sv"), text)
    got = {
        str(r.attrs.get("expr_text")): r.attrs.get("genvars")
        for r in ir.unresolved_refs
        if r.edge_kind is EdgeKind.CONNECTS
    }
    assert got["x[s]"] == ["s"]
    assert got["src_q[s]"] == ["s"]
    assert got["y[i*W +: W]"] == ["i"]
    assert got["z[1:0]"] is None  # outside any generate loop
    assert got["clk_b"] is None


def test_static_selects_are_stamped_dynamic_ones_are_not(fixtures_dir: Path) -> None:
    got = _selects(_graph(fixtures_dir, "bitsel_sync.sv", "bitsel_dynamic.sv"))
    for expr in ("x[s]", "src_q[s]", "y[i*W +: W]", "src_q[i*W +: W]", "z[1:0]", "src_q[0]"):
        assert got[expr] == "static", expr
    assert got["clk_bus[0]"] == "static"  # stamped; the clock guard drops the link
    assert got["x[sel_q]"] is None  # a run-time index
    assert got["clk_b"] is None  # a whole net is an alias, not a link


def test_generate_loop_of_synchronizers_drives_the_bus(fixtures_dir: Path) -> None:
    rows = _rows(fixtures_dir, "bitsel_sync.sv")
    # Each bit's crossing into the synchronizer is seen, and they are a bus (#570).
    into = [r for r in rows if r[0] == "port:bs_sync.d_i" and r[1] == "process:bs_top.always@26"]
    assert [(r[3], r[4], r[5]) for r in into] == [("clk_a", "clk_b", "multi_bit_n_flop")]
    # x is in clk_b: its clk_b reader crosses nothing ...
    assert not [r for r in rows if r[2] == "process:bs_top.always@33"]
    # ... and logic of x read in clk_c is a clk_b crossing launched by the
    # synchronizers' output flop.
    any_c = [r for r in rows if r[0] == "signal:bs_top.x_any"]
    assert any_c == [
        (
            "signal:bs_top.x_any",
            "process:bs_sync.always@14",
            "process:bs_top.always@35",
            "clk_b",
            "clk_c",
            "none:logic_before_sync",
        )
    ]


def test_part_selects_and_constant_selects(fixtures_dir: Path) -> None:
    rows = _rows(fixtures_dir, "bitsel_sync.sv")
    for net in ("signal:bs_part.y", "signal:bs_part.z"):
        assert [(r[1], r[3], r[4]) for r in rows if r[0] == net] == [
            ("process:bs_sync.always@14", "clk_b", "clk_c")
        ], net
    into = [r for r in rows if r[0] == "port:bs_sync.d_i" and r[1] == "process:bs_part.always@43"]
    # One for each of its two instances (#656), which take different bits (#570).
    assert [r[5] for r in into] == ["multi_bit_n_flop", "multi_bit_n_flop"]


def test_a_bus_is_synchronized_only_if_every_driver_is(fixtures_dir: Path) -> None:
    """bs_mixed: x[0] from a synchronizer, x[1] from a raw clk_a register. The
    clk_b reader of x still sees the clk_a driver, unsynchronized."""
    rows = [r for r in _rows(fixtures_dir, "bitsel_sync.sv") if r[0] == "signal:bs_mixed.x"]
    assert [(r[1], r[3], r[4]) for r in rows] == [("process:bs_mixed.always@57", "clk_a", "clk_b")]
    assert rows[0][5].startswith("none:")


def test_links_never_join_the_nets_of_two_parents(fixtures_dir: Path) -> None:
    """bs_sync is shared (not expanded) by three parents: each parent's bus is
    driven by the synchronizer, never by another parent's registers."""
    for r in _rows(fixtures_dir, "bitsel_sync.sv"):
        module = r[0].split(":", 1)[1].split(".")[0]
        if module in ("bs_top", "bs_part"):
            assert r[1].split(":", 1)[1].startswith(("bs_sync.", f"{module}.")), r


def test_per_instance_expansion_keeps_each_loop_on_its_bus(fixtures_dir: Path) -> None:
    rows = _rows(fixtures_dir, "bitsel_expand.sv")
    x = [(r[3], r[4]) for r in rows if r[0] == "signal:bs_expand.x"]
    w = [(r[3], r[4]) for r in rows if r[0] == "signal:bs_expand.w"]
    assert x == [("clk_b", "clk_c")]  # xc reads x in clk_c; xb (clk_b) crosses nothing
    assert w == [("clk_c", "clk_b")]
    into = sorted((r[4], r[5]) for r in rows if r[0] == "port:bs_xsync.d_i")
    # Both loops hand all of `src_q` on (#570).
    assert into == [("clk_b", "multi_bit_n_flop"), ("clk_c", "multi_bit_n_flop")]


def test_dynamic_select_is_followed_as_logic(fixtures_dir: Path) -> None:
    """#520: whichever bit ``x[sel_q]`` is, ``x`` is launched by the synchronizer."""
    rows = _rows(fixtures_dir, "bitsel_dynamic.sv")
    assert [r[3:] for r in rows if r[0] == "signal:bs_dyn.x"] == [
        ("clk_b", "clk_c", "none:logic_before_sync")
    ]
    assert [r[5] for r in rows if r[0] == "port:bs_dyn_sync.d_i"] == ["n_flop"]


def test_clock_bus_bits_do_not_merge_clocks(fixtures_dir: Path) -> None:
    g = _graph(fixtures_dir, "bitsel_dynamic.sv")
    rows = [r for r in _rows(fixtures_dir, "bitsel_dynamic.sv") if r[0] == "port:bs_leaf_rx.d"]
    assert [(r[1], r[2]) for r in rows] == [
        ("process:bs_leaf_tx.always@30", "process:bs_leaf_rx.always@34")
    ]
    view = clocks.clock_view(g)
    assert not [link for link in view.links if "clk" in link[1].rsplit(".", 1)[-1]]


def test_combined_read_data_of_two_fifos(fixtures_dir: Path) -> None:
    rows = _rows(fixtures_dir, "bitsel_two_fifos.sv")
    both = [r for r in rows if r[0] == "signal:bs_two_fifos.both"]
    assert [r[5] for r in both] == ["async_fifo"]  # was logic_before_sync
    suspects = clocks.cdc_suspects(_graph(fixtures_dir, "bitsel_two_fifos.sv"))
    assert not [s for s in suspects if is_unsynchronized(s.synchronizer) or s.synchronizer is None]
    assert {s.synchronizer for s in suspects if "rdata" in s.signal_id} == {FIFO}
    assert N_FLOP not in {s.synchronizer for s in suspects}


def test_assignments_refute_a_process_grained_launch(fixtures_dir: Path) -> None:
    """The bridge hands every read domain to every driven net of a process; the
    assignment facts drop the net no assignment links to the other domain and
    name the register that does launch a net (an AXI crossbar's `awvalid`
    beside its `wdata`, once bit-select links expose the FIFOs' data)."""
    rows = {r[0]: r for r in _rows(fixtures_dir, "bitsel_refine.sv")}
    assert "signal:br_refine.out_ctl" not in rows  # assigned from st_q alone
    assert rows["signal:br_refine.out_dat"][1] == "process:br_refine.always@16"  # a_q
    assert rows["signal:br_refine.out_c"][1] == "process:br_refine.always@19"  # c_q


def test_refinement_keeps_a_crossing_without_facts(fixtures_dir: Path) -> None:
    """A process without assignment facts (a stale IR, VHDL) proves nothing."""
    g = _graph(fixtures_dir, "bitsel_refine.sv")
    for _n, data in g.nodes(data=True):
        if data["kind"] is NodeKind.PROCESS and "out_ctl" in str(data["attrs"].get("assigns")):
            del data["attrs"]["assigns"]
    signals = {s.signal_id.rsplit("::", 1)[-1] for s in clocks.cdc_suspects(g)}
    assert "signal:br_refine.out_ctl" in signals
