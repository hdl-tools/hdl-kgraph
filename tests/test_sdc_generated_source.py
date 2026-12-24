"""``create_generated_clock -source`` objects, and the objects of a same-clock
generated clock, are read like a clock's own objects (#413).

Both readers (the #311 master chain and the #250 same-clock groups) compared
the net's name and its instance names only: a register's output pin, a
flattened or Quartus name, an array element or a generate scope matched
nothing, and ``-source [get_nets u/div]`` also named the ``u`` of a generate
block, whose crossing was then hidden without a word.

Now pass 2 binds the ``-source`` objects like the clock's own (role
``master_source``), and a same-clock group holds only the net copy each
object names; one that names no copy, or cannot say which, merges nothing.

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
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_generated_source"
_A = "create_clock -name a -period 5 [get_ports ca]\n"
_B = "create_clock -name b -period 7 [get_ports cb]\n"


def _build(
    root: Path, design: Path, sdc: str, options: BuildOptions | None = None
) -> tuple[dict[str, Any], list[str]]:
    """The clock payload and SDC warnings of *design* with clock ``a`` plus
    *sdc*, checked NetworkX == stored == SQL."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(design, root / design.name)
    (root / "c.sdc").write_text(_A + sdc)
    options = options or BuildOptions()
    report = run_build(root, options=options)
    db = default_db_path(root)
    payload: dict[str, Any] = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    graph, _f, _m = SqliteStore(db).load()
    groups = options.same_clock
    assert summary.clock_summary(graph, same_clock=groups) == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn, same_clock=groups) == payload
    return payload, [w for w in report.warnings if "SDC " in w]


def _ends(entries: list[dict[str, Any]]) -> list[str]:
    """Each entry's crossing net, with the instance paths it stands for."""
    return sorted("@".join([str(e["signal_name"]), *e.get("instances", ())]) for e in entries)


def _listed(payload: dict[str, Any]) -> list[str]:
    return _ends([e for e in payload["cdc_suspects"] if not e.get("declared_safe")])


def _waived(payload: dict[str, Any]) -> list[str]:
    return _ends(payload.get("cdc_suppressed", []))


def _hidden(payload: dict[str, Any]) -> int:
    return int(payload.get("same_clock_suppressed_count", 0))


def _source(obj: str, target: str) -> str:
    """A generated clock on *target* that is its source *obj*'s own clock."""
    return f"create_generated_clock -name g -source {obj} -divide_by 1 {target}\n"


# -- same-clock groups (#250): the copy the object names ------------------------------------

_BOTH = ["a_q@top.g.u@top.u"]


