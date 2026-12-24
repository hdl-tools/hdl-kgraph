"""A ``set_false_path`` ``-from`` / ``-to`` pin of a hierarchical instance (#391).

``get_pins u/q``, where ``u/q`` is an output port of the instance ``u`` (a
module port, not a cell pin), binds to the port's net. A timing tool does
not take it as a path endpoint: the path ``a_q_reg/Q -> q_reg/D`` ends at
the flop, before it reaches ``u/q``. Alone, ``-to [get_pins u/q]`` waived
the crossings on q's net (none) and said nothing; with other options, #324's
joint matcher read it as "a net the capturing register drives" and waived
the crossing into ``q_reg``. One pin, two readings.

Now a hierarchical pin is read as its net in every option, alone or joint:
it waives the crossings on that net (a through point, like ``-through
[get_pins u/q]``), never those into or out of the flop behind it. A ``-to``
output pin and a ``-from`` input pin are noted: a ``sdc_pin_direction``
entry of ``unmatched_names`` with the flop behind the pin, a build warning
and a ``query cdc`` / ``query rdc`` note. ``get_nets u/q`` is a net, not a
pin, and keeps the net readings (#324 included). NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.cli.query import _cdc_unmatched_note
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.graph.clocks import (
    NOTED_PIN_DIRECTIONS,
    UNMATCHED_SOURCES,
    hier_pin,
    pin_flop_option,
    unmatched_lines,
)
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_hier_pins"
_PIN = "sdc_pin_direction"

#: The ends of a crossing (its reader's instance path) in plain.sv / array.sv.
_U, _V = "top.u", "top.v"
_E = ["top.u[0]", "top.u[1]", "top.u[2]"]


def _built(
    root: Path, fixtures_dir: Path, sv: str, sdc: str, sdc_name: str = "clocks.sdc"
) -> tuple[dict[str, Any], list[str]]:
    """The clock payload and SDC warnings of *sv* with *sdc_name* plus
    *sdc*, checked NetworkX == stored == SQL."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / sv, root / sv)
    (root / "c.sdc").write_text((fixtures_dir / _DIR / sdc_name).read_text() + sdc)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "c.sdc" in w]


def _ends(payload: dict[str, Any], waived: bool) -> list[str]:
    """The instances (``-`` for one not analysed per instance) of each
    waived / listed crossing."""
    rows = (
        payload.get("cdc_suppressed", [])
        if waived
        else [e for e in payload["cdc_suspects"] if not e.get("declared_safe")]
    )
    return sorted(inst for e in rows for inst in e.get("instances") or ["-"])


def _warning(role: str, name: str, flop: str = "", line: int = 3) -> str:
    end = "endpoint" if role == "to" else "startpoint"
    direction = NOTED_PIN_DIRECTIONS[role]
    way = "into" if role == "to" else "out of"
    hint = (
        f", not those {way} the flop behind it; name that flop ({flop})"
        if flop
        else "; to waive a flop's crossings, name the flop"
    )
    return (
        f"SDC set_false_path -{role} object {name!r} (c.sdc:{line}) matches an {direction} pin "
        f"of a hierarchical instance, which is no path {end}: it is read as a point on "
        f"the path, waiving only the crossings on its net that pass it{hint}"
    )


def _entry(role: str, name: str, flop: str = "", line: int = 3) -> dict[str, Any]:
    row: dict[str, Any] = {
        "source": _PIN,
        "name": name,
        "file": "c.sdc",
        "line": line,
        "role": role,
        "direction": NOTED_PIN_DIRECTIONS[role],
    }
    if flop:
        row["flop"] = flop
    return row


