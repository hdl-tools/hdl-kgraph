"""A Quartus ``:`` register path of a single instance step (#412).

``{m:p1:a_q_reg}`` named ``m.p1``'s register, but ``{p1:a_q_reg}``, with one
instance step, matched no net: pass 2 looked for a ``:`` in the instance path
only, took ``p1`` for a plain path the analyses read by name, and they split
names at ``/`` only. A false path, a tie or a clock written that way did
nothing (with a warning).

Now a ``:`` before the register cell or its pin counts too, so the path binds
the register through its instances, as one of several steps does, and gives
what its ``/`` twin gives. What the object named before stays: an instance a
glob matches, and nothing for Quartus's ``entity:instance`` spelling.

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.graph.clocks import REGISTER_QUERY, quartus_register_path
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_quartus_one_level"
_PINS = "sdc_register_output_pins"
_SHADOW = "sdc_register_shadow"
_CLOCKS = (("a", "ca"), ("b", "cb"), ("c", "cc"), ("e", "cd"))

#: ``(net or instance, query, via)`` of a CONSTRAINS edge.
_Edge = tuple[str, str, str]


def _built(
    root: Path, design: Path, line: str, *edits: tuple[str, str]
) -> tuple[dict[str, Any], list[str], list[_Edge]]:
    """The clock payload, the SDC warnings and the edges of the constraint
    *line*, after a clock on each clock port of *design* with *edits*."""
    text = design.read_text()
    for old, new in edits:
        assert old in text
        text = text.replace(old, new)
    root.mkdir(parents=True, exist_ok=True)
    (root / design.name).write_text(text)
    pre = [f"create_clock -name {c} -period {len(p) + 3} [get_ports {p}]" for c, p in _CLOCKS]
    pre = [clock for clock, (_c, port) in zip(pre, _CLOCKS, strict=True) if port in text]
    (root / "c.sdc").write_text("\n".join([*pre, line]) + "\n")
    at = len(pre) + 1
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
            str(data["attrs"].get("query")),
            "/".join(graph.nodes[v]["name"] for v in data["attrs"].get("via") or ()),
        )
        for _src, dst, data in graph.edges(data=True)
        if data["kind"] is EdgeKind.CONSTRAINS and data["attrs"]["line_span"][0] == at
    )
    return payload, [w for w in report.warnings if "SDC " in w], edges


def _ends(entries: list[dict[str, Any]]) -> list[str]:
    """Each crossing's launching net, and the copies it stands for."""
    return sorted("@".join([str(e["signal_name"]), *e.get("instances", ())]) for e in entries)


def _waived(payload: dict[str, Any]) -> list[str]:
    return _ends(payload.get("cdc_suppressed", []))


def _listed(payload: dict[str, Any]) -> list[str]:
    return _ends(payload["cdc_suspects"])


def _result(payload: dict[str, Any], warnings: list[str]) -> tuple[list[str], list[str], list[str]]:
    return _waived(payload), _listed(payload), warnings


_Z = (
    "create_clock -name z -period 3 {}\n"
    "set_false_path -from [get_clocks z] -to [get_clocks {{b e}}]"
)

# -- the issue's rows --------------------------------------------------------------------

_P1, _P2 = ["m@top.p1"], ["m@top.p2"]
_FALSE_PATHS = [
    "-from [get_cells {p1:a_q_reg}]",
    "-from [get_pins {p1:a_q_reg:Q}]",
    "-from [get_pins {p1:a_q_reg/Q}]",
    "-from [get_pins {p1/a_q_reg:Q}]",
    "-through [get_pins {p1:a_q_reg:Q}]",
    "-to [get_cells {p1:q_reg}]",
    "-to [get_pins {p1:q_reg:D}]",
    "-to [get_pins {p1:q_reg/D}]",
    "-to [get_pins {p1:q_reg[0]:D}]",
]


