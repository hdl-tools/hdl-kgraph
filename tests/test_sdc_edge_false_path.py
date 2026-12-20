"""``set_false_path -rise_to`` / ``-fall_to`` / ``-rise_from`` / ``-fall_from``
/ ``-rise_through`` / ``-fall_through`` (#297).

An object named only through the ``-rise_*`` options of one role (or only
through the ``-fall_*`` ones) is covered for one edge: the other is still
timed, so that false path alone waives nothing, in the CDC report and the
RDC view, and a clock named that way is no clock-level declaration (no
``declared_async``). False paths that together cover both edges waive it
like a plain option: a ``-rise_to`` and a ``-fall_to`` on the same object,
in one command or two. Each one-edge command is named in the #280 warning.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.parser.tcl import SdcParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_edge_false_path"
_CLOCKS = (
    "create_clock -name ca -period 10.0 [get_ports clk_a]\n"
    "create_clock -name cb -period 7.0 [get_ports clk_b]\n"
)
_B = clocks.BOTH_EDGES
_R = frozenset({"rise"})
_F = frozenset({"fall"})
_C = clocks.BOTH_CHECKS


def _built(tmp_path: Path, files: dict[str, str]) -> dict[str, Any]:
    """The clock payload of *files*, checked NetworkX == stored == SQL."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    run_build(tmp_path, options=BuildOptions())
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload


def _listed(payload: dict[str, Any]) -> dict[str, bool]:
    """signal -> ``declared_async`` of the listed CDC suspects."""
    return {e["signal_name"]: e.get("declared_async", False) for e in payload["cdc_suspects"]}


def _edge(tmp_path: Path, fixtures_dir: Path, sdc: str) -> dict[str, Any]:
    sv = (fixtures_dir / _DIR / "edge.sv").read_text()
    return _built(tmp_path, {"edge.sv": sv, "c.sdc": _CLOCKS + sdc})


@pytest.mark.parametrize(
    ("sdc", "listed"),
    [
        # The issue's rows.
        ("", {"x": False}),
        ("set_false_path -to [get_ports x]\n", {}),
        ("set_false_path -rise_to [get_ports x]\n", {"x": False}),
        ("set_false_path -fall_to [get_ports x]\n", {"x": False}),
        # Both edges: in two commands, in one, or with a plain option.
        ("set_false_path -rise_to [get_ports x]\nset_false_path -fall_to [get_ports x]\n", {}),
        ("set_false_path -rise_to [get_ports x] -fall_to [get_ports x]\n", {}),
        ("set_false_path -rise_to [get_ports x]\nset_false_path -to [get_ports x]\n", {}),
        # Two rising edges are still one edge.
        (
            "set_false_path -rise_to [get_ports x]\nset_false_path -rise_to [get_ports x]\n",
            {"x": False},
        ),
        # A one-edge object of another role restricts the whole command:
        # x is covered only for paths launched on a_q's rising edge. (Through
        # x, the crossing net: since #314 a -to object is where the path is
        # captured, which x is not.)
        ("set_false_path -rise_from [get_nets a_q] -through [get_ports x]\n", {"x": False}),
        (
            "set_false_path -rise_from [get_nets a_q] -through [get_ports x]\n"
            "set_false_path -fall_from [get_nets a_q] -through [get_ports x]\n",
            {},
        ),
        ("set_false_path -rise_through [get_ports x]\n", {"x": False}),
        ("set_false_path -rise_through [get_ports x]\nset_false_path -fall_through x\n", {}),
    ],
    ids=[
        "none",
        "to",
        "rise-to",
        "fall-to",
        "rise-to-fall-to",
        "one-command",
        "rise-to-to",
        "rise-to-twice",
        "rise-from-to",
        "rise-from-fall-from-to",
        "rise-through",
        "rise-through-fall-through",
    ],
)
def test_one_edge_false_paths(
    tmp_path: Path, fixtures_dir: Path, sdc: str, listed: dict[str, bool]
) -> None:
    assert _listed(_edge(tmp_path, fixtures_dir, sdc)) == listed


