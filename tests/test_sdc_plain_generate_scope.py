"""A plain SDC path ``u/...`` beside an instance ``u`` in a generate scope
of the same parent (#401).

Pass 2 binds a plain path (``u/q_reg/D``, ``u/a_q``) by its leaf name and
``[get_cells u]`` by the instance name, and the analyses read the path by
the names of each copy's instance chain. The generate copy (``g.u``,
``g1.u``, ``g[0].u``) is named ``u`` too, so the object reached it as well:
a false path, case analysis or clock on ``u`` reached every copy, and with
no ``u`` in the parent's own scope it reached the generate copies alone,
with no warning. A timing tool reads ``u/...`` as the instance ``u`` of the
parent's own scope only.

Now an instance in a generate block is named by its scope too (``g.u``,
``g/u``, ``g_u``, ``g[0].u``, #394), never by its name alone: ``u/...``
names only an instance ``u`` declared directly in the parent's scope, and
with none it names no net (warned). The ``clock_domains`` labels name each
copy by its generate scope (``top.u``, ``top.g.u``, ``top.g[*].u``, #393).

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

_DIR = "sdc_plain_generate_scope"

#: top.u waived, g.u listed (labelled by its scope since #393).
_ONE = (["leaf@top.u"], ["leaf@top.g.u"])
#: top.u waived, the loop's copy listed (every iteration: ``g[*]``, #393).
_ONE_LOOP = (["leaf@top.u"], ["leaf@top.g[*].u"])
#: Nothing waived: the one row standing for both copies stays listed.
_NONE = ([], ["leaf"])


def _build(
    root: Path, design: Path, sdc: str, base: str | None = None
) -> tuple[dict[str, Any], list[str], list[tuple[str, str, dict[str, Any]]]]:
    """The clock payload, SDC warnings and CONSTRAINS edges to nets and
    instances of *design* with *base* (``clocks.sdc`` by default) plus
    *sdc*, checked NetworkX == stored == SQL."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(design, root / design.name)
    if base is None:
        base = (design.parent / "clocks.sdc").read_text()
    (root / "c.sdc").write_text(base + sdc)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    edges = sorted(
        (
            src.split("::")[-1],
            dst.split("::")[-1],
            {k: v for k, v in d["attrs"].items() if k != "line_span"},
        )
        for src, dst, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CONSTRAINS and d["attrs"].get("query") != "ports"
    )
    return payload, [w for w in report.warnings if "c.sdc" in w], edges


def _end(entry: dict[str, Any]) -> str:
    module = str(entry["reader_id"]).split("::process:")[1].split(".")[0]
    return "@".join([module, *entry.get("instances", ())])


def _waived(payload: dict[str, Any]) -> list[str]:
    return sorted(_end(e) for e in payload.get("cdc_suppressed", ()))


def _listed(payload: dict[str, Any]) -> list[str]:
    return sorted(_end(e) for e in payload["cdc_suspects"] if not e.get("declared_safe"))


def _pairs(entries: list[dict[str, Any]]) -> list[str]:
    return sorted(pair for e in entries for pair in e.get("clock_pairs", {}))


_FORMS = [
    "-to [get_pins u/q_reg/D]",
    "-to [get_cells u/q_reg]",
    "-from [get_cells u/a_q_reg]",
    "-from [get_pins u/a_q_reg/Q]",
    "-through [get_nets u/a_q]",
    "-through [get_pins u/a_q]",
    "-to [get_cells u]",
    "-from [get_cells u]",
]


# -- top.u beside g.u: u/... waives top.u alone -------------------------------------


@pytest.mark.parametrize("line", _FORMS)
def test_plain_path_names_the_parent_scope(tmp_path: Path, fixtures_dir: Path, line: str) -> None:
    """``u/...`` waives one copy; with ``g.u/...`` beside it, both are
    waived, so the one it waives is not g.u."""
    payload, warnings, _e = _build(
        tmp_path, fixtures_dir / _DIR / "plain.sv", f"set_false_path {line}\n"
    )
    assert (_waived(payload), _listed(payload)) == _ONE
    assert warnings == []
    scoped = (
        line.replace("u/", "g.u/")
        if "u/" in line
        else line.replace("[get_cells u]", "[get_cells g.u]")
    )
    payload, warnings, _e = _build(
        tmp_path / "both",
        fixtures_dir / _DIR / "plain.sv",
        f"set_false_path {line}\nset_false_path {scoped}\n",
    )
    # Both copies, each by its own label (#393; one "leaf" row before).
    assert (_waived(payload), _listed(payload)) == (["leaf@top.g.u@top.u"], [])
    assert warnings == []


