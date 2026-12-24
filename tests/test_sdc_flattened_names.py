"""A ``set_false_path`` ``get_cells`` object written as a flattened netlist
name (#351).

Design Compiler and other flows that flatten the hierarchy fold an instance
path into one name: ``gen_blk[0].u_sync`` becomes ``gen_blk_0__u_sync``,
``u_top/u_sync`` becomes ``u_top_u_sync`` and ``u_arr[1]`` ``u_arr_1_``. An
SDC written against the netlist uses those names, alone or as the instance
part of a register name (``gen_blk_0__u_sync/q_reg``). #343 / #350 read
hierarchical paths only, so such an object matched no net and waived
nothing. Now pass 2, when no instance has the name and the path reading
finds nothing, splits it into steps (instance names and generate labels of
the design, ``_<n>_`` loop indices, joined by ``_``) and resolves it as the
path those steps spell, when exactly one such reading names an instance:

* a flattened path reads as its hierarchical form, with the same verdicts
  (``u_top_u_sync`` waives as ``u_top/u_sync``; ``gen_blk_0__u_sync``
  waives iteration 0 as ``gen_blk[0].u_sync`` does since #349, and was
  undecided before);
* a real instance with the name wins over the flattened reading;
* a name two readings match names neither, with a pass-2 warning.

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
from hdl_kgraph.graph.clocks import REGISTER_QUERY
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_flattened_names"

#: The crossings of flat.sv, by the capturing module (each instantiated once).
_TOP = "msync"  # a1 into u_top/u_sync
_ARR = "sync"  # aa into u_arr[*]
_GEN = "gsync"  # ag into gen_blk[*].u_sync
_IF = "isync"  # ai into gen_if.u_gi
_XA = "csync"  # ax into u_x/y_z
_XB = "dsync"  # ay into u_x_y/z
_P = "psync"  # ap into u_p/u_q
_R = "rsync"  # ar into the real instance u_p_u_q
_H = "hsync"  # ah into u_g/g_on/u_h


def _built(
    root: Path,
    fixtures_dir: Path,
    sdc: str,
    sdc_name: str = "clocks.sdc",
    design: str = "flat.sv",
) -> tuple[dict[str, Any], list[str], Any]:
    """The clock payload, SDC warnings and graph of *design* with
    ``clocks.sdc`` plus *sdc* (or the fixture *sdc_name* alone), checked
    NetworkX == stored == SQL."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / design, root / design)
    text = (fixtures_dir / _DIR / sdc_name).read_text()
    (root / "c.sdc").write_text(text + sdc)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    said = [w for w in report.warnings if "set_false_path" in w or "get_cells" in w]
    return payload, said, graph


def _end(entry: dict[str, Any]) -> str:
    module = str(entry["reader_id"]).split("::process:")[1].split(".")[0]
    return "@".join([module, *entry.get("instances", ())])


def _waived(payload: dict[str, Any]) -> list[str]:
    """The capturing ends of the crossings the SDC waived."""
    return sorted(_end(e) for e in payload.get("cdc_suppressed", ()))


def _listed(payload: dict[str, Any]) -> list[str]:
    """The capturing ends of the crossings still listed."""
    return sorted(_end(e) for e in payload["cdc_suspects"] if not e.get("declared_safe"))


def _no_net(name: str, line: int = 3) -> str:
    return f"SDC set_false_path object {name!r} (c.sdc:{line}) matches no net; it waives nothing"


