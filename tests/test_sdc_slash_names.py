"""An instance whose own name holds a ``/``: ``\\m/u1[0]`` (#529).

A flattening tool keeps the path of an instance as its name, so its SDC still
says ``m/u1[0]/q_reg``. Only ``{m/u1[0]}`` itself was found, and nothing at all of
``\\m/u1``. Several ``/`` parts of a path are now read as the one name of such an
instance, where the path names nothing step by step. NetworkX == stored == SQL.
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

_DIR = "sdc_slash_names"
_CLOCKS = (
    "create_clock -name a -period 5 [get_ports ca]\ncreate_clock -name b -period 7 [get_ports cb]\n"
)
#: Every way to name the instance {0}, or something in it.
_OBJECTS = (
    "-to [get_cells {{{0}}}]",
    "-from [get_cells {{{0}}}]",
    "-to [get_cells {{{0}/q_reg}}]",
    "-to [get_cells {{{0}/q_reg[0]}}]",
    "-from [get_cells {{{0}/a_q_reg}}]",
    "-to [get_pins {{{0}/q_reg/D}}]",
    "-from [get_pins {{{0}/a_q_reg/Q}}]",
    "-to [get_nets {{{0}/a_q}}]",
    "-through [get_nets {{{0}/a_q}}]",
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
    return _payload(root), [w for w in report.warnings if "SDC" in w or "sdc" in w]


def _waived(payload: dict[str, Any]) -> list[str]:
    return sorted(
        inst for entry in payload.get("cdc_suppressed", []) for inst in entry.get("instances") or []
    )


@pytest.mark.parametrize("obj", _OBJECTS)
@pytest.mark.parametrize(
    ("design", "path", "waived"),
    [
        ("flat.sv", "m/u1[0]", r"top.\m/u1[0]"),
        # As SV writes the name, and as Tcl escapes it.
        ("flat.sv", r"\m/u1[0]", r"top.\m/u1[0]"),
        ("flat.sv", r"m\/u1[0]", r"top.\m/u1[0]"),
        # Without an index; m and u2 are instances elsewhere.
        ("flat.sv", "m/u2", r"top.\m/u2"),
        ("flat.sv", r"\m/u2", r"top.\m/u2"),
        ("flat.sv", "m/n/u2", r"top.\m/n/u2"),
        # Scopes of a loop in the name, and a register's name.
        ("flat.sv", "g[0].m/s_reg", r"top.\g[0].m/s_reg"),
        # An element of an array of that name.
        ("flat.sv", "m/arr[1]", r"top.\m/arr[1]"),
        # One hierarchy level up, and in a real loop.
        ("below.sv", "s/m/u2", r"mid.\m/u2"),
        ("below.sv", "s/g[1].m/u1", r"mid.g[1].\m/u1"),
        ("below.sv", "s/g[1]/m/u1", r"mid.g[1].\m/u1"),
        # The real hierarchy goes first, and \/ still names the other.
        ("both.sv", "m/u1[0]", "mid.u1[0]"),
        ("both.sv", r"m\/u1[0]", r"top.\m/u1[0]"),
    ],
)
def test_every_object_names_the_instance(
    tmp_path: Path, fixtures_dir: Path, design: str, path: str, waived: str, obj: str
) -> None:
    line = f"set_false_path {obj.format(path)}"
    payload, warnings = _built(tmp_path, fixtures_dir, design, line)
    assert (_waived(payload), warnings) == ([waived], [])


@pytest.mark.parametrize("obj", [_OBJECTS[0], *_OBJECTS[2:4], *_OBJECTS[5:7], _OBJECTS[8]])
def test_a_vhdl_name_is_written_as_it_is(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    obj = obj.replace("/q_reg", "/b_q_reg").replace("_reg[0]", "_reg")
    payload, warnings = _built(
        tmp_path,
        fixtures_dir,
        "flat.vhd",
        f"set_false_path {obj.format(chr(92) + 'm/u1' + chr(92))}",
    )
    assert (_waived(payload), warnings) == (["rtl.\\m/u1\\"], [])


@pytest.mark.parametrize(
    ("design", "obj", "waived"),
    [
        ("flat.sv", "-to [get_cells {m/u*[0]/q_reg}]", [r"top.\m/u1[0]"]),
        ("flat.sv", "-to [get_cells {m/u*/q_reg}]", [r"top.\m/u1[0]", r"top.\m/u2"]),
        ("flat.sv", "-through [get_nets {m/*/u2/a_q}]", [r"top.\m/n/u2"]),
        ("flat.sv", "-to [get_cells {m/arr[*]/q_reg}]", [r"top.\m/arr"]),
        # The hierarchy goes first here too.
        ("both.sv", "-to [get_cells {m/u*[0]/q_reg}]", ["mid.u1[0]"]),
    ],
)
def test_a_glob_matches_part_by_part(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str, waived: list[str]
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, design, f"set_false_path {obj}")
    assert (_waived(payload), warnings) == (waived, [])


@pytest.mark.parametrize(
    ("design", "obj"),
    [
        ("flat.sv", "get_cells {m/u1[1]}"),
        ("flat.sv", "get_cells {m/u1[1]/q_reg}"),
        ("flat.sv", "get_cells {m/u1/q_reg}"),
        ("flat.sv", "get_cells {m/u10/q_reg}"),
        ("flat.sv", "get_cells {M/u2/q_reg}"),
        ("flat.sv", "get_cells {m/arr[2]/q_reg}"),
        ("flat.sv", "get_cells {m/arr/q_reg}"),
        ("flat.sv", "get_nets {n/u2/a_q}"),
        ("flat.sv", "get_nets {m/u2/nope}"),
        ("flat.sv", r"get_cells {m\/n/u2/q_reg}"),  # u2 below \m/n, which there is none of
        ("below.sv", "get_cells {m/u2}"),  # a name without a path: the top level only (#521)
        ("flat.vhd", "get_cells {m/u1/b_q_reg}"),
    ],
)
def test_no_other_name_matches(tmp_path: Path, fixtures_dir: Path, design: str, obj: str) -> None:
    option = "-through" if obj.startswith("get_nets") else "-to"
    payload, warnings = _built(tmp_path, fixtures_dir, design, f"set_false_path {option} [{obj}]")
    assert _waived(payload) == []
    assert [u["source"] for u in payload["unmatched_names"]] == ["set_false_path"]
    assert len(warnings) == 1
    assert "c.sdc:3" in warnings[0]


def test_an_array_whose_name_has_an_index_needs_one_too(tmp_path: Path) -> None:
    """``{m/u1[0]/q_reg}`` is in the instance ``\\m/u1[0]`` of the top, and in no
    element of an array of that name."""
    leaf = (
        (Path(__file__).parent / "fixtures" / _DIR / "both.sv").read_text().split("module mid(")[0]
    )
    (tmp_path / "d.sv").write_text(
        f"""{leaf}
