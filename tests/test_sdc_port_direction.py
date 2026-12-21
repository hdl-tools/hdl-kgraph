"""A joint ``set_false_path`` ``get_ports`` object of the wrong direction (#342).

A ``-from`` output port names no path startpoint, and a ``-to`` input port no
path endpoint: a timing tool warns and ignores either. #314's joint matcher
read a ``-from`` output port's net as "the net the launching register drives",
so ``-from [get_ports qb] -to [get_clocks a]`` silently waived every crossing
launched by the flop that drives ``qb``, in the CDC report and the RDC view.
With several options, such a match is now left out of its option, like a
``-to`` port (#324), and each is noted: a ``sdc_port_direction`` entry of
``unmatched_names`` and a build warning (a ``-to`` input port matched nothing
already, but said nothing). The other objects of the option still match. A
single-option false path keeps the net reading, and ``-from`` input ports,
Q pins, cells, nets, ``-to`` output ports and ``-through`` ports are read as
before. NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.graph.clocks import UNMATCHED_SOURCES, misdirected_port
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_port_direction"

#: The crossings of ports.sv, as ``(net, launch, capture)``.
_AB = ("a_q", "ca", "cb")  # into qb_reg, the flop that drives the port qb
_QA = ("qb", "cb", "ca")  # launched from qb_reg, into y
_ALL = [_AB, _QA]

_FROM = (
    "matches an output port, which is no path startpoint; "
    "as in a timing tool, that match waives nothing"
)
_TO = (
    "matches an input port, which is no path endpoint; "
    "as in a timing tool, that match waives nothing"
)


def _built(
    root: Path, fixtures_dir: Path, sv: str, sdc: str, sdc_name: str = "clocks.sdc"
) -> tuple[dict[str, Any], list[str]]:
    """The clock payload and false-path warnings of *sv* with *sdc_name*
    plus *sdc*, checked NetworkX == stored == SQL."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / sv, root / sv)
    text = (fixtures_dir / _DIR / sdc_name).read_text()
    (root / "c.sdc").write_text(text + sdc)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "set_false_path" in w]


def _listed(payload: dict[str, Any]) -> list[tuple[str, str, str]]:
    """``(net, launch, capture)`` of the listed suspects, sorted."""
    return sorted(
        (e["signal_name"], e["driver_domain"], e["reader_domain"])
        for e in payload["cdc_suspects"]
        if not e.get("declared_safe")
    )


def _said(payload: dict[str, Any]) -> list[tuple[str, str, str]]:
    """``(source, name, role)`` of each ``unmatched_names`` entry."""
    return [
        (r["source"], r["name"], str(r.get("role", ""))) for r in payload.get("unmatched_names", [])
    ]


def _warning(role: str, name: str, line: int = 3) -> str:
    return f"SDC set_false_path -{role} object {name!r} (c.sdc:{line}) " + (
        _FROM if role == "from" else _TO
    )


_PD = "sdc_port_direction"


@pytest.mark.parametrize(
    ("options", "listed", "said"),
    [
        ("", _ALL, []),
        # A -from output port is no startpoint: qb -> y stays listed.
        ("-from [get_ports qb] -to [get_clocks a]", _ALL, [(_PD, "qb", "from")]),
        ("-from [get_ports qb] -to [get_pins y_reg/D]", _ALL, [(_PD, "qb", "from")]),
        ("-from [get_ports qb] -to [get_cells y_reg]", _ALL, [(_PD, "qb", "from")]),
        ("-from [get_ports qb] -through [get_nets qb]", _ALL, [(_PD, "qb", "from")]),
        # A bare -from name is a get_ports object.
        ("-from qb -to [get_clocks a]", _ALL, [(_PD, "qb", "from")]),
        # a_q's own output port: its crossing into qb_reg stays listed.
        ("-from [get_ports po] -to [get_clocks b]", _ALL, [(_PD, "po", "from")]),
        # The other -from objects of the option still match.
        (
            "-from [list [get_clocks b] [get_ports qb]] -to [get_clocks a]",
            [_AB],
            [(_PD, "qb", "from")],
        ),
        (
            "-from [list [get_pins qb_reg/Q] [get_ports qb]] -to [get_clocks a]",
            [_AB],
            [(_PD, "qb", "from")],
        ),
        # A -to input port is no endpoint: it matched nothing, now it is said.
        ("-from [get_clocks a] -to [get_ports d]", _ALL, [(_PD, "d", "to")]),
        ("-from [get_ports qb] -to [get_ports d]", _ALL, [(_PD, "d", "to"), (_PD, "qb", "from")]),
        # A half whose only -from is misdirected matches nothing: said once,
        # not also as a half false path.
        ("-setup -from [get_ports qb] -to [get_clocks a]", _ALL, [(_PD, "qb", "from")]),
        # Unchanged: a -from input port matches no launch, and says nothing.
        ("-from [get_ports d] -to [get_clocks b]", _ALL, []),
        # Unchanged: the flop that drives qb, by Q pin, cell or net.
        ("-from [get_pins qb_reg/Q] -to [get_clocks a]", [_AB], []),
        ("-from [get_cells qb_reg] -to [get_clocks a]", [_AB], []),
        ("-from [get_nets qb] -to [get_clocks a]", [_AB], []),
        # Unchanged: a -to output port is an endpoint (#324), a -through port
        # is read as its net.
        ("-from [get_clocks a] -to [get_ports qb]", _ALL, []),
        ("-through [get_ports qb] -to [get_clocks a]", [_AB], []),
        # Unchanged: one option, the crossings on the port's net (qb -> y).
        ("-from [get_ports qb]", [_AB], []),
        ("-to [get_ports d]", _ALL, []),
    ],
    ids=[
        "none",
        "from-output-to-clock",
        "from-output-to-pin",
        "from-output-to-cell",
        "from-output-through-net",
        "from-bare-name",
        "from-other-output",
        "from-output-or-clock",
        "from-output-or-q-pin",
        "to-input",
        "from-output-to-input",
        "half",
        "from-input",
        "from-q-pin",
        "from-cell",
        "from-net",
        "to-output",
        "through-port",
        "lone-from-output",
        "lone-to-input",
    ],
)
def test_port_direction_cdc(
    tmp_path: Path,
    fixtures_dir: Path,
    options: str,
    listed: list[tuple[str, str, str]],
    said: list[tuple[str, str, str]],
) -> None:
    sdc = f"set_false_path {options}\n" if options else ""
    payload, warnings = _built(tmp_path, fixtures_dir, "ports.sv", sdc)
    assert _listed(payload) == sorted(listed)
    assert _said(payload) == said
    assert warnings == [_warning(role, name) for _s, name, role in said]