def _too_low(name: str, *paths: str, line: int = 3) -> str:
    """A path that starts below the top level names nothing (#647)."""
    return _no_net(name, line) + (
        "; a path starts at the top level, and this one fits only further down: write the full "
        f"path ({', '.join(paths)}), or set [build].top to the unit the "
        "file is for"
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


def _ambiguous(name: str, paths: str, count: int = 2, line: int = 3) -> str:
    return (
        f"SDC get_cells name {name!r} (c.sdc:{line}) reads as {count} flattened instance "
        f"paths ({paths}); it names none of them, so name one by its path"
    )


_ALL = sorted([_TOP, _ARR, _GEN, _IF, _XA, _XB, _P, _R, _H])
#: The copies of gen_blk and u_arr once an object names one element and
#: the loop or array is analysed per element (#349).
_GEN0, _GEN1 = f"{_GEN}@top.gen_blk[0].u_sync", f"{_GEN}@top.gen_blk[1].u_sync"
_ARR0, _ARR1 = f"{_ARR}@top.u_arr[0]", f"{_ARR}@top.u_arr[1]"
#: The crossings listed in place of _GEN / _ARR, by the row's line.
_SPLIT_LISTED = {
    "-to [get_cells gen_blk_0__u_sync]": [_GEN1],
    "-to [get_cells gen_blk_0__u_sync/q_reg]": [_GEN1],
    "-to [get_pins gen_blk_1__u_sync/q_reg/D]": [_GEN0],
    "-to [get_cells u_arr_1_]": [_ARR0],
    "-to [get_cells u_arr_0_/q_reg]": [_ARR1],
    "-to [get_cells {gen_blk[0].u_sync}]": [_GEN1],
}


@pytest.mark.parametrize(
    ("line", "waived", "said"),
    [
        ("", [], []),
        # The issue's rows (#351): a loop iteration, alone and as a register
        # name's instance part, is found and matched as its path form is:
        # that iteration's copy since #349 (undecided before). These fail
        # before #351 ("matches no net").
        ("-to [get_cells gen_blk_0__u_sync]", [_GEN0], []),
        ("-to [get_cells gen_blk_0__u_sync/q_reg]", [_GEN0], []),
        ("-to [get_pins gen_blk_1__u_sync/q_reg/D]", [_GEN1], []),
        # A parent and child folded into one name: waived as u_top/u_sync.
        ("-to [get_cells u_top_u_sync]", [_TOP], []),
        ("-to [get_cells u_top_u_sync/q_reg]", [_TOP], []),
        ("-from [get_clocks ca] -to [get_cells u_top_u_sync]", [_TOP], []),
        # An if-generate block: one step, no index.
        ("-to [get_cells gen_if_u_gi]", [_IF], []),
        ("-to [get_cells gen_if_u_gi/q_reg]", [_IF], []),
        # A flattened step under a parent path, or all of it folded.
        ("-to [get_cells u_g/g_on_u_h]", [_H], []),
        ("-to [get_cells u_g_g_on_u_h]", [_H], []),
        ("-to [get_cells u_g/g_on_u_h/q_reg]", [_H], []),
        # An array element: that element (#349), and its register when the
        # output port slices per element (#369).
        ("-to [get_cells u_arr_1_]", [_ARR1], []),
        ("-to [get_cells u_arr_0_/q_reg]", [_ARR0], []),
        # Boundaries. The path forms (#343, #350, #349).
        ("-to [get_cells {gen_blk[0].u_sync}]", [_GEN0], []),
        ("-to [get_cells {gen_blk[*].u_sync/q_reg}]", [_GEN], []),
        ("-to [get_cells u_top/u_sync]", [_TOP], []),
        # A real instance with the flattened name of another path wins.
        ("-to [get_cells u_p_u_q]", [_R], []),
        ("-to [get_cells u_p/u_q]", [_P], []),
        # Two readings match (u_x/y_z, u_x_y/z): neither, with a warning.
        (
            "-to [get_cells u_x_y_z]",
            [],
            [_ambiguous("u_x_y_z", "u_x/y_z, u_x_y/z"), _no_net("u_x_y_z")],
        ),
        ("-to [get_cells u_x/y_z]", [_XA], []),
        # A loop index past the loop's literal bounds reads as its path form
        # does: since #349 it names no instance, as an array index past the
        # array does (undecided before).
        ("-to [get_cells gen_blk_2__u_sync]", [], [_no_net("gen_blk_2__u_sync")]),
        ("-to [get_cells {gen_blk[2].u_sync}]", [], [_no_net("gen_blk[2].u_sync")]),
        # No reading matches: as before.
        ("-to [get_cells gen_nope_0__u_sync]", [], [_no_net("gen_nope_0__u_sync")]),
        ("-to [get_cells u_top_u_nope]", [], [_no_net("u_top_u_nope")]),
        ("-to [get_cells gen_blk_0__u_sync/x_reg]", [], [_no_net("gen_blk_0__u_sync/x_reg")]),
        # Folded register (#373): u_sync_q_reg reads as u_sync/q_reg, below u_top (#647).
        ("-to [get_cells u_top/u_sync_q_reg]", [_TOP], []),
        ("-to [get_cells u_sync_q_reg]", [], [_too_low("u_sync_q_reg", "u_top/u_sync_q_reg")]),
        # A generate step skipped (u_h sits in g_on under u_g): still no net.
        ("-to [get_cells u_g_u_h_q_reg]", [], [_no_net("u_g_u_h_q_reg")]),
    ],
    ids=[
        "none",
        "loop-iteration",
        "loop-iteration-register",
        "loop-iteration-register-pin",
        "parent-child",
        "parent-child-register",
        "parent-child-joint",
        "if-block",
        "if-block-register",
        "under-a-path",
        "under-a-path-folded",
        "under-a-path-register",
        "array-element",
        "array-element-register",
        "path-form-instance",
        "path-form-register",
        "path-form-plain",
        "real-name-wins",
        "real-name-path",
        "ambiguous",
        "ambiguous-path-form",
        "loop-bounds",
        "loop-bounds-path-form",
        "no-such-block",
        "no-such-child",
        "no-such-register",
        "flattened-register-under-a-path",
        "flattened-register-below-the-top",
        "skipped-step-folded-register",
    ],
)
def test_flattened_names(
    tmp_path: Path, fixtures_dir: Path, line: str, waived: list[str], said: list[str]
) -> None:
    sdc = f"set_false_path {line}\n" if line else ""
    payload, warnings, _g = _built(tmp_path, fixtures_dir, sdc)
    assert _waived(payload) == waived
    split = _SPLIT_LISTED.get(line, [])
    whole = {e.split("@")[0] for e in [*waived, *split]}
    assert _listed(payload) == sorted([*(e for e in _ALL if e not in whole), *split])
    assert warnings == said


def test_unmatched_entries(tmp_path: Path, fixtures_dir: Path) -> None:
    """A flattened element register whose array port slices per element (#369)
    and a flattened loop iteration (#349) are matched; an ambiguous name stays
    a ``set_false_path`` entry."""
    sdc = (
        "set_false_path -to [get_cells u_arr_0_/q_reg]\n"
        "set_false_path -to [get_cells u_x_y_z]\n"
        "set_false_path -to [get_cells gen_blk_0__u_sync]\n"
    )
    payload, _w, _g = _built(tmp_path, fixtures_dir, sdc)
    assert payload["unmatched_names"] == [
        {
            "source": "set_false_path",
            "name": "u_x_y_z",
            "file": "c.sdc",
            "line": 4,
            "flattened": ["u_x/y_z", "u_x_y/z"],
        },
    ]


def test_flat_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    """flat.sdc (a parity fixture)."""
    payload, warnings, _g = _built(tmp_path, fixtures_dir, "", "flat.sdc")
    assert _waived(payload) == sorted([_TOP, _IF, _R, _GEN0])
    assert _listed(payload) == sorted([_ARR, _GEN1, _XA, _XB, _P, _H])
    assert warnings == [
        _ambiguous("u_x_y_z", "u_x/y_z, u_x_y/z", line=6),
        _no_net("u_x_y_z", 6),
    ]


def test_pass2_edges(tmp_path: Path, fixtures_dir: Path) -> None:
    """Pass 2 gives a flattened name the edges its path form gets: the
    instance with ``via`` and ``element`` (#343), or the register's net with
    the chain down to its instance (#350)."""
    sdc = "".join(
        f"set_false_path -to [get_cells {p}]\n"
        for p in ("gen_blk_0__u_sync", "gen_blk_0__u_sync/q_reg", "u_top_u_sync", "u_p_u_q")
    )
    _p, _w, graph = _built(tmp_path, fixtures_dir, sdc)
    edges: dict[str, list[tuple[str, str | None, dict[str, Any], float]]] = {}
    for _src, dst, data in graph.edges(data=True):
        attrs = data["attrs"]
        if data["kind"] is EdgeKind.CONSTRAINS and attrs.get("role") == "to":
            extra = {k: attrs[k] for k in ("via", "element") if k in attrs}
            edges.setdefault(str(attrs["pattern"]), []).append(
                (dst.split("::")[-1], attrs.get("query"), extra, data["confidence"])
            )
    g_sync = "flat.sv::instance:top.u_sync"
    top = "flat.sv::instance:top.u_top"
    assert edges["gen_blk_0__u_sync"] == [("instance:top.u_sync", "cells", {"element": True}, 1.0)]
    assert edges["gen_blk_0__u_sync/q_reg"] == [
        ("port:gsync.q", REGISTER_QUERY, {"via": [g_sync], "element": True}, 1.0)
    ]
    assert edges["u_top_u_sync"] == [("instance:mid.u_sync", "cells", {"via": [top]}, 1.0)]
    # The real instance, read by name: no via.
    assert edges["u_p_u_q"] == [("instance:top.u_p_u_q", "cells", {}, 1.0)]


def test_flat_steps() -> None:
    """How pass 2 splits one flattened step: names of the design joined by
    ``_``, each followed by any ``_<n>_`` indices; an unnamed ``genblk<n>``
    is a name too; a split that leaves an unknown name is no reading."""
    from hdl_kgraph.graph.builder import _Linker

    linker = _Linker([], None)
    names = ("u_top", "u_sync", "u_top_u_sync", "gen_blk", "u_m")
    linker._step_names = (frozenset(names), frozenset({"v_x"}))  # SV and VHDL ones (#479)
    assert linker._flat_steps("gen_blk_0__u_sync") == [[("gen_blk", "[0]"), ("u_sync", "")]]
    assert sorted(linker._flat_steps("u_top_u_sync")) == [
        [("u_top", ""), ("u_sync", "")],
        [("u_top_u_sync", "")],
    ]
    assert linker._flat_steps("u_m_1__2_") == [[("u_m", "[1][2]")]]
    assert linker._flat_steps("genblk1_u_sync") == [[("genblk1", ""), ("u_sync", "")]]
    assert linker._flat_steps("u_top_x") == []
    # An SV name in its own case, a VHDL one in any; a step stays as written.
    assert linker._flat_steps("U_top_u_sync") == []
    assert linker._flat_steps("u_top_V_x") == [[("u_top", ""), ("V_x", "")]]
    # A step that is not a plain name is read as a path step; an empty one
    # reads as nothing.
    assert linker._flat_readings("u_top/gen_blk[0].u_sync") == []
    assert linker._flat_readings("u_top//u_sync") == []
    assert linker._flat_readings("u_top_u_sync/gen_blk_0__u_sync") == [
        [("u_top", ""), ("u_sync", ""), ("gen_blk", "[0]"), ("u_sync", "")],
        [("u_top_u_sync", ""), ("gen_blk", "[0]"), ("u_sync", "")],
    ]


# -- the VHDL twin (#418) --------------------------------------------------------------


@pytest.mark.parametrize(
    ("obj", "waived"),
    [
        ("[get_cells u_top_u_sync]", ["msync"]),
        ("[get_cells u_top_u_sync/q_reg]", ["msync"]),
        ("[get_cells u_top_u_sync_q_reg]", ["msync"]),  # a folded register (#373)
        ("[get_cells gen_blk_0__u_sync]", ["gsync@rtl.gen_blk[0].u_sync"]),
        ("[get_cells gen_blk_0__u_sync/q_reg]", ["gsync@rtl.gen_blk[0].u_sync"]),
        ("[get_cells gen_blk_1__u_sync_q_reg]", ["gsync@rtl.gen_blk[1].u_sync"]),
        ("[get_cells {gen_blk_*__u_sync/q_reg}]", ["gsync"]),
        ("[get_cells {GEN_BLK_*__U_SYNC/Q_REG}]", ["gsync"]),
        ("[get_cells gen_if_u_gi/q_reg]", ["isync@rtl.gen_if.u_gi"]),
        ("[get_pins gen_if_u_gi_q_reg/D]", ["isync@rtl.gen_if.u_gi"]),
    ],
)
def test_vhdl_names(tmp_path: Path, fixtures_dir: Path, obj: str, waived: list[str]) -> None:
    payload, warnings, _graph = _built(
        tmp_path, fixtures_dir, f"set_false_path -to {obj}\n", design="flat.vhd"
    )
    ends = [
        "@".join([str(e["reader_id"]).rsplit(".", 1)[1].removesuffix("_ff"), *e["instances"]])
        for e in payload["cdc_suppressed"]
    ]
    assert (ends, warnings) == (waived, [])


@pytest.mark.parametrize(
    ("name", "paths"),
    [
        ("u_x_y_z", "instance paths (u_x/y_z, u_x_y/z)"),
        ("u_x_y_z/q_reg", "paths (u_x/y_z/q_reg, u_x_y/z/q_reg)"),
        ("u_x_y_z_q_reg", "paths (u_x/y_z/q_reg, u_x_y/z/q_reg)"),
    ],
)
def test_vhdl_ambiguous_names(tmp_path: Path, fixtures_dir: Path, name: str, paths: str) -> None:
    payload, warnings, _graph = _built(
        tmp_path, fixtures_dir, f"set_false_path -to [get_cells {name}]\n", design="flat.vhd"
    )
    assert warnings == [
        f"SDC get_cells name {name!r} (c.sdc:3) reads as 2 flattened {paths}; "
        "it names none of them, so name one by its path",
        _no_net(name),
    ]
    assert _waived(payload) == []
