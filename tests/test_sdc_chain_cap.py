"""The :data:`~hdl_kgraph.graph.clocks.MAX_SDC_CHAINS` overflow of an
instance object (#354).

:class:`~hdl_kgraph.graph.clocks.SdcObjects` caps the instance chains it
enumerates for a process under a ``get_cells`` object (#329). Past the cap,
``SdcObjects._inside_of`` reads the process as undecided: it cannot tell
whether every chain passes through the instance, so the crossing stays listed
and the command is said as ``sdc_undecided_false_path``. It is never a waiver
(that would hide crossings the object may not name) and never "no flop" (that
would say the object is wrong).

chains.sv instantiates ``mid`` (a launching flop ``u_l`` on ``clk_a`` and a
capturing flop ``u_c`` on ``clk_b``) twice, so each flop stands for two
chains; lowering the cap to one sends every instance object over them down
the overflow branch: a ``-to`` and a ``-from`` leaf, a #343 path (whose #279
expansion is past the cap too) and a #340 ``-through`` instance. A generated
binary tree checks the real cap, at it and one level past it.

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_chain_cap"

#: The crossing u_l -> u_c, as a suspect or waiver lists its instances: the
#: one crossing of mid analysed once, or the copy under u_a / u_b once mid is
#: expanded for a path (#279).
_ONCE: tuple[str, ...] = ()
_UA = ("top.u_a.u_c",)
_UB = ("top.u_b.u_c",)


def _built(root: Path, sdc: str, design: str) -> tuple[dict[str, Any], list[str]]:
    """The clock payload and ``set_false_path`` warnings of *design* with
    *sdc*, checked NetworkX == stored == SQL."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "t.sv").write_text(design)
    (root / "c.sdc").write_text(sdc)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "set_false_path" in w]


def _waived(payload: dict[str, Any]) -> list[tuple[str, ...]]:
    return sorted(tuple(e.get("instances", ())) for e in payload.get("cdc_suppressed", ()))


def _listed(payload: dict[str, Any]) -> list[tuple[str, ...]]:
    return sorted(
        tuple(e.get("instances", ())) for e in payload["cdc_suspects"] if not e.get("declared_safe")
    )


def _undecided(line: int = 3) -> str:
    return (
        f"c.sdc: 1 set_false_path command(s) the graph cannot match to a crossing "
        f"(line {line}): "
        "a -from or -to net is one of several nets its register process drives, a -through "
        "net or instance is on only some of the combinational paths into the crossing net, or "
        "an instance object stands for flops it cannot tell from those of other instances, so "
        "the crossings they may waive stay listed"
    )


def _fixture(fixtures_dir: Path, line: str) -> tuple[str, str]:
    sdc = (fixtures_dir / _DIR / "clocks.sdc").read_text() + f"set_false_path {line}\n"
    return sdc, (fixtures_dir / _DIR / "chains.sv").read_text()


_OBJECTS = [
    ("-to [get_cells -hierarchical u_c]", "u_c", [_ONCE], []),
    ("-from [get_cells -hierarchical u_l]", "u_l", [_ONCE], []),
    # #343: a path names the u_a copy only (#279 expansion) under the cap.
    ("-to [get_cells u_a/u_c]", "u_a/u_c", [_UA], [_UB]),
    ("-from [get_cells u_b/u_l]", "u_b/u_l", [_UB], [_UA]),
    # #340: the crossing leaves the instance u_l through its pins.
    ("-through [get_cells -hierarchical u_l]", "u_l", [_ONCE], []),
    ("-through [get_cells u_a/u_c]", "u_a/u_c", [_UA], [_UB]),
]
_IDS = ["to", "from", "to-path", "from-path", "through", "through-path"]


@pytest.mark.parametrize(("line", "name", "waived", "listed"), _OBJECTS, ids=_IDS)
def test_under_cap(
    tmp_path: Path,
    fixtures_dir: Path,
    line: str,
    name: str,
    waived: list[tuple[str, ...]],
    listed: list[tuple[str, ...]],
) -> None:
    """The boundary: under the cap each object waives what it names."""
    payload, warnings = _built(tmp_path, *_fixture(fixtures_dir, line))
    assert _waived(payload) == waived
    assert _listed(payload) == listed
    assert warnings == []
    assert payload.get("unmatched_names", []) == []