@pytest.mark.parametrize(
    ("design", "obj", "target", "listed", "hidden"),
    [
        # A plain u/div is top's own u, never g's: g.u's crossing stays listed.
        ("gdom.sv", "[get_nets u/div]", "[get_ports cg2]", _BOTH, 0),
        ("gdom.sv", "[get_nets u/div]", "[get_ports {cg1 cg2}]", ["a_q@top.g.u"], 1),
        ("gdom.sv", "[get_nets */div]", "[get_ports cg2]", _BOTH, 0),
        ("gdom.sv", "[get_ports cg2]", "[get_nets u/div]", _BOTH, 0),
        ("unnamed.sv", "[get_nets u/div]", "[get_ports cg2]", ["a_q@top.genblk1.u@top.u"], 0),
        # g's copy, by its scope: `.`, `/`, Quartus, flattened, §27.6.
        ("gdom.sv", "[get_nets g.u/div]", "[get_ports cg2]", ["a_q@top.u"], 1),
        ("gdom.sv", "[get_nets g/u/div]", "[get_ports cg2]", ["a_q@top.u"], 1),
        ("gdom.sv", "[get_nets {g:u:div}]", "[get_ports cg2]", ["a_q@top.u"], 1),
        ("gdom.sv", "[get_nets g_u/div]", "[get_ports cg2]", ["a_q@top.u"], 1),
        ("gdom.sv", "[get_pins g.u/div_reg/Q]", "[get_ports cg2]", ["a_q@top.u"], 1),
        ("gdom.sv", "[get_ports cg2]", "[get_nets g.u/div]", ["a_q@top.u"], 1),
        ("unnamed.sv", "[get_nets genblk1.u/div]", "[get_ports cg2]", ["a_q@top.u"], 1),
        # A register's output pin, plain and flattened, on either side.
        ("gen.sv", "[get_pins p1/div_reg/Q]", "[get_ports cg1]", ["a_q@top.p2"], 1),
        ("gen.sv", "[get_pins p1/div_reg/QN]", "[get_ports cg1]", ["a_q@top.p2"], 1),
        ("gen.sv", "[get_pins p1_div_reg/Q]", "[get_ports cg1]", ["a_q@top.p2"], 1),
        ("gen.sv", "[get_ports cg1]", "[get_pins p1/div_reg/Q]", ["a_q@top.p2"], 1),
        ("gen.sv", "[get_nets {p1:div}]", "[get_ports cg1]", ["a_q@top.p2"], 1),
        # The instance path folded into the net's name (#417).
        ("gen.sv", "[get_nets p1_div]", "[get_ports cg1]", ["a_q@top.p2"], 1),
        ("gen.sv", "[get_pins p1_div]", "[get_ports cg1]", ["a_q@top.p2"], 1),
        ("gen.sv", "[get_ports cg1]", "[get_nets p1_div]", ["a_q@top.p2"], 1),
        # Controls that worked before.
        ("gen.sv", "[get_nets p1/div]", "[get_ports cg1]", ["a_q@top.p2"], 1),
        ("gen.sv", "p1/div", "[get_ports cg1]", ["a_q@top.p2"], 1),
        ("gen.sv", "[get_nets p1/div]", "[get_pins p1/cg]", ["a_q@top.p2"], 1),
        # VHDL names match in any case (#423).
        ("gen.vhd", "[get_nets P1/DIV]", "[get_ports CG1]", ["a_q@rtl.p2"], 1),
        ("gen.vhd", "[get_pins P1/DIV_REG/Q]", "[get_ports CG1]", ["a_q@rtl.p2"], 1),
        # Two copies of one module under one top, by path.
        ("nested.sv", "[get_nets m1/u/div]", "[get_ports cg1]", ["a_q@top.m2.u"], 1),
        ("nested.sv", "[get_nets m1_u/div]", "[get_ports cg1]", ["a_q@top.m2.u"], 1),
        # Black-box pins, by generate scope (#416).
        ("box.sv", "[get_pins u_bb/O]", "[get_ports cg1]", ["b_q"], 1),
        ("box.sv", "[get_pins u_bb/O]", "[get_ports cg2]", ["a_q", "b_q"], 0),
        ("box.sv", "[get_pins g/u_bb/O]", "[get_ports cg2]", ["a_q"], 1),
        ("box.sv", "[get_ports cg2]", "[get_pins g/u_bb/O]", ["a_q"], 1),
    ],
)
def test_a_same_clock_group_holds_the_copy_named(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    obj: str,
    target: str,
    listed: list[str],
    hidden: int,
) -> None:
    payload, warnings = _build(tmp_path, fixtures_dir / _DIR / design, _source(obj, target))
    assert (_listed(payload), _hidden(payload), warnings) == (listed, hidden, [])


def test_combinational_group_is_scoped_too(tmp_path: Path, fixtures_dir: Path) -> None:
    sdc = "create_generated_clock -name g -combinational -source [get_ports cg2] [get_nets u/div]\n"
    payload, warnings = _build(tmp_path, fixtures_dir / _DIR / "gdom.sv", sdc)
    assert (_listed(payload), _hidden(payload), warnings) == (_BOTH, 0, [])


def _elements(tmp_path: Path, fixtures_dir: Path, obj: str, clock: str = "cb") -> tuple[Any, ...]:
    """What ``-source {obj}`` as *clock*'s own clock does on the array."""
    design = fixtures_dir / _DIR / "chain_gen.sv"
    payload, warnings = _build(tmp_path, design, _source(obj, f"[get_ports {clock}]"))
    return _listed(payload), _hidden(payload), warnings


@pytest.mark.parametrize(
    ("obj", "listed", "hidden"),
    [
        ("[get_nets {u[1]/div2}]", ["a_q@top.g.u@top.u[0]"], 1),
        ("[get_nets {u:1:div2}]", ["a_q@top.g.u@top.u[0]"], 1),
        ("[get_pins u_1__div2_reg/Q]", ["a_q@top.g.u@top.u[0]"], 1),
        ("[get_nets {u[*]/div2}]", ["a_q@top.g.u"], 1),
        ("[get_nets g.u/div2]", ["a_q@top.u"], 1),
    ],
)
def test_an_array_element_is_named_by_its_index(
    tmp_path: Path, fixtures_dir: Path, obj: str, listed: list[str], hidden: int
) -> None:
    assert _elements(tmp_path, fixtures_dir, obj) == (listed, hidden, [])


