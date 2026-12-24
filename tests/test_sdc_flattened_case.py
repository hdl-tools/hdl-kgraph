"""A flattened name in an SDC object follows the case rule of its design (#479).

SystemVerilog names are case-sensitive and VHDL names are not, and #423 applied
that to SDC paths. The reader of flattened names (#351, #373) still replaced
each piece with the design's own name, whatever its case: ``m_u/a_q``,
``m_u_a_q_reg`` and, as a path that matches nothing is tried as a flattened
one, ``m/u/a_q`` named the SV instances ``M/U``, so an object that names no
instance waived (or tied) one, silently. And ``M_U/A_Q``, as VHDL source may
write it, matched no net. Now each piece names an SV instance or generate label
as written and a VHDL one in any case, as #417 reads a folded net.

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_flattened_case"
_MIXED = ("mixed.sv", "mixed.vhd")


def _built(
    root: Path, fixtures_dir: Path, designs: tuple[str, ...], line: str
) -> tuple[dict[str, Any], list[str], Any]:
    """The clock payload, SDC warnings and graph of *designs* with the clocks
    ``a`` / ``b`` and *line* as line 3 of ``c.sdc``."""
    for design in designs:
        (root / design).write_text((fixtures_dir / _DIR / design).read_text())
    (root / "c.sdc").write_text((fixtures_dir / _DIR / "clocks.sdc").read_text() + line + "\n")
    report = run_build(root)
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    assert summary.clock_summary(graph) == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "SDC " in w], graph


def _waived(payload: dict[str, Any]) -> set[str]:
    """The copies of the crossings the SDC waived (the net of one with one copy)."""
    return {
        copy
        for entry in payload.get("cdc_suppressed", [])
        for copy in entry.get("instances") or [entry["signal_name"]]
    }


def _bound(graph: Any) -> list[str]:
    """The nodes the edges of line 3 name."""
    return sorted(
        dst.split(":")[-1]
        for _src, dst, data in graph.edges(data=True)
        if data["kind"] is EdgeKind.CONSTRAINS and data["attrs"]["line_span"][0] == 3
    )


def _name(line: str) -> str:
    return line.split("[get_")[1].split(" ", 1)[1].rstrip("]").strip("{}")


# -- SV: as written ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "obj"),
    [
        ("base.sv", "-through [get_nets m_u/a_q]"),
        ("base.sv", "-through [get_pins m_u/a_q]"),
        ("base.sv", "-from [get_cells m_u/a_q_reg]"),
        ("base.sv", "-from [get_pins m_u/a_q_reg/Q]"),
        ("base.sv", "-from [get_cells m_u_a_q_reg]"),
        ("base.sv", "-from [get_cells m_U_a_q_reg]"),
        ("base.sv", "-from [get_cells M_u_a_q_reg]"),
        ("base.sv", "-to [get_pins m_u_q_reg/D]"),
        # Nothing is flattened: a path that matches nothing is tried as one.
        ("base.sv", "-through [get_nets m/u/a_q]"),
        ("base.sv", "-from [get_cells m/u/a_q_reg]"),
        ("base.sv", "-to [get_cells m_u]"),
        ("base.sv", "-to [get_cells m/u]"),
        ("base.sv", "-to [get_cells M/u]"),
        ("base.sv", "-to [get_cells {m_*}]"),
        ("base.sv", "-through [get_nets {m_?/a_q}]"),
        ("base.sv", "-through [get_nets m_u_a_q]"),  # as since #417
        ("base.sv", "-through [get_nets {m_u:a_q}]"),
        ("one.sv", "-to [get_cells u]"),
        ("one.sv", "-through [get_nets u/a_q]"),
        ("one.sv", "-from [get_cells u/a_q_reg]"),
        ("one.sv", "-from [get_cells u_a_q_reg]"),
        ("one.sv", "-from [get_cells u/A_Q_reg]"),
        # A generate label, with an index.
        ("gen.sv", "-through [get_nets gen_0__u/a_q]"),
        ("gen.sv", "-through [get_nets GEN_0__U/a_q]"),
        ("gen.sv", "-through [get_nets {gen[0]/u/a_q}]"),
        ("gen.sv", "-from [get_cells gen_0__u_a_q_reg]"),
        ("gen.sv", "-to [get_cells gen_0__u]"),
        ("gen.sv", "-to [get_cells {gen_*__u}]"),
        ("cells.sv", "-through [get_pins m_u_bb/A]"),
        ("cells.sv", "-through [get_pins m/u_bb/A]"),
    ],
)
def test_sv_in_another_case_names_nothing(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str
) -> None:
    payload, warnings, graph = _built(tmp_path, fixtures_dir, (design,), f"set_false_path {obj}")
    name = _name(obj)
    assert _waived(payload) == set()
    assert payload["cdc_suspect_count"] == 1
    assert warnings == [
        f"SDC set_false_path object {name!r} (c.sdc:3) matches no net; it waives nothing"
    ]
    assert [row["name"] for row in payload["unmatched_names"]] == [name]
    assert _bound(graph) == []


@pytest.mark.parametrize(
    ("design", "obj", "waived"),
    [
        ("base.sv", "-through [get_nets M_U/a_q]", {"mid.U"}),
        ("base.sv", "-through [get_nets M_U_a_q]", {"mid.U"}),
        ("base.sv", "-from [get_cells M_U_a_q_reg]", {"mid.U"}),
        ("base.sv", "-to [get_cells M_U]", {"mid.U"}),
        ("base.sv", "-through [get_nets M/U/a_q]", {"mid.U"}),
        ("base.sv", "-to [get_cells {M_*}]", {"mid.U", "mid.V"}),
        ("both.sv", "-from [get_cells u_a_q_reg]", {"top.u"}),
        ("both.sv", "-from [get_cells U_a_q_reg]", {"top.U"}),
        ("both.sv", "-through [get_nets u/a_q]", {"top.u"}),
        ("gen.sv", "-through [get_nets GEN_0__u/a_q]", {"top.GEN[0].u"}),
        ("gen.sv", "-from [get_cells GEN_1__u_a_q_reg]", {"top.GEN[1].u"}),
        ("cells.sv", "-through [get_pins M_U_BB/A]", {"a_q"}),
    ],
)
def test_sv_as_written_is_named(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str, waived: set[str]
) -> None:
    payload, warnings, _g = _built(tmp_path, fixtures_dir, (design,), f"set_false_path {obj}")
    assert (_waived(payload), warnings) == (waived, [])


@pytest.mark.parametrize("obj", ["[get_nets m_u/sel]", "[get_pins m_u_sel_reg/Q]"])
def test_an_sv_tie_in_another_case_ties_nothing(
    tmp_path: Path, fixtures_dir: Path, obj: str
) -> None:
    payload, warnings, graph = _built(
        tmp_path, fixtures_dir, ("base.sv",), f"set_case_analysis 0 {obj}"
    )
    assert "static_nets" not in payload
    assert warnings == [
        f"SDC set_case_analysis target {_name(obj)!r} (c.sdc:3) matches no net; it ties nothing"
    ]
    assert _bound(graph) == []


@pytest.mark.parametrize("obj", ["[get_nets M_U/sel]", "[get_pins M_U_sel_reg/Q]"])
def test_an_sv_tie_as_written_ties(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    payload, warnings, _g = _built(
        tmp_path, fixtures_dir, ("base.sv",), f"set_case_analysis 0 {obj}"
    )
    assert (payload["static_nets"], warnings) == (["mid.U.sel"], [])


@pytest.mark.parametrize("obj", ["[get_pins m_u/a_q_reg/Q]", "[get_nets m/u/a_q]"])
def test_an_sv_clock_in_another_case_clocks_nothing(
    tmp_path: Path, fixtures_dir: Path, obj: str
) -> None:
    _payload, warnings, graph = _built(
        tmp_path, fixtures_dir, ("base.sv",), f"create_clock -name z -period 3 {obj}"
    )
    assert warnings == [f"SDC clock 'z' object {_name(obj)!r} (c.sdc:3) matches no net"]
    assert _bound(graph) == []


# -- VHDL: in any case ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("obj", "waived"),
    [
        ("-through [get_nets M_U/A_Q]", {"rtl.u"}),
        ("-from [get_cells M_U_A_Q_reg]", {"rtl.u"}),
        ("-from [get_cells M_U_A_Q_REG]", {"rtl.u"}),
        ("-from [get_cells M_U/A_Q_reg]", {"rtl.u"}),
        ("-to [get_cells M_U]", {"rtl.u"}),
        ("-to [get_pins M_U_Q_REG/D]", {"rtl.u"}),
        ("-through [get_nets GEN_0__W/A_Q]", {"rtl.gen[0].w"}),
        ("-to [get_cells Gen_1__w]", {"rtl.gen[1].w"}),
        ("-to [get_cells {M_[U]}]", {"rtl.u"}),
        # The same (correct) rows.
        ("-through [get_nets m_u/a_q]", {"rtl.u"}),
        ("-from [get_cells m_u_a_q_reg]", {"rtl.u"}),
        ("-through [get_nets M/U/A_Q]", {"rtl.u"}),
        ("-to [get_cells M/U]", {"rtl.u"}),
        ("-through [get_nets M_U_A_Q]", {"rtl.u"}),
        # An extended identifier (#436) as written, the step above in any case.
        ("-to [get_cells M_\\Ue\\]", {"rtl.\\Ue\\"}),
        ("-to [get_cells M_\\ue\\]", set()),
        ("-to [get_cells M_\\UE\\]", set()),
    ],
)
def test_vhdl_in_any_case_is_named(
    tmp_path: Path, fixtures_dir: Path, obj: str, waived: set[str]
) -> None:
    payload, warnings, _g = _built(tmp_path, fixtures_dir, ("base.vhd",), f"set_false_path {obj}")
    assert _waived(payload) == waived
    assert len(warnings) == (0 if waived else 1)


def test_a_vhdl_tie_in_any_case_ties(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings, _g = _built(
        tmp_path, fixtures_dir, ("base.vhd",), "set_case_analysis 0 [get_pins M_U_SEL_REG/Q]"
    )
    assert (payload["static_nets"], warnings) == (["rtl.u.sel"], [])


# -- a path that crosses languages ------------------------------------------------------


@pytest.mark.parametrize(
    ("obj", "waived"),
    [
        ("-through [get_nets M_U_L/a_q]", {"smid.L"}),
        ("-through [get_nets M_u_L/a_q]", {"smid.L"}),
        ("-from [get_cells M_U_L_a_q_reg]", {"smid.L"}),
        ("-to [get_cells M_U_L]", {"smid.L"}),
        ("-to [get_cells {M_*_L}]", {"smid.L"}),
        ("-to [get_cells {M_[U]_?}]", {"smid.L", "smid.K"}),
        ("-to [get_cells {U_[KL]}]", {"smid.L", "smid.K"}),
        ("-to [get_cells {M_?}]", {"m"}),  # every copy
        ("-to [get_cells {m_?}]", set()),  # its last instance is VHDL, M is not
        ("-through [get_nets m_U_L/a_q]", set()),
        ("-through [get_nets M_U_l/a_q]", set()),
        ("-from [get_cells m_u_L_a_q_reg]", set()),
        ("-to [get_cells M_U_l]", set()),
        ("-to [get_cells {m_*_L}]", set()),
        ("-to [get_cells {*_U_l}]", set()),
        ("-to [get_cells {M_[U]_[a-z]}]", set()),
    ],
)
def test_each_step_reads_by_its_own_language(
    tmp_path: Path, fixtures_dir: Path, obj: str, waived: set[str]
) -> None:
    """``M`` and ``L`` are SV, ``u`` between them is VHDL."""
    payload, warnings, _g = _built(tmp_path, fixtures_dir, _MIXED, f"set_false_path {obj}")
    assert _waived(payload) == waived
    assert len(warnings) == (0 if waived else 1)


@pytest.mark.parametrize(
    ("pattern", "matches"),
    [
        ("M_u", True),
        ("M_U", True),
        ("m_u", False),
        ("?_[UV]", True),
        ("?_[!u]", False),
        ("[A-Z]_U", True),
        ("[a-z]_U", False),
        ("*", True),
        ("M_u[0]", False),  # an index, no class (#474)
    ],
)
def test_a_glob_reads_each_name_by_its_language(pattern: str, matches: bool) -> None:
    assert clocks.sdc_flat_name_matches(["M", "u"], [False, True], pattern) is matches
