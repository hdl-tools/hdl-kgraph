"""An SDC path that fits instances of two modules (#521, #647).

``p/q_reg`` with ``leaf p`` in ``top`` and ``other p`` in ``wrap``: pass 2 binds
it to a net of each, every one was judged alone, and both crossings were waived
with no warning (#521). A path starts at the top level, so it names ``leaf p``
only (#647). With ``-hierarchical`` it is looked up at every level and does not
say which ``p`` it means: it names nothing, as the nets of one object are
compared. NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import (
    CDC_READING,
    CDC_READING_META,
    default_db_path,
    run_build,
    run_update,
)
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_ambiguous_modules"


def _write(root: Path, fixtures_dir: Path, design: str, line: str) -> None:
    shutil.copy(fixtures_dir / _DIR / design, root / design)
    (root / "c.sdc").write_text((fixtures_dir / _DIR / "clocks.sdc").read_text() + line + "\n")


def _payload(root: Path) -> dict[str, Any]:
    """The clock payload of the build at *root*: NetworkX == stored == SQL."""
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:  # closes it
        assert clock_summary_sql(conn) == payload
    return payload


def _built(
    root: Path, fixtures_dir: Path, design: str, line: str
) -> tuple[dict[str, Any], list[str]]:
    _write(root, fixtures_dir, design, line)
    report = run_build(root)
    return _payload(root), [w for w in report.warnings if "SDC " in w]


def _modules(payload: dict[str, Any], key: str) -> list[str]:
    """The modules whose crossing is in *key*: ``leaf`` is ``top.p``'s."""
    return sorted({e["driver_id"].rsplit(":", 1)[-1].split(".")[0] for e in payload.get(key, [])})


def _name(line: str) -> str:
    return line.split("[get_")[1].rsplit(" ", 1)[1].removesuffix("]").strip("{}")


_BOTH = [
    "-to [get_cells {p/q_reg}]",
    "-to [get_pins p/q_reg/D]",
    "-from [get_cells {p/a_q_reg}]",
    "-from [get_pins p/a_q_reg/Q]",
    "-through [get_nets {p/a_q}]",
    "-from [get_cells {p/a_q_reg}] -to [get_clocks {b e}]",
    # A glob in the leaf does not say which p.
    "-to [get_cells {p/*_reg}]",
    "-through [get_nets {p/a_*}]",
    # Quartus's and the flattened form (#477 compared one net's chains only).
    "-through [get_nets {p:a_q}]",
    "-through [get_nets p_a_q]",
    "-to [get_cells {p:q_reg}]",
    "-to [get_cells p_q_reg]",
]


def _at_every_level(line: str) -> str:
    """*line* with ``-hierarchical`` in its first query."""
    head, query = line.split("[get_", 1)
    return f"{head}[get_{query.replace(' ', ' -hierarchical ', 1)}"


@pytest.mark.parametrize("line", _BOTH)
@pytest.mark.parametrize("design", ["base.sv", "same_clocks.sv", "base.vhd"])
def test_the_top_level_wins(tmp_path: Path, fixtures_dir: Path, design: str, line: str) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, design, f"set_false_path {line}")
    assert _modules(payload, "cdc_suppressed") == ["leaf"]
    assert _modules(payload, "cdc_suspects") == ["other"]
    assert (warnings, payload.get("unmatched_names")) == ([], None)


@pytest.mark.parametrize("line", _BOTH)
@pytest.mark.parametrize("design", ["base.sv", "same_clocks.sv", "base.vhd"])
def test_two_modules_name_nothing(
    tmp_path: Path, fixtures_dir: Path, design: str, line: str
) -> None:
    line = _at_every_level(line)
    payload, warnings = _built(tmp_path, fixtures_dir, design, f"set_false_path {line}")
    assert payload.get("cdc_suppressed", []) == []
    assert _modules(payload, "cdc_suspects") == ["leaf", "other"]
    name = _name(line.split(" -to [get_clocks")[0])
    assert warnings == [
        f"SDC set_false_path object {name!r} (c.sdc:5) matches no net; it waives nothing"
    ]
    assert [r["name"] for r in payload["unmatched_names"]] == [name]


