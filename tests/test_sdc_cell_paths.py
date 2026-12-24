"""A ``set_false_path`` ``get_cells`` object naming an instance by a path or
an element (#343).

#329 made an instance object stand for the flops under it, but pass 2 bound a
``get_cells`` name to an INSTANCE by its leaf name only: ``u_top/u_sync``,
``u_a/u_b/u_sync``, ``u_arr[0]`` and ``gen_blk[0].u_sync`` matched no
instance, were said to match no net, and waived nothing. Now pass 2 reads the
path (the parent instances by the units they instantiate, the generate
blocks from the SV ``generate`` attr, array and loop indexes) and records the
parent instances (``via``) and a partial index (``element``) on the edge:

* a path names that instance only where it is reached through its parents,
  so a module instantiated as ``u_top`` and ``u_a/u_b`` is expanded (#279)
  and only the copy named is waived;
* an index that names only some elements of an array or iterations of a
  loop names that element's copy: since #349 the array or loop is analysed
  per element (an array of known size per element, a loop per iteration
  named plus one copy for the others), where before it left the crossing
  undecided; ``[*]`` or no index names them all;
* a path to an instance with no flop is said as such (#329), a path that
  matches nothing still matches no net.

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_cell_paths"

#: The copies of the crossings of paths.sv, by the reader instance paths.
_TOP = "top.u_top.u_sync"  # a1 into u_top/u_sync
_AB = "outer.u_b.u_sync"  # a2 into u_a/u_b/u_sync
_M = "top.u_m.u_sync"  # am into u_m[*]/u_sync
_ARR = "top.u_arr"  # aa into u_arr[*]
# A loop's copy reads its block for every iteration (#393; before, the
# instance's name alone: top.u_sync, top.u_un).
_GEN = "top.gen_blk[*].u_sync"  # ag into gen_blk[*].u_sync
_UN = "top.genblk2[*].u_un"  # au into genblk2[*].u_un (IEEE 1800 §27.6)


def _built(
    root: Path, fixtures_dir: Path, sdc: str, sdc_name: str = "clocks.sdc"
) -> tuple[dict[str, Any], list[str], Any]:
    """The clock payload, SDC warnings and graph of paths.sv with
    ``clocks.sdc`` plus *sdc* (or the fixture *sdc_name* alone), checked
    NetworkX == stored == SQL."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / "paths.sv", root / "paths.sv")
    text = (fixtures_dir / _DIR / sdc_name).read_text()
    (root / "c.sdc").write_text(text + sdc)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "set_false_path" in w], graph


def _waived(payload: dict[str, Any]) -> list[str]:
    """The reader instances of the crossings the SDC waived."""
    return sorted(i for e in payload.get("cdc_suppressed", ()) for i in e.get("instances", ()))


def _listed(payload: dict[str, Any]) -> list[str]:
    """The reader instances of the crossings still listed."""
    return sorted(
        i
        for e in payload["cdc_suspects"]
        if not e.get("declared_safe")
        for i in e.get("instances", ())
    )


def _no_net(name: str, line: int = 3) -> str:
    return f"SDC set_false_path object {name!r} (c.sdc:{line}) matches no net; it waives nothing"


def _no_flop(name: str, line: int = 3) -> str:
    return (
        f"SDC set_false_path object {name!r} (c.sdc:{line}) names an instance with no flop; "
        "it waives nothing"
    )


def _no_index(name: str, form: str, line: int = 3) -> str:
    """An instance array named with no index names no element (#427)."""
    return _no_net(name, line) + (
        "; it names an instance array or generate loop without an index, which names no element: "
        f"write {{{form}}} for every element"
    )


def _too_low(name: str, *paths: str, line: int = 3) -> str:
    """A path that starts below the top level names nothing (#647)."""
    return _no_net(name, line) + (
        "; a path starts at the top level, and this one fits only further down: write the full "
        f"path ({', '.join(paths)}), or set [build].top to the unit the "
        "file is for"
    )


