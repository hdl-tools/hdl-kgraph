"""A net whose instance path is folded into its name (#417).

A flattened netlist writes the net ``a_q`` of ``m/u`` as ``m_u_a_q``. The
register form (``m_u_q_reg``, #373) and a flattened prefix (``m_u/a_q``, #351)
resolved, but the net form matched no net. Now:

* a real net, port or instance the name reaches as written wins, and no other
  reading is tried (#351, #415);
* else each split at a ``_`` into an instance path and a net below it is a
  reading; exactly one that holds the net resolves, through ``via``, several
  are ambiguous (#397), none is the plain "matches no net", with no edge.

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
from hdl_kgraph.graph.builder import MAX_CELL_PATHS, _by_flat_name, _folds
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_folded_net"
_PINS = "sdc_register_output_pins"

#: ``(net, via, elements)`` of a CONSTRAINS edge.
_Edge = tuple[str, str, str]


def _built(
    root: Path, fixtures_dir: Path, design: str, lines: str
) -> tuple[dict[str, Any], list[str], list[_Edge]]:
    """The clock payload, the SDC warnings and the net edges of *lines*, from
    line 3 of ``c.sdc`` on, on *design* (a file of this topic's fixtures, or
    ``<topic>/<file>``)."""
    root.mkdir(parents=True, exist_ok=True)
    src = fixtures_dir / (design if "/" in design else f"{_DIR}/{design}")
    shutil.copy(src, root / src.name)
    (root / "c.sdc").write_text((fixtures_dir / _DIR / "clocks.sdc").read_text() + lines + "\n")
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:  # closes the connection
        assert clock_summary_sql(conn) == payload
    edges = sorted(
        (
            dst.split(":")[-1],
            "/".join(graph.nodes[v]["name"] for v in data["attrs"].get("via") or ()),
            ",".join(sel[1] for sel in data["attrs"].get("selects") or () if sel),
        )
        for _src, dst, data in graph.edges(data=True)
        if data["kind"] is EdgeKind.CONSTRAINS
        and data["attrs"]["line_span"][0] > 2
        and data["attrs"].get("query") in ("nets", "pins")
    )
    return payload, [w for w in report.warnings if "SDC " in w], edges


def _tags(entries: list[dict[str, Any]]) -> list[str]:
    return sorted(
        "@".join([str(e["signal_id"]).split(":")[-1], *e.get("instances", ())]) for e in entries
    )


def _waived(payload: dict[str, Any]) -> list[str]:
    return _tags(payload.get("cdc_suppressed", []))


def _listed(payload: dict[str, Any]) -> list[str]:
    return _tags(payload["cdc_suspects"])


def _no_net(name: str) -> str:
    return f"SDC set_false_path object {name!r} (c.sdc:3) matches no net; it waives nothing"


def _ambiguous(query: str, name: str, *paths: str) -> str:
    return (
        f"SDC {query} name {name!r} (c.sdc:3) reads as {len(paths)} flattened paths "
        f"({', '.join(paths)}); it names none of them, so name one by its path"
    )


# -- the issue's rows, SV and VHDL ----------------------------------------------------

_OBJECTS = [
    "-through [get_nets m_u_a_q]",
    "-from [get_nets m_u_a_q]",
    "-to [get_nets m_u_a_q]",
    "-through [get_pins m_u_a_q]",
    "-from [get_pins m_u_a_q]",
    "-through [get_nets {m_u_a_q[0]}]",
    "-through [get_nets m/u_a_q]",
    "-through [get_pins m/u_a_q]",
    "-through [get_nets {m_u_a_*}]",
    "-through [get_nets {m/u_a_*}]",
    "-through [get_nets {m*/u_a_q}]",
    "-through [get_nets {*_u_a_q}]",
    "-from [get_clocks a] -through [get_nets m_u_a_q] -to [get_clocks b]",
    # The Quartus forms: a flattened path, then a folded net.
    "-through [get_nets {m_u:a_q}]",
    "-through [get_nets {m:u_a_q}]",
]


@pytest.mark.parametrize("design", ["net.sv", "net.vhd"])
@pytest.mark.parametrize("obj", _OBJECTS)
def test_a_folded_net_names_one_copy(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str
) -> None:
    payload, warnings, edges = _built(tmp_path, fixtures_dir, design, f"set_false_path {obj}")
    unit, mid = ("leaf", "mid") if design == "net.sv" else ("rtl", "rtl")
    assert [(net, via) for net, via, _sel in edges] == [(f"{unit}.a_q", "m/u")]
    assert warnings == []
    assert "unmatched_names" not in payload
    assert _waived(payload) == [f"{unit}.a_q@{mid}.u"]
    assert f"{unit}.a_q@{mid}.v" in _listed(payload)


@pytest.mark.parametrize(
    ("obj", "net"),
    [
        ("M_U_A_Q", "a_q"),
        ("M/U_A_Q", "a_q"),
        ("{M_U_A_*}", "a_q"),
        ("{M_U:A_Q}", "a_q"),
        (r"{m_u_\B_q\}", r"\B_q" + "\\"),
        (r"{M_U_\B_q\}", r"\B_q" + "\\"),
    ],
)
def test_vhdl_names_match_in_any_case(
    tmp_path: Path, fixtures_dir: Path, obj: str, net: str
) -> None:
    line = f"set_false_path -through [get_nets {obj}]"
    payload, warnings, edges = _built(tmp_path, fixtures_dir, "net.vhd", line)
    assert [(dst, via) for dst, via, _sel in edges] == [(f"rtl.{net}", "m/u")]
    assert (warnings, len(payload["cdc_suppressed"])) == ([], 1)


@pytest.mark.parametrize(
    ("design", "name"),
    [
        ("net.sv", "m_u_nosuch"),
        ("net.sv", "m/u_nosuch"),
        ("net.sv", "m_nosuch_a_q"),
        ("net.sv", "nosuch_a_q"),
        ("net.sv", "M_U_a_q"),  # SV names match exactly
        ("net.sv", "m_u:nosuch"),
        ("net.sv", "M_u:a_q"),
        ("net.sv", "m_u_a_q_"),
        ("net.vhd", "m_u_\\b_q\\"),  # an extended identifier: as written
        ("net.vhd", "m_u_b_q"),
        ("elems.sv", "u_7__a_q"),  # out of range
        ("elems.sv", "u_a_q"),  # an array with no index names no element (#427)
        ("elems.sv", "w_a_q"),  # w is in a generate block (#401)
        ("elems.sv", "gen_blk_w_a_q"),
        ("elems.sv", "u[7]_a_q"),  # as u_7__a_q; u[1]_a_q is a name (#530)
    ],
)
def test_no_reading_is_a_plain_miss(
    tmp_path: Path, fixtures_dir: Path, design: str, name: str
) -> None:
    line = f"set_false_path -through [get_nets {{{name}}}]"
    payload, warnings, edges = _built(tmp_path, fixtures_dir, design, line)
    shown = name.replace("\\", "\\\\")
    assert warnings == [
        f"SDC set_false_path object '{shown}' (c.sdc:3) matches no net; it waives nothing"
    ]
    assert edges == []
    assert _waived(payload) == []
    assert payload["unmatched_names"] == [
        {"source": "set_false_path", "name": name, "file": "c.sdc", "line": 3}
    ]


# -- set_case_analysis and clocks ------------------------------------------------------


@pytest.mark.parametrize("obj", ["[get_nets p1_sel]", "[get_pins p1_sel]", "[get_nets {p1_se*}]"])
def test_case_analysis_ties_the_folded_net(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    case = f"{_PINS}/case.sv"
    payload, warnings, edges = _built(
        tmp_path / "net", fixtures_dir, case, f"set_case_analysis 0 {obj}"
    )
    register, *_ = _built(
        tmp_path / "reg", fixtures_dir, case, "set_case_analysis 0 [get_pins p1_sel_reg/Q]"
    )
    assert ("cleaf.sel", "p1", "") in edges
    assert warnings == []
    assert payload == register
    assert _listed(payload) == ["cleaf.m@top.p2"]


def test_a_clock_is_defined_on_the_folded_net(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings, edges = _built(
        tmp_path,
        fixtures_dir,
        f"{_PINS}/clock.sv",
        "create_clock -name e -period 13 [get_ports cd]\n"
        "create_clock -name z -period 3 [get_nets p1_div]\n"
        "set_false_path -from [get_clocks z] -to [get_clocks {b e}]",
    )
    assert edges == [("dleaf.div", "p1", "")]
    assert warnings == []
    assert _waived(payload) == ["dleaf.a_q@top.p1"]
    assert _listed(payload) == ["dleaf.a_q@top.p2"]


def test_a_generated_clock_source_is_a_folded_net(tmp_path: Path, fixtures_dir: Path) -> None:
    lines = (
        "create_clock -name z -period 3 [get_nets {0}div]\n"
        "create_generated_clock -name g -divide_by 1 -source [get_nets {0}div] [get_nets {1}div]"
    )
    folded, warnings, edges = _built(
        tmp_path / "f", fixtures_dir, "clk.sv", lines.format("p1_", "p2_")
    )
    path, *_ = _built(tmp_path / "p", fixtures_dir, "clk.sv", lines.format("p1/", "p2/"))
    assert warnings == []
    assert edges == [("dleaf.div", "p1", ""), ("dleaf.div", "p1", ""), ("dleaf.div", "p2", "")]
    (group,), (twin,) = folded["same_clock"], path["same_clock"]
    assert group["domains"] == twin["domains"] == ["p1.div", "p2.div"]
    assert {**folded, "same_clock": 0} == {**path, "same_clock": 0}


# -- elements and generate scopes: as the path form ------------------------------------


@pytest.mark.parametrize(
    ("name", "path", "waived"),
    [
        ("u_1__a_q", "u[1]/a_q", ["leaf.a_q@top.u[1]"]),
        ("u[1]_a_q", "u[1]/a_q", ["leaf.a_q@top.u[1]"]),
        ("u_[0]__a_q", "u[0]/a_q", ["leaf.a_q@top.u[0]"]),
        ("u_*__a_q", "u[*]/a_q", ["leaf.a_q"]),
        ("g_w_a_q", "g.w/a_q", ["gleaf.a_q"]),
        ("g/w_a_q", "g.w/a_q", ["gleaf.a_q"]),
        ("gen_blk_0__w_a_q", "gen_blk[0].w/a_q", ["lleaf.a_q@top.gen_blk[0].w"]),
        ("gen_blk_*__w_a_q", "gen_blk[*].w/a_q", ["lleaf.a_q"]),
        ("gen_blk[1]/w_a_q", "gen_blk[1].w/a_q", ["lleaf.a_q@top.gen_blk[1].w"]),
        ("gen_blk:1:w_a_q", "gen_blk[1].w/a_q", ["lleaf.a_q@top.gen_blk[1].w"]),
        ("gen_blk_1__w:a_q", "gen_blk[1].w/a_q", ["lleaf.a_q@top.gen_blk[1].w"]),
    ],
)
@pytest.mark.parametrize("query", ["get_nets", "get_pins"])
def test_elements_and_scopes(
    tmp_path: Path, fixtures_dir: Path, name: str, path: str, waived: list[str], query: str
) -> None:
    def build(sub: str, obj: str) -> tuple[dict[str, Any], list[str], list[_Edge]]:
        line = f"set_false_path -through [{query} {{{obj}}}]"
        return _built(tmp_path / sub, fixtures_dir, "elems.sv", line)

    payload, warnings, edges = build("folded", name)
    twin, _said, twin_edges = build("path", path)
    assert warnings == []
    assert edges == twin_edges
    assert _waived(payload) == waived
    assert _listed(payload) == _listed(twin)


# -- several readings -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "name", "paths"),
    [
        ("get_nets", "u_x_y_n", ["u_x/y_n", "u_x_y/n"]),
        ("get_pins", "u_x_y_n[0]", ["u_x/y_n[0]", "u_x_y/n[0]"]),
        ("get_nets", "u_x_y_*", ["u_x/y_n", "u_x_y/n"]),
        ("get_nets", "u*_y_n", ["u_x/y_n", "u_x_y/n"]),
    ],
)
def test_several_readings_are_ambiguous(
    tmp_path: Path, fixtures_dir: Path, query: str, name: str, paths: list[str]
) -> None:
    line = f"set_false_path -through [{query} {{{name}}}]"
    payload, warnings, edges = _built(tmp_path, fixtures_dir, "ambig.sv", line)
    assert warnings == [_ambiguous(query, name, *paths), _no_net(name)]
    assert edges == []
    assert _waived(payload) == []
    assert payload["unmatched_names"] == [
        {
            "source": "set_false_path",
            "name": name,
            "file": "c.sdc",
            "line": 3,
            "flattened": paths,
            "flattened_instance": False,
        }
    ]


@pytest.mark.parametrize(
    ("line", "source"),
    [
        ("set_case_analysis 0 [get_nets u_x_y_n]", "set_case_analysis"),
        ("create_clock -name z -period 3 [get_nets u_x_y_n]", "sdc_clock"),
    ],
)
def test_ambiguous_case_analysis_and_clock(
    tmp_path: Path, fixtures_dir: Path, line: str, source: str
) -> None:
    payload, warnings, edges = _built(tmp_path, fixtures_dir, "ambig.sv", line)
    assert warnings[0] == _ambiguous("get_nets", "u_x_y_n", "u_x/y_n", "u_x_y/n")
    assert edges == []
    (row,) = payload["unmatched_names"]
    assert (row["source"], row["flattened"]) == (source, ["u_x/y_n", "u_x_y/n"])


@pytest.mark.parametrize("obj", ["h/u_x_y_n", "{h*/u_x_y_n}"])
def test_an_ambiguous_clock_object_binds_nothing(
    tmp_path: Path, fixtures_dir: Path, obj: str
) -> None:
    """Not ``other.u_x_y_n`` either, which only shares the leaf name: the
    CLOCKED_BY promotion would back that net's clock with it (#424)."""
    design = "under.sv"
    line = f"create_clock -name z -period 3 [get_nets {obj}]"
    _payload, warnings, edges = _built(tmp_path / "clock", fixtures_dir, design, line)
    prefix = obj.strip("{}").split("/")[0]
    paths = (f"{prefix}/u_x/y_n", f"{prefix}/u_x_y/n")
    assert warnings[0] == _ambiguous("get_nets", obj.strip("{}"), *paths)
    assert edges == []
    line = f"set_false_path -through [get_nets {obj}]"
    payload, warnings, edges = _built(tmp_path / "path", fixtures_dir, design, line)
    assert warnings[0] == _ambiguous("get_nets", obj.strip("{}"), *paths)
    assert (edges, _waived(payload)) == ([], [])