@pytest.mark.parametrize("obj", ["[get_nets p1.div]", "[get_pins p1.div_reg.Q]"])
def test_the_hierarchy_separator_applies(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    """A `.` path is split only where the SDC sets it, as for a clock's own."""
    design = fixtures_dir / _DIR / "gen.sv"
    sdc = _source(obj, "[get_ports cg1]")
    payload, warnings = _build(tmp_path / "dot", design, "set_hierarchy_separator .\n" + sdc)
    assert (_listed(payload), _hidden(payload), warnings) == (["a_q@top.p2"], 1, [])
    payload, warnings = _build(tmp_path / "slash", design, sdc)
    assert (_listed(payload), _hidden(payload)) == (["a_q@top.p1@top.p2"], 0)
    assert len(warnings) == 1


# -- same-clock groups: an object that places no copy merges nothing, and says so ------------


@pytest.mark.parametrize(
    ("design", "obj", "clock", "listed", "extra", "hint"),
    [
        ("gen.sv", "p1/nosuch", "cg1", ["a_q@top.p1@top.p2"], {}, ""),
        ("gen.sv", "p1_nosuch", "cg1", ["a_q@top.p1@top.p2"], {}, ""),
        # Several copies and nothing to choose one: none is merged.
        (
            "gdom.sv",
            "div",
            "cg2",
            _BOTH,
            {"declared_in": ["gleaf"], "below": ["g.u/div", "u/div"]},
            "; without a path or -hierarchical it names the top level only, and that name is in"
            " 1 module (gleaf) further down: use -hierarchical, or a path (g.u/div, u/div), or"
            " set [build].top to the unit the file is for",
        ),
        (
            "nested.sv",
            "u/div",
            "cg1",
            ["a_q@top.m1.u@top.m2.u"],
            {"below": ["m1/u/div", "m2/u/div"], "relative": True},  # #647
            "; a path starts at the top level, and this one fits only further down: write the"
            " full path (m1/u/div, m2/u/div), or set [build].top to the"
            " unit the file is for",
        ),
        # An array with no index names no element (#427).
        (
            "chain_gen.sv",
            "u/div2",
            "cb",
            ["a_q"],
            {"indexed": "u[*]/div2"},
            "; it names an instance array or generate loop without an index, which names no"
            " element: write {u[*]/div2} for every element",
        ),
        # A register's cell or input pin (#403).
        (
            "gen.sv",
            "p1/div_reg",
            "cg1",
            ["a_q@top.p1@top.p2"],
            {},
            "; a generated clock names pins and ports, not a cell: name the register's clock"
            " pin 'p1/div_reg/C' for the clock it divides, or its output pin 'p1/div_reg/Q' for"
            " a clock it drives",
        ),
        (
            "gen.sv",
            "p1/div_reg/D",  # the clock pin CK names a net (#533)
            "cg1",
            ["a_q@top.p1@top.p2"],
            {},
            "; 'D' is an input pin of the register, which the graph does not hold: name the net"
            " feeding 'D', or the register's output pin 'p1/div_reg/Q' for a clock the flop"
            " drives",
        ),
    ],
)
def test_an_object_that_names_no_copy_merges_nothing(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    obj: str,
    clock: str,
    listed: list[str],
    extra: dict[str, Any],
    hint: str,
) -> None:
    sdc = _source(f"[get_pins {obj}]", f"[get_ports {clock}]")
    payload, warnings = _build(tmp_path, fixtures_dir / _DIR / design, sdc)
    assert (_listed(payload), _hidden(payload)) == (listed, 0)
    group = sorted([clock, obj])
    entry = {"source": "sdc_same_clock", "name": obj, "group": group, **extra}
    assert payload["unmatched_names"] == [entry]
    (warning,) = warnings
    assert warning.startswith(f"SDC generated-clock object {obj!r} ")
    assert warning.endswith(f"(group: {', '.join(group)}){hint}")


def test_an_ambiguous_flattened_source_lists_its_readings(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    design = fixtures_dir / "sdc_flattened_ambiguous" / "ambig.sv"
    sdc = _source("[get_nets u_x_y_z/q]", "[get_ports clk_b]")
    payload, _warnings = _build(tmp_path, design, sdc)
    (entry,) = [r for r in payload["unmatched_names"] if r["source"] == "sdc_same_clock"]
    assert entry["flattened"] == ["u_x/y_z/q", "u_x_y/z/q"]
    assert entry["flattened_instance"] is False


def test_a_configured_group_keeps_its_reading(tmp_path: Path, fixtures_dir: Path) -> None:
    """``[cdc] same_clock`` still compares instance names, so its ``u/div`` is
    any ``u``'s; an SDC group next to it is read by scope."""
    options = BuildOptions(same_clock=[["u/div", "cg2"]])
    payload, _w = _build(tmp_path, fixtures_dir / _DIR / "gdom.sv", "", options)
    assert (_listed(payload), _hidden(payload)) == (["a_q@top.u"], 1)
    sdc = _source("[get_nets u/div]", "[get_ports cg1]")
    payload, _w = _build(tmp_path, fixtures_dir / _DIR / "gdom.sv", sdc, options)
    assert [g.get("source") for g in payload["same_clock"]] == [None, "sdc"]


def test_the_reset_view_merges_the_same_copy(tmp_path: Path, fixtures_dir: Path) -> None:
    design = fixtures_dir / _DIR / "rdc.sv"
    payload, _w = _build(tmp_path / "u", design, _source("[get_nets u/div]", "[get_ports cg2]"))
    assert payload["rdc_crossings"][0]["reset_domains"] == ["cg1", "cg2"]
    assert "rdc_same_clock_suppressed_count" not in payload
    payload, _w = _build(tmp_path / "g", design, _source("[get_nets g.u/div]", "[get_ports cg2]"))
    assert payload["rdc_crossings"][0]["reset_domains"] == ["cg1"]
    assert payload["rdc_same_clock_suppressed_count"] == 1


# -- the master of a generated clock (#311) -------------------------------------------------


def _chain(root: Path, design: Path, inst: str, source: str) -> tuple[Any, ...]:
    """The waived and listed crossings, and the warnings, of a false path
    from ``z`` on *inst*'s div and the clocks generated from it, one of them
    on *inst*'s div2 with *source*."""
    sdc = (
        f"{_B}create_clock -name z -period 3 [get_nets {{{inst}/div}}]\n"
        f"create_generated_clock -name g -source {source} -divide_by 2 "
        f"[get_nets {{{inst}/div2}}]\n"
        "set_false_path -from [get_clocks z -include_generated_clocks] -to [get_clocks b]\n"
    )
    payload, warnings = _build(root, design, sdc)
    return _waived(payload), _listed(payload), warnings


@pytest.mark.parametrize(
    ("design", "inst", "source", "waived", "listed"),
    [
        ("chain.sv", "p1", "[get_nets p1/div]", ["a_q@top.p1"], ["a_q@top.p2"]),
        ("chain.sv", "p1", "[get_pins p1/div_reg/Q]", ["a_q@top.p1"], ["a_q@top.p2"]),
        ("chain.sv", "p1", "[get_pins p1_div_reg/Q]", ["a_q@top.p1"], ["a_q@top.p2"]),
        ("chain_gen.sv", "g.u", "[get_nets g.u/div]", ["a_q@top.g.u"], ["a_q@top.u"]),
        ("chain_gen.sv", "g.u", "[get_nets {g:u:div}]", ["a_q@top.g.u"], ["a_q@top.u"]),
        ("chain_gen.sv", "u[1]", "[get_nets {u[1]/div}]", ["a_q@top.u[1]"], None),
        ("chain_gen.sv", "u[1]", "[get_nets {u:1:div}]", ["a_q@top.u[1]"], None),
    ],
)
def test_the_source_names_the_master(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    inst: str,
    source: str,
    waived: list[str],
    listed: list[str] | None,
) -> None:
    listed = listed or ["a_q@top.g.u@top.u[0]"]
    got = _chain(tmp_path, fixtures_dir / _DIR / design, inst, source)
    assert got == (waived, listed, [])


@pytest.mark.parametrize(
    ("design", "inst", "source", "listed", "hint"),
    [
        # Another copy's net carries no clock.
        ("chain_gen.sv", "g.u", "{u[0]/div}", ["a_q@top.g.u@top.u[0]@top.u[1]"], ""),
        ("chain.sv", "p1", "p1/nosuch", ["a_q@top.p1@top.p2"], ""),
        (
            "chain_gen.sv",
            "u[1]",
            "u/div",
            ["a_q@top.g.u@top.u[0]@top.u[1]"],
            "; -source object 'u/div' matches no net; it names an instance array or generate"
            " loop without an index, which names no element: write {u[*]/div} for every element",
        ),
        (
            "chain.sv",
            "p1",
            "p1/div_reg",
            ["a_q@top.p1@top.p2"],
            "; -source object 'p1/div_reg' matches no net; a generated clock names pins and"
            " ports, not a cell: name the register's clock pin 'p1/div_reg/C' for the clock it"
            " divides, or its output pin 'p1/div_reg/Q' for a clock it drives",
        ),
    ],
)
def test_a_source_that_names_no_master_is_warned_about(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    inst: str,
    source: str,
    listed: list[str],
    hint: str,
) -> None:
    got = _chain(tmp_path, fixtures_dir / _DIR / design, inst, f"[get_pins {source}]")
    text = (
        "SDC generated clock 'g' (c.sdc:4): its -source objects carry no clock; "
        f"get_clocks -include_generated_clocks does not add it{hint}"
    )
    assert got == ([], listed, [text])


def test_the_entry_and_the_note_name_the_source_object(tmp_path: Path, fixtures_dir: Path) -> None:
    _chain(tmp_path, fixtures_dir / _DIR / "chain_gen.sv", "u[1]", "[get_nets u/div]")
    stored = SqliteStore(default_db_path(tmp_path)).load_summary("clock_domains")
    (entry,) = json.loads(stored or "{}")["unmatched_names"]
    assert list(entry.items()) == [
        ("source", "sdc_generated_clock"),
        ("name", "g"),
        ("file", "c.sdc"),
        ("line", 4),
        ("reason", "source"),
        ("object", "u/div"),
        ("indexed", "u[*]/div"),
    ]
    out = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(tmp_path))]).output
    assert "u/div; an instance array or generate loop needs an index: u[*]/div)" in out


