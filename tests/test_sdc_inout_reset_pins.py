"""#522: a false path to an inout pin with logic behind it, and to or from a pin
whose path ends in a reset.

``set_false_path -to [get_pins u/d]`` waived nothing on an ``inout`` ``d`` with
an inverter before the flop of ``u``, silently, though it waives that crossing
on an ``input``. It reads alike now, for the paths that enter ``u`` by the pin
only. A ``-from`` inout pin, and a pin whose path ends in a flop's reset, still
waive nothing past logic, and are said: a ``sdc_pin_feed_through`` entry
(#518) with a ``reason``. NetworkX == stored == SQL.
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
from hdl_kgraph.graph.clocks import (
    MATCH,
    NO_MATCH,
    UNDECIDED,
    CrossingEnds,
    PinPath,
    _pin_state,
    cdc_suspects,
)
from hdl_kgraph.pipeline import (
    CDC_READING,
    CDC_READING_META,
    default_db_path,
    run_build,
    run_update,
)
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_inout_reset_pins"
_FED = "sdc_pin_feed_through"
_UNDECIDED = "sdc_undecided_false_path"
_DIRECTION = "sdc_pin_direction"


def _built(
    root: Path, fixtures_dir: Path, design: str, *lines: str
) -> tuple[list[str], list[str], dict[str, Any], list[str]]:
    """``(waived, listed, payload, SDC warnings)`` of *design* with a false path
    per line; each crossing is its net, ``@`` its instance."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / design, root / design)
    sdc = (fixtures_dir / _DIR / "clocks.sdc").read_text()
    (root / "c.sdc").write_text(sdc + "".join(f"set_false_path {line}\n" for line in lines))
    report = run_build(root)
    store = SqliteStore(default_db_path(root))
    graph, _f, _m = store.load()
    payload = summary.clock_summary(graph)
    assert json.loads(store.load_summary("clock_domains") or "{}") == payload
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    ends: dict[bool, list[str]] = {True: [], False: []}
    for s in cdc_suspects(graph):
        inst = f"@{s.reader_instance}" if s.reader_instance else ""
        ends[s.declared_safe].append(s.signal_name + inst)
    warnings = [w for w in report.warnings if "c.sdc" in w]
    return sorted(ends[True]), sorted(ends[False]), payload, warnings


def _said(payload: dict[str, Any]) -> list[tuple[str, ...]]:
    return [
        (r["source"], r["name"], *([r["reason"]] if "reason" in r else []))
        for r in payload.get("unmatched_names", [])
    ]


# -- inout pins ----------------------------------------------------------------


@pytest.mark.parametrize("clock", ["", "-from [get_clocks a] "])
@pytest.mark.parametrize("design", ["io.sv", "input.sv"])
def test_to_an_inout_pin_reads_as_an_input(
    tmp_path: Path, fixtures_dir: Path, design: str, clock: str
) -> None:
    """The crossing in u is waived; v's, on the same net, is not."""
    waived, listed, payload, warnings = _built(
        tmp_path, fixtures_dir, design, f"{clock}-to [get_pins u/d]"
    )
    assert (waived, listed) == (["t@top.u"], ["t@top.v"])
    assert _said(payload) == []
    assert warnings == []


@pytest.mark.parametrize("line", ["-to [get_pins u/d]", "-through [get_pins u/d]"])
def test_vhdl_inout(tmp_path: Path, fixtures_dir: Path, line: str) -> None:
    waived, listed, payload, _w = _built(tmp_path, fixtures_dir, "io.vhd", line)
    assert (waived, listed) == (["t"], [])
    assert _said(payload) == []


@pytest.mark.parametrize("clock", ["", " -to [get_clocks b]"])
def test_from_an_inout_pin_is_said(tmp_path: Path, fixtures_dir: Path, clock: str) -> None:
    waived, listed, payload, warnings = _built(
        tmp_path, fixtures_dir, "io.vhd", f"-from [get_pins u/d]{clock}"
    )
    assert (waived, listed) == ([], ["t"])
    assert payload["unmatched_names"] == [
        {
            "source": _FED,
            "name": "u/d",
            "file": "c.sdc",
            "line": 3,
            "role": "from",
            "listed": ["t"],
            "reason": "inout",
        }
    ]
    assert warnings == [
        "SDC set_false_path -from object 'u/d' (c.sdc:3) matches an inout pin of a hierarchical "
        "instance, which covers no path that passes it and goes on through logic: the crossings "
        "on t stay listed; use -through to name such a path"
    ]


