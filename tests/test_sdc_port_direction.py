"""A joint ``set_false_path`` ``get_ports`` object of the wrong direction (#342).

A ``-from`` output port names no path startpoint, and a ``-to`` input port no
path endpoint: a timing tool warns and ignores either. #314's joint matcher
read a ``-from`` output port's net as "the net the launching register drives",
so ``-from [get_ports qb] -to [get_clocks a]`` silently waived every crossing
launched by the flop that drives ``qb``, in the CDC report and the RDC view.
With several options, such a match is now left out of its option, like a
``-to`` port (#324), and each is noted: a ``sdc_port_direction`` entry of
``unmatched_names`` and a build warning (a ``-to`` input port matched nothing
already, but said nothing). The other objects of the option still match.
``-from`` input ports, Q pins, cells, nets, ``-to`` output ports and
``-through`` input ports are read as before. NetworkX == stored == SQL.

A single-option false path (#347): a ``-from`` output port that is a
top-level port (of a configured or inferred top) is dropped and noted the
same way, and so is a sub-module port bound to it (#294's reading), with the
net any other match shares with it.
A sub-module port keeps the block-level net reading (#271, #294), and so does
a lone ``-to`` input port.

A ``-through`` output port (#348): a path through it ends there, so no path
between two flops passes through it (a timing tool times ``qb_reg/Q ->
y_reg/D`` through the net, not the port object). #314's joint matcher read it
as its net, so ``-through [get_ports qb] -to [get_pins y_reg/D]`` silently
waived the crossing launched by the flop behind the port. It is now noted and
waives nothing, joint, or alone (a top-level port, as a ``-from`` one, #347);
only that match is left out, not a ``get_nets`` object of the same name.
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
_THROUGH = (
    "matches an output port, through which no path between two flops "
    "passes; as in a timing tool, that match waives nothing"
)
_MISS = {"from": _FROM, "through": _THROUGH, "to": _TO}


def _built(
    root: Path,
    fixtures_dir: Path,
    sv: str,
    sdc: str,
    sdc_name: str = "clocks.sdc",
    tops: tuple[str, ...] = (),
) -> tuple[dict[str, Any], list[str]]:
    """The clock payload and false-path warnings of *sv* with *sdc_name*
    plus *sdc* (and the configured *tops*), checked NetworkX == stored ==
    SQL."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / sv, root / sv)
    text = (fixtures_dir / _DIR / sdc_name).read_text()
    (root / "c.sdc").write_text(text + sdc)
    report = run_build(root, options=BuildOptions(top=list(tops)))
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph, tops)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn, tops) == payload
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
    return f"SDC set_false_path -{role} object {name!r} (c.sdc:{line}) " + _MISS[role]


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
        # Unchanged: a -to output port is an endpoint (#324).
        ("-from [get_clocks a] -to [get_ports qb]", _ALL, []),
        # #348: no flop-to-flop path passes through the output port qb, so
        # qb_reg -> y (launched behind it) stays listed. Was waived, unsaid;
        # this row pinned that reading before #348.
        ("-through [get_ports qb] -to [get_clocks a]", _ALL, [(_PD, "qb", "through")]),
        (
            "-from [get_clocks b] -through [get_ports qb] -to [get_clocks a]",
            _ALL,
            [(_PD, "qb", "through")],
        ),
        ("-through [get_ports qb] -to [get_pins y_reg/D]", _ALL, [(_PD, "qb", "through")]),
        ("-through [get_ports qb] -to [get_cells y_reg]", _ALL, [(_PD, "qb", "through")]),
        ("-through qb -to [get_clocks a]", _ALL, [(_PD, "qb", "through")]),
        # a_q's own output port po: a_q -> qb_reg stays listed.
        ("-through [get_ports po] -to [get_clocks b]", _ALL, [(_PD, "po", "through")]),
        ("-setup -through [get_ports qb] -to [get_clocks a]", _ALL, [(_PD, "qb", "through")]),
        # Only the port match is left out: a net of the same name still
        # waives (the -from twin was dropped with the port before #348).
        (
            "-through [list [get_ports qb] [get_nets qb]] -to [get_clocks a]",
            [_AB],
            [(_PD, "qb", "through")],
        ),
        (
            "-from [list [get_ports qb] [get_nets qb]] -to [get_clocks a]",
            [_AB],
            [(_PD, "qb", "from")],
        ),
        # Unchanged: the net and the Q pin behind the port, and a -through
        # input port (its net; on no crossing here).
        ("-through [get_nets qb] -to [get_pins y_reg/D]", [_AB], []),
        ("-through [get_pins qb_reg/Q] -to [get_pins y_reg/D]", [_AB], []),
        ("-through [get_nets qb] -to [get_clocks a]", [_AB], []),
        ("-through [get_ports d] -to [get_clocks b]", _ALL, []),
        # Alone too (#347), the top-level output port qb is no startpoint:
        # qb -> y stays listed, said once (not also as a half false path).
        ("-from [get_ports qb]", _ALL, [(_PD, "qb", "from")]),
        ("-from qb", _ALL, [(_PD, "qb", "from")]),
        ("-from [get_ports {qb y}]", _ALL, [(_PD, "qb", "from"), (_PD, "y", "from")]),
        ("-setup -from [get_ports qb]", _ALL, [(_PD, "qb", "from")]),
        ("-fall_from [get_ports qb]", _ALL, [(_PD, "qb", "from")]),
        # The clock of the option is still read: clock-level, it leaves the
        # unsynchronized qb -> y listed (declared_async, #276).
        ("-from [list [get_clocks b] [get_ports qb]]", _ALL, [(_PD, "qb", "from")]),
        # Unchanged: a lone -from input port, and a lone -to input port (the
        # net reading of #271 / #294).
        ("-from [get_ports d]", _ALL, []),
        ("-to [get_ports d]", _ALL, []),
        # Unchanged: a lone -to output port waives the crossings on its net.
        ("-to [get_ports qb]", [_AB], []),
        # #348: alone too, no flop-to-flop path passes through the top-level
        # output port qb (or po): their crossings stay listed.
        ("-through [get_ports qb]", _ALL, [(_PD, "qb", "through")]),
        ("-through [get_ports po]", _ALL, [(_PD, "po", "through")]),
        ("-through [get_ports {qb po}]", _ALL, [(_PD, "po", "through"), (_PD, "qb", "through")]),
        ("-hold -through [get_ports qb]", _ALL, [(_PD, "qb", "through")]),
        # Unchanged: a lone -through net, and a lone -through input port.
        ("-through [get_nets qb]", [_AB], []),
        ("-through [get_ports d]", _ALL, []),
        # #368: a lone dropped get_ports match in [list ...] must not drop a
        # same-name get_nets object in the same option.
        ("-from [get_nets qb]", [_AB], []),
        ("-from [list [get_ports qb] [get_nets qb]]", [_AB], [(_PD, "qb", "from")]),
        ("-through [list [get_ports qb] [get_nets qb]]", [_AB], [(_PD, "qb", "through")]),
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
        "through-output-to-clock",
        "through-output-from-clock",
        "through-output-to-pin",
        "through-output-to-cell",
        "through-bare-name",
        "through-other-output",
        "through-output-half",
        "through-output-or-net",
        "from-output-or-net",
        "through-net",
        "through-q-pin",
        "through-net-to-clock",
        "through-input",
        "lone-from-output",
        "lone-from-bare-name",
        "lone-from-output-glob",
        "lone-from-output-half",
        "lone-from-output-one-edge",
        "lone-from-output-or-clock",
        "lone-from-input",
        "lone-to-input",
        "lone-to-output",
        "lone-through-output",
        "lone-through-other-output",
        "lone-through-output-glob",
        "lone-through-output-half",
        "lone-through-net",
        "lone-through-input",
        "lone-from-net",
        "lone-from-output-or-net",
        "lone-through-output-or-net",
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
    # Only the hierarchical-pin notes (#391) follow it.
    assert UNMATCHED_SOURCES[-2:] == (_PD, "sdc_pin_direction")
    assert _said(payload) == [("set_false_path", "nosuch_reg/D", ""), (_PD, "qb", "from")]
    assert warnings[-1] == _warning("from", "qb")


