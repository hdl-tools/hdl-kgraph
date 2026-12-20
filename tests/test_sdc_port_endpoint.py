"""A joint ``set_false_path`` whose ``-to`` is an output port (#324).

In SDC, ``-to [get_ports qb]`` covers only the paths that end at the port
``qb``. The path from a flop on clock ``a`` to the D pin of the flop that
drives ``qb`` ends at that flop, not at the port, so a false path such as
``-from [get_clocks a] -to [get_ports qb]`` (a common output I/O exception)
waives no flop-to-flop crossing. #314's joint matcher read the port's net as
"a net the capturing register drives" and waived the crossing into
``qb_reg``. A ``get_ports`` object in a joint ``-to`` now matches no
crossing; alone it waives the crossings on its net, as before. A ``-to
[get_nets qb]`` keeps #314's reading (a net its capturing register drives),
a ``-to`` register pin (``qb_reg/D``, #316) still covers the crossing into
the flop, a ``-from`` input port still matches nothing and a ``-from`` Q pin
of the flop that drives a port still names that flop. CDC and RDC alike,
NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_port_endpoint"

#: The crossings of ports.sv, as ``(net, launch, capture)``.
_AB = ("a_q", "ca", "cb")  # into qb_reg, the flop that drives the port qb
_QA = ("qb", "cb", "ca")  # launched from qb_reg, into y
_ALL = [_AB, _QA]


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


@pytest.mark.parametrize(
    ("options", "listed"),
    [
        ("", _ALL),
        # The issue's three commands: they end at the port, not at qb_reg.
        ("-from [get_clocks a] -to [get_ports qb]", _ALL),
        ("-from [get_cells a_q_reg] -to [get_ports qb]", _ALL),
        ("-through [get_nets a_q] -to [get_ports qb]", _ALL),
        # A bare -to name is a get_ports object.
        ("-from [get_clocks a] -to qb", _ALL),
        # A -to port that a_q drives: a_q -> po is no crossing.
        ("-from [get_clocks a] -to [get_ports po]", _ALL),
        # A -to register pin is the flop's end (#316): still waived.
        ("-from [get_clocks a] -to [get_pins qb_reg/D]", [_QA]),
        ("-from [get_clocks a] -to [get_cells qb_reg]", [_QA]),
        # The other -to objects of the option still match.
        ("-from [get_clocks a] -to [list [get_ports qb] [get_pins qb_reg/D]]", [_QA]),
        ("-from [get_clocks a] -to [list [get_ports qb] [get_clocks b]]", [_QA]),
        # A -to net keeps #314's reading: a net the capturing flop drives.
        ("-from [get_clocks a] -to [get_nets qb]", [_QA]),
        # A -from input port is no register's net: it matches nothing.
        ("-from [get_ports d] -to [get_clocks b]", _ALL),
        ("-from [get_ports d] -to [get_pins qb_reg/D]", _ALL),
        # The Q pin of the flop that drives qb names that flop.
        ("-from [get_pins qb_reg/Q] -to [get_clocks a]", [_AB]),
        ("-from [get_cells qb_reg] -to [get_clocks a]", [_AB]),
        # One option: unchanged, every crossing on the port's net is waived
        # (qb -> y on qb), and po's net carries none.
        ("-to [get_ports qb]", [_AB]),
        ("-to [get_ports po]", _ALL),
    ],
    ids=[
        "none",
        "from-clock-to-port",
        "from-cell-to-port",
        "through-net-to-port",
        "to-bare-name",
        "to-other-port",
        "to-d-pin",
        "to-cell",
        "to-port-or-pin",
        "to-port-or-clock",
        "to-net",
        "from-input-port",
        "from-input-port-to-pin",
        "from-q-pin",
        "from-cell",
        "lone-to-port",
        "lone-to-other-port",
    ],
)
def test_port_endpoint_cdc(
    tmp_path: Path, fixtures_dir: Path, options: str, listed: list[tuple[str, str, str]]
) -> None:
    sdc = f"set_false_path {options}\n" if options else ""
    payload, warnings = _built(tmp_path, fixtures_dir, "ports.sv", sdc)
    assert _listed(payload) == sorted(listed)
    assert warnings == []
    assert "unmatched_names" not in payload


def test_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    # The I/O exceptions waive nothing; the Q-pin one waives qb -> y.
    payload, warnings = _built(tmp_path, fixtures_dir, "ports.sv", "", "ports.sdc")
    assert _listed(payload) == [_AB]
    assert warnings == []
    assert "unmatched_names" not in payload


@pytest.mark.parametrize(
    "to",
    ["[get_ports qb]", "[get_ports po]"],
    ids=["to-capture-port", "to-other-port"],
)
def test_half_to_port_is_no_open_half(tmp_path: Path, fixtures_dir: Path, to: str) -> None:
    # A -setup half that ends at a port matches no crossing, so no crossing
    # stays timed by it: no sdc_half_false_path, like any other port.
    sdc = f"set_false_path -setup -from [get_clocks a] -to {to}\n"
    payload, warnings = _built(tmp_path, fixtures_dir, "ports.sv", sdc)
    assert _listed(payload) == _ALL
    assert warnings == []
    assert "unmatched_names" not in payload


def test_half_to_pin_is_still_open(tmp_path: Path, fixtures_dir: Path) -> None:
    # The nearest case that must stay: a half that matches the crossing.
    sdc = "set_false_path -setup -from [get_clocks a] -to [get_pins qb_reg/D]\n"
    payload, warnings = _built(tmp_path, fixtures_dir, "ports.sv", sdc)
    assert _listed(payload) == _ALL
    assert [(r["source"], r["name"]) for r in payload["unmatched_names"]] == [
        ("sdc_half_false_path", "a qb_reg/D")
    ]
    assert len(warnings) == 1


def test_sub_module_port(tmp_path: Path, fixtures_dir: Path) -> None:
    # A block-level -to port, the output of the flop inside u: still a port.
    payload, _w = _built(tmp_path, fixtures_dir, "hier.sv", "", "hier.sdc")
    assert [(e["signal_name"], e["reader_domain"]) for e in payload["cdc_suspects"]] == [
        ("i", "cb")
    ]
    assert not payload["cdc_suspects"][0].get("declared_safe")


def _rdc(payload: dict[str, Any]) -> list[tuple[str, ...]]:
    return [tuple(e["reset_domains"]) for e in payload.get("rdc_crossings", [])]


_RB = ("r", "ca", "cb")
_RC = ("r", "ca", "cc")


@pytest.mark.parametrize(
    ("options", "rdc", "cdc"),
    [
        ("", [("cb", "cc")], [_RB, _RC]),
        ("-from [get_clocks a] -to [get_ports qb]", [("cb", "cc")], [_RB, _RC]),
        ("-from [get_cells r_reg] -to [get_ports qb]", [("cb", "cc")], [_RB, _RC]),
        ("-through [get_nets r] -to [get_ports qb]", [("cb", "cc")], [_RB, _RC]),
        # The flop by cell: its reset is covered (#316).
        ("-from [get_clocks a] -to [get_cells qb_reg]", [("cc",)], [_RC]),
        # A -to net keeps #314's reading.
        ("-from [get_clocks a] -to [get_nets qb]", [("cc",)], [_RC]),
        # One option: unchanged.
        ("-to [get_ports qb]", [("cb", "cc")], [_RB, _RC]),
    ],
    ids=[
        "none",
        "from-clock-to-port",
        "from-cell-to-port",
        "through-net-to-port",
        "to-cell",
        "to-net",
        "lone-to-port",
    ],
)
def test_port_endpoint_rdc(
    tmp_path: Path,
    fixtures_dir: Path,
    options: str,
    rdc: list[tuple[str, ...]],
    cdc: list[tuple[str, str, str]],
) -> None:
    sdc = f"set_false_path {options}\n" if options else ""
    payload, warnings = _built(tmp_path, fixtures_dir, "rdc.sv", sdc, "rclocks.sdc")
    assert _rdc(payload) == rdc
    assert _listed(payload) == cdc
    assert warnings == []


def test_rdc_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, _w = _built(tmp_path, fixtures_dir, "rdc.sv", "", "rdc.sdc")
    assert _rdc(payload) == [("cb",)]
    assert _listed(payload) == [_RB]