@pytest.mark.parametrize("obj", _FALSE_PATHS)
def test_false_path_waives_the_copy_named(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    payload, warnings, edges = _built(
        tmp_path, fixtures_dir / _PINS / "case.sv", f"set_false_path {obj}"
    )
    assert _result(payload, warnings) == (_P1, _P2, [])
    assert [(query, via) for _net, query, via in edges] == [("registers", "p1")]
    assert "unmatched_names" not in payload


@pytest.mark.parametrize("pin", ["p1:sel_reg/Q", "p1:sel_reg:Q", "p1/sel_reg:Q"])
def test_case_analysis_ties_the_copy_named(tmp_path: Path, fixtures_dir: Path, pin: str) -> None:
    design = fixtures_dir / _PINS / "case.sv"
    payload, warnings, edges = _built(
        tmp_path / "pin", design, f"set_case_analysis 0 [get_pins {{{pin}}}]"
    )
    assert _result(payload, warnings) == ([], _P2, [])
    assert edges == [("cleaf.sel", "registers", "p1")]
    net, _w, _e = _built(tmp_path / "net", design, "set_case_analysis 0 [get_nets p1/sel]")
    assert payload == net


@pytest.mark.parametrize("pin", ["p1:div_reg:Q", "p1:div_reg/Q", "p1/div_reg:Q", "p1:div_reg:QN"])
def test_clock_is_on_the_copy_named(tmp_path: Path, fixtures_dir: Path, pin: str) -> None:
    payload, warnings, _edges = _built(
        tmp_path, fixtures_dir / _PINS / "clock.sv", _Z.format(f"[get_pins {{{pin}}}]")
    )
    assert _result(payload, warnings) == (["a_q@top.p1"], ["a_q@top.p2"], [])


@pytest.mark.parametrize("pin", ["p1:div_reg:Q", "p1:div_reg/Q"])
@pytest.mark.parametrize("own", [False, True], ids=["source", "target"])
def test_generated_clock_objects(tmp_path: Path, fixtures_dir: Path, pin: str, own: bool) -> None:
    """The ``-source`` object, or the generated clock's own: cg1 is p1's div."""
    pair = [f"[get_pins {{{pin}}}]", "[get_ports cg1]"]
    source, target = reversed(pair) if own else pair
    payload, warnings, _edges = _built(
        tmp_path,
        fixtures_dir / "sdc_generated_source" / "gen.sv",
        f"create_generated_clock -name g -source {source} -divide_by 1 {target}",
    )
    assert _result(payload, warnings) == ([], ["a_q@top.p2"], [])
    assert payload["same_clock_suppressed_count"] == 1


@pytest.mark.parametrize(
    "line",
    [
        "set_false_path -from [get_cells {p1:a_q_reg}]",
        "set_false_path -from [get_pins {p1:a_q_reg:Q}]",
        "set_false_path -from [get_pins {p1:a_q_reg/Q}]",
        "set_case_analysis 0 [get_pins {p1:sel_reg:Q}]",
    ],
)
def test_the_only_instance(tmp_path: Path, fixtures_dir: Path, line: str) -> None:
    payload, warnings, _edges = _built(tmp_path, fixtures_dir / _DIR / "one.sv", line)
    waived = [] if "case" in line else ["m"]
    assert _result(payload, warnings) == (waived, [], [])


# -- the same as its `/` twin --------------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "obj", "twin", "waived"),
    [
        # A glob step (#418): each copy.
        (f"{_PINS}/case.sv", "[get_cells {p*:a_q_reg}]", "[get_cells {p*/a_q_reg}]", 2),
        (f"{_PINS}/case.sv", "[get_cells {p?:a_*_reg}]", "[get_cells {p?/a_*_reg}]", 2),
        (f"{_PINS}/case.sv", "[get_cells {p1:*_reg}]", "[get_cells {p1/*_reg}]", 1),
        # Mixed separators, and a path that starts below the top.
        (f"{_SHADOW}/scopes.sv", "[get_cells {w_x/y:a_reg}]", "[get_cells w_x/y/a_reg]", 1),
        (f"{_SHADOW}/scopes.sv", "[get_pins {w_x/y/a_reg:Q}]", "[get_pins w_x/y/a_reg/Q]", 1),
        (f"{_SHADOW}/scopes.sv", "[get_cells {y:a_reg}]", "[get_cells y/a_reg]", 0),  # #647
        # An instance s_reg in u's generate block hides no register (#415).
        (f"{_SHADOW}/scopes.sv", "[get_cells {u:a_reg}]", "[get_cells u/a_reg]", 1),
        # VHDL: any case, and a generate block's or loop's u2 / u3 by its
        # scope only (#401).
        (f"{_DIR}/leaf.vhd", "[get_cells {U1:A_Q_REG}]", "[get_cells U1/A_Q_REG]", 1),
        (f"{_DIR}/leaf.vhd", "[get_pins {u1:a_q_reg:Q}]", "[get_pins u1/a_q_reg/Q]", 1),
        (f"{_DIR}/leaf.vhd", "[get_cells {u*:a_q_reg}]", "[get_cells {u*/a_q_reg}]", 1),
        (f"{_DIR}/leaf.vhd", "[get_cells {u2:a_q_reg}]", "[get_cells u2/a_q_reg]", 0),
        (f"{_DIR}/leaf.vhd", "[get_cells {u3:a_q_reg}]", "[get_cells u3/a_q_reg]", 0),
        # An array's elements are named with an index (#427).
        (f"{_PINS}/case_arr.sv", "[get_cells {u:a_q_reg}]", "[get_cells u/a_q_reg]", 0),
        (f"{_PINS}/case_arr.sv", "[get_cells {u:1:a_q_reg}]", "[get_cells {u[1]/a_q_reg}]", 1),
        (f"{_PINS}/case_arr.sv", "[get_cells {u*:a_q_reg}]", "[get_cells {u*/a_q_reg}]", 1),
        # x_s_reg is an instance of a block: no flattened x/s_reg (#351).
        (f"{_SHADOW}/ambig.sv", "[get_cells {x_s_reg:a_q_reg}]", "[get_cells x_s_reg/a_q_reg]", 0),
        # u is a copy under m1 and one under m2: which one? (#262)
        ("sdc_generated_source/nested.sv", "[get_cells {u:a_q_reg}]", "[get_cells u/a_q_reg]", 0),
        ("sdc_generated_source/nested.sv", "[get_cells {u:*_reg}]", "[get_cells u/*_reg]", 0),
        ("sdc_generated_source/nested.sv", "[get_cells {u*:*_reg}]", "[get_cells u*/*_reg]", 1),
    ],
)
def test_reads_as_its_slash_twin(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str, twin: str, waived: int
) -> None:
    results = []
    for name, text in (("colon", obj), ("slash", twin)):
        payload, warnings, _edges = _built(
            tmp_path / name, fixtures_dir / design, f"set_false_path -from {text}"
        )
        # One wholly waived reads with its copies or as one, never as listed.
        results.append((_waived(payload), _listed(payload), len(warnings)))
    (colon, colon_listed, colon_warned), (slash, slash_listed, slash_warned) = results
    assert (colon_listed, colon_warned) == (slash_listed, slash_warned)
    assert bool(colon) is bool(slash) is bool(waived)
    if colon_listed:
        assert colon == slash


