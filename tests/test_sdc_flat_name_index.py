"""A flattened name may keep the brackets of an element: ``m_u1[0]`` (#530).

Design Compiler writes the element ``u1[0]`` of ``m`` as ``m_u1_0_``, which was
read; other tools write ``m_u1[0]``, which matched no net. Both spell the same
element now, in every option and with the register or net folded in. So
``m_s_reg[0]`` is the instance ``s_reg[0]`` of ``m`` where it has one, as
``m_s_reg_0_`` is: before, it silently waived the register ``s``.
NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import (
    CDC_READING,
    CDC_READING_META,
    default_db_path,
    run_build,
    run_update,
)
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_flat_name_index"
_CLOCKS = (
    "create_clock -name a -period 5 [get_ports ca]\ncreate_clock -name b -period 7 [get_ports cb]\n"
)


def _payload(root: Path) -> dict[str, Any]:
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:  # closes it
        assert clock_summary_sql(conn) == payload
    return payload


def _built(root: Path, fixtures: Path, design: str, line: str) -> tuple[dict[str, Any], list[str]]:
    shutil.copy(fixtures / _DIR / design, root)
    (root / "c.sdc").write_text(f"{_CLOCKS}{line}\n")
    report = run_build(root)
    return _payload(root), [w for w in report.warnings if "SDC" in w]


def _waived(payload: dict[str, Any]) -> list[str]:
    """The instances of the waived crossings, or the net of one without."""
    return sorted(
        inst
        for entry in payload.get("cdc_suppressed", [])
        for inst in entry.get("instances") or [entry["signal_name"]]
    )


@pytest.mark.parametrize(
    ("design", "obj", "waived"),
    [
        ("array.sv", "-to [get_cells {m_u1[0]}]", ["mid.u1[0]"]),
        ("array.sv", "-from [get_cells {m_u1[0]}]", ["mid.u1[0]"]),
        ("array.sv", "-to [get_cells {m_u1[1]}]", ["mid.u1[1]"]),
        ("array.sv", "-to [get_cells {m_u1[0]/q_reg}]", ["mid.u1[0]"]),
        ("array.sv", "-to [get_cells {m_u1[0]_q_reg}]", ["mid.u1[0]"]),
        ("array.sv", "-to [get_cells {m_u1[0]_q_reg[0]}]", ["mid.u1[0]"]),
        ("array.sv", "-to [get_pins {m_u1[0]_q_reg/D}]", ["mid.u1[0]"]),
        ("array.sv", "-from [get_pins {m_u1[0]/a_q_reg/Q}]", ["mid.u1[0]"]),
        ("array.sv", "-through [get_nets {m_u1[0]/a_q}]", ["mid.u1[0]"]),
        ("array.sv", "-through [get_nets {m_u1[0]_a_q}]", ["mid.u1[0]"]),
        ("array.sv", "-through [get_nets {m/u1[0]_a_q}]", ["mid.u1[0]"]),
        # Every element, and never u10 (#474).
        ("array.sv", "-to [get_cells {m_u1[*]}]", ["mid.u1"]),
        ("array.sv", "-through [get_nets {m_u1[*]_a_q}]", ["mid.u1"]),
        ("array.sv", "-to [get_cells {m_u*[0]}]", ["mid.u1[0]"]),
        ("array.sv", "-to [get_cells {m_*[0]_q_reg}]", ["mid.u1[0]"]),
        ("array.sv", "-through [get_nets {m_u*[0]_a_q}]", ["mid.u1[0]"]),
        # Design Compiler's spelling, and the path, as before.
        ("array.sv", "-to [get_cells m_u1_0_]", ["mid.u1[0]"]),
        ("array.sv", "-to [get_cells m_u1_0__q_reg]", ["mid.u1[0]"]),
        ("array.sv", "-through [get_nets m_u1_0_/a_q]", ["mid.u1[0]"]),
        ("array.sv", "-to [get_cells {m/u1[0]/q_reg}]", ["mid.u1[0]"]),
        ("array.sv", "-to [get_cells m_u10]", ["mid.u10"]),
        # An iteration of a loop, of one and of two digits.
        *(
            (design, obj.format(i), [f"{unit}.g[{i}].u"])
            for design, unit in (("loop.sv", "mid"), ("loop.vhd", "rtl"))
            for i in (2, 12)
            for obj in (
                "-to [get_cells {{m_g[{}]_u}}]",
                "-to [get_cells {{m_g[{}]/u/q_reg}}]",
                "-to [get_cells {{m/g[{}]_u_q_reg}}]",
                "-through [get_nets {{m_g[{}]_u/a_q}}]",
                "-through [get_nets {{m_g[{}]_u_a_q}}]",
            )
        ),
        ("loop.vhd", "-to [get_cells {M_G[2]_U}]", ["rtl.g[2].u"]),
        # The instance s_reg[0], not the register s (#415, #475).
        ("shadow.sv", "-to [get_cells {m_s_reg[0]}]", ["mid.s_reg[0]"]),
        ("shadow.sv", "-to [get_cells m_s_reg_0_]", ["mid.s_reg[0]"]),
        ("shadow.sv", "-to [get_cells {m/s_reg[0]}]", ["mid.s_reg[0]"]),
        ("shadow.sv", "-to [get_cells {m_s_reg[0]/q_reg}]", ["mid.s_reg[0]"]),
    ],
)
def test_a_flattened_name_with_an_index(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str, waived: list[str]
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, design, f"set_false_path {obj}")
    assert (_waived(payload), warnings) == (waived, [])


@pytest.mark.parametrize(
    ("design", "obj"),
    [
        ("array.sv", "get_cells {m_u1[5]}"),
        ("array.sv", "get_cells {m_u1[5]_q_reg}"),
        ("array.sv", "get_nets {m_u1[5]_a_q}"),
        ("array.sv", "get_cells {m_u10[0]}"),
        ("array.sv", "get_nets {m_u[0]_a_q}"),
        ("loop.sv", "get_cells {m_g[13]_u}"),
        ("loop.vhd", "get_nets {m_g[13]_u_a_q}"),
    ],
)
def test_an_index_no_element_has_names_nothing(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str
) -> None:
    option = "-through" if obj.startswith("get_nets") else "-to"
    payload, warnings = _built(tmp_path, fixtures_dir, design, f"set_false_path {option} [{obj}]")
    assert _waived(payload) == []
    assert [u["source"] for u in payload["unmatched_names"]] == ["set_false_path"]
    assert len(warnings) == 1


def test_a_register_bit_is_still_one(tmp_path: Path, fixtures_dir: Path) -> None:
    """Without an instance called ``s_reg``, ``m_s_reg[0]`` is a bit of ``s``: its four
    are ``s``, one leaves the crossing listed for the others (#692)."""
    text = (fixtures_dir / _DIR / "shadow.sv").read_text().replace("leaf s_reg ", "leaf v ")
    (tmp_path / "d.sv").write_text(text)
    for bits, waived in ((range(4), ["b_q"]), (range(1), [])):
        names = " ".join(f"m_s_reg[{bit}]" for bit in bits)
        (tmp_path / "c.sdc").write_text(f"{_CLOCKS}set_false_path -to [get_cells {{{names}}}]\n")
        report = run_build(tmp_path)
        assert _waived(_payload(tmp_path)) == waived
        assert not [w for w in report.warnings if "SDC" in w]


def test_a_name_with_two_readings_names_neither(tmp_path: Path, fixtures_dir: Path) -> None:
    """``m_u1[0]`` is an element of ``m/u1`` and of ``m_u1``, one below it."""
    text = (fixtures_dir / _DIR / "array.sv").read_text()
    text = text.replace(
        "  mid m (", "  wrap m_x (.ca(ca), .cb(cb), .d(d), .q());\n  mid m ("
    ).replace(
        "module top(",
        "module wrap(input logic ca, cb, input logic [2:0] d, output logic [2:0] q);\n"
        "  leaf u1 [1:0] (.ca(ca), .cb(cb), .d(d[1:0]), .q(q[1:0]));\nendmodule\nmodule top(",
    )
    text = text.replace("leaf u10 (", "wrap x (.ca(ca), .cb(cb), .d(d), .q());\n  leaf u10 (")
    (tmp_path / "d.sv").write_text(text)
    (tmp_path / "c.sdc").write_text(f"{_CLOCKS}set_false_path -to [get_cells {{m_x_u1[0]}}]\n")
    report = run_build(tmp_path)
    payload = _payload(tmp_path)
    assert _waived(payload) == []
    (row,) = payload["unmatched_names"]
    assert row["flattened"] == ["m/x/u1[0]", "m_x/u1[0]"]
    assert any("reads as 2 flattened instance paths" in w for w in report.warnings)


@pytest.mark.parametrize(
    ("line", "source"),
    [
        ("create_clock -name k -period 3 [get_nets {m_u1[5]/a_q}]", "sdc_clock"),
        ("create_clock -name k -period 3 [get_nets {m_u1[0]/a_q}]", ""),
        ("set_case_analysis 0 [get_nets {m_u1[5]_a_q}]", "set_case_analysis"),
        ("set_case_analysis 0 [get_nets {m_u1[0]_a_q}]", ""),
    ],
)
def test_clocks_and_ties_read_it_too(
    tmp_path: Path, fixtures_dir: Path, line: str, source: str
) -> None:
    payload, _warnings = _built(tmp_path, fixtures_dir, "array.sv", line)
    assert [u["source"] for u in payload.get("unmatched_names", [])] == [source] * bool(source)


# -- update --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "obj", "reparsed"),
    [
        (
            "array.sv",
            "get_cells {m_u1[0]_q_reg}",
            {"c.sdc": "flattened names with an index not read"},
        ),
        (
            "shadow.sv",
            "get_cells {m_s_reg[0]}",
            {"c.sdc": "flattened names with an index not read"},
        ),
        ("array.sv", "get_cells {m/u1[0]/q_reg}", {}),
        ("array.sv", "get_cells m_u1_0__q_reg", {}),
    ],
)
def test_update_reads_the_names_once(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str, reparsed: dict[str, str]
) -> None:
    """A database from before has no edge, or one to the wrong net."""
    built, _w = _built(tmp_path, fixtures_dir, design, f"set_false_path -to [{obj}]")
    with closing(sqlite3.connect(default_db_path(tmp_path))) as conn, conn:
        if reparsed:
            conn.execute("DELETE FROM edges WHERE kind = 'CONSTRAINS' AND src LIKE '%false_path%'")
        conn.execute("UPDATE meta SET value = 'source-pins' WHERE key = ?", (CDC_READING_META,))
        conn.execute(
            "UPDATE meta SET value = json_set(value, '$.tool', 'older') WHERE key = ?",
            ("summary_inputs",),
        )
    report = run_update(tmp_path)
    assert report.full_rebuild_reason is None
    assert report.reparsed == reparsed
    assert _payload(tmp_path) == built
    if reparsed:
        assert SqliteStore(default_db_path(tmp_path)).load_meta()[CDC_READING_META] == CDC_READING
    assert run_update(tmp_path).up_to_date
