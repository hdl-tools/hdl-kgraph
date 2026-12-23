"""``set_case_analysis`` and SDC clocks on a synthesized register's output pin (#403).

A timing tool takes a flop's output pin as the object of ``set_case_analysis``
(``set_case_analysis 0 [get_pins p1/sel_reg/Q]``, a quasi-static mode flop)
and of ``create_clock`` / ``create_generated_clock`` (``[get_pins
p1/div_reg/Q]``, a divider flop). ``set_false_path`` reads the same register
names (#316), but pass 2 read them for false paths only, so these objects
matched no net: the tie or the clock did nothing, and a warning said so.

Now a register's output pin names the net the flop drives, exactly as the
net form does (``p1/sel``, ``p1/div``), in every form ``set_false_path``
reads: a plain, flat, Vivado-bit, flattened (#373), generate-scope (#394,
#401), array-element and loop (#387, #388) path, and with a custom
hierarchy separator. ``set_case_analysis`` reads ``Q`` only (a constant on
``QN`` is the complement, and a timing tool does not carry it back to
``Q``'s loads); a clock reads ``Q`` and ``QN``. An input pin (``D``, ``CK``,
a reset) and a ``get_cells`` cell still match no net, with a warning that
names the output pin.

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
from hdl_kgraph.graph.clocks import REGISTER_QUERY, register_net
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_register_output_pins"

#: The designs with a second pair of clocks (cc -> cd) on the other copy.
_FOUR_CLOCKS = {"case.sv", "case_gen.sv", "clock.sv", "clock_gen.sv"}


def _base(design: str) -> str:
    """The clock lines every build of *design* starts with."""
    lines = [
        "create_clock -name a -period 5 [get_ports ca]",
        "create_clock -name b -period 7 [get_ports cb]",
    ]
    if design in _FOUR_CLOCKS:
        lines += [
            "create_clock -name c -period 11 [get_ports cc]",
            "create_clock -name e -period 13 [get_ports cd]",
        ]
    return "\n".join(lines) + "\n"


def _build(
    root: Path, fixtures_dir: Path, design: str, sdc: str
) -> tuple[dict[str, Any], list[str], Any]:
    """The clock payload, SDC warnings and graph of *design* with its clocks
    plus *sdc*, checked NetworkX == stored == SQL."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / design, root / design)
    (root / "c.sdc").write_text(_base(design) + sdc)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "c.sdc" in w], graph


def _end(entry: dict[str, Any]) -> str:
    module = str(entry["reader_id"]).split("::process:")[1].split(".")[0]
    pairs = ",".join(sorted(entry.get("clock_pairs", {})))
    return "@".join([module, *entry.get("instances", ())]) + f"[{pairs}]"


def _waived(payload: dict[str, Any]) -> list[str]:
    return sorted(_end(e) for e in payload.get("cdc_suppressed", ()))


def _listed(payload: dict[str, Any]) -> list[str]:
    return sorted(_end(e) for e in payload["cdc_suspects"] if not e.get("declared_safe"))


def _promoted(graph: Any) -> list[tuple[str, str, float, Any]]:
    """The CLOCKED_BY edges with their confidence and SDC evidence (#223)."""
    return sorted(
        (src, dst, d["confidence"], d["attrs"].get("evidence"))
        for src, dst, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CLOCKED_BY
    )


_FP = "set_false_path -from [get_clocks z] -to [get_clocks {b e}]\n"
_FP2 = "set_false_path -from [get_clocks z] -to [get_clocks b]\n"