def test_entry_keys(tmp_path: Path, fixtures_dir: Path) -> None:
    sdc = "set_false_path -from [get_ports qb] -to [get_clocks a]\n"
    payload, _w = _built(tmp_path, fixtures_dir, "ports.sv", sdc)
    assert payload["unmatched_names"] == [
        {"source": _PD, "name": "qb", "file": "c.sdc", "line": 3, "role": "from"}
    ]
    assert payload["unmatched_name_count"] == 1


def test_last_in_the_source_order(tmp_path: Path, fixtures_dir: Path) -> None:
    # After a set_false_path miss (and every other source).
    sdc = "set_false_path -from [get_ports qb] -to [get_pins nosuch_reg/D]\n"
    payload, warnings = _built(tmp_path, fixtures_dir, "ports.sv", sdc)
    assert UNMATCHED_SOURCES[-1] == _PD
    assert _said(payload) == [("set_false_path", "nosuch_reg/D", ""), (_PD, "qb", "from")]
    assert warnings[-1] == _warning("from", "qb")


def test_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    # Lines 4 and 6 waive nothing and are said; the Q pin waives qb -> y.
    payload, warnings = _built(tmp_path, fixtures_dir, "ports.sv", "", "joint.sdc")
    assert _listed(payload) == [_AB]
    assert _said(payload) == [(_PD, "d", "to"), (_PD, "qb", "from")]
    assert warnings == [_warning("to", "d", 6), _warning("from", "qb", 4)]


_RB = [("ca", "cb")]


@pytest.mark.parametrize(
    ("options", "rdc", "said"),
    [
        ("", _RB, []),
        ("-from [get_ports r] -to [get_cells qb_reg]", _RB, [(_PD, "r", "from")]),
        ("-from [get_ports r] -to [get_clocks b]", _RB, [(_PD, "r", "from")]),
        # Unchanged: the launcher by its Q pin, and a single option.
        ("-from [get_pins r_reg/Q] -to [get_clocks b]", [], []),
        ("-from [get_ports r]", [], []),
    ],
    ids=["none", "from-output-to-cell", "from-output-to-clock", "from-q-pin", "lone-from-output"],
)
def test_port_direction_rdc(
    tmp_path: Path,
    fixtures_dir: Path,
    options: str,
    rdc: list[tuple[str, str]],
    said: list[tuple[str, str, str]],
) -> None:
    sdc = f"set_false_path {options}\n" if options else ""
    payload, warnings = _built(tmp_path, fixtures_dir, "rdc.sv", sdc, "rclocks.sdc")
    assert [
        (e["launch_domains"][0], e["reset_domains"][0]) for e in payload.get("rdc_crossings", [])
    ] == rdc
    assert payload.get("rdc_suppressed_count", 0) == (0 if rdc else 1)
    assert _said(payload) == said
    assert warnings == [_warning(role, name) for _s, name, role in said]


def test_rdc_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "rdc.sv", "", "rdc.sdc")
    assert len(payload["rdc_crossings"]) == 1
    assert warnings == [_warning("from", "r", 4)]


def test_query_note(tmp_path: Path, fixtures_dir: Path) -> None:
    root = tmp_path / "r"
    root.mkdir()
    shutil.copy(fixtures_dir / _DIR / "ports.sv", root / "ports.sv")
    shutil.copy(fixtures_dir / _DIR / "joint.sdc", root / "c.sdc")
    assert CliRunner().invoke(main, ["build", str(root)]).exit_code == 0
    db = str(default_db_path(root))
    for command in ("cdc", "rdc"):
        result = CliRunner().invoke(main, ["query", command, "--db", db])
        assert result.exit_code == 0, result.output
        notes = [line for line in result.output.splitlines() if line.startswith("note:")]
        assert notes == [
            "note: set_false_path get_ports object of the wrong direction (a -from output "
            "port or a -to input port), so that match waives nothing: d (-to, c.sdc:6), "
            "qb (-from, c.sdc:4)."
        ]


@pytest.mark.parametrize(
    ("role", "direction", "wrong"),
    [
        ("from", "output", True),
        ("from", "out", True),  # VHDL
        ("from", "buffer", True),  # VHDL
        ("from", "OUTPUT", True),
        ("from", "input", False),
        ("from", "inout", False),
        ("from", None, False),
        ("to", "input", True),
        ("to", "in", True),  # VHDL
        ("to", "output", False),
        ("to", "inout", False),
        ("to", "", False),
        ("through", "output", False),
        ("through", "input", False),
    ],
)
def test_misdirected_port(role: str, direction: str | None, wrong: bool) -> None:
    assert misdirected_port(role, direction) is wrong