@pytest.mark.parametrize("line", _FORMS)
def test_copies_on_different_clocks(tmp_path: Path, fixtures_dir: Path, line: str) -> None:
    """g.u on cc -> cd: ``u/...`` waives top.u's ca -> cb crossing alone (the
    path forms matched no net, two copies in one elaboration)."""
    base = (fixtures_dir / _DIR / "diff.sdc").read_text().splitlines(keepends=True)[:4]
    payload, warnings, _e = _build(
        tmp_path, fixtures_dir / _DIR / "diff.sv", f"set_false_path {line}\n", "".join(base)
    )
    assert _pairs(payload["cdc_suppressed"]) == ["top.ca -> top.cb"]
    assert _pairs(payload["cdc_suspects"]) == ["top.cc -> top.cd"]
    assert warnings == []


def test_cells_edge(tmp_path: Path, fixtures_dir: Path) -> None:
    """``[get_cells u]`` binds the instance u of top alone, not the generate
    copy (``generate: ['g']``)."""
    _p, _w, edges = _build(
        tmp_path, fixtures_dir / _DIR / "plain.sv", "set_false_path -to [get_cells u]\n"
    )
    assert [(dst, attrs.get("confidence")) for _src, dst, attrs in edges] == [
        ("instance:top.u", None)
    ]


# -- no u in the parent's own scope: u/... names no net ------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "-to [get_pins u/q_reg/D]",
        "-to [get_cells u/q_reg]",
        "-through [get_nets u/a_q]",
        "-to [get_cells u]",
    ],
)
@pytest.mark.parametrize("design", ["blocks.sv", "loop.sv"])
def test_only_generate_copies(tmp_path: Path, fixtures_dir: Path, design: str, line: str) -> None:
    payload, warnings, edges = _build(
        tmp_path, fixtures_dir / _DIR / design, f"set_false_path {line}\n"
    )
    assert (_waived(payload), _listed(payload)) == _NONE
    pattern = line.split()[-1].rstrip("]")
    assert warnings == [
        f"SDC set_false_path object '{pattern}' (c.sdc:3) matches no net; it waives nothing"
    ]
    if "get_cells u]" in line:
        assert edges == []


@pytest.mark.parametrize(
    ("design", "line", "waived", "listed"),
    [
        # Unchanged: the scoped and flattened forms (#394).
        # Labelled by scope since #393 (both read top.u before).
        ("blocks.sv", "-to [get_pins g1.u/q_reg/D]", ["leaf@top.g1.u"], ["leaf@top.g2.u"]),
        ("blocks.sv", "-to [get_pins g2_u/q_reg/D]", ["leaf@top.g2.u"], ["leaf@top.g1.u"]),
        ("loop.sv", "-to [get_pins {g[0].u/q_reg/D}]", ["leaf@top.g[0].u"], ["leaf@top.g[1].u"]),
        ("loop.sv", "-to [get_pins {g[*].u/q_reg/D}]", ["leaf"], []),
        # A plain u beside a loop: top.u alone (the loop's copy, listed,
        # reads top.g[*].u, #393; test_loopmix_every_copy waives it too).
        ("loopmix.sv", "-to [get_pins u/q_reg/D]", *_ONE_LOOP),
        ("loopmix.sv", "-to [get_cells u]", *_ONE_LOOP),
    ],
)
def test_scoped_forms(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    line: str,
    waived: list[str],
    listed: list[str],
) -> None:
    payload, warnings, _e = _build(
        tmp_path, fixtures_dir / _DIR / design, f"set_false_path {line}\n"
    )
    assert _waived(payload) == waived
    assert _listed(payload) == listed
    assert warnings == []


