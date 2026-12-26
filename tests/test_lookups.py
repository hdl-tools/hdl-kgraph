"""The whole-design analyses read the graph once, not once for each question (#793).

The numbers here count walks and lookups, not time: a design with more instances and
crossings must not walk the graph more often.
"""

from __future__ import annotations

import contextlib
from collections import Counter
from pathlib import Path
from typing import Any

import networkx as nx
import pytest

import hdl_kgraph.pipeline as pipeline
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.graph.bit_reach import BitReach
from hdl_kgraph.graph.cell_paths import graph_cell_paths
from hdl_kgraph.graph.lookups import edges_of, kept, unchanged
from hdl_kgraph.graph.summary import build_summaries
from hdl_kgraph.pipeline import run_build
from hdl_kgraph.schema import EdgeKind, Language, NodeKind

LEAF = """
module leaf(input logic ca, input logic cb, input logic [3:0] d, output logic [3:0] q);
  logic [3:0] a_q, mid, r1, r2, r3;
  always_ff @(posedge ca) a_q <= d;
  assign mid = a_q + 4'd1;
  always_ff @(posedge cb) q <= mid;
  always_ff @(posedge cb) r1 <= mid;
  always_ff @(posedge cb) r2 <= mid;
  always_ff @(posedge cb) r3 <= mid;
endmodule
"""


def _write(root: Path, leaves: int) -> None:
    """*leaves* instances, half of them with their clocks the other way round, and a
    false path to one of them."""
    nets = "".join(f"  logic [3:0] w{n};\n" for n in range(leaves + 1))
    insts = "".join(
        f"  leaf u{n}(.ca({'clk_a' if n % 2 else 'clk_b'}), .cb({'clk_b' if n % 2 else 'clk_a'}),"
        f" .d(w{n}), .q(w{n + 1}));\n"
        for n in range(leaves)
    )
    root.mkdir()
    (root / "top.sv").write_text(
        f"{LEAF}module top(input logic clk_a, input logic clk_b);\n{nets}{insts}endmodule\n"
    )
    (root / "top.sdc").write_text(
        "create_clock -name a -period 10 [get_ports clk_a]\n"
        "create_clock -name b -period 7 [get_ports clk_b]\n"
        "set_false_path -from [get_cells u0/a_q_reg*]\n"
        + "".join(
            f"set_false_path -from [get_pins u0/a_q_reg/Q] -to [get_pins u{n}/q_reg/D]\n"
            for n in range(leaves)
        )
    )


def _graph(root: Path, leaves: int, monkeypatch: pytest.MonkeyPatch) -> nx.MultiDiGraph:
    """The graph that a build hands to its analyses."""
    _write(root, leaves)
    held: list[nx.MultiDiGraph] = []

    def keep(graph: nx.MultiDiGraph, *args: Any) -> dict[str, dict[str, Any]]:
        held.append(graph)
        return build_summaries(graph, *args)

    with monkeypatch.context() as patch:
        patch.setattr(pipeline, "build_summaries", keep)
        run_build(root)
    return held[0]


class _Walks:
    """The edge view of a graph, which counts the walks over all of it."""

    def __init__(self, view: Any) -> None:
        self._view, self.count = view, 0

    def __call__(self, nbunch: Any = None, *args: Any, **kwargs: Any) -> Any:
        self.count += nbunch is None
        return self._view(nbunch, *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._view, name)


def _walks(graph: nx.MultiDiGraph) -> int:
    walks = _Walks(graph.edges)
    graph.__dict__["edges"] = walks
    build_summaries(graph)
    del graph.__dict__["edges"]
    return walks.count