@pytest.mark.parametrize("name", ["u_x_y_m", "u_x_y_m*", "u*_y_m"])
def test_only_a_reading_that_holds_the_net_counts(
    tmp_path: Path, fixtures_dir: Path, name: str
) -> None:
    line = f"set_false_path -through [get_nets {{{name}}}]"
    payload, warnings, edges = _built(tmp_path, fixtures_dir, "ambig.sv", line)
    assert (warnings, edges) == ([], [("xa.y_m", "u_x", "")])
    assert _waived(payload) == ["xa.y_m"]


def test_a_glob_names_every_net_that_reads_one_way(tmp_path: Path, fixtures_dir: Path) -> None:
    line = "set_false_path -through [get_nets {m_?_a_q}]"
    payload, warnings, edges = _built(tmp_path, fixtures_dir, "net.sv", line)
    assert (warnings, edges) == ([], [("leaf.a_q", "m/u", ""), ("leaf.a_q", "m/v", "")])
    assert _waived(payload) == ["leaf.a_q@mid.u@mid.v"]


# -- a real name wins ------------------------------------------------------------------


def test_a_real_net_of_the_name_wins(tmp_path: Path, fixtures_dir: Path) -> None:
    line = "set_false_path -through [get_nets u_a_q]"
    payload, warnings, edges = _built(tmp_path, fixtures_dir, "real.sv", line)
    assert (warnings, edges) == ([], [("top.u_a_q", "", "")])
    assert (_waived(payload), _listed(payload)) == (["top.u_a_q"], ["leaf.a_q"])