def test_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    # Lines 4 and 6 waive nothing and are said; the Q pin waives qb -> y.
    payload, warnings = _built(tmp_path, fixtures_dir, "ports.sv", "", "joint.sdc")
    assert _listed(payload) == [_AB]
    assert _said(payload) == [(_PD, "d", "to"), (_PD, "qb", "from")]
    assert warnings == [_warning("to", "d", 6), _warning("from", "qb", 4)]


def test_through_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    # #348: lines 5, 6 and 8 waive nothing and are said; line 10 (an input
    # port) is read as its net.
    payload, warnings = _built(tmp_path, fixtures_dir, "ports.sv", "", "through.sdc")
    assert _listed(payload) == _ALL
    assert payload["unmatched_names"] == [
        {"source": _PD, "name": name, "file": "c.sdc", "line": line, "role": "through"}
        for name, line in (("po", 8), ("qb", 5), ("qb", 6))
    ]
    assert warnings == [
        _warning("through", "po", 8),
        _warning("through", "qb", 5),
        _warning("through", "qb", 6),
    ]


def test_lone_list_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    # #368: a lone dropped get_ports match in [list ...] leaves a same-name
    # get_nets object intact, waiving qb -> y while still noting the
    # misdirected port matches.
    payload, warnings = _built(tmp_path, fixtures_dir, "ports.sv", "", "lone_list.sdc")
    assert _listed(payload) == [_AB]
    assert payload["unmatched_names"] == [
        {"source": _PD, "name": "qb", "file": "c.sdc", "line": 5, "role": "from"},
        {"source": _PD, "name": "qb", "file": "c.sdc", "line": 6, "role": "through"},
    ]
    assert warnings == [_warning("from", "qb", 5), _warning("through", "qb", 6)]


