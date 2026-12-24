"""An SDC object whose instance path has a step that names no instance,
generate label or flattened name binds no net (#424).

``nosuch/q_reg`` and ``g/s_reg/q_reg`` (``g`` holds no ``s_reg``) were warned
about ("matches no net") and waived nothing, but pass 2 still bound them by
their leaf name alone: CONSTRAINS edges with no ``via`` to every ``q`` of the
design. Now they emit no edge, as ``get_cells nosuch`` already did; the
warning, the ``unmatched_names`` entry, the ``query cdc`` note and every
analysis result are unchanged. A path whose steps all name something keeps
its reading (#316).

The objects a clock is defined on are no exception, and there the edge did
change a result: ``create_clock [get_nets nosuch/div]`` matched no net and
still backed the clock ``div`` (0.4 to 1.0, see the last tests).

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_path_no_instance"


def _built(
    root: Path, fixtures_dir: Path, design: str, line: str
) -> tuple[dict[str, Any], list[str], Any]:
    """The clock payload, SDC warnings and graph of *design* (a file of this
    topic's fixtures, or ``<topic>/<file>``) with the clocks ``a`` / ``b``
    plus *line* as line 3 of ``c.sdc``, checked NetworkX == stored == SQL."""
    root.mkdir(parents=True, exist_ok=True)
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
    return payload, [w for w in report.warnings if "SDC " in w], graph


def _edges(graph: Any) -> list[tuple[str, float, bool]]:
    """``(target, confidence, whether it has a via)`` of each CONSTRAINS edge
    of line 3 to a net."""
    return sorted(
        (dst.split("::")[-1], data["confidence"], "via" in data["attrs"])
        for _src, dst, data in graph.edges(data=True)
        if data["kind"] is EdgeKind.CONSTRAINS and data["attrs"]["line_span"][0] == 3
    )


def _waived(payload: dict[str, Any]) -> list[str]:
    return sorted(i for e in payload.get("cdc_suppressed", ()) for i in e.get("instances", ()))


def _no_net(name: str) -> str:
    return f"SDC set_false_path object {name!r} (c.sdc:3) matches no net; it waives nothing"


# -- no edge ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "obj"),
    [
        ("two.sv", "-to [get_cells nosuch/q_reg]"),
        ("two.sv", "-to [get_cells g/u1/q_reg]"),
        ("two.sv", "-to [get_cells u1/nosuch/q_reg]"),
        ("two.sv", "-to [get_pins nosuch/q_reg/D]"),
        ("two.sv", "-through [get_nets nosuch/a_q]"),
        ("noshadow.sv", "-to [get_cells g/s_reg/q_reg]"),
        ("noshadow.sv", "-to [get_pins g/s_reg/q_reg/D]"),
        ("noshadow.sv", "-to [get_cells g/nosuch/q_reg]"),
        ("noshadow.sv", "-to [get_cells x/u/q_reg]"),
        ("noshadow.sv", "-through [get_nets g/nosuch/a_q]"),
        # Other spellings of the step: a plain pin, a register's output pin,
        # `.`, an index, a top module's own name.
        ("two.sv", "-from [get_pins nosuch/d]"),
        ("two.sv", "-through [get_pins nosuch/a_q_reg/Q]"),
        ("two.sv", "-through [get_nets nosuch.u1/a_q]"),
        ("two.sv", "-to [get_cells nosuch.u1/q_reg]"),
        ("two.sv", "-to [get_cells {nosuch[0]/q_reg}]"),
        ("two.sv", "-through [get_nets top/u1/a_q]"),
        # Globs: of the step, of another step, of the leaf.
        ("two.sv", "-through [get_nets {nosuch*/a_q}]"),
        ("two.sv", "-to [get_cells {u1/n*/q_reg}]"),
        ("two.sv", "-through [get_nets {*/nosuch/a_q}]"),
        ("two.sv", "-through [get_nets {nosuch/a_*}]"),
        # A flattened name of no known steps, plain and as a glob.
        ("sdc_flattened_leaf/leaf.sv", "-through [get_nets u_z/n]"),
        ("sdc_flattened_leaf/leaf.sv", "-through [get_nets {u_x_*_q/n}]"),
        # An unnamed block no scope has (#419).
        ("sdc_plain_generate_scope/blocks.sv", "-through [get_nets genblk9.u/a_q]"),
        # VHDL names, in any case (#423).
        ("sdc_vhdl_case/up.vhd", "-through [get_nets U_X/NOSUCH/N]"),
        ("sdc_vhdl_case/up.vhd", "-to [get_cells NOSUCH/N_REG]"),
    ],
)
def test_a_path_with_an_unknown_step_binds_nothing(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str
) -> None:
    payload, warnings, graph = _built(tmp_path, fixtures_dir, design, f"set_false_path {obj}")
    name = obj.split(" ")[-1].strip("{}]")
    assert _edges(graph) == []
    assert warnings == [_no_net(name)]
    assert payload["unmatched_names"] == [
        {"source": "set_false_path", "name": name, "file": "c.sdc", "line": 3}
    ]
    assert _waived(payload) == []
    notes = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(tmp_path))])
    assert notes.exit_code == 0, notes.output
    assert f"{name} (set_false_path, c.sdc:3)" in notes.output


@pytest.mark.parametrize("obj", ["[get_nets nosuch/a_q]", "[get_pins nosuch/a_q_reg/Q]"])
def test_case_analysis(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    payload, warnings, graph = _built(
        tmp_path, fixtures_dir, "two.sv", f"set_case_analysis 0 {obj}"
    )
    name = obj.split(" ")[-1].strip("]")
    assert _edges(graph) == []
    assert warnings == [
        f"SDC set_case_analysis target {name!r} (c.sdc:3) matches no net; it ties nothing"
    ]
    assert payload["unmatched_names"] == [
        {"source": "set_case_analysis", "name": name, "file": "c.sdc", "line": 3}
    ]
    assert "static_nets" not in payload


@pytest.mark.parametrize("obj", ["[get_nets nosuch/div]", "[get_pins nosuch/div_reg/Q]"])
def test_generated_clock_source(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    """A ``-source`` object (#413): only the clock's own ``cb`` is bound."""
    payload, warnings, graph = _built(
        tmp_path,
        fixtures_dir,
        "div.sv",
        f"create_generated_clock -name g -divide_by 1 -source {obj} [get_ports cb]",
    )
    name = obj.split(" ")[-1].strip("]")
    assert _edges(graph) == [("port:dleaf.cb", 0.6, False), ("port:top.cb", 0.6, False)]
    assert warnings == [f"SDC generated-clock object {name!r} matches no net (group: cb, {name})"]
    assert payload["unmatched_names"] == [
        {"source": "sdc_same_clock", "name": name, "group": ["cb", name]}
    ]


@pytest.mark.parametrize(
    "options",
    [
        "-from [get_clocks a] -to [get_cells nosuch/q_reg]",
        "-from [get_cells nosuch/a_q_reg] -to [get_clocks b]",
        "-from [get_clocks a] -through [get_nets nosuch/a_q] -to [get_clocks b]",
    ],
)
def test_a_joint_false_path_still_waives_nothing(
    tmp_path: Path, fixtures_dir: Path, options: str
) -> None:
    """The option that binds nothing is not read as an option left out."""
    payload, warnings, graph = _built(tmp_path, fixtures_dir, "two.sv", f"set_false_path {options}")
    assert not [e for e in _edges(graph) if not e[0].startswith("clock:")]
    assert len(warnings) == 1 and "matches no net" in warnings[0]
    assert _waived(payload) == []
    assert payload["cdc_suspect_count"] == 1


def test_the_other_objects_of_the_command_keep_their_edges(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    payload, warnings, graph = _built(
        tmp_path,
        fixtures_dir,
        "two.sv",
        "set_false_path -to [get_cells {u1/q_reg nosuch/q_reg}]",
    )
    assert _edges(graph) == [("port:leaf.q", 0.6, False), ("port:top.q", 0.6, False)]
    assert warnings == [_no_net("nosuch/q_reg")]
    assert _waived(payload) == ["top.u1"]


# -- unchanged ----------------------------------------------------------------------


_Q = [("port:leaf.q", 0.6, False), ("port:top.q", 0.6, False)]
_AQ = [("signal:leaf.a_q", 1.0, False)]


@pytest.mark.parametrize(
    ("design", "obj", "edges", "waived"),
    [
        # A plain path whose steps all name instances is read by name (#316),
        # as are a bare name and a character class.
        ("two.sv", "-to [get_cells u1/q_reg]", _Q, ["top.u1"]),
        ("two.sv", "-to [get_pins u1/q_reg/D]", _Q, ["top.u1"]),
        ("two.sv", "-through [get_nets u1/a_q]", _AQ, ["top.u1"]),
        ("two.sv", "-through [get_nets {u*/a_q}]", _AQ, None),
        ("two.sv", "-to [get_cells -hierarchical q_reg]", _Q, None),
        ("two.sv", "-through [get_nets -hierarchical a_q]", _AQ, None),
        ("two.sv", "-to [get_cells {u[1-2]/q_reg}]", _Q, None),
        # A generate scope, and its flattened spelling, bind through `via`.
        ("noshadow.sv", "-through [get_nets g/u/a_q]", [("signal:leaf.a_q", 1.0, True)], None),
        ("noshadow.sv", "-to [get_cells g_u/q_reg]", [("port:leaf.q", 1.0, True)], None),
        # A black-box pin is no edge: the analyses read it (#271, #416).
        ("sdc_black_box_scope/plain.sv", "-through [get_pins u_bb/A]", [], None),
    ],
)
def test_a_path_whose_steps_all_name_something_is_unchanged(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    obj: str,
    edges: list[tuple[str, float, bool]],
    waived: list[str] | None,
) -> None:
    """*waived*: the copies waived, ``None`` for every one."""
    payload, warnings, graph = _built(tmp_path, fixtures_dir, design, f"set_false_path {obj}")
    assert _edges(graph) == edges
    assert warnings == []
    if waived is None:
        assert payload["cdc_suppressed_count"] == 1
        assert not [e for e in payload["cdc_suspects"] if not e.get("declared_safe")]
    else:
        assert _waived(payload) == waived


@pytest.mark.parametrize(
    ("design", "obj", "edges"),
    [
        # No edge before either.
        ("two.sv", "-to [get_cells nosuch]", []),
        ("noshadow.sv", "-to [get_cells g/u/nosuch_reg]", []),
        # Every step names something, though no chain does: still by name.
        ("two.sv", "-through [get_nets u2/u1/a_q]", _AQ),
        ("two.sv", "-through [get_nets u2_u1/a_q]", _AQ),
        ("noshadow.sv", "-through [get_nets u/a_q]", _AQ),
        ("noshadow.sv", "-to [get_cells g/s_reg]", [("port:top.s", 1.0, False)]),
        # A glob that matches a real instance, none of whose readings holds
        # the net (#418; before, an edge by the leaf name).
        ("sdc_flattened_leaf/leaf.sv", "-through [get_nets {u_x_*/q0}]", []),
    ],
)
def test_other_unmatched_objects_are_unchanged(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    obj: str,
    edges: list[tuple[str, float, bool]],
) -> None:
    payload, warnings, graph = _built(tmp_path, fixtures_dir, design, f"set_false_path {obj}")
    assert _edges(graph) == edges
    assert warnings == [_no_net(obj.split(" ")[-1].strip("{}]"))]
    assert _waived(payload) == []


def test_a_path_from_a_unit_that_is_no_top(tmp_path: Path, fixtures_dir: Path) -> None:
    """``mid``'s constraints name ``leaf``'s net from ``mid`` down (#269), with
    ``mid`` the configured top only (#647)."""
    design = fixtures_dir / _DIR / "two.sv"
    wrapped = tmp_path / "src"
    wrapped.mkdir()
    text = design.read_text().replace("module top(", "module mid(")
    text += (
        "module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q);\n"
        "  mid m (.ca(ca), .cb(cb), .d(d), .q(q));\nendmodule\n"
    )
    for i, top in enumerate(((), ("top",), ("mid",))):
        root = tmp_path / str(i)
        root.mkdir()
        (root / "wrapped.sv").write_text(text)
        (root / "c.sdc").write_text(
            (fixtures_dir / _DIR / "clocks.sdc").read_text()
            + "set_false_path -through [get_nets u1/a_q]\n"
        )
        report = run_build(root, options=BuildOptions(top=list(top)))
        graph, _f, _m = SqliteStore(default_db_path(root)).load()
        assert _edges(graph) == _AQ
        assert _waived(summary.clock_summary(graph, top)) == (["mid.u1"] if top == ("mid",) else [])
        said = [w for w in report.warnings if "u1/a_q" in w]
        assert [w.split("write ")[1].split(", or")[0] for w in said] == (
            [] if top == ("mid",) else ["the full path (m/u1/a_q)"]
        )


# -- the objects a clock is defined on -------------------------------------------------


def _div_confidence(payload: dict[str, Any]) -> float:
    (div,) = [d for d in payload["domains"] if d["clock"] == "div"]
    return float(div["min_confidence"])


@pytest.mark.parametrize(
    "obj",
    [
        "[get_nets nosuch/div]",
        "[get_pins nosuch/div_reg/Q]",
        "[get_nets u1/nosuch/div]",
        "[get_nets {nosuch*/div}]",
    ],
)
def test_a_clock_object_that_names_nothing_backs_no_clock(
    tmp_path: Path, fixtures_dir: Path, obj: str
) -> None:
    """A ``create_clock`` that matches no net does not promote the CLOCKED_BY
    edges (#223) of the net its last step happens to be called: the domain
    keeps the confidence it has without the line."""
    payload, warnings, graph = _built(
        tmp_path,
        fixtures_dir,
        "sdc_clock_promotion/pair.sv",
        f"create_clock -name z -period 3 {obj}",
    )
    name = obj.split(" ")[-1].strip("{}]")
    assert _edges(graph) == []
    assert warnings == [f"SDC clock 'z' object {name!r} (c.sdc:3) matches no net"]
    assert _div_confidence(payload) == 0.4


@pytest.mark.parametrize(
    "obj", ["[get_nets -hierarchical div]", "[get_nets {u*/div}]", "[get_pins {u*/div_reg/Q}]"]
)
def test_a_clock_object_that_names_every_copy_still_backs_its_clock(
    tmp_path: Path, fixtures_dir: Path, obj: str
) -> None:
    """Every copy, as #402 asks: ``u1/div`` alone does not promote."""
    payload, warnings, graph = _built(
        tmp_path,
        fixtures_dir,
        "sdc_clock_promotion/pair.sv",
        f"create_clock -name z -period 3 {obj}",
    )
    assert {e[0] for e in _edges(graph)} == {"signal:dleaf.div"}
    assert warnings == []
    assert _div_confidence(payload) == 1.0


def test_a_same_clock_object_that_names_nothing_joins_no_group(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """A divide-by-1 clock's own object is a member of its group through its
    edge (#413). One that names nothing is reported as the clock object it is."""
    payload, warnings, graph = _built(
        tmp_path,
        fixtures_dir,
        "div.sv",
        "create_generated_clock -name g -divide_by 1 -source [get_ports ca] [get_nets nosuch/div]",
    )
    assert not [e for e in _edges(graph) if "div" in e[0]]
    assert warnings == ["SDC clock 'g' object 'nosuch/div' (c.sdc:3) matches no net"]
    assert payload["unmatched_names"] == [
        {"source": "sdc_clock", "name": "nosuch/div", "clock": "g", "file": "c.sdc", "line": 3}
    ]