# -- the issue's table ----------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "line", "waived", "listed", "noted"),
    [
        # The bold rows: an output pin under -to, alone or joint, waives
        # nothing (the crossing ends at q_reg/D, inside u) and is noted.
        ("plain.sv", "-to [get_pins u/q]", [], [_U, _V], ("u/q", "u/q_reg/D")),
        ("array.sv", "-to [get_pins {u[1]/q}]", [], _E, ("u[1]/q", "u[1]/q_reg/D")),
        # u[*] names every element: the array is not analysed per element.
        ("array.sv", "-to [get_pins {u[*]/q}]", [], ["-"], ("u[*]/q", "u[*]/q_reg/D")),
        (
            "plain.sv",
            "-from [get_clocks a] -to [get_pins u/q]",
            [],
            [_U, _V],
            ("u/q", "u/q_reg/D"),
        ),
        (
            "array.sv",
            "-from [get_clocks a] -to [get_pins {u[1]/q}]",
            [],
            _E,
            ("u[1]/q", "u[1]/q_reg/D"),
        ),
        (
            "array.sv",
            "-from [get_clocks a] -to [get_pins {u[*]/q}]",
            [],
            ["-"],
            ("u[*]/q", "u[*]/q_reg/D"),
        ),
        # An input pin under -from (the flop it feeds launches a_q): the same.
        ("plain.sv", "-from [get_pins u/d]", [], [_U, _V], ("u/d", "u/a_q_reg")),
        (
            "plain.sv",
            "-from [get_pins u/d] -to [get_clocks b]",
            [],
            [_U, _V],
            ("u/d", "u/a_q_reg"),
        ),
        # A clock input pin: no flop reads it as data, so none is named.
        ("plain.sv", "-from [get_pins u/ca]", [], [_U, _V], ("u/ca", "")),
        # Unchanged rows.
        ("plain.sv", "-to [get_nets u/q]", [], [_U, _V], None),
        ("plain.sv", "-from [get_clocks a] -to [get_nets u/q]", [_U], [_V], None),
        ("plain.sv", "-through [get_pins u/q]", [], [_U, _V], None),
        ("plain.sv", "-to [get_pins u/q_reg/D]", [_U], [_V], None),
        ("array.sv", "-to [get_pins {u[1]/q_reg/D}]", [_E[1]], [_E[0], _E[2]], None),
        ("plain.sv", "-from [get_clocks a] -to [get_pins u/q_reg/D]", [_U], [_V], None),
        ("plain.sv", "-from [get_cells u/a_q_reg]", [_U], [_V], None),
    ],
    ids=[
        "to-pin",
        "to-element-pin",
        "to-all-elements-pin",
        "joint-to-pin",
        "joint-to-element-pin",
        "joint-to-all-elements-pin",
        "from-input-pin",
        "joint-from-input-pin",
        "from-clock-pin",
        "to-net",
        "joint-to-net",
        "through-pin",
        "to-data-pin",
        "to-element-data-pin",
        "joint-to-data-pin",
        "from-cell",
    ],
)
def test_hierarchical_pin(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    line: str,
    waived: list[str],
    listed: list[str],
    noted: tuple[str, str] | None,
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, design, f"set_false_path {line}\n")
    assert _ends(payload, True) == waived
    assert _ends(payload, False) == listed
    if noted is None:
        assert payload.get("unmatched_names", []) == []
        assert warnings == []
        return
    name, flop = noted
    role = "to" if "-to [get_pins" in line else "from"
    assert payload["unmatched_names"] == [_entry(role, name, flop)]
    option = pin_flop_option(role, flop) if flop else ""
    assert warnings == [_warning(role, name, option)]
    assert unmatched_lines(payload) == warnings


@pytest.mark.parametrize(
    ("design", "lone", "joint"),
    [
        ("plain.sv", "-to [get_pins u/q]", "-from [get_clocks a] -to [get_pins u/q]"),
        ("array.sv", "-to [get_pins {u[1]/q}]", "-from [get_clocks a] -to [get_pins {u[1]/q}]"),
        ("array.sv", "-to [get_pins {u[*]/q}]", "-from [get_clocks a] -to [get_pins {u[*]/q}]"),
        ("plain.sv", "-from [get_pins u/d]", "-from [get_pins u/d] -to [get_clocks b]"),
        ("through.sv", "-to [get_pins u/q]", "-from [get_clocks a] -to [get_pins u/q]"),
        ("input.sv", "-to [get_pins u/d]", "-from [get_clocks a] -to [get_pins u/d]"),
        ("through.sv", "-from [get_pins u/q]", "-from [get_pins u/q] -to [get_clocks b]"),
    ],
    ids=[
        "to-pin",
        "to-element-pin",
        "to-all-elements-pin",
        "from-input-pin",
        "through-design",
        "to-input-pin",
        "from-output-pin",
    ],
)
def test_lone_and_joint_agree(
    tmp_path: Path, fixtures_dir: Path, design: str, lone: str, joint: str
) -> None:
    """One reading for both forms: the same crossings waived and listed, and
    the same note."""
    one, one_warnings = _built(tmp_path / "lone", fixtures_dir, design, f"set_false_path {lone}\n")
    two, two_warnings = _built(
        tmp_path / "joint", fixtures_dir, design, f"set_false_path {joint}\n"
    )
    assert _ends(one, True) == _ends(two, True)
    assert _ends(one, False) == _ends(two, False)
    assert one.get("unmatched_names") == two.get("unmatched_names")
    assert one_warnings == two_warnings


# -- the net reading where a crossing passes the pin ---------------------------