def test_lone_two_commands_unchanged(tmp_path: Path, fixtures_dir: Path) -> None:
    # #368 boundary: separate get_ports and get_nets commands waive qb -> y
    # and note the port match.
    sdc = "set_false_path -from [get_ports qb]\nset_false_path -from [get_nets qb]\n"
    payload, warnings = _built(tmp_path, fixtures_dir, "ports.sv", sdc)
    assert _listed(payload) == [_AB]
    assert _said(payload) == [(_PD, "qb", "from")]
    assert warnings == [_warning("from", "qb", 3)]


_RB = [("ca", "cb")]


@pytest.mark.parametrize(
    ("options", "rdc", "said"),
    [
        ("", _RB, []),
        ("-from [get_ports r] -to [get_cells qb_reg]", _RB, [(_PD, "r", "from")]),
        ("-from [get_ports r] -to [get_clocks b]", _RB, [(_PD, "r", "from")]),
        # Unchanged: the launcher by its Q pin.
        ("-from [get_pins r_reg/Q] -to [get_clocks b]", [], []),
        # Alone too (#347): the output port r is no startpoint.
        ("-from [get_ports r]", _RB, [(_PD, "r", "from")]),
        # Unchanged: the launcher's net, alone.
        ("-from [get_nets r]", [], []),
        # #348: the reset crossing is on the net r, not through the output
        # port r: it stays listed, joint or alone.
        ("-through [get_ports r] -to [get_cells qb_reg]", _RB, [(_PD, "r", "through")]),
        ("-through [get_ports r]", _RB, [(_PD, "r", "through")]),
        # Unchanged: the net r.
        ("-through [get_nets r] -to [get_cells qb_reg]", [], []),
        # #368: lone [list [get_ports r] [get_nets r]] still waives RDC via the net.
        ("-from [list [get_ports r] [get_nets r]]", [], [(_PD, "r", "from")]),
        ("-through [list [get_ports r] [get_nets r]]", [], [(_PD, "r", "through")]),
    ],
    ids=[
        "none",
        "from-output-to-cell",
        "from-output-to-clock",
        "from-q-pin",
        "lone-from-output",
        "lone-from-net",
        "through-output-to-cell",
        "lone-through-output",
        "through-net-to-cell",
        "lone-from-output-or-net",
        "lone-through-output-or-net",
    ],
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


def test_rdc_through_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "rdc.sv", "", "rthrough.sdc")
    assert len(payload["rdc_crossings"]) == 1
    assert _said(payload) == [(_PD, "r", "through"), (_PD, "r", "through")]
    assert warnings == [_warning("through", "r", 5), _warning("through", "r", 6)]


