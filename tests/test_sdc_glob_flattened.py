"""A glob step of an SDC object's path that matches a real instance is still
read as a flattened name (#418).

With ``u_x/y_z`` holding ``n`` and a real ``u_x_y`` that does not,
``[get_nets {u_x_*/n}]`` was read as a real path only: it matched no net, and
kept a CONSTRAINS edge by its bare leaf name. #351's "a real name wins" is a
rule about an exact name; a glob is a set of names, so only its readings that
hold the object count (#397):

* a real instance path that holds it decides, as before: the glob names every
  such instance, and no flattened name besides;
* else the flattened names that hold it are named, through ``via``; one that
  reads as several paths is ambiguous;
* else the object matches no net and has no edge.

The same for a register, ``set_case_analysis``, a clock, a generated clock's
``-source`` (#413) and a black-box pin (#416), in SV and VHDL. The objects a
clock is defined on keep the edge they had when they match no net (#424).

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
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_glob_flattened"
_LEAF = "sdc_flattened_leaf"

#: ``(net, via, confidence)`` of a CONSTRAINS edge.
_Edge = tuple[str, str, float]


def _built(
    root: Path, fixtures_dir: Path, design: str, line: str
) -> tuple[dict[str, Any], list[str], list[_Edge]]:
    """The clock payload, the SDC warnings and the edges of *line*, line 3 of
    ``c.sdc`` after the clocks ``a`` / ``b``, on *design* (a file of this
    topic's fixtures, or ``<topic>/<file>``)."""
    src = fixtures_dir / (design if "/" in design else f"{_DIR}/{design}")
    shutil.copy(src, root / src.name)
    (root / "c.sdc").write_text((fixtures_dir / _DIR / "clocks.sdc").read_text() + line + "\n")
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    edges = sorted(
        (
            dst.split(":")[-1],
            "/".join(graph.nodes[v]["name"] for v in data["attrs"].get("via") or ()),
            data["confidence"],
        )
        for _src, dst, data in graph.edges(data=True)
        if data["kind"] is EdgeKind.CONSTRAINS and data["attrs"]["line_span"][0] == 3
    )
    return payload, [w for w in report.warnings if "SDC " in w], edges


def _waived(payload: dict[str, Any]) -> list[str]:
    """Each waived crossing's net, by its unit and the copies it stands for."""
    return sorted(
        "@".join([str(e["signal_id"]).split(":")[-1], *e.get("instances", ())])
        for e in payload.get("cdc_suppressed", ())
    )


def _no_net(name: str) -> str:
    return f"SDC set_false_path object {name!r} (c.sdc:3) matches no net; it waives nothing"


def _ambiguous(query: str, name: str, *paths: str) -> str:
    return (
        f"SDC {query} name {name!r} (c.sdc:3) reads as {len(paths)} flattened paths "
        f"({', '.join(paths)}); it names none of them, so name one by its path"
    )


# -- the issue's rows, SV and VHDL ----------------------------------------------------

_DESIGNS = pytest.mark.parametrize("design", [f"{_LEAF}/leaf.sv", f"{_LEAF}/leaf.vhd"])


@_DESIGNS
@pytest.mark.parametrize(
    "obj",
    [
        "-through [get_nets {u_x_*/n}]",
        "-through [get_nets {u_x_y*/n}]",
        "-through [get_nets {u_x_[xy]*/n}]",
        "-from [get_cells {u_x_*/n_reg}]",
        "-from [get_cells {u_x_*:n_reg}]",
        "-through [get_pins {u_x_*/n_reg/Q}]",
        # No real instance matches: as before (#373, #397).
        "-through [get_nets {u_x_*_z/n}]",
        "-through [get_nets {u_x_?_z/n}]",
    ],
)
def test_the_flattened_reading_is_named(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str
) -> None:
    payload, warnings, edges = _built(tmp_path, fixtures_dir, design, f"set_false_path {obj}")
    assert [(dst.split(".")[-1], via, conf) for dst, via, conf in edges] == [("n", "u_x/y_z", 0.8)]
    assert warnings == []
    assert "unmatched_names" not in payload
    assert [e["signal_name"] for e in payload["cdc_suppressed"]] == ["n"]
    assert [e["signal_name"] for e in payload["cdc_suspects"]] == ["m"]


@pytest.mark.parametrize("obj", ["{U_X_*/N}", "{u_X_Y*/n}"])
def test_vhdl_glob_matches_in_any_case(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    payload, warnings, edges = _built(
        tmp_path, fixtures_dir, f"{_LEAF}/leaf.vhd", f"set_false_path -through [get_nets {obj}]"
    )
    assert [via for _dst, via, _c in edges] == ["u_x/y_z"]
    assert (warnings, len(payload["cdc_suppressed"])) == ([], 1)


@_DESIGNS
@pytest.mark.parametrize("obj", ["[get_nets {u_x_*/n}]", "[get_pins {u_x_*/n_reg/Q}]"])
@pytest.mark.parametrize(
    "command",
    [
        "set_case_analysis 0 {}",
        "create_clock -name z -period 3 {}",
        "create_generated_clock -name z -divide_by 2 -source {} [get_ports d0]",
    ],
    ids=["case-analysis", "clock", "generated-source"],
)
def test_the_other_commands_read_it_alike(
    tmp_path: Path, fixtures_dir: Path, design: str, command: str, obj: str
) -> None:
    payload, warnings, edges = _built(tmp_path, fixtures_dir, design, command.format(obj))
    named = [(dst.split(".")[-1], via, conf) for dst, via, conf in edges if via]
    assert named == [("n", "u_x/y_z", 0.8)]
    assert not [e for e in edges if not e[1] and e[0].endswith("n")]
    assert warnings == []
    assert "unmatched_names" not in payload
    assert len(payload.get("static_nets", ())) == ("case" in command)


@_DESIGNS
@pytest.mark.parametrize("leaf", ["nosuch", "q0"])
def test_no_reading_has_no_edge(tmp_path: Path, fixtures_dir: Path, design: str, leaf: str) -> None:
    """``q0`` is a port of ``top`` only: not bound by its leaf name."""
    payload, warnings, edges = _built(
        tmp_path, fixtures_dir, design, f"set_false_path -through [get_nets {{u_x_*/{leaf}}}]"
    )
    assert edges == []
    assert warnings == [_no_net(f"u_x_*/{leaf}")]
    assert payload["unmatched_names"] == [
        {"source": "set_false_path", "name": f"u_x_*/{leaf}", "file": "c.sdc", "line": 3}
    ]


# -- a real path that holds the object decides ------------------------------------------


@pytest.mark.parametrize(
    ("design", "obj", "waived"),
    [
        # The glob's real instance, one level down.
        (f"{_LEAF}/leaf.sv", "-through [get_nets {u_x_*/z/m}]", ["leaf_b.m"]),
        # u_x_y holds n: u_x/y_z's, a flattened name of the glob, stays listed.
        ("both.sv", "-through [get_nets {u_x_*/n}]", ["leaf_c.n"]),
        ("both.sv", "-from [get_cells {u_x_*/n_reg}]", ["leaf_c.n"]),
        ("both.sv", "-through [get_nets {u*/n}]", ["leaf_c.n"]),
        # Every real instance, not an ambiguity.
        ("many.sv", "-through [get_nets {*/m}]", ["leaf_b.m"]),
        ("steps.sv", "-through [get_nets {*/n}]", ["leaf_a.n"]),
        ("steps.sv", "-through [get_nets {u_x*/y_z/n}]", ["leaf_a.n"]),
        # A component bound by a configuration (by name only: its target
        # is the component), and one step up.
        ("cfg.vhd", "-through [get_nets {u_x_*/n}]", ["rtl.n@rtl.u_x_c"]),
        ("cfg.vhd", "-through [get_nets {U_X_*/Y_Z/N}]", ["rtl.n@rtl.u_x_m.y_z"]),
        # A real black box with the pin: the parsed y_z's A stays listed.
        ("boxreal.sv", "-through [get_pins {u_x_*/A}]", ["top.a"]),
        ("boxreal.sv", "-through [get_nets {u_x_*/A}]", ["top.a"]),
    ],
)
def test_a_real_path_that_holds_it_wins(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str, waived: list[str]
) -> None:
    payload, warnings, edges = _built(tmp_path, fixtures_dir, design, f"set_false_path {obj}")
    assert _waived(payload) == waived
    assert warnings == []
    assert {via for _dst, via, _c in edges} == {""}  # read by its names, as before


@pytest.mark.parametrize(
    ("name", "conf"), [("u_x_y/n", 0.6), ("u_x_y/m", 1.0)], ids=["not-held", "held"]
)
def test_an_exact_real_name_wins(
    tmp_path: Path, fixtures_dir: Path, name: str, conf: float
) -> None:
    """#351 for an exact name: the real ``u_x_y`` decides, though the
    flattened ``u_x/y`` holds ``n``; the glob names it, as ``u_x_y`` does not."""
    line = "set_false_path -through [get_nets {}]"
    payload, warnings, edges = _built(tmp_path, fixtures_dir, "shadow.sv", line.format(name))
    held = name.endswith("m")
    assert (warnings, _waived(payload)) == (([], ["leaf_b.m"]) if held else ([_no_net(name)], []))
    assert {(via, c) for _dst, via, c in edges} == {("", conf)}
    payload, warnings, edges = _built(tmp_path, fixtures_dir, "shadow.sv", line.format("{u_x_*/n}"))
    assert (warnings, _waived(payload)) == ([], ["leaf_a.n"])
    assert edges == [("leaf_a.n", "u_x/y", 0.8)]


# -- several flattened names, arrays, loops, scopes, steps ------------------------------


@pytest.mark.parametrize(
    ("design", "obj", "waived", "vias"),
    [
        # Two names, each read one way: the glob names both, as {u_x_*_z/n} did.
        (
            "many.sv",
            "-through [get_nets {u_x_*/n}]",
            ["leaf_a.n@mid.y_z", "leaf_c.n@mid.w"],
            ["u_x/w", "u_x/y_z"],
        ),
        # An array's elements and a loop's iterations: s_v_0_, s_g_1__t.
        ("many.sv", "-through [get_nets {s_[pv]*/n}]", ["leaf_a.n@arr.v"], ["s/v"]),
        ("many.sv", "-from [get_cells {s_[pv]*1_/n_reg}]", ["leaf_a.n@arr.v[1]"], ["s/v"]),
        ("many.sv", "-through [get_nets {s_[pg]*0*/n}]", ["leaf_c.n@arr.g[0].t"], ["s/t"]),
        # The real instance the glob names is in the generate block h.
        ("scope.sv", "-through [get_nets {*/u_h/n}]", ["leaf_c.n"], ["u_h"]),
        ("scope.sv", "-through [get_nets {g/u_x_*/m}]", ["leaf_b.m@top.g.u_x_y"], ["u_x_y"]),
        ("scope.sv", "-through [get_nets {g_u_x_*/n}]", ["leaf_a.n"], ["u_x/y_z"]),
        # Several steps, exact, real globs and flattened ones.
        (
            "steps.sv",
            "-through [get_nets {u_c1/u_x_*/n}]",
            ["leaf_a.n@top.u_c1.u_x.y_z"],
            ["u_c1/u_x/y_z"],
        ),
        # u_c1 is a real instance, so not the flattened u/c1 too.
        (
            "steps.sv",
            "-from [get_cells {u_c*/u_x_*/n_reg}]",
            ["leaf_a.n@top.u_c1.u_x.y_z@top.u_c2.u_x.y_z"],
            ["u_c1/u_x/y_z", "u_c2/u_x/y_z"],
        ),
        # Unchanged: a path with a step no instance matches keeps the
        # flattened readings it had.
        (
            "steps.sv",
            "-through [get_nets {u_c*/u_x_?_z/n}]",
            ["leaf_a.n@deep.c1.u_x.y_z"],
            ["u/c1/u_x/y_z"],
        ),
        # Which had none for a real step beside a flattened one.
        (
            "steps.sv",
            "-through [get_nets {u_c2*/u_x_?_z/n}]",
            ["leaf_a.n@top.u_c2.u_x.y_z"],
            ["u_c2/u_x/y_z"],
        ),
    ],
)
def test_readings_through_via(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str, waived: list[str], vias: list[str]
) -> None:
    payload, warnings, edges = _built(tmp_path, fixtures_dir, design, f"set_false_path {obj}")
    assert warnings == []
    assert _waived(payload) == waived
    assert sorted(via for _dst, via, _c in edges) == vias


@pytest.mark.parametrize(
    "obj",
    [
        "{u_*/n}",  # a plain step does not reach into a generate block (#401)
        "{u_x*/n}",
        "{h/u_x_*/n}",
    ],
)
def test_a_scope_is_named(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    payload, warnings, edges = _built(
        tmp_path, fixtures_dir, "scope.sv", f"set_false_path -through [get_nets {obj}]"
    )
    assert (edges, warnings, _waived(payload)) == ([], [_no_net(obj.strip("{}"))], [])


@pytest.mark.parametrize("command", ["set_false_path -through", "set_case_analysis 0"])
@pytest.mark.parametrize(
    ("query", "tail"), [("get_nets", "/div"), ("get_pins", "/div_reg/Q")], ids=["net", "register"]
)
def test_one_name_read_two_ways_is_ambiguous(
    tmp_path: Path, fixtures_dir: Path, command: str, query: str, tail: str
) -> None:
    payload, warnings, edges = _built(
        tmp_path, fixtures_dir, "clk.sv", f"{command} [{query} {{u_x_*{tail}}}]"
    )
    paths = [f"u_x/y_z{tail}", f"u_x_y/z{tail}"]
    assert edges == []
    assert warnings[0] == _ambiguous(query, f"u_x_*{tail}", *paths)
    assert len(warnings) == 2
    (entry,) = payload["unmatched_names"]
    assert (entry["flattened"], entry["flattened_instance"]) == (paths, False)
    assert not payload.get("static_nets")


# -- the objects a clock is defined on (#424) -------------------------------------------


@pytest.mark.parametrize("obj", ["[get_nets {%s/div}]", "[get_pins {%s/div_reg/Q}]"])
@pytest.mark.parametrize(
    ("glob", "via", "warned"),
    [("v_*", "v/y_z", 0), ("v_1*", "", 1), ("u_x_*", "", 2)],
    ids=["named", "none", "ambiguous"],
)
def test_a_clocks_own_object_keeps_its_edge(
    tmp_path: Path, fixtures_dir: Path, obj: str, glob: str, via: str, warned: int
) -> None:
    """Resolved, it has its ``via``; refused, it keeps the edge by its leaf
    name that the CLOCKED_BY promotion reads (#424)."""
    line = f"create_clock -name z -period 3 {obj % glob}"
    payload, warnings, edges = _built(tmp_path, fixtures_dir, "clk.sv", line)
    assert edges == [("dleaf.div", via, 0.8 if via else 1.0)]
    assert len(warnings) == warned
    divs = [d["min_confidence"] for d in payload["domains"] if d["clock"] == "div"]
    # Resolved, div is split per instance, as for the exact v/y_z/div.
    assert divs == ([1.0, 1.0] if via else [1.0])


def test_a_refused_clock_glob_in_a_scope_keeps_its_edge(tmp_path: Path, fixtures_dir: Path) -> None:
    """As above, where the glob's own path goes through a generate block."""
    line = "create_clock -name z -period 3 [get_nets {g/u_x_*/q2}]"
    _payload, warnings, edges = _built(tmp_path, fixtures_dir, "scope.sv", line)
    assert edges == [("top.q2", "", 1.0)]
    assert warnings == ["SDC clock 'z' object 'g/u_x_*/q2' (c.sdc:3) matches no net"]


# -- black-box pins (#416) --------------------------------------------------------------


@pytest.mark.parametrize("obj", ["{u_x_*/A}", "{u_x_?b/A}", "u_x_bb/A"])
def test_a_flattened_black_box_pin_is_named(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    payload, warnings, edges = _built(
        tmp_path, fixtures_dir, "box.sv", f"set_false_path -through [get_pins {obj}]"
    )
    assert (_waived(payload), warnings, edges) == (["xmid.a"], [], [])


def test_case_analysis_on_a_flattened_black_box_pin(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings, _edges = _built(
        tmp_path, fixtures_dir, "box.sv", "set_case_analysis 0 [get_pins {u_x_*/A}]"
    )
    assert (payload["static_nets"], warnings) == (["xmid.a"], [])


@pytest.mark.parametrize("obj", ["{u_x_*/B}", "{u_x_y*/A}"])
def test_a_black_box_pin_no_reading_holds(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    payload, warnings, _edges = _built(
        tmp_path, fixtures_dir, "box.sv", f"set_false_path -through [get_pins {obj}]"
    )
    assert (_waived(payload), warnings) == ([], [_no_net(obj.strip("{}"))])