def _undecided(line: int = 3, count: int = 1) -> str:
    return (
        f"c.sdc: {count} set_false_path command(s) the graph cannot match to a crossing "
        f"(line {line}): "
        "a -from or -to net is one of several nets its register process drives, a -through "
        "net or instance is on only some of the combinational paths into the crossing net, or "
        "an instance object stands for flops it cannot tell from those of other instances, so "
        "the crossings they may waive stay listed"
    )


@pytest.mark.parametrize(
    ("line", "waived", "said"),
    [
        ("", [], []),
        # A path names that copy only (#279 expansion): these rows fail before.
        ("-to [get_cells u_top/u_sync]", [_TOP], []),
        ("-to [get_cells u_a/u_b/u_sync]", [_AB], []),
        ("-to [get_cells u_b/u_sync]", [], [_too_low("u_b/u_sync", "u_a/u_b/u_sync")]),
        ("-to [get_cells -hierarchical u_top/u_sync]", [_TOP], []),
        ("-from [get_clocks ca] -to [get_cells u_a/u_b/u_sync]", [_AB], []),
        ("-to [get_cells u_*/u_sync]", [_AB, _M, _TOP], []),
        # Every element of an array, or one of an array of one: waived.
        ("-to [get_cells {u_arr[*]}]", [_ARR], []),
        ("-to [get_cells {u_m[*]/u_sync}]", [_M], []),
        # No index names no element (#427; every element before).
        ("-to [get_cells u_m/u_sync]", [], [_no_index("u_m/u_sync", "u_m[*]/u_sync")]),
        # Every iteration of a generate loop (Vivado's `.`, or `/`).
        ("-to [get_cells {gen_blk[*].u_sync}]", [_GEN], []),
        ("-to [get_cells {gen_blk[*]/u_sync}]", [_GEN], []),
        # A loop step with no index names no iteration (#427; every
        # iteration before).
        ("-to [get_cells gen_blk.u_sync]", [], [_no_index("gen_blk.u_sync", "gen_blk[*].u_sync")]),
        ("-to [get_cells {genblk2[*].u_un}]", [_UN], []),
        # One element or iteration: that copy only (#349; undecided before).
        ("-to [get_cells {u_arr[0]}]", ["top.u_arr[0]"], []),
        ("-to [get_cells {u_m[1]/u_sync}]", ["top.u_m[1].u_sync"], []),
        ("-to [get_cells {gen_blk[0].u_sync}]", ["top.gen_blk[0].u_sync"], []),
        ("-to [get_cells {gen_blk[1]/u_sync}]", ["top.gen_blk[1].u_sync"], []),
        # Options that do not meet, or a path that launches nothing: silent.
        ("-from [get_clocks cb] -to [get_cells u_top/u_sync]", [], []),
        ("-from [get_cells u_top/u_sync]", [], []),
        # -through an instance: the paths through its pins (#340), so the
        # crossing into the flop under u_top/u_sync only; an element, that
        # element's (#349).
        ("-through [get_cells u_top/u_sync]", [_TOP], []),
        ("-through [get_cells {u_arr[0]}]", ["top.u_arr[0]"], []),
        # A path to an instance with no flop (#329).
        ("-to [get_cells u_top/u_comb]", [], [_no_flop("u_top/u_comb")]),
        # Boundaries: a path that matches nothing still matches no net.
        ("-to [get_cells u_nope/u_sync]", [], [_no_net("u_nope/u_sync")]),
        ("-to [get_cells u_top/u_nope]", [], [_no_net("u_top/u_nope")]),
        ("-to [get_cells u_a/u_sync]", [], [_no_net("u_a/u_sync")]),
        ("-to [get_cells {u_arr[2]}]", [], [_no_net("u_arr[2]")]),
        ("-to [get_cells {u_top[0]/u_sync}]", [], [_no_net("u_top[0]/u_sync")]),
        ("-to [get_cells {gen_nope[0].u_sync}]", [], [_no_net("gen_nope[0].u_sync")]),
        ("-to [get_cells {u_sync.u_sync}]", [], [_no_net("u_sync.u_sync")]),
        ("-to [get_cells {u_top/gen_blk[0].u_sync}]", [], [_no_net("u_top/gen_blk[0].u_sync")]),
        # Leaf names, unchanged (#329); an array's names no element (#427;
        # every element before).
        ("-to [get_cells u_top]", [_TOP], []),
        ("-to [get_cells u_arr]", [], [_no_index("u_arr", "u_arr[*]")]),
    ],
    ids=[
        "none",
        "path",
        "deep-path",
        "relative-path",
        "hierarchical",
        "joint",
        "glob-step",
        "array-every-element",
        "array-every-element-path",
        "array-no-index-path",
        "loop-every-iteration",
        "loop-every-iteration-slash",
        "loop-no-index",
        "unnamed-loop",
        "array-element",
        "array-element-path",
        "loop-iteration",
        "loop-iteration-slash",
        "joint-wrong-clock",
        "from-launching-nothing",
        "through",
        "through-element",
        "no-flop",
        "no-such-parent",
        "no-such-leaf",
        "skipped-level",
        "out-of-range",
        "not-an-array",
        "no-such-block",
        "not-a-block",
        "block-in-wrong-unit",
        "leaf",
        "leaf-array",
    ],
)
def test_cell_paths(
    tmp_path: Path, fixtures_dir: Path, line: str, waived: list[str], said: list[str]
) -> None:
    sdc = f"set_false_path {line}\n" if line else ""
    payload, warnings, _g = _built(tmp_path, fixtures_dir, sdc)
    assert _waived(payload) == waived
    assert not set(waived) & set(_listed(payload))
    assert warnings == said