@pytest.mark.parametrize(
    ("name", "edges", "waived"),
    [
        # A net of that name in any module: matched by its leaf, as before,
        # though t/a_q folds to it too.
        ("t_a_q", [("other.t_a_q", "", "")], ["other.t_a_q"]),
        ("s_a_q", [("mid.s_a_q", "", "")], ["mid.s_a_q"]),
        ("*_a_q", [(f"{n}_a_q", "", "") for n in ("mid.s", "other.t", "other.v")], None),
        # Under the path m, its own net s_a_q wins; the v_a_q of another
        # module is not reached, so m/v's a_q is the one named.
        ("m/s_a_q", [("mid.s_a_q", "", "")], ["mid.s_a_q"]),
        ("m:s_a_q", [("mid.s_a_q", "m", "")], ["mid.s_a_q"]),
        ("m/v_a_q", [("leaf.a_q", "m/v", "")], ["leaf.a_q@mid.v"]),
        ("m*/v_a_q", [("leaf.a_q", "m/v", "")], ["leaf.a_q@mid.v"]),
        # mid's instance is called u_a_q.
        ("u_a_q", [], []),
        ("m/u_a_q", [], []),
        ("m:u_a_q", [], []),
        # A pin of the black-box cell bb, which the graph binds to no net.
        ("bb/t_a_q", [("other.t_a_q", "", "")], []),
    ],
)
def test_names_a_real_object_keeps(
    tmp_path: Path,
    fixtures_dir: Path,
    name: str,
    edges: list[_Edge],
    waived: list[str] | None,
) -> None:
    # A name without a path is one of the top level only since #582.
    every = "-hierarchical " if set(name).isdisjoint("/:") else ""
    line = f"set_false_path -through [get_nets {every}{{{name}}}]"
    payload, warnings, found = _built(tmp_path, fixtures_dir, "taken.sv", line)
    assert found == edges
    assert _waived(payload) == (
        ["mid.s_a_q", "other.t_a_q", "other.v_a_q"] if waived is None else waived
    )
    assert warnings == ([] if waived != [] else [_no_net(name)])