# -- the -source edges are only the readers' of -source --------------------------------------


def test_a_source_object_is_not_the_clock(tmp_path: Path, fixtures_dir: Path) -> None:
    """The -source net gets a ``master_source`` edge; it is no net the clock
    is defined on: a false path from ``g`` leaves div's crossing listed, and
    the net's CLOCKED_BY evidence is not upgraded."""
    sdc = (
        "create_generated_clock -name g -source [get_nets p1/div] -divide_by 2 [get_ports cg1]\n"
        "create_clock -name h -period 7 [get_ports cg2]\n"
        "set_false_path -from [get_clocks g]\n"
    )
    payload, warnings = _build(tmp_path, fixtures_dir / _DIR / "gen.sv", sdc)
    assert (_waived(payload), _listed(payload)) == ([], ["a_q@top.p1@top.p2"])
    assert warnings == []
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    roles = {
        (graph.nodes[dst]["name"], d["attrs"]["role"])
        for src, dst, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CONSTRAINS and graph.nodes[src]["name"] == "g"
    }
    assert roles == {("cg1", "clock_source"), ("div", clocks.MASTER_SOURCE_ROLE)}
    div = [
        d["attrs"].get("evidence")
        for _s, dst, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CLOCKED_BY and graph.nodes[dst]["name"] == "div"
    ]
    assert div and "sdc_create_clock" not in div


def test_an_unread_source_expands_no_module(tmp_path: Path, fixtures_dir: Path) -> None:
    """A -source object no analysis reads leaves the module's copies folded."""
    sdc = "create_generated_clock -name g -source [get_nets p1/div] -divide_by 2 [get_ports cg1]\n"
    _build(tmp_path, fixtures_dir / _DIR / "gen.sv", sdc)
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    assert not clocks.graph_sdc_paths(graph)
    clock = [d for _n, d in graph.nodes(data=True) if d["kind"] is NodeKind.CLOCK]
    assert {d["name"] for d in clock} == {"a", "g"}
