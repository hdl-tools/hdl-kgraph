"""``set_false_path`` split across commands per check or transition (#305).

A ``-setup`` and a ``-hold`` false path (or a ``-rise`` and a ``-fall`` one)
on the same objects, or on the same clock pair, together cover the paths as
fully as one plain false path: they waive the same, in the CDC report, the
clock-level ``declared_async`` verdict, the RDC view and on black-box pin
objects (#282), in both builders. They combine with the one-edge objects of
#297 (:class:`hdl_kgraph.graph.clocks.EdgeCover`). The #280 warning names only
the commands that stay uncovered.

``split.sv``: ``a_q`` is launched on ``clk_a`` and read on ``clk_b``, once
unsynchronized (through ``u_sub``) and once through a 2-flop synchronizer.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.parser.tcl import SdcParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_split_false_path"
_CLOCKS = (
    "create_clock -name ca -period 10 [get_ports clk_a]\n"
    "create_clock -name cb -period 7 [get_ports clk_b]\n"
)
_B = clocks.BOTH_EDGES
_C = clocks.BOTH_CHECKS
_R = frozenset({"rise"})
_F = frozenset({"fall"})
_S = frozenset({"setup"})
_H = frozenset({"hold"})


def _built(root: Path, files: dict[str, str]) -> tuple[list[str], dict[str, Any]]:
    """The half-false-path build warnings of *files* (said after linking,
    #307) and their clock payload, checked NetworkX == stored == SQL; no
    SDC file warns in pass 1."""
    root.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (root / name).write_text(text)
        if name.endswith(".sdc"):
            assert not SdcParser().parse(Path(name), text).warnings
    report = run_build(root)
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    warnings = [w for w in clocks.unmatched_lines(payload) if "set_false_path command" in w]
    assert [w for w in report.warnings if "set_false_path command" in w] == warnings
    return warnings, payload


def _split(root: Path, fixtures_dir: Path, sdc: str) -> tuple[list[str], dict[str, Any]]:
    return _built(root, {"split.sv": (fixtures_dir / _DIR / "split.sv").read_text(), "c.sdc": sdc})


def _counts(payload: dict[str, Any]) -> tuple[int, int, int]:
    """``(listed, of them declared_async, suppressed)`` CDC crossings."""
    listed = payload.get("cdc_suspects", [])
    return (
        len(listed),
        sum(1 for s in listed if s.get("declared_async")),
        payload.get("cdc_suppressed_count", 0),
    )


@pytest.mark.parametrize(
    ("sdc", "counts", "warned"),
    [
        # The issue's rows.
        ("", (2, 0, 0), ""),
        ("set_false_path -through [get_nets a_q]\n", (0, 0, 2), ""),
        ("set_false_path -rise -fall -through [get_nets a_q]\n", (0, 0, 2), ""),
        (
            "set_false_path -rise_through [get_nets a_q]\n"
            "set_false_path -fall_through [get_nets a_q]\n",
            (0, 0, 2),
            "",
        ),
        (
            "set_false_path -rise -through [get_nets a_q]\n"
            "set_false_path -fall -through [get_nets a_q]\n",
            (0, 0, 2),
            "",
        ),
        (
            "set_false_path -setup -through [get_nets a_q]\n"
            "set_false_path -hold -through [get_nets a_q]\n",
            (0, 0, 2),
            "",
        ),
        ("set_false_path -from [get_clocks ca] -to [get_clocks cb]\n", (1, 1, 1), ""),
        (
            "set_false_path -rise -from [get_clocks ca] -to [get_clocks cb]\n"
            "set_false_path -fall -from [get_clocks ca] -to [get_clocks cb]\n",
            (1, 1, 1),
            "",
        ),
        (
            "set_false_path -setup -from [get_clocks ca] -to [get_clocks cb]\n"
            "set_false_path -hold -from [get_clocks ca] -to [get_clocks cb]\n",
            (1, 1, 1),
            "",
        ),
        # One half alone still waives nothing (#280).
        ("set_false_path -hold -through [get_nets a_q]\n", (2, 0, 0), "3"),
        # Two of the same half are still one half.
        (
            "set_false_path -hold -through [get_nets a_q]\n"
            "set_false_path -hold -through [get_nets a_q]\n",
            (2, 0, 0),
            "3, 4",
        ),
        # Other objects: no cover.
        (
            "set_false_path -setup -through [get_nets a_q]\n"
            "set_false_path -hold -through [get_nets s1]\n",
            (2, 0, 0),
            "3, 4",
        ),
        # The other direction of the clock pair: no cover.
        (
            "set_false_path -setup -from [get_clocks ca] -to [get_clocks cb]\n"
            "set_false_path -hold -from [get_clocks cb] -to [get_clocks ca]\n",
            (2, 0, 0),
            "3, 4",
        ),
        # Setup on rising data and hold on falling data leave the other two
        # combinations timed.
        (
            "set_false_path -setup -rise -through [get_nets a_q]\n"
            "set_false_path -hold -fall -through [get_nets a_q]\n",
            (2, 0, 0),
            "3, 4",
        ),
        # A half and a one-edge object combine (#297): -hold covers hold on
        # both edges, the two -setup -rise_/-fall_through setup on each edge.
        (
            "set_false_path -hold -through [get_nets a_q]\n"
            "set_false_path -setup -rise_through [get_nets a_q]\n"
            "set_false_path -setup -fall_through [get_nets a_q]\n",
            (0, 0, 2),
            "",
        ),
        # A plain false path covers a half on the same object.
        (
            "set_false_path -hold -through [get_nets a_q]\n"
            "set_false_path -through [get_nets a_q]\n",
            (0, 0, 2),
            "",
        ),
    ],
    ids=[
        "none",
        "plain",
        "rise-fall-one-command",
        "rise-through-fall-through",
        "rise-fall",
        "setup-hold",
        "clocks",
        "clocks-rise-fall",
        "clocks-setup-hold",
        "hold",
        "hold-twice",
        "other-object",
        "other-direction",
        "diagonal",
        "half-and-edges",
        "half-and-plain",
    ],
)
def test_split_false_paths(
    tmp_path: Path, fixtures_dir: Path, sdc: str, counts: tuple[int, int, int], warned: str
) -> None:
    warnings, payload = _split(tmp_path, fixtures_dir, _CLOCKS + sdc)
    assert _counts(payload) == counts
    assert [w.split("(line ")[1].split(")")[0] for w in warnings] == ([warned] if warned else [])


@pytest.mark.parametrize(
    ("sdc", "counts", "warned"),
    [
        ("split.sdc", (0, 0, 2), False),
        ("diagonal.sdc", (2, 0, 0), True),
        ("clocks.sdc", (1, 1, 1), False),
    ],
)
def test_fixtures(
    tmp_path: Path, fixtures_dir: Path, sdc: str, counts: tuple[int, int, int], warned: bool
) -> None:
    warnings, payload = _split(tmp_path, fixtures_dir, (fixtures_dir / _DIR / sdc).read_text())
    assert _counts(payload) == counts
    assert bool(warnings) is warned


def test_rdc_split_clock_false_path(tmp_path: Path, fixtures_dir: Path) -> None:
    """A -setup and a -hold false path from clk_c to clk_d mark that
    reset-domain crossing ``declared_async`` like one plain command (with
    only the -hold one, #280's ``rdc_half.sdc``, it is not)."""
    _w, payload = _built(
        tmp_path,
        {
            "sdc_top.sv": (fixtures_dir / "rdc_sync" / "sdc_top.sv").read_text(),
            "c.sdc": (fixtures_dir / _DIR / "rdc_split.sdc").read_text(),
        },
    )
    crossings = [(c["reset_domains"], c.get("declared_async")) for c in payload["rdc_crossings"]]
    # As with one plain -from clk_c -to clk_d (rdc_sync/sdc_top.sdc): clk_d
    # joins the declared crossing.
    assert crossings == [(["clk_c", "clk_f"], None), (["clk_b", "clk_d"], True)]


_RESET = """
module t(input logic clk_a, clk_b, req, m1, input logic [7:0] d, output logic [7:0] q);
  logic soft_q, w1, core_rst_n;
  always_ff @(posedge clk_a) soft_q <= req;
  assign w1 = soft_q & m1;
  assign core_rst_n = w1 & req;
  always_ff @(posedge clk_b) if (!core_rst_n) q <= 0; else q <= d;
endmodule
"""


@pytest.mark.parametrize(
    ("sdc", "suppressed"),
    [
        ("set_false_path -rise -to [get_nets core_rst_n]\n", False),
        (
            "set_false_path -rise -to [get_nets core_rst_n]\n"
            "set_false_path -fall -to [get_nets core_rst_n]\n",
            True,
        ),
        (
            "set_false_path -setup -to [get_nets core_rst_n]\n"
            "set_false_path -hold -to [get_nets core_rst_n]\n",
            True,
        ),
    ],
    ids=["rise", "rise-fall", "setup-hold"],
)
def test_rdc_split_reset_false_path(tmp_path: Path, sdc: str, suppressed: bool) -> None:
    _w, payload = _built(tmp_path, {"t.sv": _RESET, "t.sdc": sdc})
    if suppressed:
        assert "rdc_crossings" not in payload
        assert payload["rdc_suppressed_count"] == 1
    else:
        assert len(payload["rdc_crossings"]) == 1
        assert "rdc_suppressed_count" not in payload


@pytest.mark.parametrize(
    ("sdc", "listed"),
    [
        ("set_false_path -setup -through [get_pins u_bb/A]\n", 1),
        (
            "set_false_path -setup -through [get_pins u_bb/A]\n"
            "set_false_path -hold -through [get_pins u_bb/A]\n",
            0,
        ),
        (
            "set_false_path -rise -through [get_pins u_bb/A]\n"
            "set_false_path -fall -through [get_pins u_bb/A]\n",
            0,
        ),
    ],
    ids=["setup", "setup-hold", "rise-fall"],
)
def test_split_black_box_pin(tmp_path: Path, fixtures_dir: Path, sdc: str, listed: int) -> None:
    """A black-box pin object (#282) follows the same rule."""
    _w, payload = _built(
        tmp_path,
        {
            "design.sv": (fixtures_dir / "sdc_black_box_objects" / "through.sv").read_text(),
            "c.sdc": _CLOCKS.replace("7", "10") + sdc,
        },
    )
    assert len(payload.get("cdc_suspects", [])) == listed


def test_split_sub_module_port_waiver(tmp_path: Path, fixtures_dir: Path) -> None:
    """A split ``get_ports x`` false path that waives only through a
    sub-module port is said per command (#303), as one plain one is."""
    root = tmp_path / "p"
    root.mkdir()
    shutil.copy(fixtures_dir / "sdc_submodule_port_waiver" / "design.sv", root / "design.sv")
    shutil.copy(fixtures_dir / _DIR / "port_split.sdc", root / "c.sdc")
    run_build(root)
    db = default_db_path(root)
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    graph, _f, _m = SqliteStore(db).load()
    assert payload == summary.clock_summary(graph, ())
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert "cdc_suspects" not in payload or payload["cdc_suspects"] == []
    assert [s["signal_name"] for s in payload["cdc_suppressed"]] == ["x"]
    assert [(u["source"], u["line"]) for u in payload["unmatched_names"]] == [
        ("sdc_port_waiver", 6),
        ("sdc_port_waiver", 7),
    ]


def test_parser_leaves_halves_to_the_build() -> None:
    """Pass 1 no longer says half false paths (#307): whether one is
    completed depends on the other SDC files and on which names alias one
    net, known only after linking."""
    ir = SdcParser().parse(
        Path("c.sdc"),
        "set_false_path -setup -through [get_nets b]\n"
        "set_false_path -rise -through [get_nets c] -through [get_nets d]\n",
    )
    assert ir.warnings == []


def test_half_false_path_and_uncovered() -> None:
    assert not clocks.half_false_path({"set_type": "false_path", "through": ["n"]})
    assert clocks.half_false_path({"set_type": "false_path", "check": "hold"})
    assert clocks.half_false_path({"set_type": "false_path", "transition": "rise"})
    assert clocks.half_false_path(
        {"set_type": "false_path", "through": ["n"], "rise_through": ["n"]}
    )
    assert not clocks.half_false_path({"set_type": "multicycle_path", "check": "hold"})
    roots: clocks.EdgeCover[str] = clocks.EdgeCover()
    pairs: clocks.EdgeCover[tuple[str, str]] = clocks.EdgeCover()
    roots.add(["n1"], (_B, _B, _B, _S, _B), "setup_n1")
    roots.add(["n1"], (_B, _B, _B, _H, _B), "hold_n1")
    roots.add(["n1", "n2"], (_B, _B, _B, _C, _R), "rise_n1_n2")
    pairs.add([("a", "b")], (_B, _B, _B, _C, _R), "rise_ab")
    roots.add([], (_B, _B, _B, _S, _B), "setup_nothing")
    covers = [(roots, roots.covered()), (pairs, pairs.covered())]
    halves = ["setup_n1", "hold_n1", "rise_n1_n2", "rise_ab", "setup_nothing"]
    # n2 has no falling half, the pair none either; a half that names no
    # net or clock pair is not said (a plain one would waive nothing too).
    assert clocks.uncovered_false_paths(halves, covers) == {"rise_n1_n2", "rise_ab"}
    assert roots.owned("setup_n1") == {"n1"} and roots.owned("other") == set()


def test_halves_and_cover() -> None:
    assert clocks.false_path_halves({"set_type": "false_path"}) == (_C, _B)
    assert clocks.false_path_halves({"check": "hold", "transition": "rise"}) == (_H, _R)
    hold = {"set_type": "false_path", "check": "hold", "through": ["n"]}
    assert clocks.edge_pattern(hold, ("through", "n")) == (_B, _B, _B, _H, _B)
    assert clocks.covers_both_edges([(_B, _B, _B, _S, _B), (_B, _B, _B, _H, _B)])
    assert clocks.covers_both_edges([(_B, _B, _B, _C, _R), (_B, _B, _B, _C, _F)])
    assert not clocks.covers_both_edges([(_B, _B, _B, _S, _R), (_B, _B, _B, _H, _F)])
    cover: clocks.EdgeCover[str] = clocks.EdgeCover()
    cover.add(["n1", "n2"], (_B, _B, _B, _S, _B))
    cover.add(["n1"], (_B, _B, _B, _H, _B))
    assert cover.covered() == {"n1"}
