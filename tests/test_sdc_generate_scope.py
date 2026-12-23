"""An SDC path to an instance in a generate scope next to a same-named
instance array or instance in the parent (#394).

``g.u/q_reg/D``, ``g/u/q_reg/D``, the flattened ``g_u/q_reg/D`` and
``[get_cells g.u]`` resolved in pass 2 (a CONSTRAINS edge through the
generate copy ``top.u@N``), yet matched no net: the per-instance expansion
(#279) read the object's instance chain by its names only, and ``u`` names
the array as well, so ``leaf`` was not expanded and the one copy standing
for both instances was dropped. The expansion now also reads a bound
object's chain by its instance ids, so the copies are told apart and the
object names the generate copy alone: false paths (``-from`` / ``-to`` /
``-through``, nets, pins, registers and instances), case analysis, clocks
and the RDC view.

The ``clock_domains`` labels name the generate copy by its scope
(``top.g.u``, #393), apart from the array (``top.u``) and its elements
(``top.u[1]``).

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

_DIR = "sdc_generate_scope"

#: One copy waived, one listed: the generate copy (``top.g.u`` since #393;
#: ``top.u`` before) and the array (``top.u``).
_ONE = (["leaf@top.g.u"], ["leaf@top.u"])
_ONE_R = (["rleaf@top.g.u"], ["rleaf@top.u"])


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


# -- the issue's rows: each form waives g.u only ---------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "-to [get_pins g.u/q_reg/D]",
        "-to [get_pins g/u/q_reg/D]",
        "-to [get_pins g_u/q_reg/D]",
        "-to [get_cells g.u/q_reg]",
        "-to [get_cells g_u/q_reg]",
        "-to [get_cells g.u]",
        "-from [get_cells g/u]",
        "-to [get_cells g_u]",
        "-from [get_pins g.u/a_q_reg/Q]",
        "-through [get_nets g.u/a_q]",
        "-through [get_nets g_u/a_q]",
        "-through [get_pins g/u/a_q_reg/Q]",
    ],
)
@pytest.mark.parametrize("design", ["shadow.sv", "after.sv"])
def test_generate_copy_beside_array(
    tmp_path: Path, fixtures_dir: Path, design: str, line: str
) -> None:
    payload, warnings, _e = _build(
        tmp_path, fixtures_dir / _DIR / design, f"set_false_path {line}\n"
    )
    assert (_waived(payload), _listed(payload)) == _ONE
    assert warnings == []


@pytest.mark.parametrize(
    ("lines", "waived", "listed"),
    [
        # g.u and u[1]: the array's other elements stay listed, g.u does not.
        (
            ["-to [get_pins g.u/q_reg/D]", "-to [get_pins {u[1]/q_reg/D}]"],
            ["leaf@top.g.u@top.u[1]"],
            ["leaf@top.u[0]@top.u[2]"],
        ),
        (
            ["-to [get_cells g.u]", "-to [get_cells {u[1]}]"],
            ["leaf@top.g.u@top.u[1]"],
            ["leaf@top.u[0]@top.u[2]"],
        ),
        # g.u and every element of the array: every copy, nothing left
        # (each by its label since #393; one "leaf" row before).
        (
            ["-to [get_pins g.u/q_reg/D]", "-to [get_pins {u[*]/q_reg/D}]"],
            ["leaf@top.g.u@top.u"],
            [],
        ),
        # Every element of the array alone: g.u stays listed.
        (["-to [get_pins {u[*]/q_reg/D}]"], ["leaf@top.u"], ["leaf@top.g.u"]),
        # One element: g.u listed as top.g.u (#393; top.u before).
        (
            ["-to [get_pins {u[1]/q_reg/D}]"],
            ["leaf@top.u[1]"],
            ["leaf@top.g.u@top.u[0]@top.u[2]"],
        ),
    ],
    ids=["with-element", "cells-with-element", "with-every-element", "every-element", "element"],
)
def test_generate_copy_told_from_array(
    tmp_path: Path, fixtures_dir: Path, lines: list[str], waived: list[str], listed: list[str]
) -> None:
    sdc = "".join(f"set_false_path {line}\n" for line in lines)
    payload, warnings, _e = _build(tmp_path, fixtures_dir / _DIR / "shadow.sv", sdc)
    assert _waived(payload) == waived
    assert _listed(payload) == listed
    assert warnings == []


def test_generate_copy_edge(tmp_path: Path, fixtures_dir: Path) -> None:
    """Pass 2 already bound g.u/q_reg/D through the generate copy (the
    expansion was what failed): ``via`` is the instance inside g."""
    _p, _w, edges = _build(
        tmp_path, fixtures_dir / _DIR / "shadow.sv", "set_false_path -to [get_pins g.u/q_reg/D]\n"
    )
    ((_src, dst, attrs),) = edges
    assert dst == "port:leaf.q"
    assert attrs["via"] == ["shadow.sv::instance:top.u@13"]


@pytest.mark.parametrize(
    ("design", "line", "labels"),
    [
        ("nested.sv", "-to [get_pins g.h.u/q_reg/D]", ("top.g.h.u", "top.u")),
        ("nested.sv", "-to [get_pins g/h/u/q_reg/D]", ("top.g.h.u", "top.u")),
        ("nested.sv", "-to [get_pins g_h_u/q_reg/D]", ("top.g.h.u", "top.u")),
        ("nested.sv", "-to [get_cells g.h.u]", ("top.g.h.u", "top.u")),
        ("sub.sv", "-to [get_pins m/g.u/q_reg/D]", ("mid.g.u", "mid.u")),
        ("sub.sv", "-to [get_pins g.u/q_reg/D]", ("mid.g.u", "mid.u")),
        ("sub.sv", "-to [get_pins m_g_u/q_reg/D]", ("mid.g.u", "mid.u")),
        ("sub.sv", "-to [get_cells m/g/u]", ("mid.g.u", "mid.u")),
        ("blocks.sv", "-to [get_pins g1.u/q_reg/D]", ("top.g1.u", "top.g2.u")),
        ("blocks.sv", "-to [get_cells g2/u]", ("top.g2.u", "top.g1.u")),
        ("shadow.vhd", "-to [get_pins g.u/q_reg/D]", ("rtl.g.u", "rtl.u")),
        ("shadow.vhd", "-to [get_pins g_u/q_reg/D]", ("rtl.g.u", "rtl.u")),
        ("shadow.vhd", "-through [get_nets g/u/a_q]", ("rtl.g.u", "rtl.u")),
        ("shadow.vhd", "-to [get_cells g.u]", ("rtl.g.u", "rtl.u")),
    ],
)
def test_other_scopes(
    tmp_path: Path, fixtures_dir: Path, design: str, line: str, labels: tuple[str, str]
) -> None:
    """A nested scope (g.h.u), the design one level down (m/g.u), #393's two
    if blocks with no other instance of leaf (g1.u, g2.u), and VHDL (#352)."""
    payload, warnings, _e = _build(
        tmp_path, fixtures_dir / _DIR / design, f"set_false_path {line}\n"
    )
    waived, listed = _waived(payload), _listed(payload)
    assert len(waived) == len(listed) == 1
    # Each copy by its own label (#393: both read alike before).
    assert (waived[0].split("@")[1:], listed[0].split("@")[1:]) == ([labels[0]], [labels[1]])
    assert warnings == []


@pytest.mark.parametrize(
    ("line", "waived", "listed"),
    [
        # A named loop g beside the array u: every iteration, one iteration.
        # The loop's copy reads top.g[*].u for every iteration (#393; top.u
        # before); g[0] / g[1] / u[0] are unchanged.
        ("-to [get_pins {g[*].u/q_reg/D}]", ["leaf@top.g[*].u"], ["leaf@top.u"]),
        ("-to [get_pins {g[0].u/q_reg/D}]", ["leaf@top.g[0].u"], ["leaf@top.g[1].u@top.u"]),
        ("-to [get_pins {u[*]/q_reg/D}]", ["leaf@top.u"], ["leaf@top.g[*].u"]),
        ("-to [get_pins {u[0]/q_reg/D}]", ["leaf@top.u[0]"], ["leaf@top.g[*].u@top.u[1]"]),
    ],
)
def test_loop_beside_array(
    tmp_path: Path, fixtures_dir: Path, line: str, waived: list[str], listed: list[str]
) -> None:
    payload, warnings, _e = _build(
        tmp_path, fixtures_dir / _DIR / "loop.sv", f"set_false_path {line}\n"
    )
    assert _waived(payload) == waived
    assert _listed(payload) == listed
    assert warnings == []


# -- case analysis, clocks and RDC -------------------------------------------------


@pytest.mark.parametrize("net", ["g.u/sel", "g/u/sel", "g_u/sel"])
def test_case_analysis(tmp_path: Path, fixtures_dir: Path, net: str) -> None:
    """The tie reaches g.u alone: the array's crossing stays listed (it was
    tied in every copy, hiding it)."""
    payload, warnings, _e = _build(
        tmp_path, fixtures_dir / _DIR / "case.sv", f"set_case_analysis 0 [get_nets {net}]\n"
    )
    assert _listed(payload) == ["cleaf@top.u"]  # the array, unchanged
    assert warnings == []


@pytest.mark.parametrize("net", ["g.u/div", "g/u/div", "g_u/div"])
def test_clock(tmp_path: Path, fixtures_dir: Path, net: str) -> None:
    sdc = (
        f"create_clock -name z -period 3 [get_nets {net}]\n"
        "set_false_path -from [get_clocks z] -to [get_clocks b]\n"
    )
    payload, warnings, _e = _build(tmp_path, fixtures_dir / _DIR / "clock.sv", sdc)
    assert _waived(payload) == ["dleaf@top.g.u"]  # top.u before #393
    assert _listed(payload) == ["dleaf@top.u"]
    assert warnings == []


# -- the parity fixtures (tests/test_summaries_sql.py) ------------------------------


@pytest.mark.parametrize(
    ("design", "sdc", "waived", "listed"),
    [
        ("shadow.sv", "shadow.sdc", *_ONE),
        ("shadow.sv", "cells.sdc", *_ONE),
        ("shadow.vhd", "vhd.sdc", ["rtl@rtl.g.u"], ["rtl@rtl.u"]),
        ("case.sv", "case.sdc", [], ["cleaf@top.u"]),
        ("clock.sv", "clock.sdc", ["dleaf@top.g.u"], ["dleaf@top.u"]),
        ("rdc.sv", "rdc.sdc", *_ONE_R),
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
    assert warnings == []
    if design == "rdc.sv":
        # The array's crossing stays listed; g.u's is waived.
        (entry,) = payload["rdc_crossings"]
        assert entry.get("launcher_instances") == ["top.u"]
