"""#518: a ``-to`` / ``-from`` pin that a crossing's path only passes is said.

``set_false_path -to [get_pins u/d]`` waives nothing on a path that enters ``u``
at ``d``, leaves it again and ends in a flop of the parent, nor does ``-from
[get_pins u/q]`` on one no flop of ``u`` launches. That is right (the pin is no
end of the path) and stays, but nothing said so. Now each is a
``sdc_pin_feed_through`` entry of ``unmatched_names``, a build warning and a
``query cdc`` / ``query rdc`` note, with the nets that stay listed.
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
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.graph.clocks import cdc_suspects
from hdl_kgraph.pipeline import (
    CDC_READING,
    CDC_READING_META,
    default_db_path,
    run_build,
    run_update,
)
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_pin_feed_through"
_FED = "sdc_pin_feed_through"


def _built(
    root: Path, fixtures_dir: Path, design: str, *lines: str
) -> tuple[list[str], dict[str, Any], list[str]]:
    """``(waived nets, payload, SDC warnings)`` of *design* with *lines* after
    the clocks, each a ``set_false_path`` unless it names its command."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / design, root / design)
    sdc = (fixtures_dir / _DIR / "clocks.sdc").read_text()
    (root / "c.sdc").write_text(
        sdc + "".join(f"{'' if x.startswith('set_') else 'set_false_path '}{x}\n" for x in lines)
    )
    report = run_build(root)
    store = SqliteStore(default_db_path(root))
    graph, _f, _m = store.load()
    payload = summary.clock_summary(graph)
    assert json.loads(store.load_summary("clock_domains") or "{}") == payload
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    waived = sorted(s.signal_name for s in cdc_suspects(graph) if s.declared_safe)
    return waived, payload, [w for w in report.warnings if "c.sdc" in w]


def _entry(name: str, role: str, *listed: str, line: int = 3, count: int = 0) -> dict[str, Any]:
    out: dict[str, Any] = {"source": _FED, "name": name, "file": "c.sdc", "line": line}
    out |= {"role": role, "listed": list(listed)}
    return out | ({"listed_signal_count": count} if count else {})


def _sources(payload: dict[str, Any]) -> list[str]:
    return [r["source"] for r in payload.get("unmatched_names", [])]


# -- the issue's table --------------------------------------------------------


@pytest.mark.parametrize("clock", ["", "-from [get_clocks a] "])
@pytest.mark.parametrize(
    ("design", "net"), [("base.sv", "w"), ("direct.sv", "q"), ("copy.sv", "w"), ("base.vhd", "w")]
)
def test_to_an_input_pin(
    tmp_path: Path, fixtures_dir: Path, design: str, net: str, clock: str
) -> None:
    waived, payload, warnings = _built(tmp_path, fixtures_dir, design, f"{clock}-to [get_pins u/d]")
    assert waived == []
    assert payload["cdc_suspect_count"] == 1
    assert payload["unmatched_names"] == [_entry("u/d", "to", net)]
    assert warnings == [
        "SDC set_false_path -to object 'u/d' (c.sdc:3) is no endpoint of a path that passes this "
        f"pin and ends outside the instance: the crossings on {net} stay listed; use -through to "
        "name such a path"
    ]


@pytest.mark.parametrize("clock", ["", " -to [get_clocks b]"])
@pytest.mark.parametrize("design", ["base.sv", "copy.sv", "base.vhd"])
def test_from_an_output_pin(tmp_path: Path, fixtures_dir: Path, design: str, clock: str) -> None:
    waived, payload, warnings = _built(
        tmp_path, fixtures_dir, design, f"-from [get_pins u/q]{clock}"
    )
    assert waived == []
    assert payload["unmatched_names"] == [_entry("u/q", "from", "w")]
    assert warnings == [
        "SDC set_false_path -from object 'u/q' (c.sdc:3) is no startpoint of a path that passes "
        "this pin and starts outside the instance: the crossings on w stay listed; use -through "
        "to name such a path"
    ]


@pytest.mark.parametrize(
    ("design", "line", "waives", "sources"),
    [
        ("direct.sv", "-from [get_pins u/q]", True, []),
        ("base.sv", "-to [get_pins u/q]", False, ["sdc_pin_direction"]),
        ("base.sv", "-from [get_pins u/d]", False, ["sdc_pin_direction"]),
        ("base.sv", "-to [get_cells u]", False, ["set_false_path"]),
        ("base.sv", "-through [get_pins u/d]", True, []),
        ("base.sv", "-through [get_pins u/q]", True, []),
        ("base.sv", "-through [get_cells u]", True, []),
        # The command would not cover the crossing by another option either.
        ("base.sv", "-from [get_clocks b] -to [get_pins u/d]", False, []),
        ("base.sv", "-from [get_pins u/q] -to [get_clocks a]", False, []),
        # An output pin beside a flop of the instance.
        ("mixed.sv", "-to [get_pins v/o]", False, ["sdc_pin_direction"]),
    ],
)
def test_other_lines_get_no_such_note(
    tmp_path: Path, fixtures_dir: Path, design: str, line: str, waives: bool, sources: list[str]
) -> None:
    waived, payload, _w = _built(tmp_path, fixtures_dir, design, line)
    assert bool(waived) is waives
    assert _sources(payload) == sources


