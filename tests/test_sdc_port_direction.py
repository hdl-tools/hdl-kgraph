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
``-through`` ports are read as before. NetworkX == stored == SQL.

A single-option false path (#347): a ``-from`` output port that is a
top-level port (of a configured or inferred top) is dropped and noted the
same way, and so is a sub-module port bound to it (#294's reading), with the
net any other match shares with it.
A sub-module port keeps the block-level net reading (#271, #294), and so does
a lone ``-to`` input port.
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
        "lone-from-bare-name",
        "lone-from-output-glob",
        "lone-from-output-half",
        "lone-from-output-one-edge",
        "lone-from-output-or-clock",
        "lone-from-input",
        "lone-to-input",
        "lone-to-output",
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
        # Unchanged: the launcher by its Q pin.
        ("-from [get_pins r_reg/Q] -to [get_clocks b]", [], []),
        # Alone too (#347): the output port r is no startpoint.
        ("-from [get_ports r]", _RB, [(_PD, "r", "from")]),
        # Unchanged: the launcher's net, alone.
        ("-from [get_nets r]", [], []),
    ],
    ids=[
        "none",
        "from-output-to-cell",
        "from-output-to-clock",
        "from-q-pin",
        "lone-from-output",
        "lone-from-net",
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
    ],
    ids=["none", "lone-from-output", "configured-top", "sub-module-only", "pin"],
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