@pytest.mark.parametrize(("line", "name", "waived", "listed"), _OBJECTS, ids=_IDS)
def test_past_cap_undecided(
    tmp_path: Path,
    fixtures_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    line: str,
    name: str,
    waived: list[tuple[str, ...]],
    listed: list[tuple[str, ...]],
) -> None:
    """Past the cap the object is undecided: the crossing stays listed, the
    command is said once as ``sdc_undecided_false_path``; no waiver, and
    not "names an instance with no flop"."""
    monkeypatch.setattr(clocks, "MAX_SDC_CHAINS", 1)
    payload, warnings = _built(tmp_path, *_fixture(fixtures_dir, line))
    if name == "u_a/u_c" and "-through" in line:
        # u_c's output net is merged with u_b's, so mid is analysed per
        # instance (#516) and no chain is left to count.
        assert (_waived(payload), _listed(payload), warnings) == (waived, listed, [])
        return
    assert _waived(payload) == []
    assert _listed(payload) == [_ONCE]
    assert warnings == [_undecided()]
    assert payload["unmatched_names"] == [
        {"source": "sdc_undecided_false_path", "name": name, "file": "c.sdc", "line": 3}
    ]


def test_past_cap_no_baseline(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no false path the lowered cap changes nothing."""
    monkeypatch.setattr(clocks, "MAX_SDC_CHAINS", 1)
    sdc = (fixtures_dir / _DIR / "clocks.sdc").read_text()
    payload, warnings = _built(tmp_path, sdc, (fixtures_dir / _DIR / "chains.sv").read_text())
    assert _waived(payload) == []
    assert _listed(payload) == [_ONCE]
    assert warnings == []
    assert payload.get("unmatched_names", []) == []


def _tree(levels: int) -> str:
    """A binary tree of *levels* modules, each instantiating the next twice
    (``u0``, ``u1``), over a leaf holding the crossing ``u_l`` -> ``u_c``: its
    flops stand for ``2**levels`` instance chains."""
    out = [
        "module launch(input logic clk, input logic d, output logic q);\n"
        "  always_ff @(posedge clk) q <= d;\nendmodule\n",
        "module capture(input logic clk, input logic d, output logic q);\n"
        "  always_ff @(posedge clk) q <= d;\nendmodule\n",
        f"module l{levels}(input logic clk_a, input logic clk_b, input logic d, output logic q);\n"
        "  logic x;\n"
        "  launch u_l(.clk(clk_a), .d(d), .q(x));\n"
        "  capture u_c(.clk(clk_b), .d(x), .q(q));\nendmodule\n",
    ]
    for k in range(levels - 1, -1, -1):
        out.append(
            f"module l{k}(input logic clk_a, input logic clk_b, input logic [1:0] d,\n"
            "  output logic [1:0] q);\n"
            f"  l{k + 1} u0(.clk_a(clk_a), .clk_b(clk_b), .d(d[0]), .q(q[0]));\n"
            f"  l{k + 1} u1(.clk_a(clk_a), .clk_b(clk_b), .d(d[1]), .q(q[1]));\nendmodule\n"
        )
    return "\n".join(out)


@pytest.mark.parametrize(
    "line", ["-to [get_cells -hierarchical u_c]", "-from [get_cells -hierarchical u_l]"]
)
@pytest.mark.parametrize(("levels", "over"), [(12, False), (13, True)], ids=["at-cap", "past-cap"])
def test_real_cap(tmp_path: Path, fixtures_dir: Path, line: str, levels: int, over: bool) -> None:
    """The real cap, unpatched: 2**12 chains are enumerated and waived,
    2**13 are past :data:`~hdl_kgraph.graph.clocks.MAX_SDC_CHAINS` and
    undecided."""
    assert (2**levels > clocks.MAX_SDC_CHAINS) == over
    sdc = (fixtures_dir / _DIR / "clocks.sdc").read_text() + f"set_false_path {line}\n"
    payload, warnings = _built(tmp_path, sdc, _tree(levels))
    if over:
        assert (_waived(payload), _listed(payload)) == ([], [_ONCE])
        assert warnings == [_undecided()]
    else:
        assert (_waived(payload), _listed(payload)) == ([_ONCE], [])
        assert warnings == []