# -- only what stays listed ------------------------------------------------------


def test_both_pins_of_one_command(tmp_path: Path, fixtures_dir: Path) -> None:
    _w, payload, _x = _built(
        tmp_path, fixtures_dir, "base.sv", "-from [get_pins u/q] -to [get_pins u/d]"
    )
    assert payload["unmatched_names"] == [_entry("u/d", "to", "w"), _entry("u/q", "from", "w")]


@pytest.mark.parametrize(
    "other", ["-to [get_cells y_reg]", "-through [get_nets m]", "-from [get_cells a_q_reg]"]
)
def test_no_note_when_another_line_waives_the_crossing(
    tmp_path: Path, fixtures_dir: Path, other: str
) -> None:
    waived, payload, warnings = _built(
        tmp_path, fixtures_dir, "base.sv", "-to [get_pins u/d]", other
    )
    assert waived == ["w"]
    assert _sources(payload) == []
    assert warnings == []


def test_declared_async_is_still_listed(tmp_path: Path, fixtures_dir: Path) -> None:
    """The clocks declared asynchronous leave the unsynchronized crossing
    listed (#276), so it is still said."""
    groups = "set_clock_groups -asynchronous -group a -group b"
    _w, payload, _x = _built(tmp_path, fixtures_dir, "base.sv", "-to [get_pins u/d]", groups)
    assert payload["cdc_suspects"][0]["declared_async"] is True
    assert payload["unmatched_names"] == [_entry("u/d", "to", "w")]


def test_same_clock_crossing_is_not_said(tmp_path: Path, fixtures_dir: Path) -> None:
    tmp_path.mkdir(exist_ok=True)
    (tmp_path / "hdl-kgraph.toml").write_text('[cdc]\nsame_clock = [["ca", "cb"]]\n')
    shutil.copy(fixtures_dir / _DIR / "base.sv", tmp_path / "base.sv")
    shutil.copy(fixtures_dir / _DIR / "to.sdc", tmp_path / "c.sdc")
    result = CliRunner().invoke(main, ["build", str(tmp_path)])
    assert result.exit_code == 0, result.output
    payload = json.loads(SqliteStore(default_db_path(tmp_path)).load_summary("clock_domains") or "")
    assert payload["cdc_suspect_count"] == 0
    assert _sources(payload) == []


def test_a_pin_with_flops_of_its_own(tmp_path: Path, fixtures_dir: Path) -> None:
    """The line waives the crossing into u's flop and is said for the one that
    leaves u again; v's crossings on the same net are not its business."""
    waived, payload, _w = _built(tmp_path, fixtures_dir, "mixed.sv", "-to [get_pins u/d]")
    assert waived == ["t"]
    assert payload["cdc_suspect_count"] == 3
    assert payload["unmatched_names"] == [_entry("u/d", "to", "w")]
    both = ("-to [get_pins u/d]", "-through [get_pins u/o]")
    waived, payload, _w = _built(tmp_path / "both", fixtures_dir, "mixed.sv", *both)
    assert waived == ["t", "w"]
    assert _sources(payload) == []


def test_a_launcher_the_crossing_does_not_name(tmp_path: Path, fixtures_dir: Path) -> None:
    """The crossing on w names the register ``near``; ``far``, which goes
    through u, is timed too (#517). Waived by its own line, it is not said."""
    _w, payload, _x = _built(tmp_path, fixtures_dir, "launchers.sv", "-to [get_pins u/d]")
    assert payload["unmatched_names"] == [_entry("u/d", "to", "w")]
    _w, payload, _x = _built(
        tmp_path / "far",
        fixtures_dir,
        "launchers.sv",
        "-to [get_pins u/d]",
        "-from [get_cells far_reg]",
    )
    assert _sources(payload) == []


def test_only_some_paths_pass(tmp_path: Path, fixtures_dir: Path) -> None:
    """One path of the crossing goes through v and one round it."""
    _w, payload, _x = _built(tmp_path, fixtures_dir, "launchers.sv", "-to [get_pins v/d]")
    assert payload["unmatched_names"] == [_entry("v/d", "to", "x")]