def test_loopmix_every_copy(tmp_path: Path, fixtures_dir: Path) -> None:
    sdc = (
        "set_false_path -to [get_pins u/q_reg/D]\nset_false_path -to [get_pins {g[*].u/q_reg/D}]\n"
    )
    payload, warnings, _e = _build(tmp_path, fixtures_dir / _DIR / "loopmix.sv", sdc)
    # Both copies, each by its own label (#393; one "leaf" row before, as
    # both read top.u).
    assert (_waived(payload), _listed(payload)) == (["leaf@top.g[*].u@top.u"], [])
    assert warnings == []


# -- one level down, VHDL, no generate scope -----------------------------------------


@pytest.mark.parametrize(
    ("design", "line", "scoped", "labels"),
    [
        ("sub.sv", "-to [get_pins m/u/q_reg/D]", "-to [get_pins m/g/u/q_reg/D]", "mid"),
        ("sub.sv", "-to [get_cells m/u]", "-to [get_cells m/g.u]", "mid"),
        ("shadow.vhd", "-to [get_pins u/q_reg/D]", "-to [get_pins g.u/q_reg/D]", "rtl"),
        ("shadow.vhd", "-through [get_nets u/a_q]", "-through [get_nets g/u/a_q]", "rtl"),
        ("shadow.vhd", "-to [get_cells u]", "-to [get_cells g.u]", "rtl"),
    ],
)
def test_other_designs(
    tmp_path: Path, fixtures_dir: Path, design: str, line: str, scoped: str, labels: str
) -> None:
    """The design one level down (m/u) and VHDL (#352): one copy waived
    alone, both with the scoped form beside it."""
    payload, warnings, _e = _build(
        tmp_path, fixtures_dir / _DIR / design, f"set_false_path {line}\n"
    )
    waived, listed = _waived(payload), _listed(payload)
    assert len(waived) == len(listed) == 1
    # Each copy by its own label (#393: both read <parent>.u before).
    assert (waived[0].split("@")[1:], listed[0].split("@")[1:]) == (
        [f"{labels}.u"],
        [f"{labels}.g.u"],
    )
    assert warnings == []
    payload, warnings, _e = _build(
        tmp_path / "both",
        fixtures_dir / _DIR / design,
        f"set_false_path {line}\nset_false_path {scoped}\n",
    )
    assert _listed(payload) == []
    assert len(_waived(payload)) == 1
    assert warnings == []


def test_no_generate_scope(tmp_path: Path, fixtures_dir: Path) -> None:
    """Unchanged: with u and v in top, u/... waives top.u."""
    payload, warnings, _e = _build(
        tmp_path, fixtures_dir / _DIR / "nogen.sv", "set_false_path -to [get_pins u/q_reg/D]\n"
    )
    assert (_waived(payload), _listed(payload)) == (["leaf@top.u"], ["leaf@top.v"])
    assert warnings == []


# -- case analysis and clocks ----------------------------------------------------------


@pytest.mark.parametrize("query", ["nets", "pins"])
def test_case_analysis(tmp_path: Path, fixtures_dir: Path, query: str) -> None:
    """The tie reaches top.u alone (it tied sel in both copies, hiding both
    crossings); with g.u/sel tied too, nothing is listed."""
    sdc = f"set_case_analysis 0 [get_{query} u/sel]\n"
    payload, warnings, _e = _build(tmp_path, fixtures_dir / _DIR / "case.sv", sdc)
    assert _listed(payload) == ["cleaf@top.g.u"]
    assert warnings == []
    sdc += f"set_case_analysis 0 [get_{query} g.u/sel]\n"
    payload, warnings, _e = _build(tmp_path / "both", fixtures_dir / _DIR / "case.sv", sdc)
    assert _listed(payload) == []
    assert warnings == []