def test_a_net_and_a_folded_net_of_one_flattened_name(tmp_path: Path, fixtures_dir: Path) -> None:
    """``m_s_a_q`` is ``mid``'s own ``s_a_q`` or the ``a_q`` of its ``s``."""
    line = "set_false_path -through [get_nets m_s_a_q]"
    payload, warnings, edges = _built(tmp_path, fixtures_dir, "taken.sv", line)
    assert warnings[0] == _ambiguous("get_nets", "m_s_a_q", "m/s/a_q", "m/s_a_q")
    assert (edges, _waived(payload)) == ([], [])


# -- the split ------------------------------------------------------------------------


def test_folds() -> None:
    assert _folds("m_u_q") == [("m", "u_q"), ("m_u", "q")]
    assert _folds("u_1__q") == [("u", "1__q"), ("u_1", "_q"), ("u_1_", "q")]
    assert _folds("_q") == _folds("q_") == _folds("q") == _folds("") == []
    assert _folds("m.u_q") == []
    # After the index of an element, which is no net's (#530).
    assert _folds("u[1]_q") == [("u[1]", "q")]
    assert _folds("m_u[1]_a_q") == [("m_u[1]", "a_q"), ("m_u[1]_a", "q")]
    # Not inside a glob class or a VHDL extended identifier.
    assert _folds("m_[a_]q") == [("m", "[a_]q")]
    assert _folds("m_\\a_[0]\\") == [("m", "\\a_[0]\\")]
    assert _folds("m_\\a[0]_b\\") == [("m", "\\a[0]_b\\")]
    assert len(_folds("a" + "_a" * MAX_CELL_PATHS)) == MAX_CELL_PATHS
    assert _folds("a" + "_a" * (MAX_CELL_PATHS + 1)) == []