def test_fixture_one_and_both_edges(tmp_path: Path, fixtures_dir: Path) -> None:
    sv = (fixtures_dir / _DIR / "edge.sv").read_text()
    one = _built(
        tmp_path / "one",
        {"edge.sv": sv, "c.sdc": (fixtures_dir / _DIR / "one_edge.sdc").read_text()},
    )
    assert _listed(one) == {"x": False}
    both = _built(
        tmp_path / "both",
        {"edge.sv": sv, "c.sdc": (fixtures_dir / _DIR / "both_edges.sdc").read_text()},
    )
    assert _listed(both) == {}
    assert both["cdc_suppressed_count"] == 1


@pytest.mark.parametrize(
    ("sdc", "listed"),
    [
        # A clock named only by -rise_from: no clock-level declaration.
        (
            "set_false_path -rise_from [get_clocks ca] -to [get_clocks cb]\n",
            {"a_q": False, "b_q": False, "c_q": False},
        ),
        (
            "set_false_path -from [get_clocks ca] -fall_to [get_clocks cb]\n",
            {"a_q": False, "b_q": False, "c_q": False},
        ),
        # Both launch edges: a declaration.
        (
            "set_false_path -rise_from [get_clocks ca] -to [get_clocks cb]\n"
            "set_false_path -fall_from [get_clocks ca] -to [get_clocks cb]\n",
            {"a_q": True, "b_q": True, "c_q": True},
        ),
        # rise->rise and fall->fall leave rise->fall and fall->rise timed.
        (
            "set_false_path -rise_from [get_clocks ca] -rise_to [get_clocks cb]\n"
            "set_false_path -fall_from [get_clocks ca] -fall_to [get_clocks cb]\n",
            {"a_q": False, "b_q": False, "c_q": False},
        ),
    ],
    ids=["rise-from-clock", "fall-to-clock", "both-from-clock", "diagonal"],
)
def test_one_edge_clock_false_paths(
    tmp_path: Path, fixtures_dir: Path, sdc: str, listed: dict[str, bool]
) -> None:
    sv = (fixtures_dir / "sdc_half_false_path" / "hfp.sv").read_text()
    assert _listed(_built(tmp_path, {"hfp.sv": sv, "c.sdc": _CLOCKS + sdc})) == listed


def test_fixture_clocks(tmp_path: Path, fixtures_dir: Path) -> None:
    files = {
        "hfp.sv": (fixtures_dir / "sdc_half_false_path" / "hfp.sv").read_text(),
        "c.sdc": (fixtures_dir / _DIR / "clocks.sdc").read_text(),
    }
    payload = _built(tmp_path, files)
    assert _listed(payload) == {"b_q": False, "c_q": False}
    assert payload["cdc_suppressed_count"] == 1


def test_rdc_one_edge_clock_false_path(tmp_path: Path, fixtures_dir: Path) -> None:
    """A -fall_from clock false path does not mark the clk_c -> clk_d
    reset-domain crossing ``declared_async``; the clock groups still do."""
    files = {
        "sdc_top.sv": (fixtures_dir / "rdc_sync" / "sdc_top.sv").read_text(),
        "c.sdc": (fixtures_dir / _DIR / "rdc_edge.sdc").read_text(),
    }
    plain, marked = _built(tmp_path, files)["rdc_crossings"]
    assert "declared_async" not in plain
    assert plain["reset_domains"] == ["clk_c", "clk_d", "clk_f"]
    assert marked["declared_async"] is True
    assert marked["reset_domains"] == ["clk_b"]


_RESET = """
module t(input logic clk_a, clk_b, req, m1, input logic [7:0] d, output logic [7:0] q);
  logic soft_q, w1, core_rst_n;
  always_ff @(posedge clk_a) soft_q <= req;
  assign w1 = soft_q & m1;
  assign core_rst_n = w1 & req;
  always_ff @(posedge clk_b) if (!core_rst_n) q <= 0; else q <= d;
endmodule
"""


def test_rdc_one_edge_reset_false_path(tmp_path: Path) -> None:
    """A -rise_to false path on the reset net suppresses no RDC crossing;
    with a -fall_to it does."""
    one = _built(
        tmp_path / "one",
        {"t.sv": _RESET, "t.sdc": "set_false_path -rise_to [get_nets core_rst_n]\n"},
    )
    assert len(one["rdc_crossings"]) == 1
    assert "rdc_suppressed_count" not in one
    both = _built(
        tmp_path / "both",
        {
            "t.sv": _RESET,
            "t.sdc": "set_false_path -rise_to [get_nets core_rst_n]\n"
            "set_false_path -fall_to [get_nets core_rst_n]\n",
        },
    )
    assert "rdc_crossings" not in both
    assert both["rdc_suppressed_count"] == 1


