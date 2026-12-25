"""A black-box cell's pin is named by the same path rules as any object (#416).

``[get_pins u_bb/A]`` on a cell whose module is not parsed names the net its
connection list binds to ``A`` (#271, #282). The lookup compared the cell's
name and pin only, in the case pass 1 stored them: a plain ``u_bb/A`` also
reached the ``u_bb`` of a generate block, so a false path on one cell waived
the crossing of the other, silently, while ``g/u_bb/A`` and a VHDL
``u_bb/A`` named nothing.

Now the cell path is read by pass 2's own reader: a generate scope is named
(``g/u_bb``, ``g.u_bb``, flattened ``g_u_bb``, Quartus ``g:u_bb``, §27.6
``genblk1.u_bb``), a loop or array by an index or a glob, a VHDL cell or pin
in any case, and a cell inside a scoped copy (``g1.u/pll/CO``) by that copy
alone. A net each iteration of a loop declares, named through some of them
only, stays listed.

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_black_box_scope"


def _build(
    root: Path, design: Path, sdc: str, options: BuildOptions | None = None
) -> tuple[dict[str, Any], list[str]]:
    """The clock payload and SDC warnings of *design* with ``clocks.sdc``
    plus *sdc*, checked NetworkX == stored == SQL."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(design, root / design.name)
    (root / "c.sdc").write_text((design.parent / "clocks.sdc").read_text() + sdc)
    options = options or BuildOptions()
    report = run_build(root, options=options)
    db = default_db_path(root)
    payload: dict[str, Any] = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    if options == BuildOptions():
        graph, _f, _m = SqliteStore(db).load()
        assert summary.clock_summary(graph) == payload
        with SqliteStore(db)._connect() as conn:
            assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "c.sdc" in w or "matches no net" in w]


def _end(entry: dict[str, Any]) -> str:
    """The crossing's net, with the instance paths it stands for."""
    return "@".join([str(entry["signal_name"]), *entry.get("instances", ())])


def _waived(payload: dict[str, Any]) -> list[str]:
    return sorted(_end(e) for e in payload.get("cdc_suppressed", ()))


def _listed(payload: dict[str, Any]) -> list[str]:
    return sorted(_end(e) for e in payload["cdc_suspects"] if not e.get("declared_safe"))


def _unmatched(payload: dict[str, Any]) -> list[tuple[str, str | None]]:
    return [(r["name"], r.get("indexed")) for r in payload.get("unmatched_names", ())]


# -- false paths: which copy a path names ------------------------------------------------


@pytest.mark.parametrize("option", ["-through", "-from", "-to"])
@pytest.mark.parametrize(
    ("design", "pattern", "waived", "listed"),
    [
        # A plain name is the cell of top's own scope, never g's.
        ("both.sv", "u_bb/A", ["a"], ["b"]),
        ("both.sv", "u_bb:A", ["a"], ["b"]),
        ("plain.sv", "u_bb/A", ["a"], []),
        # g's copy, by its scope: `/`, `.`, Quartus, flattened, a glob.
        ("both.sv", "g/u_bb/A", ["b"], ["a"]),
        ("both.sv", "g.u_bb/A", ["b"], ["a"]),
        ("both.sv", "g:u_bb:A", ["b"], ["a"]),
        ("both.sv", "g_u_bb/A", ["b"], ["a"]),
        ("both.sv", "*/u_bb/A", ["b"], ["a"]),
        ("gen.sv", "g/u_bb/A", ["a"], []),
        ("gen.sv", "g.u_bb/A", ["a"], []),
        ("gen.sv", "g_u_bb/A", ["a"], []),
        # Unnamed blocks, by their §27.6 names (#419).
        ("unnamed.sv", "genblk1.u_bb/A", ["a"], ["b"]),
        ("unnamed.sv", "genblk2/u_bb/A", ["b"], ["a"]),
        # VHDL: cells, labels and pins in any case (#423).
        ("plain.vhd", "u_bb/a", ["a"], []),
        ("plain.vhd", "u_bb/A", ["a"], []),
        ("plain.vhd", "U_BB/A", ["a"], []),
        ("gen.vhd", "g/u_bb/a", ["a"], []),
        ("gen.vhd", "g.u_bb/A", ["a"], []),
        ("gen.vhd", "G/U_BB/A", ["a"], []),
        ("gen.vhd", "g_u_bb/A", ["a"], []),
        ("loop.vhd", "g(0).u_bb/A", ["a"], ["n"]),
        ("loop.vhd", "H[*].U_IN/A", ["n"], ["a"]),
        # One reading of a flattened name each.
        ("flat.sv", "g.u_bb/A", ["a"], ["b"]),
        ("flat.sv", "g_u.bb/A", ["b"], ["a"]),
    ],
)
def test_path_names_its_copy(
    tmp_path: Path,
    fixtures_dir: Path,
    option: str,
    design: str,
    pattern: str,
    waived: list[str],
    listed: list[str],
) -> None:
    sdc = f"set_false_path {option} [get_pins {{{pattern}}}]\n"
    payload, warnings = _build(tmp_path, fixtures_dir / _DIR / design, sdc)
    assert (_waived(payload), _listed(payload), warnings) == (waived, listed, [])


