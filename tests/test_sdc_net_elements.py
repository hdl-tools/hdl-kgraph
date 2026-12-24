"""A Quartus-form ``get_nets`` object naming one element of an instance
array or one iteration of a generate loop (#387).

Pass 2 binds ``get_nets {u:1:a_q}`` to the module net ``leaf.a_q`` through
the instance ``top.u``, with the element it names on the CONSTRAINS edge
(``via``, ``element``, ``selects``), as for ``get_cells`` / ``get_pins``
register names (#349, #350). But the analysis split the array per element
only for those: a net object kept the module net, which stands for every
element, so the false path waived every element's crossing (and a
``set_case_analysis`` tied, a clock named, every element's net). Now:

* every SDC object bound through an instance chain with ``selects`` (a
  ``set_false_path`` object, a net-tying ``set_case_analysis`` object, a
  clock's) splits the array or loop per element (:func:`clocks.via_elements`),
  and names only the copies of the elements it names, in the CDC and RDC
  views;
* where the analysis cannot tell the element's net from the others' (not
  split: past the element cap; or split, but the elements share the net), a
  ``set_false_path`` is undecided (``sdc_undecided_false_path``) and the
  crossings stay listed; a ``set_case_analysis`` ties nothing (a
  ``set_case_analysis`` entry); a clock names no net;
* the ``get_cells`` / ``get_pins`` forms, a ``*`` element and an index out
  of range are unchanged.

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
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_net_elements"

#: The crossings of array.sv / generate.sv, unsplit and per element.
_LEAF = "leaf"
_U0, _U1, _U2 = (f"{_LEAF}@top.u[{i}]" for i in range(3))
_G0, _G2 = f"{_LEAF}@top.g[0].on.u", f"{_LEAF}@top.g[2].on.u"


def _built(
    root: Path, fixtures_dir: Path, design: str, sdc: str, sdc_name: str = "clocks.sdc"
) -> tuple[dict[str, Any], list[str]]:
    """The clock payload and SDC warnings of the fixture *design* with
    ``clocks.sdc`` (or *sdc_name*) plus *sdc*, checked NetworkX == stored
    == SQL."""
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
    return payload, [w for w in report.warnings if "c.sdc" in w]


def _end(entry: dict[str, Any]) -> str:
    module = str(entry["reader_id"]).split("::process:")[1].split(".")[0]
    return "@".join([module, *entry.get("instances", ())])


def _waived(payload: dict[str, Any]) -> list[str]:
    """The capturing ends of the crossings the SDC waived."""
    return sorted(_end(e) for e in payload.get("cdc_suppressed", ()))


def _listed(payload: dict[str, Any]) -> list[str]:
    """The capturing ends of the crossings still listed (not declared safe)."""
    return sorted(_end(e) for e in payload["cdc_suspects"] if not e.get("declared_safe"))


def _no_net(name: str, line: int = 3) -> str:
    return f"SDC set_false_path object {name!r} (c.sdc:{line}) matches no net; it waives nothing"


def _undecided(lines: str = "3", count: int = 1) -> str:
    return (
        f"c.sdc: {count} set_false_path command(s) the graph cannot match to a crossing "
        f"(line {lines}): "
        "a -from or -to net is one of several nets its register process drives, a -through "
        "net or instance is on only some of the combinational paths into the crossing net, or "
        "an instance object stands for flops it cannot tell from those of other instances, so "
        "the crossings they may waive stay listed"
    )


def _ties_nothing(name: str, line: int = 3) -> str:
    return f"SDC set_case_analysis target {name!r} (c.sdc:{line}) matches no net; it ties nothing"


def _no_index(text: str, form: str) -> str:
    """*text*, a warning about an object that names an instance array with
    no index, which names no element (#427), with its hint."""
    return text + (
        "; it names an instance array or generate loop without an index, which names no element: "
        f"write {{{form}}} for every element"
    )


@pytest.mark.parametrize(
    ("design", "lines", "waived", "listed", "said"),
    [
        ("array.sv", [], [], [_LEAF], []),
        # The issue's rows: these waived every element before.
        ("array.sv", ["-through [get_nets {u:1:a_q}]"], [_U1], [f"{_U0}@top.u[2]"], []),
        ("generate.sv", ["-through [get_nets {g:2:on:u:a_q}]"], [_G2], [_G0], []),
        # The other single-option roles, and two elements of three.
        ("array.sv", ["-from [get_nets {u:1:a_q}]"], [_U1], [f"{_U0}@top.u[2]"], []),
        (
            "array.sv",
            ["-through [get_nets {u:1:a_q u:0:a_q}]"],
            [f"{_U0}@top.u[1]"],
            [_U2],
            [],
        ),
        # Joint with a clock: the element net still names one element.
        (
            "array.sv",
            ["-from [get_clocks a] -through [get_nets {u:2:a_q}]"],
            [_U2],
            [f"{_U0}@top.u[1]"],
            [],
        ),
        # Unchanged: get_cells / get_pins split per element (#349).
        ("array.sv", ["-from [get_cells {u:1:a_q_reg}]"], [_U1], [f"{_U0}@top.u[2]"], []),
        ("array.sv", ["-to [get_pins {u:1:q_reg:D}]"], [_U1], [f"{_U0}@top.u[2]"], []),
        ("generate.sv", ["-from [get_cells {g:2:on:u:a_q_reg}]"], [_G2], [_G0], []),
        # Unchanged: every element, and out of range / an absent iteration.
        ("array.sv", ["-through [get_nets {u:*:a_q}]"], [_LEAF], [], []),
        ("array.sv", ["-through [get_nets {u:7:a_q}]"], [], [_LEAF], [_no_net("u:7:a_q")]),
        (
            "generate.sv",
            ["-through [get_nets {g:1:on:u:a_q}]"],
            [],
            [_LEAF],
            [_no_net("g:1:on:u:a_q")],
        ),
        # Not told apart: past the element cap (not split), or split with
        # every element on one net (a_top): undecided, listed.
        ("bounds.sv", ["-through [get_nets {u_big:3:a_q}]"], [], ["cap", _LEAF], [_undecided()]),
        ("bounds.sv", ["-from [get_nets {u_big:3:a_q}]"], [], ["cap", _LEAF], [_undecided()]),
        (
            "bounds.sv",
            ["-to [get_nets {w_arr:1:d}]"],
            [],
            ["cap@top.w_arr[0]@top.w_arr[1]", _LEAF],
            [_undecided()],
        ),
        (
            "bounds.sv",
            ["-through [get_nets {w_arr:1:d}]"],
            [],
            ["cap@top.w_arr[0]@top.w_arr[1]", _LEAF],
            [_undecided()],
        ),
    ],
    ids=[
        "none",
        "array-element",
        "loop-iteration",
        "array-element-from",
        "two-elements",
        "joint-clock",
        "cells-unchanged",
        "pins-unchanged",
        "loop-cells-unchanged",
        "every-element",
        "out-of-range",
        "absent-iteration",
        "past-cap-through",
        "past-cap-from",
        "shared-net-to",
        "shared-net-through",
    ],
)
def test_net_element_false_path(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    lines: list[str],
    waived: list[str],
    listed: list[str],
    said: list[str],
) -> None:
    sdc = "".join(f"set_false_path {line}\n" for line in lines)
    payload, warnings = _built(tmp_path, fixtures_dir, design, sdc)
    assert _waived(payload) == waived
    assert _listed(payload) == listed
    assert warnings == said


def test_undecided_entry(tmp_path: Path, fixtures_dir: Path) -> None:
    """An element net told apart is matched; one past the cap is an
    ``sdc_undecided_false_path`` entry."""
    sdc = (
        "set_false_path -through [get_nets {u_big:3:a_q}]\n"
        "set_false_path -to [get_nets {w_arr:1:d}]\n"
    )
    payload, _w = _built(tmp_path, fixtures_dir, "bounds.sv", sdc)
    assert payload["unmatched_names"] == [
        {"source": "sdc_undecided_false_path", "name": "u_big:3:a_q", "file": "c.sdc", "line": 3},
        {"source": "sdc_undecided_false_path", "name": "w_arr:1:d", "file": "c.sdc", "line": 4},
    ]


def test_instance_contexts(tmp_path: Path, fixtures_dir: Path) -> None:
    """The net object splits the array per element, as get_cells does."""
    payload, _w = _built(
        tmp_path, fixtures_dir, "array.sv", "set_false_path -through [get_nets {u:1:a_q}]\n"
    )
    assert payload["instance_contexts"] == [
        {"module": "leaf", "instance_count": 3, "instances": ["top.u[0]", "top.u[1]", "top.u[2]"]}
    ]


def test_via_elements() -> None:
    """Every object bound through an instance chain with selects names its
    elements, whatever its query; none without selects or a chain."""
    selects = [["[1]", "u[1]", [[0, 2]]]]
    for query in ("nets", "pins", clocks.REGISTER_QUERY):
        attrs = {"query": query, "via": ["i:top.u"], "selects": selects}
        assert clocks.via_elements(attrs) == [("i:top.u", "[1]", "u[1]", ((0, 2),))]
    assert clocks.via_elements({"query": "nets", "via": ["i:top.u"]}) == []
    assert clocks.via_elements({"query": "nets", "selects": selects}) == []


# -- set_case_analysis -------------------------------------------------------


@pytest.mark.parametrize(
    ("lines", "listed", "said"),
    [
        ([], ["bleaf", "cleaf", "pleaf"], []),
        # Ties u[1] only (before: every element, hiding u[0] and u[2]).
        (["{u:1:sel}"], ["bleaf", "cleaf@top.u[0]@top.u[2]", "pleaf"], []),
        # A plain instance in the Quartus form: p1 only (before: p2 too).
        (["{p1:sel}"], ["bleaf", "cleaf", "pleaf@top.p2"], []),
        # Past the element cap: not split, so it ties nothing, and says so
        # (before: every element).
        (["{ub:3:sel}"], ["bleaf", "cleaf", "pleaf"], [_ties_nothing("ub:3:sel")]),
        # Unchanged: every element (``*``), an index out of range. A path
        # to the array with no index ties no element (#427; every element
        # before).
        (["{u:*:sel}"], ["bleaf", "pleaf"], []),
        (
            ["u/sel"],
            ["bleaf", "cleaf", "pleaf"],
            [_no_index(_ties_nothing("u/sel"), "u[*]/sel")],
        ),
        (["{u:7:sel}"], ["bleaf", "cleaf", "pleaf"], [_ties_nothing("u:7:sel")]),
    ],
    ids=["none", "array-element", "plain-instance", "past-cap", "every", "path", "out-of-range"],
)
def test_net_element_case_analysis(
    tmp_path: Path, fixtures_dir: Path, lines: list[str], listed: list[str], said: list[str]
) -> None:
    sdc = "".join(f"set_case_analysis 0 [get_nets {line}]\n" for line in lines)
    payload, warnings = _built(tmp_path, fixtures_dir, "case.sv", sdc)
    assert _listed(payload) == listed
    assert warnings == said


def test_case_analysis_unmatched_entry(tmp_path: Path, fixtures_dir: Path) -> None:
    """An element past the cap is a ``set_case_analysis`` entry; one told
    apart is not."""
    sdc = "set_case_analysis 0 [get_nets {u:1:sel}]\nset_case_analysis 0 [get_nets {ub:3:sel}]\n"
    payload, _w = _built(tmp_path, fixtures_dir, "case.sv", sdc)
    assert payload["unmatched_names"] == [
        {"source": "set_case_analysis", "name": "ub:3:sel", "file": "c.sdc", "line": 4},
    ]


# -- create_clock --------------------------------------------------------------


@pytest.mark.parametrize(
    ("clock", "waived", "listed"),
    [
        # The clock names u[1]'s div only: the clock-to-clock false path
        # waives u[1]'s synchronized crossing (before: every element's).
        ("{u:1:div}", ["dleaf@top.u[1]"], ["bdleaf", "dleaf@top.u[0]@top.u[2]"]),
        # Past the element cap: the clock names no net (before: every
        # element's).
        ("{ub:3:div}", [], ["bdleaf", "dleaf"]),
        # A bare name with -hierarchical (#582): every element, as before.
        ("-hierarchical div", ["bdleaf", "dleaf"], []),
    ],
    ids=["array-element", "past-cap", "bare"],
)
def test_net_element_clock(
    tmp_path: Path, fixtures_dir: Path, clock: str, waived: list[str], listed: list[str]
) -> None:
    sdc = (
        f"create_clock -name z -period 3 [get_nets {clock}]\n"
        "set_false_path -from [get_clocks z] -to [get_clocks b]\n"
    )
    payload, _w = _built(tmp_path, fixtures_dir, "clock.sv", sdc)
    assert _waived(payload) == waived
    assert _listed(payload) == listed


# -- RDC -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("lines", "instances"),
    [
        ([], None),
        # u[1]'s reset crossing waived, u[0]'s and u[2]'s listed (before:
        # all three waived).
        (["-through [get_nets {u:1:r_q}]"], ["top.u[0]", "top.u[2]"]),
        (["-from [get_nets {u:1:r_q}]"], ["top.u[0]", "top.u[2]"]),
    ],
    ids=["none", "through", "from"],
)
def test_net_element_rdc(
    tmp_path: Path, fixtures_dir: Path, lines: list[str], instances: list[str] | None
) -> None:
    sdc = "".join(f"set_false_path {line}\n" for line in lines)
    payload, warnings = _built(tmp_path, fixtures_dir, "rdc.sv", sdc)
    assert payload["rdc_count"] == 1
    (entry,) = payload["rdc_crossings"]
    assert entry["resets"] == ["rleaf.r_q"]
    assert entry.get("launcher_instances") == instances
    assert warnings == []


# -- the parity fixtures -------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "waived", "listed"),
    [
        ("array", [_U1], [f"{_U0}@top.u[2]"]),
        ("generate", [_G2], [_G0]),
        ("bounds", [], ["cap@top.w_arr[0]@top.w_arr[1]", _LEAF]),
        ("case", [], ["bleaf", "cleaf@top.u[0]@top.u[2]", "pleaf@top.p2"]),
        ("clock", ["dleaf@top.u[1]"], ["bdleaf", "dleaf@top.u[0]@top.u[2]"]),
    ],
)
def test_fixture_sdc(
    tmp_path: Path, fixtures_dir: Path, design: str, waived: list[str], listed: list[str]
) -> None:
    """The ``<design>.sdc`` parity fixtures (tests/test_summaries_sql.py)."""
    payload, _w = _built(tmp_path, fixtures_dir, f"{design}.sv", "", f"{design}.sdc")
    assert _waived(payload) == waived
    assert _listed(payload) == listed