def test_unmatched_entries(tmp_path: Path, fixtures_dir: Path) -> None:
    """An element is matched (#349: undecided before), not "matches no
    net"; a path to no instance is a ``set_false_path`` entry as before."""
    sdc = "set_false_path -to [get_cells {u_arr[0]}]\nset_false_path -to [get_cells u_x/u_sync]\n"
    payload, _w, _g = _built(tmp_path, fixtures_dir, sdc)
    assert payload["unmatched_names"] == [
        {"source": "set_false_path", "name": "u_x/u_sync", "file": "c.sdc", "line": 4},
    ]


def test_paths_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    """paths.sdc (a parity fixture)."""
    payload, warnings, _g = _built(tmp_path, fixtures_dir, "", "paths.sdc")
    assert _waived(payload) == [_AB, _GEN, "top.u_arr[0]", _TOP]
    assert "top.u_arr[1]" in _listed(payload)
    assert warnings == [_no_net("u_nope/u_sync", 8), _no_flop("u_top/u_comb", 7)]


def _cell_edges(graph: Any) -> dict[str, list[tuple[str, dict[str, Any]]]]:
    out: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for _src, dst, data in graph.edges(data=True):
        if data["kind"] is EdgeKind.CONSTRAINS and graph.nodes[dst]["kind"] is NodeKind.INSTANCE:
            attrs = data["attrs"]
            extra = {k: attrs[k] for k in ("via", "element") if k in attrs}
            out.setdefault(str(attrs["pattern"]), []).append((dst, extra))
    return {k: sorted(v, key=lambda e: (e[0], str(e[1]))) for k, v in out.items()}


def test_pass2_edges(tmp_path: Path, fixtures_dir: Path) -> None:
    """Pass 2 binds each path to the instance with its parents (``via``)
    and a partial index (``element``); a leaf name gets neither."""
    sdc = "".join(
        f"set_false_path -to [get_cells {{{p}}}]\n"
        for p in ("u_a/u_b/u_sync", "u_*/u_sync", "u_m[1]/u_sync", "gen_blk[*].u_sync", "u_top")
    )
    _p, _w, graph = _built(tmp_path, fixtures_dir, sdc)
    sync = "paths.sv::instance:mid.u_sync"
    u_a, u_b = "paths.sv::instance:top.u_a", "paths.sv::instance:outer.u_b"
    u_m, u_top = "paths.sv::instance:top.u_m", "paths.sv::instance:top.u_top"
    assert _cell_edges(graph) == {
        "u_a/u_b/u_sync": [(sync, {"via": [u_a, u_b]})],
        "u_*/u_sync": [(sync, {"via": [u_b]}), (sync, {"via": [u_m]}), (sync, {"via": [u_top]})],
        "u_m[1]/u_sync": [(sync, {"via": [u_m], "element": True})],
        "gen_blk[*].u_sync": [("paths.sv::instance:top.u_sync", {})],
        "u_top": [(u_top, {})],
    }