module mid(input logic ca, cb, d, output logic q);
  leaf \\m/u1[0] [1:0] (.ca(ca), .cb(cb), .d(d), .q());
endmodule
module top(input logic ca, cb, d, output logic q);
  mid x (.ca(ca), .cb(cb), .d(d), .q());
  leaf \\m/u1[0] (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
"""
    )
    (tmp_path / "c.sdc").write_text(f"{_CLOCKS}set_false_path -to [get_cells {{m/u1[0]/q_reg}}]\n")
    run_build(tmp_path)
    assert _waived(_payload(tmp_path)) == [r"top.\m/u1[0]"]


@pytest.mark.parametrize(
    ("obj", "tail"),
    [("get_cells a/b/c", ""), ("get_cells a/b/c/q_reg", "/q_reg"), ("get_nets a/b/c/a_q", "/a_q")],
)
def test_two_instances_of_one_path_are_not_told_apart(
    tmp_path: Path, fixtures_dir: Path, obj: str, tail: str
) -> None:
    """The warning lists how to name each, and each of those works."""
    option = "-through" if obj.startswith("get_nets") else "-to"
    payload, warnings = _built(tmp_path, fixtures_dir, "two.sv", f"set_false_path {option} [{obj}]")
    assert _waived(payload) == []
    (row,) = payload["unmatched_names"]
    names = [rf"a\/b/c{tail}", rf"a\/b\/c{tail}"]
    assert row["flattened"] == names
    assert any(f"({', '.join(names)})" in w for w in warnings)
    query = obj.split()[0]
    for name, waived in zip(names, (["sub.c"], [r"top.\a/b/c"]), strict=True):
        payload, warnings = _built(
            tmp_path, fixtures_dir, "two.sv", f"set_false_path {option} [{query} {{{name}}}]"
        )
        assert (_waived(payload), warnings) == (waived, [])


@pytest.mark.parametrize("path", ["m/u2", "m/u1[0]"])
def test_a_clock_and_a_tie_read_it_too(tmp_path: Path, fixtures_dir: Path, path: str) -> None:
    line = (
        f"create_generated_clock -name k -divide_by 2 -source [get_ports ca] "
        f"[get_nets {{{path}/a_q}}]\nset_case_analysis 0 [get_pins {{{path}/a_q_reg/Q}}]"
    )
    payload, warnings = _built(tmp_path, fixtures_dir, "flat.sv", line)
    assert (payload.get("unmatched_names", []), warnings) == ([], [])


# -- update --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "obj", "reparsed"),
    [
        ("flat.sv", "get_cells {m/u2/q_reg}", {"c.sdc": "instance names with a / not read"}),
        ("flat.sv", "get_cells {m/u1[0]}", {"c.sdc": "instance names with a / not read"}),
        ("flat.sv", "get_cells m", {}),
    ],
)
def test_update_reads_the_names_once(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str, reparsed: dict[str, str]
) -> None:
    built, _w = _built(tmp_path, fixtures_dir, design, f"set_false_path -to [{obj}]")
    with closing(sqlite3.connect(default_db_path(tmp_path))) as conn, conn:
        if reparsed:
            conn.execute("DELETE FROM edges WHERE kind = 'CONSTRAINS' AND src LIKE '%false_path%'")
        conn.execute("UPDATE meta SET value = 'flat-indexes' WHERE key = ?", (CDC_READING_META,))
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


def test_a_design_without_such_a_name_is_left_alone(tmp_path: Path, fixtures_dir: Path) -> None:
    text = (fixtures_dir / _DIR / "both.sv").read_text().replace("leaf \\m/u1[0] ", "leaf v ")
    (tmp_path / "d.sv").write_text(text)
    (tmp_path / "c.sdc").write_text(f"{_CLOCKS}set_false_path -to [get_cells {{m/u1[0]}}]\n")
    run_build(tmp_path)
    with closing(sqlite3.connect(default_db_path(tmp_path))) as conn, conn:
        conn.execute("UPDATE meta SET value = 'flat-indexes' WHERE key = ?", (CDC_READING_META,))
    report = run_update(tmp_path)
    assert (report.reparsed, report.full_rebuild_reason) == ({}, None)
