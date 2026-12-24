"""Quartus's ``entity:instance`` in front of the last step of a path (#513).

``{leaf:p:q_reg}`` is the register ``q`` of ``p`` in an instance ``leaf``, or,
as Quartus writes it, that of the instance ``p`` of the module ``leaf``. #412
and #478 refuse such a pair at the end of a path (``leaf:s_reg``), but in front
of the cell, net or pin it was read as two instances, so with both in the
design another instance's crossing was waived (or tied), silently.

Now the object matches no net when any ``:`` pair of its path may name such an
instance; ``leaf/p/q_reg`` says the one and ``p/q_reg`` the other.

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_quartus_entity_mid"
#: As Quartus writes a path, once declared.
_SEP = "set_hierarchy_separator |\n"


def _built(
    root: Path, fixtures_dir: Path, design: str, line: str
) -> tuple[dict[str, Any], list[str]]:
    """The clock payload and SDC warnings of *design* with the clocks ``a`` /
    ``b`` and *line* at the end of ``c.sdc``."""
    (root / design).write_text((fixtures_dir / _DIR / design).read_text())
    (root / "c.sdc").write_text((fixtures_dir / _DIR / "clocks.sdc").read_text() + line + "\n")
    report = run_build(root)
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    assert summary.clock_summary(graph) == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "SDC " in w]


def _nets(entries: list[dict[str, Any]]) -> list[str]:
    """``leaf.a_q`` for a crossing in ``leaf`` (``top.p``), ``other.a_q``
    for one in ``other`` (``top.leaf.p``)."""
    ids = (str(entry["signal_id"]).split(":")[-1] for entry in entries)
    return sorted(net.replace("_rtl.", ".") for net in ids)  # a VHDL architecture's


_BOTH = ["leaf.a_q", "other.a_q"]


def _name(line: str) -> str:
    return line.split("[get_")[1].split(" ", 1)[1].removesuffix("]").strip("{}")


@pytest.mark.parametrize(
    ("design", "line"),
    [
        ("base.sv", "-to [get_cells {leaf:p:q_reg}]"),
        ("base.sv", "-from [get_cells {leaf:p:a_q_reg}]"),
        ("base.sv", "-to [get_pins {leaf:p:q_reg:D}]"),
        ("base.sv", "-to [get_cells {leaf:p/q_reg}]"),
        ("base.sv", "-to [get_cells {leaf:p:*_reg}]"),
        ("base.sv", "-to [get_cells {leaf:p*:q_reg}]"),
        ("base.sv", "-to [get_cells {le*:p:q_reg}]"),
        ("base.sv", "-through [get_nets {lea?:p:a_q}]"),
        ("base.sv", "-to [get_cells {le*:p}]"),
        ("base.sv", "-through [get_nets {leaf:p:a_q}]"),
        ("base.sv", "-from [get_nets {leaf:p:a_*}]"),
        ("base.sv", "-through [get_pins {leaf:p:q}]"),
        ("base.sv", "-to [get_cells {leaf:p}]"),
        ("base.sv", "-through [get_cells {leaf:p}]"),
        ("base.sv", f"{_SEP}-to [get_cells {{leaf:p|q_reg}}]"),
        ("base.sv", f"{_SEP}-through [get_nets {{leaf:p|a_q}}]"),
        ("mid.sv", "-to [get_cells {m:leaf:p:q_reg}]"),
        ("mid.sv", "-to [get_cells {m/leaf:p:q_reg}]"),
        ("mid.sv", "-to [get_cells {leaf:p:q_reg}]"),
        ("mid.sv", "-through [get_nets {m:leaf:p:a_q}]"),
        ("mid.sv", "-to [get_cells {m:leaf:p}]"),
        ("mid.sv", f"{_SEP}-to [get_cells {{m|leaf:p|q_reg}}]"),
        ("base.vhd", "-to [get_cells {leaf:p:q_reg}]"),
        ("base.vhd", "-to [get_cells {LEAF:P:Q_REG}]"),
        ("base.vhd", "-through [get_nets {Leaf:p:a_q}]"),
        ("cells.sv", "-from [get_pins {leaf:p:u_bb:A}]"),
        # As before #513.
        ("base.sv", "-to [get_cells {wrap:leaf:p:q_reg}]"),
        ("base.sv", "-to [get_cells {leaf:p|q_reg}]"),
        ("mid.sv", f"{_SEP}-to [get_cells {{mid:m|leaf:p|q_reg}}]"),
        ("other.sv", "-to [get_cells {leaf:p:q_reg}]"),
        ("other.sv", "-through [get_nets {leaf:p:a_q}]"),
        ("other.sv", "-to [get_cells {leaf:p}]"),
    ],
)
def test_two_readings_name_nothing(
    tmp_path: Path, fixtures_dir: Path, design: str, line: str
) -> None:
    line = f"set_false_path {line}".replace(f"set_false_path {_SEP}", f"{_SEP}set_false_path ")
    payload, warnings = _built(tmp_path, fixtures_dir, design, line)
    assert payload.get("cdc_suppressed", []) == []
    assert _nets(payload["cdc_suspects"]) == _BOTH
    at = 3 + line.count("\n")
    assert [w.removesuffix("; it waives nothing") for w in warnings] == [
        f"SDC set_false_path object {_name(line)!r} (c.sdc:{at}) matches no net"
    ]
    assert [row["name"] for row in payload["unmatched_names"]] == [_name(line)]


@pytest.mark.parametrize("obj", ["[get_nets {leaf:p:sel}]", "[get_pins {leaf:p:sel_reg:Q}]"])
def test_case_analysis_ties_nothing(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "tie.sv", f"set_case_analysis 0 {obj}")
    assert "static_nets" not in payload
    assert len(payload["cdc_suspects"]) == 2
    assert warnings == [
        f"SDC set_case_analysis target {_name(obj)!r} (c.sdc:3) matches no net; it ties nothing"
    ]


@pytest.mark.parametrize("obj", ["[get_nets {leaf:p:a_q}]", "[get_pins {leaf:p:a_q_reg:Q}]"])
@pytest.mark.parametrize("command", ["create_clock", "create_generated_clock"])
def test_clock_reaches_nothing(tmp_path: Path, fixtures_dir: Path, command: str, obj: str) -> None:
    options = "-period 3" if command == "create_clock" else "-source [get_ports ca]"
    line = f"{command} -name z {options} {obj}"
    payload, warnings = _built(tmp_path, fixtures_dir, "base.sv", line)
    assert _nets(payload["cdc_suspects"]) == _BOTH
    assert warnings == [f"SDC clock 'z' object {_name(obj)!r} (c.sdc:3) matches no net"]


@pytest.mark.parametrize(
    ("design", "obj", "waived"),
    [
        # `/` joins instances only: the way out for each reading.
        ("base.sv", "-to [get_cells {leaf/p/q_reg}]", ["other.a_q"]),
        ("base.sv", "-to [get_cells {leaf/p}]", ["other.a_q"]),
        ("base.sv", f"{_SEP}-to [get_cells {{leaf|p|q_reg}}]", ["other.a_q"]),
        ("mid.sv", "-to [get_cells {m:leaf/p/q_reg}]", ["other.a_q"]),
        ("mid.sv", "-to [get_cells {m:p:q_reg}]", ["leaf.a_q"]),
        ("cells.sv", "-from [get_pins {leaf/p/u_bb/A}]", ["other.a_q"]),
        # A bare `*` before the `:` stands for any instance (#477).
        ("base.sv", "-to [get_cells {*:p:q_reg}]", ["other.a_q"]),
        # One reading: no p of the module leaf, or none in the scope m names.
        ("alone.sv", "-to [get_cells {leaf:p:q_reg}]", ["other.a_q"]),
        ("alone.sv", "-through [get_nets {leaf:p:a_q}]", ["other.a_q"]),
        ("alone.sv", "-to [get_cells {leaf:p}]", ["other.a_q"]),
        ("elsewhere.sv", "-to [get_cells {m:leaf:p:q_reg}]", ["other.a_q"]),
        ("elsewhere.sv", "-through [get_nets {m:leaf:p:a_q}]", ["other.a_q"]),
        ("elsewhere.sv", "-to [get_cells {m:leaf:p}]", ["other.a_q"]),
        ("elsewhere.sv", "-to [get_cells {n:p:q_reg}]", ["leaf.a_q"]),
    ],
)
def test_one_reading_is_named(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str, waived: list[str]
) -> None:
    line = f"set_false_path {obj}".replace(f"set_false_path {_SEP}", f"{_SEP}set_false_path ")
    payload, warnings = _built(tmp_path, fixtures_dir, design, line)
    assert _nets(payload["cdc_suppressed"]) == waived
    assert warnings == []