@pytest.mark.parametrize(
    ("pins", "said"),
    [
        ("u/d", [_entry("u/d", "to", "w")]),
        ("u/e", [_entry("u/e", "to", "w")]),
        ("{u/d u/e}", [_entry("u/d", "to", "w"), _entry("u/e", "to", "w")]),
        ("v/d", [_entry("v/d", "to", "x")]),
        # No path passes v/e.
        ("v/e", []),
        # Which of the two the nested instance is on is not told.
        ("t/d", []),
        ("{t/d t/e}", [_entry("t/d", "to", "v2"), _entry("t/e", "to", "v2")]),
    ],
)
def test_two_pins_on_one_net(
    tmp_path: Path, fixtures_dir: Path, pins: str, said: list[dict[str, Any]]
) -> None:
    waived, payload, _w = _built(tmp_path, fixtures_dir, "twins.sv", f"-to [get_pins {pins}]")
    assert waived == []
    assert payload.get("unmatched_names", []) == said


def test_many_nets_are_capped(tmp_path: Path, fixtures_dir: Path) -> None:
    _w, payload, warnings = _built(tmp_path, fixtures_dir, "wide.sv", "-to [get_pins {u/d a[1]/d}]")
    assert payload["unmatched_names"] == [
        _entry("a[1]/d", "to", "x"),
        _entry("u/d", "to", "w0", "w1", "w2", "w3", "w4", count=7),
    ]
    assert "the crossings on w0, w1, w2, w3, w4, +2 more stay listed" in warnings[1]


def test_halves_are_said_line_by_line(tmp_path: Path, fixtures_dir: Path) -> None:
    lines = ("-setup -to [get_pins u/d]", "-hold -to [get_pins u/d]")
    waived, payload, _w = _built(tmp_path, fixtures_dir, "base.sv", *lines)
    assert waived == []
    assert payload["unmatched_names"] == [
        _entry("u/d", "to", "w", line=3),
        _entry("u/d", "to", "w", line=4),
    ]


# -- resets, the CLI, older databases ----------------------------------------------


@pytest.mark.parametrize(
    ("line", "entry"),
    [
        ("-to [get_pins u/d]", _entry("u/d", "to", "r")),
        ("-from [get_pins u/q]", _entry("u/q", "from", "r")),
    ],
)
def test_reset_of_a_flop_outside(
    tmp_path: Path, fixtures_dir: Path, line: str, entry: dict[str, Any]
) -> None:
    """The path ends in the reset of the parent's flop: a reset-domain
    crossing, said once; ``-through`` the pin waives it."""
    _w, plain, _x = _built(tmp_path / "none", fixtures_dir, "reset.sv")
    assert plain["rdc_count"] == 1
    _w, payload, _x = _built(tmp_path / "line", fixtures_dir, "reset.sv", line)
    assert payload["rdc_crossings"] == plain["rdc_crossings"]
    assert payload["unmatched_names"] == [entry]
    through = line.replace("-to", "-through").replace("-from", "-through")
    _w, payload, _x = _built(tmp_path / "through", fixtures_dir, "reset.sv", through)
    assert "rdc_count" not in payload
    assert _sources(payload) == []


@pytest.mark.parametrize("command", ["cdc", "rdc"])
def test_query_note(tmp_path: Path, fixtures_dir: Path, command: str) -> None:
    _built(tmp_path, fixtures_dir, "base.sv", "-to [get_pins u/d]")
    result = CliRunner().invoke(main, ["query", command, "--db", str(default_db_path(tmp_path))])
    assert result.exit_code == 0, result.output
    assert [x for x in result.output.splitlines() if x.startswith("note: set_false_path")] == [
        "note: set_false_path -to or -from a pin of a hierarchical instance that the path only "
        "passes, so it stays listed (use -through): u/d (-to, c.sdc:3; listed: w)."
    ]


def test_update_of_an_older_database_adds_the_note(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patched:
        patched.setattr(clocks, "fed_nets", lambda *_a: {})
        _w, payload, _x = _built(tmp_path, fixtures_dir, "base.sv", "-to [get_pins u/d]")
    assert _sources(payload) == []
    with closing(sqlite3.connect(default_db_path(tmp_path))) as conn, conn:
        conn.execute("UPDATE meta SET value = 'module-paths' WHERE key = ?", (CDC_READING_META,))
        conn.execute(
            "UPDATE meta SET value = json_set(value, '$.tool', 'older') WHERE key = ?",
            ("summary_inputs",),
        )
    run_update(tmp_path)
    store = SqliteStore(default_db_path(tmp_path))
    payload = json.loads(store.load_summary("clock_domains") or "{}")
    assert payload["unmatched_names"] == [_entry("u/d", "to", "w")]
    assert store.load()[2][CDC_READING_META] == CDC_READING