#: ``(design, register-pin line, the net-form line it must equal)``.
_SAME = [
    # set_case_analysis, the issue's rows
    ("case.sv", "[get_pins p1/sel_reg/Q]", "[get_nets p1/sel]"),
    ("case.sv", "[get_pins {p1/sel_reg[0]/Q}]", "[get_nets p1/sel]"),
    ("case.sv", "[get_pins p1_sel_reg/Q]", "[get_nets p1/sel]"),
    ("case.sv", "p1/sel_reg/Q", "[get_nets p1/sel]"),
    ("case.sv", "[get_pins p*/sel_reg/Q]", "[get_nets p*/sel]"),
    ("case_flat.sv", "[get_pins sel_reg/Q]", "[get_nets sel]"),
    ("case_gen.sv", "[get_pins u/sel_reg/Q]", "[get_pins u/sel]"),
    ("case_gen.sv", "[get_pins g/u/sel_reg/Q]", "[get_pins g/u/sel]"),
    ("case_gen.sv", "[get_pins g.u/sel_reg/Q]", "[get_pins g/u/sel]"),
    ("case_gen.sv", "[get_pins g_u_sel_reg/Q]", "[get_pins g/u/sel]"),
    ("case_arr.sv", "[get_pins {u[1]/sel_reg/Q}]", "[get_nets {u[1]/sel}]"),
    ("case_arr.sv", "[get_pins u_1__sel_reg/Q]", "[get_nets {u[1]/sel}]"),
    ("case_arr.sv", "[get_pins {u:1:sel_reg/Q}]", "[get_nets {u[1]/sel}]"),
    ("case_arr.sv", "[get_pins {u[*]/sel_reg/Q}]", "[get_nets {u[*]/sel}]"),
    ("case_arr.sv", "[get_pins {gl[1].v/sel_reg/Q}]", "[get_nets {gl[1].v/sel}]"),
    ("case_arr.sv", "[get_pins {gl[1]/v/sel_reg/Q}]", "[get_nets {gl[1].v/sel}]"),
    ("case_arr.sv", "[get_pins gl_1__v_sel_reg/Q]", "[get_nets {gl[1].v/sel}]"),
]

_SAME_CLOCK = [
    ("clock.sv", "[get_pins p1/div_reg/Q]", "[get_nets p1/div]", _FP),
    ("clock.sv", "[get_pins p1/div_reg/QN]", "[get_nets p1/div]", _FP),
    ("clock.sv", "[get_pins {p1/div_reg[0]/Q}]", "[get_nets p1/div]", _FP),
    ("clock.sv", "[get_pins p1_div_reg/Q]", "[get_nets p1/div]", _FP),
    ("clock_flat.sv", "[get_pins div_reg/Q]", "[get_nets div]", _FP2),
    ("clock_gen.sv", "[get_pins u/div_reg/Q]", "[get_nets u/div]", _FP),
    ("clock_gen.sv", "[get_pins g/u/div_reg/Q]", "[get_nets g/u/div]", _FP),
    ("clock_gen.sv", "[get_pins g.u/div_reg/Q]", "[get_nets g/u/div]", _FP),
    ("clock_arr.sv", "[get_pins {u[1]/div_reg/Q}]", "[get_nets {u[1]/div}]", _FP2),
    ("clock_arr.sv", "[get_pins u_1__div_reg/Q]", "[get_nets {u[1]/div}]", _FP2),
    ("clock_arr.sv", "[get_pins {gl[1].v/div_reg/Q}]", "[get_nets {gl[1].v/div}]", _FP2),
]


@pytest.mark.parametrize(("design", "obj", "net"), _SAME, ids=[f"{d}:{o}" for d, o, _n in _SAME])
def test_case_analysis_register_pin_is_its_net(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str, net: str
) -> None:
    """The register's output pin ties what the net form ties: the same
    payload, no warning, and something tied."""
    untied, _w, _g = _build(tmp_path / "none", fixtures_dir, design, "")
    want, warned, _g = _build(
        tmp_path / "net", fixtures_dir, design, f"set_case_analysis 0 {net}\n"
    )
    assert warned == [] and want != untied
    payload, warnings, _g = _build(
        tmp_path / "reg", fixtures_dir, design, f"set_case_analysis 0 {obj}\n"
    )
    assert warnings == []
    assert payload == want


@pytest.mark.parametrize(
    ("design", "obj", "net", "fp"), _SAME_CLOCK, ids=[f"{d}:{o}" for d, o, _n, _f in _SAME_CLOCK]
)
@pytest.mark.parametrize("command", ["create_clock", "create_generated_clock"])
def test_clock_register_pin_is_its_net(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str, net: str, fp: str, command: str
) -> None:
    """A clock on the register's output pin is the clock on its net: the
    same payload and CLOCKED_BY promotion (#223, #402), no warning, and the
    clock-to-clock false path waives something."""
    head = f"{command} -name z -period 3"
    if command == "create_generated_clock":
        head += " -source [get_ports ca] -divide_by 2"
    want, warned, wg = _build(tmp_path / "net", fixtures_dir, design, f"{head} {net}\n{fp}")
    assert warned == [] and _waived(want)
    payload, warnings, graph = _build(tmp_path / "reg", fixtures_dir, design, f"{head} {obj}\n{fp}")
    assert warnings == []
    assert payload == want
    assert _promoted(graph) == _promoted(wg)