@pytest.mark.parametrize(
    ("design", "pattern", "listed"),
    [
        ("gen.sv", "u_bb/A", ["a"]),
        ("gen.vhd", "u_bb/a", ["a"]),
        ("gen.vhd", "u_bb/A", ["a"]),
        ("loop.sv", "u_bb/A", ["a", "b", "n"]),
        ("unnamed.sv", "u_bb/A", ["a", "b"]),
        ("unnamed.sv", "genblk3/u_bb/A", ["a", "b"]),
        ("pin.sv", "u/bb/A", ["a"]),
        ("both.sv", "h/u_bb/A", ["a", "b"]),
        ("plain.vhd", "g/u_bb/A", ["a"]),
        # SV cells and pins are case-sensitive.
        ("both.sv", "g/U_BB/A", ["a", "b"]),
        ("both.sv", "g/u_bb/a", ["a", "b"]),
        # Past the literal bounds (#349).
        ("loop.sv", "g[7].u_bb/A", ["a", "b", "n"]),
        ("loop.sv", "u_arr[5]/A", ["a", "b", "n"]),
        # Two readings: which one is not known (#397).
        ("flat.sv", "g_u_bb/A", ["a", "b"]),
    ],
)
def test_path_that_names_no_cell_waives_nothing(
    tmp_path: Path, fixtures_dir: Path, design: str, pattern: str, listed: list[str]
) -> None:
    sdc = f"set_false_path -through [get_pins {{{pattern}}}]\n"
    payload, warnings = _build(tmp_path, fixtures_dir / _DIR / design, sdc)
    assert (_waived(payload), _listed(payload)) == ([], listed)
    assert warnings == [
        f"SDC set_false_path object '{pattern}' (c.sdc:3) matches no net; it waives nothing"
    ]
    assert _unmatched(payload) == [(pattern, None)]


# -- loops and arrays ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "pattern", "waived", "listed"),
    [
        # Every iteration, or one, on a net declared outside the loop: the
        # one net they share.
        ("loop.sv", "g[*].u_bb/A", ["a"], ["b", "n"]),
        ("loop.sv", "g[0].u_bb/A", ["a"], ["b", "n"]),
        ("loop.sv", "g:0:u_bb:A", ["a"], ["b", "n"]),
        ("loop.sv", "g_0__u_bb/A", ["a"], ["b", "n"]),
        ("loop.sv", "u_arr[*]/A", ["b"], ["a", "n"]),
        ("loop.sv", "u_arr[1]/A", ["b"], ["a", "n"]),
        ("loop.sv", "u_arr:1:A", ["b"], ["a", "n"]),
        ("loop.sv", "u_a*/A", ["b"], ["a", "n"]),
        ("loop.sv", "h[*].u_in/A", ["n"], ["a", "b"]),
        # a is the outer loop's own: every o, any i.
        ("nested.sv", "o[*].on.i[*].u_a/A", ["a"], ["b"]),
        ("nested.sv", "o[*].on.i[0].u_a/A", ["a"], ["b"]),
        ("nested.sv", "o[*].on.i[*].u_b/A", ["b"], ["a"]),
    ],
)
def test_indexed_loop_or_array(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    pattern: str,
    waived: list[str],
    listed: list[str],
) -> None:
    sdc = f"set_false_path -through [get_pins {{{pattern}}}]\n"
    payload, warnings = _build(tmp_path, fixtures_dir / _DIR / design, sdc)
    assert (_waived(payload), _listed(payload), warnings) == (waived, listed, [])