@pytest.mark.parametrize(
    ("line", "waived", "noted"),
    [
        # m -> y passes u/q: -through and the lone -to waive it, as before.
        ("-through [get_pins u/q]", True, False),
        ("-through [get_nets m]", True, False),
        ("-to [get_pins u/q]", True, True),
        # ... and the joint -to now does too (it read y_reg's own net, #324).
        ("-from [get_clocks a] -to [get_pins u/q]", True, True),
        # src's flop launches m: a -from output pin reads its net (no note).
        ("-from [get_pins u/q]", True, False),
        ("-from [get_pins u/q] -to [get_clocks b]", True, False),
        ("-to [get_pins y_reg/D]", True, False),
    ],
)
def test_through_pin_design(
    tmp_path: Path, fixtures_dir: Path, line: str, waived: bool, noted: bool
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "through.sv", f"set_false_path {line}\n")
    assert _ends(payload, True) == (["-"] if waived else [])
    # The flop behind u/q launches the crossing, none captures one: no flop
    # is named for the -to.
    assert payload.get("unmatched_names", []) == ([_entry("to", "u/q")] if noted else [])
    assert warnings == ([_warning("to", "u/q")] if noted else [])


@pytest.mark.parametrize(
    ("line", "waived"),
    [
        ("-to [get_pins u/d]", True),
        # Before #391 the joint -to read the net the capturing flop drives
        # (q0), and waived nothing: now it reads its own net, as alone.
        ("-from [get_clocks a] -to [get_pins u/d]", True),
        ("-to [get_pins u/q]", False),
    ],
)
def test_input_pin_under_to(tmp_path: Path, fixtures_dir: Path, line: str, waived: bool) -> None:
    """``-to [get_pins u/d]``: x crosses on d's net into the flop it feeds,
    so the net reading waives it, alone and joint, and nothing is noted (the
    ``u_sync/d`` idiom). ``u/q`` is noted, naming q_reg/D."""
    payload, warnings = _built(tmp_path, fixtures_dir, "input.sv", f"set_false_path {line}\n")
    assert _ends(payload, True) == (["-"] if waived else [])
    if waived:
        assert payload.get("unmatched_names", []) == []
        assert warnings == []
    else:
        assert payload["unmatched_names"] == [_entry("to", "u/q", "u/q_reg/D")]


# -- RDC ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "rdc", "noted"),
    [
        ("", 1, False),
        ("-to [get_pins u/q]", 1, True),
        # The joint form waived the reset crossing into q_reg (#324).
        ("-from [get_clocks a] -to [get_pins u/q]", 1, True),
        # The cell the note names waives it; so does the net reading of the
        # reset's own input pin.
        ("-to [get_cells u/q_reg]", 0, False),
        ("-to [get_pins u/r]", 0, False),
        ("-from [get_clocks a] -to [get_pins u/r]", 0, False),
    ],
)
def test_reset_crossing(
    tmp_path: Path, fixtures_dir: Path, line: str, rdc: int, noted: bool
) -> None:
    """q_reg captures r through its reset: the note names its cell, since its
    data pin would not cover a crossing into the reset (#316)."""
    sdc = f"set_false_path {line}\n" if line else ""
    payload, warnings = _built(tmp_path, fixtures_dir, "reset.sv", sdc)
    assert len(payload.get("rdc_crossings", [])) == rdc
    entry = _entry("to", "u/q", "u/q_reg")
    assert payload.get("unmatched_names", []) == ([entry] if noted else [])
    assert warnings == ([_warning("to", "u/q", "-to [get_cells u/q_reg]")] if noted else [])


# -- fixture SDC files (the parity sets) -----------------------------------------


def test_single_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "plain.sv", "", "single.sdc")
    assert _ends(payload, True) == []
    assert payload["unmatched_names"] == [
        _entry("to", "u/q", "u/q_reg/D"),
        _entry("from", "v/d", "v/a_q_reg", 4),
    ]
    assert warnings == [
        _warning("to", "u/q", "-to [get_pins u/q_reg/D]"),
        _warning("from", "v/d", "-from [get_cells v/a_q_reg]", 4),
    ]


def test_joint_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "plain.sv", "", "joint.sdc")
    assert _ends(payload, True) == []
    assert [(r["name"], r["role"]) for r in payload["unmatched_names"]] == [
        ("u/q", "to"),
        ("v/d", "from"),
    ]
    assert len(warnings) == 2