def test_rdc_lone_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "rdc.sv", "", "rlone.sdc")
    assert len(payload["rdc_crossings"]) == 1
    assert _said(payload) == [(_PD, "r", "from")]
    assert warnings == [_warning("from", "r", 5)]


# -- #347: hier.sv, a lone -from get_ports object and sub-module ports --------

#: The crossings of hier.sv, as ``(net, launch, capture)``: a_q into u_b and
#: u_s (one net, two captures), u_b's qb (the top-level port's net) into y,
#: u_s's qb (s) into z.
_HI = [("i", "ca", "cb"), ("i", "ca", "cb")]
_HQB = ("qb", "cb", "ca")  # htop.qb
_HS = ("qb", "cb", "ca")  # side.qb, on s
_WAIVER = (
    "SDC set_false_path object 'qb' (c.sdc:3): get_ports matches a top-level port and "
    "also a port of side; only the sub-module match waives 1 crossing (qb), not the "
    "top-level port (if intended, name it with get_pins <instance>/qb)"
)


def _ids(payload: dict[str, Any]) -> list[str]:
    """The signal ids of the listed suspects, sorted."""
    return sorted(
        str(e["signal_id"]).split("::")[-1]
        for e in payload["cdc_suspects"]
        if not e.get("declared_safe")
    )


@pytest.mark.parametrize(
    ("options", "tops", "listed", "said", "warned"),
    [
        ("", (), ["port:htop.qb", "port:side.i", "port:side.i", "port:side.qb"], [], []),
        # The top-level port qb and u_b's port qb on its net are no
        # startpoint: htop.qb -> y stays listed. side's port qb, a sub-module
        # port, still waives s -> z (#294 says so).
        (
            "-from [get_ports qb]",
            (),
            ["port:htop.qb", "port:side.i", "port:side.i"],
            [("sdc_port_waiver", "qb", ""), (_PD, "qb", "from")],
            [_WAIVER, _warning("from", "qb")],
        ),
        # With side a configured top, its port qb is top-level too.
        (
            "-from [get_ports qb]",
            ("htop", "side"),
            ["port:htop.qb", "port:side.i", "port:side.i", "port:side.qb"],
            [(_PD, "qb", "from")],
            [_warning("from", "qb")],
        ),
        # #348: a lone -through reads the same way: the top-level port qb
        # (and u_b's on its net) waives nothing, side's port qb still
        # waives s -> z (#294).
        (
            "-through [get_ports qb]",
            (),
            ["port:htop.qb", "port:side.i", "port:side.i"],
            [("sdc_port_waiver", "qb", ""), (_PD, "qb", "through")],
            [_WAIVER, _warning("through", "qb")],
        ),
        (
            "-through [get_ports qb]",
            ("htop", "side"),
            ["port:htop.qb", "port:side.i", "port:side.i", "port:side.qb"],
            [(_PD, "qb", "through")],
            [_warning("through", "qb")],
        ),
        # Joint, every output port match is left out, sub-module ones too
        # (as a joint -from, #342).
        (
            "-through [get_ports qb] -to [get_clocks a]",
            (),
            ["port:htop.qb", "port:side.i", "port:side.i", "port:side.qb"],
            [(_PD, "qb", "through")],
            [_warning("through", "qb")],
        ),
        # Unchanged: sub-module ports only (#271), as their nets.
        (
            "-to [get_ports i]",
            (),
            ["port:htop.qb", "port:side.qb"],
            [("sdc_port", "i", "")],
            [
                "SDC set_false_path object 'i' (c.sdc:3): get_ports matches no top-level "
                "port, only ports of side, sub; the false path is applied to it"
            ],
        ),
        # Unchanged: u_b's pin, the net it shares with the top-level port.
        (
            "-from [get_pins u_b/qb]",
            (),
            ["port:side.i", "port:side.i", "port:side.qb"],
            [],
            [],
        ),
        # #368: a lone [list [get_ports qb] [get_nets -hierarchical qb]] keeps
        # get_nets qb (waiving htop.qb -> y and side.qb -> z), while still noting the
        # misdirected top-level port match.
        (
            "-from [list [get_ports qb] [get_nets -hierarchical qb]]",
            (),
            ["port:side.i", "port:side.i"],
            [(_PD, "qb", "from")],
            [_warning("from", "qb")],
        ),
    ],
    ids=[
        "none",
        "lone-from-output",
        "configured-top",
        "lone-through-output",
        "lone-through-configured-top",
        "through-output-to-clock",
        "sub-module-only",
        "pin",
        "lone-from-output-or-net",
    ],
)
def test_lone_port_hierarchy(
    tmp_path: Path,
    fixtures_dir: Path,
    options: str,
    tops: tuple[str, ...],
    listed: list[str],
    said: list[tuple[str, str, str]],
    warned: list[str],
) -> None:
    sdc = f"set_false_path {options}\n" if options else ""
    payload, warnings = _built(tmp_path, fixtures_dir, "hier.sv", sdc, tops=tops)
    assert _ids(payload) == listed
    assert sorted(_listed(payload)) == sorted(
        {"port:htop.qb": _HQB, "port:side.qb": _HS, "port:side.i": _HI[0]}[i] for i in listed
    )
    assert _said(payload) == said
    assert warnings == warned