def test_generate_attr(tmp_path: Path) -> None:
    """Pass 1 records the generate blocks around an SV instance, outermost
    first, ``[]`` on a loop body, ``""`` for an unnamed block; none outside."""
    (tmp_path / "g.sv").write_text(
        "module s(input logic c); endmodule\n"
        "module g(input logic c);\n"
        "  s u_out(.c(c));\n"
        "  for (genvar i = 0; i < 2; i++) begin : gen_blk\n"
        "    if (1) begin : g_in s u_in(.c(c)); end\n"
        "  end\n"
        "  for (genvar j = 0; j < 2; j++) s u_un(.c(c));\n"
        "  case (1) 1: begin : g_case s u_c(.c(c)); end endcase\n"
        "endmodule\n"
    )
    run_build(tmp_path, options=BuildOptions())
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    scopes = {
        data["name"]: data["attrs"].get("generate")
        for _n, data in graph.nodes(data=True)
        if data["kind"] is NodeKind.INSTANCE
    }
    assert scopes == {
        "u_out": None,
        "u_in": ["gen_blk[]", "g_in"],
        "u_un": ["[]"],
        "u_c": ["g_case"],
    }


_EDGE_CASES = """\
module s(input logic c); endmodule
module w(input logic c);
  s u_s(.c(c));
endmodule
module g #(parameter int N = 2) (input logic c);
  if (1) begin : g_if
    s u_x(.c(c));
  end
  for (genvar i = 0; i < 2; i++) begin : gen_blk
    if (1) begin : g_in
      w u_w(.c(c));
    end
  end
  s u_p[N](.c(c));
  s u_one[0:0](.c(c));
endmodule
"""


@pytest.mark.parametrize(
    ("pattern", "bound"),
    [
        ("g_if.u_x", [("g.u_x", {})]),
        ("g_if[0].u_x", []),  # not a loop: no index
        ("u_x", []),  # a leaf name does not reach into g_if (#401; #329 did)
        ("g_in.u_w", []),  # the path starts inside a generate block
        ("gen_blk[*].g_in.u_w", [("g.u_w", {})]),
        ("gen_blk[0].g_in.u_w/u_s", [("w.u_s", {"via": ["g.u_w"], "element": True})]),
        ("gen_blk[0:1].g_in.u_w", []),  # a loop takes one index
        ("gen_blk[1].g_nope.u_w", []),
        ("{u_p[0]}", [("g.u_p", {"element": True})]),  # a parameter size
        ("{u_p[*]}", [("g.u_p", {})]),
        ("{u_one[0]}", [("g.u_one", {})]),  # an array of one
        ("{u_one[1]}", []),
        ("u_s/u_s", []),
        ("a//u_s", []),
    ],
)
def test_pass2_path_forms(tmp_path: Path, pattern: str, bound: list[tuple[str, Any]]) -> None:
    """The steps pass 2 checks (#343): generate blocks, loop and array
    indexes, a path that starts inside a block."""
    (tmp_path / "g.sv").write_text(_EDGE_CASES)
    (tmp_path / "c.sdc").write_text(f"set_false_path -to [get_cells {pattern}]\n")
    run_build(tmp_path, options=BuildOptions())
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    edges = _cell_edges(graph).get(pattern.strip("{}"), [])
    assert [
        (
            dst.split(":")[-1],
            {k: [v.split(":")[-1] for v in val] if k == "via" else val for k, val in extra.items()},
        )
        for dst, extra in edges
    ] == bound