@pytest.mark.parametrize(
    ("design", "pattern", "form"),
    [
        ("loop.sv", "g/u_bb/A", "g[*]/u_bb/A"),
        ("loop.sv", "g.u_bb/A", "g[*].u_bb/A"),
        ("loop.sv", "g:u_bb:A", "g:*:u_bb:A"),
        ("loop.sv", "h.u_in/A", "h[*].u_in/A"),
        ("loop.sv", "u_arr/A", "u_arr[*]/A"),
        ("loop.vhd", "g.u_bb/A", "g[*].u_bb/A"),
        ("elem.sv", "u/bb/A", "u[*]/bb/A"),
    ],
)
def test_unindexed_loop_or_array_warns(
    tmp_path: Path, fixtures_dir: Path, design: str, pattern: str, form: str
) -> None:
    """#427's rule, with its hint."""
    sdc = f"set_false_path -through [get_pins {{{pattern}}}]\n"
    payload, warnings = _build(tmp_path, fixtures_dir / _DIR / design, sdc)
    assert _waived(payload) == []
    assert _unmatched(payload) == [(pattern, form)]
    assert len(warnings) == 1 and f"write {{{form}}} for every element" in warnings[0]


@pytest.mark.parametrize(
    ("design", "pattern"),
    [
        ("loop.sv", "h[0].u_in/A"),
        ("loop.vhd", "h(1).u_in/A"),
        ("nested.sv", "o[0].on.i[*].u_a/A"),
        ("nested.sv", "o[*].on.i[0].u_b/A"),
        ("nested.sv", "o[0].on.i[*].u_b/A"),
    ],
)
def test_some_iterations_of_a_loops_own_net_stay_listed(
    tmp_path: Path, fixtures_dir: Path, design: str, pattern: str
) -> None:
    """Each iteration has its own net and the graph holds one for all, so the
    object is undecided: the crossing stays listed and a note says so."""
    sdc = f"set_false_path -through [get_pins {{{pattern}}}]\n"
    payload, warnings = _build(tmp_path, fixtures_dir / _DIR / design, sdc)
    assert _waived(payload) == []
    assert len(warnings) == 1 and "stay listed" in warnings[0]


@pytest.mark.parametrize("pattern", ["g.u_bb/A", "u_bb/A"])
def test_a_net_name_two_blocks_declare_stays_listed(
    tmp_path: Path, fixtures_dir: Path, pattern: str
) -> None:
    """g's own a hides top's a: the graph does not say which a cell is on."""
    sdc = f"set_false_path -through [get_pins {pattern}]\n"
    payload, warnings = _build(tmp_path, fixtures_dir / _DIR / "shadow.sv", sdc)
    assert _waived(payload) == []
    assert len(warnings) == 1 and "stay listed" in warnings[0]


def test_ifdef_alternatives_of_a_net_are_one_net(tmp_path: Path, fixtures_dir: Path) -> None:
    sdc = "set_false_path -through [get_pins u_bb/A]\n"
    payload, warnings = _build(tmp_path, fixtures_dir / _DIR / "ifdef.sv", sdc)
    assert (_listed(payload), warnings) == ([], [])


def test_loop_nets_attr(tmp_path: Path, fixtures_dir: Path) -> None:
    """Pass 1 records, on an instance in a loop, the nets of its connections
    that a block in a loop declares, and how deep."""

    def held(design: str) -> dict[str, Any]:
        root = tmp_path / design
        _build(root, fixtures_dir / _DIR / design, "")
        graph, _f, _m = SqliteStore(default_db_path(root)).load()
        return {
            d["name"]: d["attrs"].get("loop_nets")
            for _n, d in graph.nodes(data=True)
            if d["kind"] is NodeKind.INSTANCE
        }

    assert held("nested.sv") == {"u_a": {"a": 1}, "u_b": {"b": 3}}
    assert held("loop.sv") == {"u_bb": {}, "u_arr": None, "u_in": {"n": 1}}
    assert held("loop.vhd") == {"u_bb": {}, "u_in": {"n": 1}}
    assert held("gen.sv") == {"u_bb": None}


def test_an_ir_without_loop_nets_reports_the_crossing(tmp_path: Path, fixtures_dir: Path) -> None:
    """A database from before the attr does not say where a net is declared:
    one iteration's pin is undecided, every iteration's is not."""
    for pattern, found in (("g[0].u_bb/A", True), ("g[*].u_bb/A", False)):
        root = tmp_path / str(found)
        _build(root, fixtures_dir / _DIR / "loop.sv", "")
        graph, _f, _m = SqliteStore(default_db_path(root)).load()
        for _n, data in graph.nodes(data=True):
            data["attrs"].pop("loop_nets", None)
        (net,) = clocks.graph_black_box_nets(graph)(pattern)
        assert (net.net.split(":")[-1], net.part) == ("top.a", found)