def test_hier_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    # Line 5 waives only s -> z (through side's port); line 7 is read as before.
    payload, warnings = _built(tmp_path, fixtures_dir, "hier.sv", "", "hier.sdc")
    assert _ids(payload) == ["port:htop.qb", "port:side.i", "port:side.i"]
    assert _said(payload) == [("sdc_port_waiver", "qb", ""), (_PD, "qb", "from")]
    assert warnings == [_WAIVER.replace("c.sdc:3", "c.sdc:5"), _warning("from", "qb", 5)]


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
            "note: set_false_path get_ports object of the wrong direction (a -from or "
            "-through output port or a -to input port), so that match waives nothing: "
            "d (-to, c.sdc:6), qb (-from, c.sdc:4)."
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
        # #348: no flop-to-flop path passes through an output port.
        ("through", "output", True),
        ("through", "out", True),  # VHDL
        ("through", "buffer", True),  # VHDL
        ("through", "input", False),
        ("through", "in", False),
        ("through", "inout", False),
        ("through", None, False),
    ],
)
def test_misdirected_port(role: str, direction: str | None, wrong: bool) -> None:
    assert misdirected_port(role, direction) is wrong


# -- #365: lone -to [get_ports <input>] on a configured top that is also a sub-module


def _sub_top_warning(name: str, tops: str, line: int = 3, plural: bool = False) -> str:
    verb = "tops" if plural else "top"
    rel = "which are also sub-modules" if plural else "which is also a sub-module"
    return (
        f"SDC set_false_path -to object {name!r} (c.sdc:{line}) matches an input port "
        f"of configured {verb} {tops}, {rel}; it is read as its net, waiving crossings on it"
    )


@pytest.mark.parametrize(
    ("options", "tops", "listed", "said", "warned"),
    [
        ("", ("blk",), [("d", "clk_a", "clk_b")], [], []),
        # #365: configured top blk is also instantiated by soc: lone -to on its
        # input port d keeps the net reading (waives d) and warns.
        (
            "-to [get_ports d]",
            ("blk",),
            [],
            [
                {
                    "source": _PD,
                    "name": "d",
                    "file": "c.sdc",
                    "line": 3,
                    "role": "to",
                    "applied": True,
                    "declared_in": ["blk"],
                }
            ],
            [_sub_top_warning("d", "blk")],
        ),
        (
            "-to [get_ports d]",
            ("soc", "blk"),
            [],
            [
                {
                    "source": _PD,
                    "name": "d",
                    "file": "c.sdc",
                    "line": 3,
                    "role": "to",
                    "applied": True,
                    "declared_in": ["blk"],
                }
            ],
            [_sub_top_warning("d", "blk")],
        ),
        # Joint form keeps the #342 drop (d stays listed, plain sdc_port_direction).
        (
            "-from [get_clocks ca] -to [get_ports d]",
            ("blk",),
            [("d", "clk_a", "clk_b")],
            [{"source": _PD, "name": "d", "file": "c.sdc", "line": 3, "role": "to"}],
            [_warning("to", "d")],
        ),
        # No configured top (inferred top soc): keeps #271 sdc_port note.
        (
            "-to [get_ports d]",
            (),
            [],
            [
                {
                    "source": "sdc_port",
                    "name": "d",
                    "file": "c.sdc",
                    "line": 3,
                    "declared_in": ["blk"],
                    "command": "set_false_path",
                }
            ],
            [
                "SDC set_false_path object 'd' (c.sdc:3): get_ports matches no top-level port, "
                "only a port of blk; the false path is applied to it"
            ],
        ),
        # Configured top soc is not instantiated by any other unit: unaffected.
        ("-to [get_ports din]", ("soc",), [("d", "clk_a", "clk_b")], [], []),
    ],
    ids=[
        "none",
        "configured-sub-top",
        "configured-soc-and-blk",
        "joint-still-drops",
        "inferred-top-sdc-port",
        "uninstantiated-configured-top",
    ],
)
def test_lone_to_configured_sub_top(
    tmp_path: Path,
    fixtures_dir: Path,
    options: str,
    tops: tuple[str, ...],
    listed: list[tuple[str, str, str]],
    said: list[dict[str, Any]],
    warned: list[str],
) -> None:
    sdc = f"set_false_path {options}\n" if options else ""
    payload, warnings = _built(
        tmp_path, fixtures_dir, "sub_top.sv", sdc, "sub_top_clocks.sdc", tops=tops
    )
    assert _listed(payload) == listed
    assert payload.get("unmatched_names", []) == said
    assert warnings == warned