@pytest.mark.parametrize("obj", ["p/u_bb/A", "p:u_bb:A"])
def test_a_pin_of_a_black_box_cell(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    for option, listed in (("", ["other"]), ("-hierarchical ", ["leaf", "other"])):
        root = tmp_path / (option or "plain").strip()
        root.mkdir()
        line = f"set_false_path -through [get_pins {option}{{{obj}}}]"
        payload, warnings = _built(root, fixtures_dir, "cells.sv", line)
        assert _modules(payload, "cdc_suspects") == listed
        assert len(warnings) == len(listed) - 1


def test_one_file_with_a_pin_written_both_ways(tmp_path: Path, fixtures_dir: Path) -> None:
    """The plain one names the top level's pin; the other still names none."""
    lines = (
        "set_false_path -through [get_pins p/u_bb/A] -setup\n"
        "set_false_path -through [get_pins -hierarchical p/u_bb/A]"
    )
    payload, _warnings = _built(tmp_path, fixtures_dir, "cells.sv", lines)
    assert _modules(payload, "cdc_suspects") == ["leaf", "other"]


@pytest.mark.parametrize(
    "command",
    ["create_clock -name z -period 3", "create_generated_clock -name z -source [get_ports ca]"],
)
def test_a_clock_on_such_an_object_is_said(
    tmp_path: Path, fixtures_dir: Path, command: str
) -> None:
    obj = "[get_nets -hierarchical {p:a_q}]"
    payload, warnings = _built(tmp_path, fixtures_dir, "base.sv", f"{command} {obj}")
    assert warnings == [
        "SDC clock 'z' object 'p:a_q' (c.sdc:5) matches no net; it fits 2 copies (p/a_q, w/p/a_q) "
        "and names none of them: a longer path names one, a glob in the path all of them"
    ]
    assert [r["name"] for r in payload["unmatched_names"]] == ["p:a_q"]


@pytest.mark.parametrize(
    ("pin", "waived"),
    [
        ("p/ca", []),
        ("p:ca", []),
        ("-hierarchical p/ca", []),
        ("w/p/ca", ["other"]),
        ("{*/p/ca}", ["other"]),
    ],
)
def test_a_clock_on_such_an_object_is_not_on_the_lower_net(
    tmp_path: Path, fixtures_dir: Path, pin: str, waived: list[str]
) -> None:
    """The false path from z waives a crossing only where z is its launch
    clock: on ``p/ca`` it was that of both p."""
    line = (
        f"create_clock -name z -period 3 -add [get_pins {pin}]\n"
        "set_false_path -from [get_clocks z] -through [get_nets {w/p/a_q}]"
    )
    payload, _warnings = _built(tmp_path, fixtures_dir, "base.sv", line)
    assert _modules(payload, "cdc_suppressed") == waived


@pytest.mark.parametrize(
    ("design", "line", "waived"),
    [
        # Same (correct) rows: a path that says which one, or every one.
        ("base.sv", "-to [get_cells {w/p/q_reg}]", ["other"]),
        ("base.sv", "-through [get_nets {w:p:a_q}]", ["other"]),
        ("base.sv", "-to [get_cells w/p]", ["other"]),
        ("base.sv", "-to [get_cells {*/p/q_reg}]", ["other"]),
        ("base.sv", "-to [get_cells {p*/q_reg}]", ["leaf", "other"]),
        ("base.sv", "-through [get_nets {*:a_q}]", ["leaf", "other"]),
        # No design holds both p.
        ("tops.sv", "-to [get_cells {p/q_reg}]", ["leaf", "other"]),
        ("tops.sv", "-through [get_nets {p:a_q}]", ["leaf", "other"]),
        ("alternatives.sv", "-to [get_cells {g.p/q_reg}]", ["leaf", "other"]),
        ("alternatives.sv", "-through [get_nets {g:p:a_q}]", ["leaf", "other"]),
        # Every instance of the name, or the top level's only.
        ("base.sv", "-to [get_cells -hierarchical p]", ["leaf", "other"]),
        ("base.sv", "-to [get_cells p]", ["leaf"]),
    ],
)
def test_as_before(
    tmp_path: Path, fixtures_dir: Path, design: str, line: str, waived: list[str]
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, design, f"set_false_path {line}")
    assert _modules(payload, "cdc_suppressed") == waived
    assert [w for w in warnings if "set_false_path" in w] == []


@pytest.mark.parametrize(
    ("obj", "tied"),
    [
        ("p/a_q", ["leaf.a_q"]),
        ("p:a_q", ["leaf.a_q"]),
        ("p_a_q", ["leaf.a_q"]),
        ("-hierarchical p/a_q", ["leaf.a_q", "other.a_q"]),
    ],
)
def test_a_tie(tmp_path: Path, fixtures_dir: Path, obj: str, tied: list[str]) -> None:
    """``set_case_analysis`` follows a path from the top level, too, and with
    ``-hierarchical`` ties each net the path fits (#296)."""
    line = f"set_case_analysis 0 [get_nets {obj}]"
    payload, warnings = _built(tmp_path, fixtures_dir, "base.sv", line)
    assert (payload["static_nets"], warnings) == (tied, [])


def test_update_does_not_keep_an_older_verdict(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, fixtures_dir, "base.sv", "set_false_path -to [get_cells {p/q_reg}]")
    with monkeypatch.context() as patched:
        patched.setattr(clocks.SdcObjects, "fits_others", lambda *_a: False)
        patched.setattr(clocks, "low_objects", lambda *_a: clocks.LowObjects())
        run_build(tmp_path)
    with closing(sqlite3.connect(default_db_path(tmp_path))) as conn, conn:
        conn.execute(
            "UPDATE meta SET value = 'merged-instances' WHERE key = ?", (CDC_READING_META,)
        )
        conn.execute(
            "UPDATE meta SET value = json_set(value, '$.tool', 'older') WHERE key = ?",
            ("summary_inputs",),
        )
    store = SqliteStore(default_db_path(tmp_path))
    stored = json.loads(store.load_summary("clock_domains") or "")
    assert _modules(stored, "cdc_suppressed") == ["leaf", "other"]
    messages: list[str] = []
    report = run_update(tmp_path, progress=messages.append)
    assert (report.full_rebuild_reason, report.up_to_date, report.reparsed) == (None, False, {})
    assert (
        "recomputing summaries (database predates SDC paths that fit two modules naming nothing)"
        in messages
    )
    assert _modules(_payload(tmp_path), "cdc_suspects") == ["other"]
    assert store.load_meta()[CDC_READING_META] == CDC_READING
    assert run_update(tmp_path).up_to_date


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ("create_clock -name z -period 3 [get_pins p/ca]", True),
        ("create_clock -name z -period 3 [get_nets {p:a_q}]", True),
        ("create_clock -name z -period 3 [get_nets p_a_q]", True),
        ("create_generated_clock -name z -source [get_pins p/ca] [get_ports q]", True),
        ("create_clock -name z -period 3 [get_ports d]", False),
        ("set_false_path -from [get_clocks a] -to [get_clocks b]", False),
    ],
)
def test_clock_paths_in_the_store(
    tmp_path: Path, fixtures_dir: Path, line: str, found: bool
) -> None:
    """What makes ``update`` compute the summaries of an older database again."""
    _write(tmp_path, fixtures_dir, "no_top.sv", line)
    run_build(tmp_path)
    assert SqliteStore(default_db_path(tmp_path)).has_clock_paths() is found