# -- the issue's bold rows, by value -------------------------------------------------


def test_case_analysis_ties_one_instance(tmp_path: Path, fixtures_dir: Path) -> None:
    """``p1/sel_reg/Q`` ties p1's sel: p1's crossing goes, p2's stays."""
    payload, warnings, graph = _build(
        tmp_path, fixtures_dir, "case.sv", "set_case_analysis 0 [get_pins p1/sel_reg/Q]\n"
    )
    assert warnings == []
    assert _listed(payload) == ["cleaf@top.p2[top.cc -> top.cd]"]
    edges = [
        (dst.split("::")[-1], d["attrs"]["query"])
        for src, dst, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CONSTRAINS
        and graph.nodes[src]["kind"] is NodeKind.TIMING_CONSTRAINT
    ]
    assert edges == [("signal:cleaf.sel", REGISTER_QUERY)]


def test_case_analysis_generate_scope(tmp_path: Path, fixtures_dir: Path) -> None:
    """``g/u/sel_reg/Q`` ties g.u's sel alone (bound through its chain) and
    ``u/sel_reg/Q`` top.u's (#401): each leaves the other copy's crossing,
    both leave none."""
    g = "set_case_analysis 0 [get_pins g/u/sel_reg/Q]\n"
    u = "set_case_analysis 0 [get_pins u/sel_reg/Q]\n"
    payload, warnings, graph = _build(tmp_path / "g", fixtures_dir, "case_gen.sv", g)
    assert warnings == []
    assert _listed(payload) == ["cleaf@top.u[top.ca -> top.cb]"]
    vias = [
        d["attrs"].get("via")
        for _s, _d, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CONSTRAINS and d["attrs"].get("query") == REGISTER_QUERY
    ]
    assert len(vias) == 1 and vias[0]
    payload, warnings, _g = _build(tmp_path / "u", fixtures_dir, "case_gen.sv", u)
    assert warnings == []
    assert _listed(payload) == ["cleaf@top.g.u[top.cc -> top.cd]"]  # top.u before #393
    payload, warnings, _g = _build(tmp_path / "both", fixtures_dir, "case_gen.sv", g + u)
    assert (warnings, _listed(payload)) == ([], [])


def test_case_analysis_flat(tmp_path: Path, fixtures_dir: Path) -> None:
    """``sel_reg/Q`` ties the flat design's sel: nothing listed; at 1 the
    mux passes a_q and the crossing stays."""
    payload, warnings, _g = _build(
        tmp_path / "0", fixtures_dir, "case_flat.sv", "set_case_analysis 0 [get_pins sel_reg/Q]\n"
    )
    assert (warnings, _listed(payload)) == ([], [])
    payload, warnings, _g = _build(
        tmp_path / "1", fixtures_dir, "case_flat.sv", "set_case_analysis 1 [get_pins sel_reg/Q]\n"
    )
    assert (warnings, _listed(payload)) == ([], ["top[]"])


def test_clock_waives_one_instance(tmp_path: Path, fixtures_dir: Path) -> None:
    """A clock z on ``p1/div_reg/Q`` and a false path z -> b waive p1 only."""
    sdc = "create_clock -name z -period 3 [get_pins p1/div_reg/Q]\n" + _FP
    payload, warnings, _g = _build(tmp_path, fixtures_dir, "clock.sv", sdc)
    assert warnings == []
    assert _waived(payload) == ["dleaf@top.p1[dleaf.div -> top.cb]"]
    assert _listed(payload) == ["dleaf@top.p2[dleaf.div -> top.cd]"]


# -- objects the commands do not read: warned, nothing tied or clocked ---------------