def test_parser_stores_one_edge_objects_and_warns() -> None:
    ir = SdcParser().parse(
        Path("c.sdc"),
        "set_false_path -rise_to [get_ports x]\n"
        "set_false_path -rise_to [get_ports y] -fall_to [get_ports y]\n"
        "set_false_path -rise_from [get_clocks ca] -fall_through [get_nets n] -to z\n"
        "set_false_path -to [get_ports x]\n"
        "set_multicycle_path 2 -rise_to [get_ports x]\n",
    )
    fps = [n.attrs for n in ir.nodes if n.attrs.get("set_type") == "false_path"]
    assert fps[0] == {"set_type": "false_path", "to": ["x"], "rise_to": ["x"]}
    assert fps[1] == {
        "set_type": "false_path",
        "to": ["y", "y"],
        "rise_to": ["y"],
        "fall_to": ["y"],
    }
    assert fps[2]["through"] == ["n"]  # -fall_through is read (#297)
    assert fps[2]["fall_through"] == ["n"]
    assert fps[2]["rise_from"] == ["ca"]
    assert "rise_to" not in fps[3]  # a plain false path stores what it did
    through = [
        r.target_name for r in ir.unresolved_refs if (r.attrs or {}).get("role") == "through"
    ]
    assert through == ["n"]
    # Only the multicycle path is no false path; line 1 is covered by the
    # plain -to of line 4 (#305), so only line 3 warns.
    assert ir.warnings == [
        "c.sdc: 1 set_false_path command(s) with only one of -setup/-hold or -rise/-fall, "
        "or with an object named only by -rise_* or only by -fall_* options (line 3); "
        "the other check, transition or edge is still timed, so they waive no crossing "
        "(false paths on the same objects that together cover both do)"
    ]


def test_object_edges_and_cover() -> None:
    attrs = {"set_type": "false_path", "to": ["x", "y", "y"], "rise_to": ["x", "y"]}
    assert clocks.object_edges(attrs, "to", "x") == _R
    assert clocks.object_edges(attrs, "to", "y") == _B  # also named by -to
    assert clocks.object_edges(attrs, "from", "x") == _B
    assert clocks.edge_pattern(attrs, ("to", "x")) == (_B, _B, _R, _C, _B)
    # Another role's one-edge objects restrict the command.
    fp = {"set_type": "false_path", "from": ["a"], "fall_from": ["a"], "to": ["x"]}
    assert clocks.edge_pattern(fp, ("to", "x")) == (_F, _B, _B, _C, _B)
    assert clocks.covers_both_edges([clocks.FULL_EDGES])
    assert not clocks.covers_both_edges([(_B, _B, _R, _C, _B)])
    assert clocks.covers_both_edges([(_B, _B, _R, _C, _B), (_B, _B, _F, _C, _B)])
    assert not clocks.covers_both_edges([(_R, _B, _R, _C, _B), (_F, _B, _F, _C, _B)])
    cover: clocks.EdgeCover[str] = clocks.EdgeCover()
    cover.add(["n1", "n2"], (_B, _R, _B, _C, _B))
    cover.add(["n1"], (_B, _F, _B, _C, _B))
    cover.add(["n3"], clocks.FULL_EDGES)
    assert cover.covered() == {"n1", "n3"}


@pytest.mark.parametrize(
    ("sdc", "listed"),
    [
        ("set_false_path -rise_through [get_pins u_bb/A]\n", {"a_q": False}),
        (
            "set_false_path -rise_through [get_pins u_bb/A]\n"
            "set_false_path -fall_through [get_pins u_bb/A]\n",
            {},
        ),
    ],
    ids=["rise", "rise-fall"],
)
def test_one_edge_black_box_pin(
    tmp_path: Path, fixtures_dir: Path, sdc: str, listed: dict[str, bool]
) -> None:
    """A black-box pin object (#282) follows the same edge rule."""
    files = {
        "design.sv": (fixtures_dir / "sdc_black_box_objects" / "through.sv").read_text(),
        "c.sdc": _CLOCKS.replace("7.0", "10.0") + sdc,
    }
    assert _listed(_built(tmp_path, files)) == listed