# -- what names no register --------------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "obj"),
    [
        (f"{_PINS}/case.sv", "nosuch:a_q_reg"),  # no such instance (#424)
        (f"{_PINS}/case.sv", "p1:nosuch_reg"),
        (f"{_PINS}/case.sv", "cleaf:a_q_reg"),  # the unit, no instance
        (f"{_SHADOW}/scopes.sv", "w_x:a_reg"),  # a is one level below
        (f"{_SHADOW}/scopes.sv", "g:a_reg"),  # a block, no instance
        (f"{_DIR}/leaf.vhd", "b:a_q_reg"),
        # Quartus's entity:instance name of the instance s_reg of the unit
        # leaf, though an instance leaf holds a flop s.
        (f"{_DIR}/entity.sv", "leaf:s_reg"),
        (f"{_DIR}/entity.sv", "leaf:s*_reg"),
        (f"{_DIR}/entity.sv", "l*:s_reg"),
        # entity:instance|register with no `|` declared.
        (f"{_DIR}/entity.sv", "mid:leaf|a_reg"),
        (f"{_DIR}/entity.sv", "mid:leaf|s_reg"),
    ],
)
def test_names_nothing(tmp_path: Path, fixtures_dir: Path, design: str, obj: str) -> None:
    line = f"set_false_path -to [get_cells {{{obj}}}]"
    payload, warnings, edges = _built(tmp_path, fixtures_dir / design, line)
    assert (_waived(payload), edges) == ([], [])
    assert warnings == [
        f"SDC set_false_path object {obj!r} (c.sdc:3) matches no net; it waives nothing"
        if "case.sv" not in design
        else f"SDC set_false_path object {obj!r} (c.sdc:5) matches no net; it waives nothing"
    ]