def test_a_collapsed_index_matches_each_of_its_names() -> None:
    names = {"u_#__q": {1: "u[*]/q"}, "u_1__q": {2: "u_1_/q"}, "u_x__q": {3: "u_x_/q"}}
    assert _by_flat_name(names) == [{1: "u[*]/q", 2: "u_1_/q"}, {2: "u_1_/q"}, {3: "u_x_/q"}]


def test_a_long_name_of_known_steps_is_read_fast(tmp_path: Path, fixtures_dir: Path) -> None:
    """Every ``_`` of the name joins two instance names of the design, in
    exponentially many ways, none of which ends in a net."""
    root = tmp_path / "long"
    root.mkdir()
    insts = " ".join(f"leaf {'_'.join('a' * n)} ();" for n in range(1, 6))
    (root / "t.sv").write_text(
        f"module leaf(input logic q); endmodule\nmodule top; {insts} endmodule\n"
    )
    name = "_".join("a" * 80)
    lines = [f"set_false_path -through [get_nets {name}_{leaf}]" for leaf in ("b_q", "q")]
    (root / "c.sdc").write_text("\n".join(lines) + "\n")
    report = run_build(root, options=BuildOptions())
    assert sum("matches no net" in w for w in report.warnings) == 2
    assert not any("reads as" in w for w in report.warnings)