# -- what the build asks ------------------------------------------------------ #
def test_a_build_walks_the_edges_a_few_times_however_large_the_design(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    small = _walks(_graph(tmp_path / "small", 2, monkeypatch))
    large = _walks(_graph(tmp_path / "large", 12, monkeypatch))
    assert small == large
    assert large <= 10  # 81 without the lookups


def test_the_ports_of_a_module_are_listed_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = _graph(tmp_path / "d", 12, monkeypatch)
    leaf = next(n for n, d in graph.nodes(data=True) if d["qualified_name"] == "leaf")
    real, asked = graph.out_edges, Counter[str]()

    class Out:
        def __call__(self, nbunch: Any = None, *args: Any, **kwargs: Any) -> Any:
            asked[str(nbunch)] += 1
            return real(nbunch, *args, **kwargs)

    graph.__dict__["out_edges"] = Out()
    build_summaries(graph)
    del graph.__dict__["out_edges"]
    # One look for its ports, however many instances and connections there are, and a
    # few by the readers of modules.
    assert 1 <= asked[leaf] <= 4


def test_a_false_path_is_compared_with_the_copies_of_a_net_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = _graph(tmp_path / "d", 12, monkeypatch)
    asked: Counter[Any] = Counter()
    real = clocks.SdcObjects._chains

    def chains(self: Any, starts: Any, path: Any) -> Any:
        asked[id(self), tuple(starts), tuple(path)] += 1
        held.append(self)  # so that no id is used twice
        return real(self, starts, path)

    held: list[Any] = []
    monkeypatch.setattr(clocks.SdcObjects, "_chains", chains)
    build_summaries(graph)
    assert asked
    assert max(asked.values()) <= 3


def test_a_step_back_through_logic_is_worked_out_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = _graph(tmp_path / "d", 6, monkeypatch)
    asked: Counter[Any] = Counter()
    held: list[Any] = []
    real = BitReach._demands

    def demands(self: Any, proc: str, *args: Any, **kwargs: Any) -> Any:
        if args and args[0] is None:  # everything that a process without a clock reads
            asked[id(self), proc] += 1
            held.append(self)
        return real(self, proc, *args, **kwargs)

    monkeypatch.setattr(BitReach, "_demands", demands)
    build_summaries(graph)
    assert asked
    # Once for each part of the net that is asked for: a bit, or all of it.
    assert max(asked.values()) <= 2


def test_the_summaries_are_the_same_with_nothing_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = _graph(tmp_path / "d", 5, monkeypatch)
    found = build_summaries(graph)
    assert found["clock_domains"]["cdc_suspects"]
    monkeypatch.setattr(summary, "unchanged", lambda g: contextlib.nullcontext())
    assert build_summaries(graph) == found


# -- the lookups -------------------------------------------------------------- #
def _small() -> nx.MultiDiGraph:
    g = nx.MultiDiGraph()
    for name, kind in (
        ("m1", NodeKind.MODULE),
        ("m2", NodeKind.MODULE),
        ("u", NodeKind.INSTANCE),
        ("v", NodeKind.INSTANCE),
        ("p1", NodeKind.PORT),
        ("p2", NodeKind.PORT),
        ("s", NodeKind.SIGNAL),
    ):
        text = {"p1": "p", "p2": "p", "s": "p"}.get(name, name)
        g.add_node(name, kind=kind, name=text, language=Language.SYSTEMVERILOG, attrs={})
    for src, dst, kind in (
        ("v", "m1", EdgeKind.INSTANTIATES),
        ("m2", "p2", EdgeKind.DECLARES),
        ("u", "m2", EdgeKind.INSTANTIATES),
        ("u", "m1", EdgeKind.INSTANTIATES),
        ("m1", "p1", EdgeKind.DECLARES),
        ("m1", "s", EdgeKind.DECLARES),
    ):
        g.add_edge(src, dst, kind=kind, attrs={}, confidence=1.0)
    return g


KINDS = (EdgeKind.INSTANTIATES, EdgeKind.DECLARES)


@pytest.mark.parametrize("kinds", [KINDS, KINDS[::-1], KINDS[:1], (EdgeKind.READS,), ()])
def test_the_edges_come_in_the_same_order(kinds: tuple[EdgeKind, ...]) -> None:
    g = _small()
    plain = edges_of(g, *kinds)
    with unchanged(g):
        assert edges_of(g, *kinds) == plain
        edges_of(g, *kinds).clear()  # a caller's list is its own
        assert edges_of(g, *kinds) == plain


def test_an_instance_of_two_candidate_modules_has_the_ports_of_both() -> None:
    g = _small()
    asked = [("u", "p"), ("v", "p"), ("u", "none"), ("s", "p")]
    plain = [clocks._formal_ports(g, *each) for each in asked]
    assert plain[0] == ["p2", "p1"]
    with unchanged(g):
        assert [clocks._formal_ports(g, *each) for each in asked] == plain


def test_the_hierarchy_answers_the_same() -> None:
    g = _small()
    ids = ["m1", "m2", "u", "p1", "gone"]
    names = ("declarers", "children", "instances_of", "targets", "implemented", "implementers")
    plain = [getattr(clocks.GraphHierarchy(g), name)(ids) for name in names]
    with unchanged(g):
        assert [getattr(clocks.GraphHierarchy(g), name)(ids) for name in names] == plain


def test_a_changed_graph_is_read_again_afterwards() -> None:
    g = _small()
    with unchanged(g):
        assert len(edges_of(g, EdgeKind.READS)) == 0
        first = graph_cell_paths(g)
        assert graph_cell_paths(g) is first
    g.add_edge("u", "s", kind=EdgeKind.READS, attrs={}, confidence=1.0)
    assert len(edges_of(g, EdgeKind.READS)) == 1
    with unchanged(g):
        assert len(edges_of(g, EdgeKind.READS)) == 1
        assert graph_cell_paths(g) is not first


def test_nothing_is_kept_for_a_view_of_the_graph_or_after_an_error() -> None:
    g = _small()
    view = nx.restricted_view(g, ["m2"], [])
    with unchanged(g):
        with unchanged(g):  # the same graph again: one memory
            held = kept(g)
        assert held is not None and kept(g) is held
        assert kept(view) is None
        assert len(edges_of(view, EdgeKind.INSTANTIATES)) == 2
    with pytest.raises(ValueError), unchanged(g):
        raise ValueError
    assert kept(g) is None


def test_a_graph_that_changes_meanwhile_is_an_error() -> None:
    g = _small()
    with pytest.raises(AssertionError, match="the graph has changed"), unchanged(g):
        g.add_node("new")