_UNREAD_CASE = [
    (
        "[get_pins p1/sel_reg/D]",
        "'D' is an input pin of the register, and a constant there is not carried"
        " through the flop: name its output pin 'p1/sel_reg/Q' to tie the net it drives",
    ),
    (
        "[get_pins p1/sel_reg/CK]",
        "'CK' is an input pin of the register, and a constant there is not carried"
        " through the flop: name its output pin 'p1/sel_reg/Q' to tie the net it drives",
    ),
    (
        "[get_pins p1/sel_reg/RN]",
        "'RN' is an input pin of the register, and a constant there is not carried"
        " through the flop: name its output pin 'p1/sel_reg/Q' to tie the net it drives",
    ),
    (
        "[get_pins p1/sel_reg/QN]",
        "'QN' is the register's inverted output, whose constant is not carried back"
        " to 'Q': name 'p1/sel_reg/Q' with the opposite value",
    ),
    (
        "[get_cells p1/sel_reg]",
        "set_case_analysis takes pins and ports, not a cell: name the register's"
        " output pin 'p1/sel_reg/Q'",
    ),
]


@pytest.mark.parametrize(("obj", "hint"), _UNREAD_CASE, ids=[o for o, _h in _UNREAD_CASE])
def test_case_analysis_unread_register_objects(
    tmp_path: Path, fixtures_dir: Path, obj: str, hint: str
) -> None:
    """An input pin, ``QN`` or a cell ties nothing, and the warning names
    the output pin."""
    untied, _w, _g = _build(tmp_path / "none", fixtures_dir, "case.sv", "")
    payload, warnings, _g = _build(
        tmp_path / "x", fixtures_dir, "case.sv", f"set_case_analysis 0 {obj}\n"
    )
    assert payload["cdc_suspects"] == untied["cdc_suspects"]
    name = obj.split()[-1].rstrip("]")
    assert warnings == [
        f"SDC set_case_analysis target {name!r} (c.sdc:5) matches no net; it ties nothing; {hint}"
    ]


@pytest.mark.parametrize("pin", ["CK", "C", "D"])
def test_clock_unread_register_pins(tmp_path: Path, fixtures_dir: Path, pin: str) -> None:
    """A clock on an input pin clocks nothing, and the warning says why."""
    sdc = f"create_clock -name z -period 3 [get_pins p1/div_reg/{pin}]\n" + _FP
    payload, warnings, _g = _build(tmp_path, fixtures_dir, "clock.sv", sdc)
    assert _waived(payload) == []
    assert warnings == [
        f"SDC clock 'z' object 'p1/div_reg/{pin}' (c.sdc:5) matches no net;"
        f" {pin!r} is an input pin of the register, and a clock defined there reaches"
        " that flop alone, which the graph does not hold: name the register's output"
        f" pin 'p1/div_reg/Q' for a clock the flop drives, or the net feeding {pin!r}"
    ]


def test_false_path_register_pins_unchanged(tmp_path: Path, fixtures_dir: Path) -> None:
    """``set_false_path`` still reads its register pins by role (#316)."""
    payload, warnings, _g = _build(
        tmp_path / "from",
        fixtures_dir,
        "case.sv",
        "set_false_path -from [get_pins p1/a_q_reg/Q]\n",
    )
    assert warnings == []
    assert _waived(payload) == ["cleaf@top.p1[top.ca -> top.cb]"]
    payload, warnings, _g = _build(
        tmp_path / "cells", fixtures_dir, "case.sv", "set_false_path -to [get_cells p1/q_reg]\n"
    )
    assert warnings == []
    assert _waived(payload) == ["cleaf@top.p1[top.ca -> top.cb]"]