# -- a black box below a scoped copy ---------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "pattern", "waived", "listed"),
    [
        ("pin.sv", "g1.u/bb/A", ["a@top.g1.u"], ["a@top.g2.u@top.w"]),
        ("pin.sv", "g1/u/bb/A", ["a@top.g1.u"], ["a@top.g2.u@top.w"]),
        ("pin.sv", "g1_u/bb/A", ["a@top.g1.u"], ["a@top.g2.u@top.w"]),
        ("pin.sv", "g1_u_bb/A", ["a@top.g1.u"], ["a@top.g2.u@top.w"]),
        ("pin.sv", "g1:u:bb:A", ["a@top.g1.u"], ["a@top.g2.u@top.w"]),
        ("pin.sv", "g*.u/bb/A", ["a@top.g1.u@top.g2.u"], ["a@top.w"]),
        ("pin.sv", "w/bb/A", ["a@top.w"], ["a@top.g1.u@top.g2.u"]),
        (
            "elem.sv",
            "u[1]/bb/A",
            ["a@top.u[1]"],
            ["a@top.g[*].u@top.u[0]", "b@top.g[*].u@top.u[0]@top.u[1]"],
        ),
        ("elem.sv", "u[*]/bb/A", ["a@top.u"], ["a@top.g[*].u", "b@top.g[*].u@top.u"]),
        (
            "elem.sv",
            "g[2].u/bb/A",
            ["a@top.g[2].u"],
            ["a@top.g[3].u@top.u", "b@top.g[2].u@top.g[3].u@top.u"],
        ),
    ],
)
def test_a_cell_one_level_down(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    pattern: str,
    waived: list[str],
    listed: list[str],
) -> None:
    sdc = f"set_false_path -through [get_pins {{{pattern}}}]\n"
    payload, warnings = _build(tmp_path, fixtures_dir / _DIR / design, sdc)
    assert (_waived(payload), _listed(payload), warnings) == (waived, listed, [])


# -- case analysis -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "pattern", "static"),
    [
        ("case.sv", "g/u_bb/Y", ["top.y"]),
        ("case.sv", "g.u_bb/Y", ["top.y"]),
        ("case.sv", "g_u_bb/Y", ["top.y"]),
        ("case.sv", "g:u_bb:Y", ["top.y"]),
        ("case.sv", "u_bb/Y", None),
        ("elem.sv", "u[0]/bb/Y", ["top.u[0].y"]),
        ("elem.sv", "g[3].u/bb/Y", ["top.g[3].u.y"]),
        ("elem.sv", "u/bb/Y", None),
        ("loop.sv", "g[0].u_bb/A", ["top.a"]),
        ("loop.sv", "h[*].u_in/A", ["top.n"]),
        # One iteration's own net: tying it would tie them all.
        ("loop.sv", "h[0].u_in/A", None),
    ],
)
def test_case_analysis(
    tmp_path: Path, fixtures_dir: Path, design: str, pattern: str, static: list[str] | None
) -> None:
    sdc = f"set_case_analysis 0 [get_pins {{{pattern}}}]\n"
    payload, warnings = _build(tmp_path, fixtures_dir / _DIR / design, sdc)
    assert payload.get("static_nets") == static
    if static is None:
        assert len(warnings) == 1 and "matches no net; it ties nothing" in warnings[0]
    else:
        assert warnings == []
    if design == "case.sv":
        assert _listed(payload) == (["a"] if static is None else [])


def test_case_analysis_glob_ties_every_copy_it_names(tmp_path: Path, fixtures_dir: Path) -> None:
    """Two chains reach the one net leaf.a: both copies are tied, not one."""
    sdc = "set_case_analysis 0 [get_pins g*.u/bb/A]\n"
    _build(tmp_path, fixtures_dir / _DIR / "pin.sv", sdc)
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    objects = clocks.SdcObjects(
        clocks.clock_view(graph, clocks.graph_sdc_inactive(graph)),
        lambda: clocks.GraphHierarchy(graph),
        lambda n: str(graph.nodes[n]["name"]),
    )
    ties = clocks.case_analysis_ties(
        clocks.graph_case_analysis_refs(graph),
        lambda: clocks.GraphHierarchy(graph),
        lambda n: str(graph.nodes[n]["name"]),
        narrow=objects.tied,
    )
    paths = {clocks.ctx_path(net) for net in ties}
    assert paths == {("pin.sv::instance:top.u",), ("pin.sv::instance:top.u@14",)}