def test_a_path_that_leaves_by_the_inout_pin(tmp_path: Path, fixtures_dir: Path) -> None:
    """u launches it and the parent captures it: ``-to`` the pin is not its
    end, and ``-from`` it is not read as an output's; ``-through`` waives it."""
    for i, (line, waives, said) in enumerate(
        [
            ("-to [get_pins u/d]", False, [(_FED, "u/d")]),
            ("-from [get_pins u/d]", False, [(_FED, "u/d", "inout")]),
            ("-through [get_pins u/d]", True, []),
        ]
    ):
        waived, listed, payload, _w = _built(tmp_path / str(i), fixtures_dir, "drive.sv", line)
        assert (waived, listed) == ((["t"], []) if waives else ([], ["t"]))
        assert _said(payload) == said


@pytest.mark.parametrize("role", ["to", "through", "from"])
def test_a_path_that_stays_inside(tmp_path: Path, fixtures_dir: Path, role: str) -> None:
    """A pad that reads its own bus back: the path passes no pin, so the pin
    waives nothing and there is nothing to say of it."""
    waived, listed, payload, _w = _built(
        tmp_path, fixtures_dir, "pad.sv", f"-{role} [get_pins u/d]"
    )
    assert (waived, listed) == ([], ["t"])
    assert _said(payload) == []


@pytest.mark.parametrize("role", ["to", "through"])
def test_a_bus_driven_from_both_sides(tmp_path: Path, fixtures_dir: Path, role: str) -> None:
    """Only the register outside is waived: the one inside keeps the crossing
    listed (#517)."""
    waived, listed, payload, _w = _built(
        tmp_path, fixtures_dir, "bus.sv", f"-{role} [get_pins u/d]"
    )
    assert (waived, listed) == ([], ["t"])
    assert len(payload["cdc_suspects"][0]["waived_launchers"]) == 1
    assert _said(payload) == []


@pytest.mark.parametrize("role", ["to", "through"])
def test_a_register_on_both_sides(tmp_path: Path, fixtures_dir: Path, role: str) -> None:
    """One register reaches the bus from outside, and inside by another pin."""
    waived, listed, payload, _w = _built(
        tmp_path, fixtures_dir, "both.sv", f"-{role} [get_pins u/d]"
    )
    assert (waived, listed) == ([], ["t"])
    assert _said(payload) == [(_UNDECIDED, "u/d")]


_IO = PinPath(
    "x", frozenset({"inv", "ff"}), frozenset({"shared"}), frozenset(), True, "u.d", "inout"
)


@pytest.mark.parametrize(
    ("launcher", "want"),
    [("src", MATCH), ("ff", NO_MATCH), ("shared", UNDECIDED)],
)
def test_pin_state(launcher: str, want: int) -> None:
    """What drives an inout pin's net decides; an input's is driven outside."""
    ends = CrossingEnds(
        "t",
        "a",
        "b",
        frozenset({"x"}),
        frozenset({"q"}),
        through_nets=frozenset({"x"}),
        through_known=True,
        launcher=launcher,
        capturers=frozenset({"ff"}),
        through_hops=frozenset({("x", "inv", "t")}),
        through_reads=frozenset({("inv", "x", "u.d")}),
    )
    assert _pin_state("to", [_IO], ends) == want
    assert _pin_state("from", [_IO], ends) == NO_MATCH