@pytest.mark.parametrize(
    ("name", "sdc", "waived", "listed"),
    [
        ("case.sv", "case.sdc", [], ["cleaf@top.p2[top.cc -> top.cd]"]),
        ("case_gen.sv", "case_gen.sdc", [], ["cleaf@top.u[top.ca -> top.cb]"]),
        (
            "case_arr.sv",
            "case_arr.sdc",
            [],
            ["cleaf@top.gl[0].v@top.u[0]@top.u[2][top.ca -> top.cb]"],
        ),
        ("case_flat.sv", "case_flat.sdc", [], []),
        (
            "clock.sv",
            "clock.sdc",
            ["dleaf@top.p1[dleaf.div -> top.cb]"],
            ["dleaf@top.p2[dleaf.div -> top.cd]"],
        ),
        (
            "clock_gen.sv",
            "clock_gen.sdc",
            # g.u reads its scope (#393; top.u before).
            ["dleaf@top.g.u[dleaf.div -> top.cd]"],
            ["dleaf@top.u[dleaf.div -> top.cb]"],
        ),
        (
            "clock_arr.sv",
            "clock_arr.sdc",
            ["dleaf@top.gl[1].v@top.u[1][dleaf.div -> top.cb]"],
            ["dleaf@top.gl[0].v@top.u[0]@top.u[2][dleaf.div -> top.cb]"],
        ),
        ("clock_flat.sv", "clock_flat.sdc", ["top[]"], []),
    ],
)
def test_fixture_sdc(
    tmp_path: Path,
    fixtures_dir: Path,
    name: str,
    sdc: str,
    waived: list[str],
    listed: list[str],
) -> None:
    """Each fixture's own SDC (the parity sets in test_summaries_sql)."""
    shutil.copy(fixtures_dir / _DIR / name, tmp_path / name)
    shutil.copy(fixtures_dir / _DIR / sdc, tmp_path / "c.sdc")
    report = run_build(tmp_path, options=BuildOptions())
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert [w for w in report.warnings if "c.sdc" in w] == []
    assert (_waived(payload), _listed(payload)) == (waived, listed)


# -- the shared helpers ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "pattern", "role", "net"),
    [
        ("pins", "p1/sel_reg/Q", "case_analysis", "p1/sel"),
        ("pins", "p1/sel_reg[0]/Q", "case_analysis", "p1/sel"),
        ("pins", "p1/sel_reg/QN", "case_analysis", None),
        ("pins", "p1/sel_reg/D", "case_analysis", None),
        ("pins", "p1/sel_reg/CK", "case_analysis", None),
        ("cells", "p1/sel_reg", "case_analysis", None),
        ("nets", "p1/sel_reg", "case_analysis", None),
        ("pins", "p1/div_reg/Q", "clock_source", "p1/div"),
        ("pins", "p1/div_reg/QN", "clock_source", "p1/div"),
        ("pins", "p1/div_reg/CK", "clock_source", None),
        ("cells", "p1/div_reg", "clock_source", None),
        # set_false_path roles, as before (#316, #328)
        ("cells", "p1/a_q_reg", "from", "p1/a_q"),
        ("cells", "p1/a_q_reg", "to", "p1/a_q"),
        ("cells", "p1/a_q_reg", "through", None),
        ("pins", "p1/a_q_reg/CK", "from", "p1/a_q"),
        ("pins", "p1/a_q_reg/D", "to", "p1/a_q"),
        ("pins", "p1/a_q_reg/QN", "through", "p1/a_q"),
        ("pins", "p1/a_q_reg/Q", "clock", None),
    ],
)
def test_register_net(query: str, pattern: str, role: str, net: str | None) -> None:
    assert register_net(query, pattern, role) == net


def test_register_role() -> None:
    tie = {"set_type": "case_analysis", "value": "0"}
    assert clocks.register_role(NodeKind.TIMING_CONSTRAINT, tie, "to") == "case_analysis"
    rising = {"set_type": "case_analysis", "value": "rising"}
    assert clocks.register_role(NodeKind.TIMING_CONSTRAINT, rising, "to") is None
    fp = {"set_type": "false_path"}
    assert clocks.register_role(NodeKind.TIMING_CONSTRAINT, fp, "through") == "through"
    assert clocks.register_role(NodeKind.CLOCK, {}, "clock_source") == "clock_source"
    assert clocks.register_role(NodeKind.TIMING_CONSTRAINT, {"set_type": "max_delay"}, "to") is None


def test_register_object_hint() -> None:
    assert clocks.register_object_hint("set_case_analysis", "p1/sel") == ""
    assert clocks.register_object_hint("set_case_analysis", "p1/sel_reg/X") == ""
    assert clocks.register_object_hint("set_false_path", "p1/sel_reg") == ""
    assert clocks.register_object_hint("sdc_clock", "p1/div_reg/QN") == ""
    assert clocks.register_object_hint("sdc_clock", "div_reg").startswith(
        "; a clock is defined on pins and ports, not a cell"
    )