def test_config_static_and_same_clock(tmp_path: Path, fixtures_dir: Path) -> None:
    """``[cdc] static`` and ``[cdc] same_clock`` read the same paths."""
    fixtures = fixtures_dir / _DIR
    for pattern, listed in (("g.u_bb/Y", []), ("u_bb/Y", ["a"])):
        payload, _w = _build(
            tmp_path / pattern[:1], fixtures / "case.sv", "", BuildOptions(static=(pattern,))
        )
        assert _listed(payload) == listed
    for pattern, count in (("g2.u/pll/CO", 1), ("u/pll/CO", None)):
        payload, _w = _build(
            tmp_path / f"s{count}",
            fixtures / "pll.sv",
            "",
            BuildOptions(same_clock=(("cb", pattern),)),
        )
        assert payload.get("same_clock_suppressed_count") == count


# -- clocks and generated clocks ------------------------------------------------------------------


def _pll(payload: dict[str, Any]) -> tuple[list[str], list[str]]:
    return _waived(payload), _listed(payload)


@pytest.mark.parametrize("cell", ["g1.u/pll", "g1/u/pll", "g1_u/pll", "g1_u_pll"])
@pytest.mark.parametrize(
    "clock",
    [
        "create_clock -name p1 -period 3 [get_pins {cell}/CO]\n"
        "set_false_path -from [get_clocks b] -to [get_clocks p1]\n",
        "create_generated_clock -name p1 -divide_by 2 -source [get_pins {cell}/CI]"
        " [get_pins {cell}/CO]\n"
        "set_false_path -from [get_clocks b] -to [get_clocks -include_generated_clocks a]\n",
    ],
)
def test_a_clock_on_a_scoped_copy(
    tmp_path: Path, fixtures_dir: Path, cell: str, clock: str
) -> None:
    """The clock is on g1.u's ck alone, and a ``-source`` there reads that
    copy's own reference clock."""
    sdc = clock.replace("{cell}", cell)
    payload, warnings = _build(tmp_path, fixtures_dir / _DIR / "pll.sv", sdc)
    assert (_pll(payload), warnings) == ((["x@top.g1.u"], ["x@top.g2.u"]), [])


@pytest.mark.parametrize(
    ("cell", "listed", "count"),
    [
        ("g2.u", ["x@top.g1.u"], 1),
        ("g2_u", ["x@top.g1.u"], 1),
        # Two clocks, g1.u.ck and g2.u.ck, so two entries (#420).
        ("u", ["x@top.g1.u", "x@top.g2.u"], None),
    ],
)
def test_a_same_clock_pair_on_a_scoped_copy(
    tmp_path: Path, fixtures_dir: Path, cell: str, listed: list[str], count: int | None
) -> None:
    """``-divide_by 1`` from cb: only g2.u's ck is cb's own clock."""
    sdc = (
        f"create_generated_clock -name p1 -divide_by 1 -source [get_pins {cell}/pll/CI]"
        f" [get_pins {cell}/pll/CO]\n"
    )
    payload, warnings = _build(tmp_path, fixtures_dir / _DIR / "pll.sv", sdc)
    assert (_listed(payload), payload.get("same_clock_suppressed_count")) == (listed, count)
    assert bool(warnings) == (count is None)


@pytest.mark.parametrize(
    ("design", "pattern"),
    [("pll.sv", "u/pll/CO"), ("gen.sv", "u_bb/A"), ("loop.sv", "h[0].u_in/A")],
)
def test_a_clock_that_names_no_copy_warns(
    tmp_path: Path, fixtures_dir: Path, design: str, pattern: str
) -> None:
    sdc = f"create_clock -name p1 -period 3 [get_pins {{{pattern}}}]\n"
    _payload, warnings = _build(tmp_path, fixtures_dir / _DIR / design, sdc)
    assert warnings == [f"SDC clock 'p1' object '{pattern}' (c.sdc:3) matches no net"]


# -- RDC ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pattern", "waived"),
    [("g/u_mon/RST", True), ("g_u_mon/RST", True), ("u_mon/RST", False)],
)
def test_rdc_reads_the_same_objects(
    tmp_path: Path, fixtures_dir: Path, pattern: str, waived: bool
) -> None:
    """The reset crossing on rst_q is waived through g's u_mon only."""
    sdc = f"set_false_path -to [get_pins {pattern}]\n"
    payload, _w = _build(tmp_path, fixtures_dir / _DIR / "rdc.sv", sdc)
    counts = (payload.get("rdc_count"), payload.get("rdc_suppressed_count"))
    assert counts == ((None, 1) if waived else (1, None))