def test_lone_to_configured_sub_top_query_note(tmp_path: Path, fixtures_dir: Path) -> None:
    """#365: query cdc and query rdc print the applied -to note separately from
    dropped direction notes."""
    root = tmp_path / "r"
    root.mkdir()
    shutil.copy(fixtures_dir / _DIR / "sub_top.sv", root / "sub_top.sv")
    shutil.copy(fixtures_dir / _DIR / "sub_top.sdc", root / "c.sdc")
    (root / "hdl-kgraph.toml").write_text('[build]\ntop = ["blk"]\n')
    assert CliRunner().invoke(main, ["build", str(root)]).exit_code == 0
    db = str(default_db_path(root))
    for command in ("cdc", "rdc"):
        result = CliRunner().invoke(main, ["query", command, "--db", db])
        assert result.exit_code == 0, result.output
        notes = [line for line in result.output.splitlines() if line.startswith("note:")]
        assert notes == [
            "note: set_false_path -to get_ports object matches an input port of a "
            "configured top that is also a sub-module, so it is read as its net: "
            "d (c.sdc:3; blk)."
        ]


def test_lone_to_multiple_configured_sub_tops(tmp_path: Path) -> None:
    """#365: when two configured tops are both sub-modules with input port d,
    the warning lists both in plural form."""
    (tmp_path / "multi.sv").write_text(
        "module blk_a(input logic clk_b, input logic d, output logic q);\n"
        "  always_ff @(posedge clk_b) q <= d;\n"
        "endmodule\n"
        "module blk_b(input logic clk_b, input logic d, output logic q);\n"
        "  always_ff @(posedge clk_b) q <= d;\n"
        "endmodule\n"
        "module soc(input logic clk_a, input logic clk_b, input logic din,\n"
        "           output logic qa, output logic qb);\n"
        "  logic a_q;\n"
        "  always_ff @(posedge clk_a) a_q <= din;\n"
        "  blk_a u_a(.clk_b(clk_b), .d(a_q), .q(qa));\n"
        "  blk_b u_b(.clk_b(clk_b), .d(a_q), .q(qb));\n"
        "endmodule\n"
    )
    (tmp_path / "c.sdc").write_text(
        "create_clock -name ca -period 10 [get_ports clk_a]\n"
        "create_clock -name cb -period 7 [get_ports clk_b]\n"
        "set_false_path -to [get_ports d]\n"
    )
    report = run_build(tmp_path, options=BuildOptions(top=["blk_a", "blk_b"]))
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph, ("blk_a", "blk_b"))
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn, ("blk_a", "blk_b")) == payload
    assert _listed(payload) == []
    assert payload["unmatched_names"] == [
        {
            "source": _PD,
            "name": "d",
            "file": "c.sdc",
            "line": 3,
            "role": "to",
            "applied": True,
            "declared_in": ["blk_a", "blk_b"],
        }
    ]
    assert [w for w in report.warnings if "set_false_path" in w] == [
        _sub_top_warning("d", "blk_a, blk_b", plural=True)
    ]