def test_an_entity_named_step_is_an_instance(tmp_path: Path, fixtures_dir: Path) -> None:
    """The entity:instance reading needs an instance called as the cell:
    leaf:a_reg is the register a of the instance leaf."""
    payload, warnings, edges = _built(
        tmp_path, fixtures_dir / _DIR / "entity.sv", "set_false_path -from [get_cells leaf:a_reg]"
    )
    assert _result(payload, warnings) == (["a"], ["a_q"], [])
    assert edges == [("mid.a", "registers", "leaf")]


def test_quartus_entity_path_with_declared_separator(tmp_path: Path, fixtures_dir: Path) -> None:
    """``set_hierarchy_separator |``: each ``entity:instance`` step is no
    instance path, before and after."""
    payload, warnings, edges = _built(
        tmp_path,
        fixtures_dir / _PINS / "case.sv",
        "set_hierarchy_separator |\nset_false_path -from [get_cells {cleaf:p1|a_q_reg}]",
    )
    assert (_waived(payload), edges) == ([], [])
    assert warnings == [
        "SDC set_false_path object 'cleaf:p1|a_q_reg' (c.sdc:6) matches no net; it waives nothing"
    ]


@pytest.mark.parametrize("obj", ["v:s_reg", "[uv]:s_reg", "v:*_reg", "g:s_reg"])
def test_an_instance_named_before_stays_alone(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    """A cell the object already named as an instance stays all it names. g is a
    generate block of a unit below the top: that name needs -hierarchical (#521)."""
    flag = "-hierarchical " if obj[0] == "g" else ""
    payload, warnings, edges = _built(
        tmp_path,
        fixtures_dir / _SHADOW / "scopes.sv",
        f"set_false_path -to [get_cells {flag}{{{obj}}}]",
    )
    unit, via = ("mid", "") if obj[0] == "g" else ("oth", "v")
    assert edges == [(f"{unit}.s_reg", "cells", via)]
    assert ([e.split("@")[0] for e in _waived(payload)], warnings) == (["a_q"], [])


def test_a_glob_pin_names_the_register_beside_an_instance(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """v's instance s_reg has no pin D, so {[uv]:s_reg:D} named nothing: it
    names u's register, as {[uv]/s_reg/D} does (#418)."""
    payload, warnings, edges = _built(
        tmp_path,
        fixtures_dir / _SHADOW / "scopes.sv",
        "set_false_path -to [get_pins {[uv]:s_reg:D}]",
    )
    assert edges == [("mid.s", "registers", "u")]
    assert (_waived(payload), warnings) == (["a@top.u"], [])


def test_black_box_pins_as_before(tmp_path: Path, fixtures_dir: Path) -> None:
    design = fixtures_dir / "sdc_glob_flattened" / "box.sv"
    for n, pin in enumerate(("u_x/bb:A", "u_x:bb/A", "u_x:bb:A")):
        payload, warnings, _edges = _built(
            tmp_path / str(n), design, f"set_false_path -through [get_pins {{{pin}}}]"
        )
        assert (_waived(payload), warnings) == (["a"], [])
    line = "set_false_path -through [get_pins {bb:A}]"  # below the top level (#647)
    payload, (warning,), _edges = _built(tmp_path / "low", design, line)
    assert _waived(payload) == [] and "write the full path ({u_x:bb:A})" in warning


@pytest.mark.parametrize(
    ("query", "pattern", "path"),
    [
        (REGISTER_QUERY, "p1:a_q_reg", ["p1"]),
        (REGISTER_QUERY, "m/p1:a_q_reg[3]", ["m", "p1"]),
        (REGISTER_QUERY, "m/p1/q_reg:D", ["m", "p1"]),
        (REGISTER_QUERY, "m:p1:q_reg", []),
        (REGISTER_QUERY, "p1/q_reg/D", []),
        (REGISTER_QUERY, "q_reg:D", []),
        ("nets", "p1:a_q", []),
    ],
)
def test_quartus_register_path(query: str, pattern: str, path: list[str]) -> None:
    assert quartus_register_path(query, pattern) == path