def test_case_analysis_only_generate_copies(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings, _e = _build(
        tmp_path,
        fixtures_dir / _DIR / "case_blocks.sv",
        "set_case_analysis 0 [get_nets u/sel]\n",
    )
    assert _listed(payload) == ["cleaf"]
    assert warnings == [
        "SDC set_case_analysis target 'u/sel' (c.sdc:3) matches no net; it ties nothing"
    ]


def test_clock(tmp_path: Path, fixtures_dir: Path) -> None:
    """The clock z reaches top.u's div alone; a second clock y on g.u's div
    leaves z -> b waiving one copy still."""
    sdc = (fixtures_dir / _DIR / "clock.sdc").read_text()
    payload, warnings, _e = _build(tmp_path, fixtures_dir / _DIR / "clock.sv", "", sdc)
    assert _waived(payload) == ["dleaf@top.u"]
    assert _listed(payload) == ["dleaf@top.g.u"]
    assert warnings == []
    sdc += "set_false_path -from [get_clocks z] -to [get_clocks b]\n"
    sdc += "create_clock -name y -period 3 [get_nets g.u/div]\n"
    payload, warnings, _e = _build(tmp_path / "y", fixtures_dir / _DIR / "clock.sv", "", sdc)
    assert _waived(payload) == ["dleaf@top.u"]
    assert _listed(payload) == ["dleaf@top.g.u"]
    assert warnings == []


def test_clock_only_generate_copies(tmp_path: Path, fixtures_dir: Path) -> None:
    sdc = (fixtures_dir / _DIR / "clock.sdc").read_text()
    payload, warnings, _e = _build(tmp_path, fixtures_dir / _DIR / "clock_blocks.sv", "", sdc)
    assert _waived(payload) == []
    assert _listed(payload) == ["dleaf"]
    assert "SDC clock 'z' object 'u/div' (c.sdc:3) matches no net" in warnings


# -- the parity fixtures (tests/test_summaries_sql.py) ------------------------------


@pytest.mark.parametrize(
    ("design", "sdc", "waived", "listed"),
    [
        ("plain.sv", "pins.sdc", *_ONE),
        ("plain.sv", "cells.sdc", *_ONE),
        ("blocks.sv", "pins.sdc", *_NONE),
        ("loop.sv", "cells.sdc", *_NONE),
        ("shadow.vhd", "vhd.sdc", ["rtl@rtl.u"], ["rtl@rtl.g.u"]),
        ("case.sv", "case.sdc", [], ["cleaf@top.g.u"]),
        ("clock.sv", "clock.sdc", ["dleaf@top.u"], ["dleaf@top.g.u"]),
        ("rdc.sv", "rdc.sdc", ["rleaf@top.u"], ["rleaf@top.g.u"]),
    ],
)
def test_fixture_sdc(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    sdc: str,
    waived: list[str],
    listed: list[str],
) -> None:
    payload, warnings, _e = _build(
        tmp_path, fixtures_dir / _DIR / design, "", (fixtures_dir / _DIR / sdc).read_text()
    )
    assert _waived(payload) == waived
    assert _listed(payload) == listed
    if design == "rdc.sv":
        # top.u's crossing is waived; g.u's stays listed.
        (entry,) = payload["rdc_crossings"]
        assert entry.get("launcher_instances") == ["top.g.u"]
    elif design in ("blocks.sv", "loop.sv"):
        assert len(warnings) == 1 and "matches no net" in warnings[0]
    else:
        assert warnings == []


def test_diff_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings, _e = _build(
        tmp_path,
        fixtures_dir / _DIR / "diff.sv",
        "",
        (fixtures_dir / _DIR / "diff.sdc").read_text(),
    )
    assert _pairs(payload["cdc_suppressed"]) == ["top.ca -> top.cb"]
    assert _pairs(payload["cdc_suspects"]) == ["top.cc -> top.cd"]
    assert warnings == []


def test_rdc_both(tmp_path: Path, fixtures_dir: Path) -> None:
    """With g.u/r_q waived beside u/r_q, no RDC crossing is left: the plain
    path waived top.u's, not g.u's."""
    sdc = (fixtures_dir / _DIR / "rdc.sdc").read_text()
    payload, _w, _e = _build(tmp_path, fixtures_dir / _DIR / "rdc.sv", "", sdc)
    assert len(payload["rdc_crossings"]) == 1
    sdc += "set_false_path -through [get_nets g.u/r_q]\n"
    payload, warnings, _e = _build(tmp_path / "both", fixtures_dir / _DIR / "rdc.sv", "", sdc)
    assert payload.get("rdc_crossings", []) == []
    assert warnings == []