# -- a path into a reset ---------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "line", "pin", "role"),
    [
        ("rcap.sv", "-to [get_pins u/rn]", "u/rn", "to"),
        ("rcap.sv", "-from [get_clocks a] -to [get_pins u/rn]", "u/rn", "to"),
        ("rsrc.sv", "-from [get_pins u/q]", "u/q", "from"),
        ("rsrc.sv", "-from [get_pins u/q] -to [get_clocks b]", "u/q", "from"),
    ],
)
def test_reset_past_the_pin_is_said(
    tmp_path: Path, fixtures_dir: Path, design: str, line: str, pin: str, role: str
) -> None:
    """Listed in CDC and RDC as before, and said once."""
    _w, before, plain, _x = _built(tmp_path / "none", fixtures_dir, design)
    waived, listed, payload, warnings = _built(tmp_path / "line", fixtures_dir, design, line)
    assert (waived, listed) == ([], before)
    assert plain["rdc_count"] == 1
    assert payload["rdc_crossings"] == plain["rdc_crossings"]
    assert payload["unmatched_names"] == [
        {
            "source": _FED,
            "name": pin,
            "file": "c.sdc",
            "line": 3,
            "role": role,
            "listed": ["r"],
            "reason": "reset",
        }
    ]
    assert warnings == [
        f"SDC set_false_path -{role} object {pin!r} (c.sdc:3) does not cover a path that passes "
        "this pin and ends in the reset of a flop: the crossings on r stay listed; use -through "
        "to name such a path"
    ]


@pytest.mark.parametrize(("design", "pin"), [("rcap.sv", "u/rn"), ("rsrc.sv", "u/q")])
def test_through_still_waives_the_reset(
    tmp_path: Path, fixtures_dir: Path, design: str, pin: str
) -> None:
    waived, _listed, payload, _w = _built(
        tmp_path, fixtures_dir, design, f"-through [get_pins {pin}]"
    )
    assert waived == ["r"]
    assert "rdc_count" not in payload
    assert _said(payload) == []


def test_data_and_reset_pins_of_one_line(tmp_path: Path, fixtures_dir: Path) -> None:
    waived, listed, payload, _w = _built(
        tmp_path, fixtures_dir, "rcap.sv", "-to [get_pins {u/rn u/d}]"
    )
    assert (waived, listed) == (["t"], ["r"])
    assert _said(payload) == [(_FED, "u/rn", "reset")]


def test_from_an_input_pin_keeps_its_note(tmp_path: Path, fixtures_dir: Path) -> None:
    _w, _l, payload, _x = _built(tmp_path, fixtures_dir, "rcap.sv", "-from [get_pins u/rn]")
    assert _said(payload) == [(_DIRECTION, "u/rn")]


# -- the CLI, older databases ------------------------------------------------------


@pytest.mark.parametrize("command", ["cdc", "rdc"])
def test_query_note(tmp_path: Path, fixtures_dir: Path, command: str) -> None:
    _built(tmp_path, fixtures_dir, "rcap.sv", "-to [get_pins u/rn]")
    result = CliRunner().invoke(main, ["query", command, "--db", str(default_db_path(tmp_path))])
    assert result.exit_code == 0, result.output
    assert [x for x in result.output.splitlines() if x.startswith("note: set_false_path")] == [
        "note: set_false_path -to or -from a pin of a hierarchical instance that does not cover a "
        "path past it, so it stays listed (use -through): u/rn (-to, c.sdc:3; path into a reset; "
        "listed: r)."
    ]


def test_update_of_an_older_database(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patched:
        patched.setattr(
            clocks,
            "PATH_PIN_DIRECTIONS",
            {"to": frozenset({"input"}), "from": frozenset({"output"})},
        )
        waived, _l, _p, _w = _built(tmp_path, fixtures_dir, "io.sv", "-to [get_pins u/d]")
    assert waived == []
    with closing(sqlite3.connect(default_db_path(tmp_path))) as conn, conn:
        conn.execute(
            "UPDATE meta SET value = 'fed-through-pins' WHERE key = ?", (CDC_READING_META,)
        )
        conn.execute(
            "UPDATE meta SET value = json_set(value, '$.tool', 'older') WHERE key = ?",
            ("summary_inputs",),
        )
    run_update(tmp_path)
    store = SqliteStore(default_db_path(tmp_path))
    assert json.loads(store.load_summary("clock_domains") or "{}")["cdc_suppressed_count"] == 1
    assert store.load()[2][CDC_READING_META] == CDC_READING