def test_array_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    """Only the data pin of line 5 waives (u[2]); lines 3 and 4 are noted."""
    payload, warnings = _built(tmp_path, fixtures_dir, "array.sv", "", "array.sdc")
    assert _ends(payload, True) == [_E[2]]
    assert payload["unmatched_names"] == [
        _entry("to", "u[*]/q", "u[*]/q_reg/D", 4),
        _entry("to", "u[1]/q", "u[1]/q_reg/D"),
    ]
    assert warnings == [
        _warning("to", "u[*]/q", "-to [get_pins {u[*]/q_reg/D}]", 4),
        _warning("to", "u[1]/q", "-to [get_pins {u[1]/q_reg/D}]"),
    ]


@pytest.mark.parametrize(
    ("line", "waived"),
    [
        ("-to [get_pins u/q_reg/D]", [_U]),
        ("-from [get_clocks a] -to [get_pins u/q_reg/D]", [_U]),
        ("-from [get_cells u/a_q_reg]", [_U]),
        ("-from [get_cells u/a_q_reg] -to [get_clocks b]", [_U]),
    ],
)
def test_the_named_flop_waives(
    tmp_path: Path, fixtures_dir: Path, line: str, waived: list[str]
) -> None:
    """The object a note names waives the crossing the pin did not."""
    payload, warnings = _built(tmp_path, fixtures_dir, "plain.sv", f"set_false_path {line}\n")
    assert _ends(payload, True) == waived
    assert warnings == []


# -- the text ------------------------------------------------------------------


def test_last_in_the_source_order() -> None:
    assert UNMATCHED_SOURCES[-1] == _PIN


def test_cdc_note() -> None:
    payload = {
        "unmatched_names": [
            _entry("from", "u/ca"),
            _entry("to", "u/q", "u/q_reg/D"),
            _entry("to", "u[1]/q", "u[1]/q_reg"),
        ]
    }
    assert _cdc_unmatched_note(payload) == (
        "note: set_false_path object matches a pin of a hierarchical instance, which is no "
        "path startpoint or endpoint, so it is read as a point on the path, not as the "
        "flop behind it: u/ca (-from input pin, c.sdc:3), "
        "u/q (-to output pin, c.sdc:3; name -to [get_pins u/q_reg/D]), "
        "u[1]/q (-to output pin, c.sdc:3; name -to [get_cells {u[1]/q_reg}])."
    )


def test_query_cdc_and_rdc_say_it(tmp_path: Path, fixtures_dir: Path) -> None:
    root = tmp_path / "p"
    root.mkdir()
    shutil.copy(fixtures_dir / _DIR / "plain.sv", root / "plain.sv")
    shutil.copy(fixtures_dir / _DIR / "joint.sdc", root / "c.sdc")
    assert CliRunner().invoke(main, ["build", str(root)]).exit_code == 0
    db = str(default_db_path(root))
    for command in ("cdc", "rdc"):
        result = CliRunner().invoke(main, ["query", command, "--db", db])
        assert result.exit_code == 0, result.output
        notes = [line for line in result.output.splitlines() if line.startswith("note:")]
        assert notes == [
            "note: set_false_path object matches a pin of a hierarchical instance, which is "
            "no path startpoint or endpoint, so it is read as a point on the path, not as the "
            "flop behind it: u/q (-to output pin, c.sdc:3; name -to [get_pins u/q_reg/D]), "
            "v/d (-from input pin, c.sdc:4; name -from [get_cells v/a_q_reg])."
        ]


@pytest.mark.parametrize(
    ("role", "query", "pattern", "kind", "direction", "want"),
    [
        ("to", "pins", "u/q", NodeKind.PORT, "output", "output"),
        ("from", "pins", "u/d", NodeKind.PORT, "input", "input"),
        ("to", "pins", "{u[1]/q}", NodeKind.PORT, "out", "output"),
        ("to", "pins", "u:1:q", NodeKind.PORT, "buffer", "output"),
        ("to", "pins", "u/io", NodeKind.PORT, "inout", "inout"),
        ("to", "pins", "u/x", NodeKind.PORT, None, "inout"),
        # Since #515 in a -through too.
        ("through", "pins", "u/q", NodeKind.PORT, "output", "output"),
        # Not a hierarchical pin: a net, a register pin's signal, a
        # top-level name, or no port.
        ("to", "nets", "u/q", NodeKind.PORT, "output", ""),
        ("to", "registers", "u/q_reg/D", NodeKind.PORT, "output", ""),
        ("to", "pins", "q", NodeKind.PORT, "output", ""),
        ("to", "pins", "u/s", NodeKind.SIGNAL, None, ""),
    ],
)
def test_hier_pin(
    role: str, query: str, pattern: str, kind: NodeKind, direction: str | None, want: str
) -> None:
    assert hier_pin(role, query, pattern, kind, direction) == want
