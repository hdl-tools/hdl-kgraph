"""``set_false_path`` objects that name a flop by its synthesized register
name (#316).

Vivado and Design Compiler name an inferred flop ``<signal>_reg`` (a bus
bit ``<signal>_reg[3]``), so XDC false paths between flops commonly read
``-from [get_cells a_q_reg] -to [get_cells qb_reg]`` or ``-from [get_pins
a_q_reg/C] -to [get_pins qb_reg/D]``. When no instance has the cell's name
(an exact match wins), pass 2 resolves such a ``-from`` / ``-to`` object to
the net ``a_q``; it names a flop only when a clocked process drives that
net, and otherwise is said in ``unmatched_names`` as before. A ``-from``
register is the launch flop and a ``-to`` register the capture flop, matched
at that end of a crossing even when alone (#314's joint matcher): ``-to
[get_cells qb_reg]`` covers the crossings into qb, not those launched from
it. A ``-to`` data pin (``qb_reg/D``) does not cover a crossing into the
flop's reset. Per instance path (#262, #279). CDC and RDC alike, NetworkX ==
stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_register_names"

#: The crossings of regs.sv, as ``(net, launch, capture)``.
_AB = ("a_q", "ca", "cb")  # into qb
_AC = ("a_q", "ca", "cc")  # into qc
_ZC = ("z_q", "ca", "cc")  # into qc
_QA = ("qb", "cb", "ca")  # launched from qb, into y
_ALL = [_AB, _AC, _ZC, _QA]


def _built(
    root: Path, fixtures_dir: Path, sv: str, sdc: str, sdc_name: str = "clocks.sdc"
) -> tuple[dict[str, Any], list[str]]:
    """The clock payload and false-path warnings of *sv* with ``clocks.sdc``
    plus *sdc* (or the fixture *sdc_name* alone when *sdc* is empty),
    checked NetworkX == stored == SQL."""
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
        # The issue's two commands: a_q ca -> cb and nothing else.
        ("-from [get_cells a_q_reg] -to [get_cells qb_reg]", [_AC, _ZC, _QA]),
        ("-from [get_pins a_q_reg/C] -to [get_pins qb_reg/D]", [_AC, _ZC, _QA]),
        # A -to register alone: the crossings into it, not those from it.
        ("-to [get_cells qb_reg]", [_AC, _ZC, _QA]),
        ("-to [get_pins qc_reg/D]", [_AB, _QA]),
        # A -from register alone: the crossings launched from it.
        ("-from [get_cells qb_reg]", [_AB, _AC, _ZC]),
        ("-from [get_pins qb_reg/Q]", [_AB, _AC, _ZC]),
        ("-from [get_pins qb_reg/CK]", [_AB, _AC, _ZC]),
        # A bus bit names that bit of the register (#692): `qc` takes it, not `qb`.
        ("-from [get_cells {a_q_reg[1]}]", [_AB, _QA, _ZC]),
        ("-from [get_cells {a_q_reg[*]}]", [_QA, _ZC]),
        # With a clock in the other option.
        ("-from [get_cells z_q_reg] -to [get_clocks c]", [_AB, _AC, _QA]),
        ("-from [get_clocks a] -to [get_cells qc_reg]", [_AB, _QA]),
        ("-from [get_clocks b] -to [get_cells qc_reg]", _ALL),
        # Launch and capture must both match.
        ("-from [get_cells z_q_reg] -to [get_cells qb_reg]", _ALL),
        # A net in the same lone option still waives every crossing on it.
        ("-to [list [get_cells qb_reg] [get_nets z_q]]", [_AC, _QA]),
    ],
    ids=[
        "none",
        "cells",
        "pins",
        "to-cell",
        "to-pin",
        "from-cell",
        "from-q-pin",
        "from-ck-pin",
        "bus-bit",
        "bus-every-bit",
        "from-cell-to-clock",
        "from-clock-to-cell",
        "from-other-clock-to-cell",
        "from-to-mismatch",
        "with-a-net",
    ],
)
def test_register_names_cdc(
    tmp_path: Path, fixtures_dir: Path, options: str, listed: list[tuple[str, str, str]]
) -> None:
    sdc = f"set_false_path {options}\n" if options else ""
    payload, warnings = _built(tmp_path, fixtures_dir, "regs.sv", sdc)
    assert _listed(payload) == sorted(listed)
    assert warnings == []
    assert "unmatched_names" not in payload


@pytest.mark.parametrize(
    ("options", "name"),
    [
        # No such signal.
        ("-to [get_cells nope_reg]", "nope_reg"),
        # A signal, but no clocked process drives it.
        ("-to [get_cells comb_reg]", "comb_reg"),
        # Not a capture pin, not a launch pin.
        ("-to [get_pins qb_reg/Q]", "qb_reg/Q"),
        ("-from [get_pins a_q_reg/D]", "a_q_reg/D"),
        # Not read through a -through (a path passes a net, not a cell).
        ("-through [get_cells a_q_reg]", "a_q_reg"),
        # Not a register name.
        ("-to [get_cells qb_q]", "qb_q"),
        ("-to [get_cells _reg]", "_reg"),
    ],
    ids=["no-signal", "not-a-flop", "to-q-pin", "from-d-pin", "through", "no-suffix", "bare"],
)
def test_unresolved_register_names_still_warn(
    tmp_path: Path, fixtures_dir: Path, options: str, name: str
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "regs.sv", f"set_false_path {options}\n")
    assert _listed(payload) == sorted(_ALL)
    assert payload["unmatched_names"] == [
        {"source": "set_false_path", "name": name, "file": "c.sdc", "line": 4}
    ]
    assert warnings == [
        f"SDC set_false_path object '{name}' (c.sdc:4) matches no net; it waives nothing"
    ]


def test_register_edge_query(tmp_path: Path, fixtures_dir: Path) -> None:
    """Pass 2 stores the register objects with ``query: registers`` and their
    own pattern, so the analyses read them at the flop's end; another
    object keeps its query."""
    _built(
        tmp_path,
        fixtures_dir,
        "regs.sv",
        "set_false_path -from [get_pins a_q_reg/C] -to [get_cells qb_reg]\n"
        "set_false_path -to [get_nets qc]\n",
    )
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    edges = sorted(
        (str(d["attrs"]["role"]), str(d["attrs"]["query"]), str(d["attrs"]["pattern"]), v)
        for u, v, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CONSTRAINS
        and graph.nodes[u]["attrs"].get("set_type") == "false_path"
    )
    assert [(r, q, p, graph.nodes[v]["name"]) for r, q, p, v in edges] == [
        ("from", "registers", "a_q_reg/C", "a_q"),
        ("to", "nets", "qc", "qc"),
        ("to", "registers", "qb_reg", "qb"),
    ]


def test_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    """regs.sdc (the parity fixture): a_q -> cb and qb -> y waived; comb_reg
    is said."""
    payload, warnings = _built(tmp_path, fixtures_dir, "regs.sv", "", "regs.sdc")
    assert _listed(payload) == sorted([_AC, _ZC])
    assert [r["name"] for r in payload["unmatched_names"]] == ["comb_reg"]
    assert warnings == [
        "SDC set_false_path object 'comb_reg' (c.sdc:6) matches no net; it waives nothing"
    ]


@pytest.mark.parametrize(
    ("options", "listed"),
    [
        ("", [("q", "clk", "cb"), ("q", "clk", "cc")]),
        # Per instance path (#262, #279): u0 only, then u1 only.
        ("-from [get_cells u0/s_q_reg]", [("x1", "ca", "cc")]),
        ("-from [get_pins u1/s_q_reg/C]", [("x0", "ca", "cb")]),
        ("-from [get_cells u2/s_q_reg]", [("q", "clk", "cb"), ("q", "clk", "cc")]),
        # No path: with -hierarchical every instance, and without none, as the
        # top level has no s_q_reg (#582).
        ("-from [get_cells -hierarchical s_q_reg]", []),
        ("-from [get_cells s_q_reg]", [("q", "clk", "cb"), ("q", "clk", "cc")]),
    ],
    ids=["none", "u0", "u1", "no-such-instance", "every-level", "no-path"],
)
def test_register_per_instance(
    tmp_path: Path, fixtures_dir: Path, options: str, listed: list[tuple[str, str, str]]
) -> None:
    sdc = f"set_false_path {options}\n" if options else ""
    payload, _w = _built(tmp_path, fixtures_dir, "hier.sv", sdc)
    assert _listed(payload) == listed


def test_hier_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "hier.sv", "", "hier.sdc")
    assert _listed(payload) == [("x1", "ca", "cc")]
    assert warnings == []


@pytest.mark.parametrize(
    ("obj", "listed", "said"),
    [
        # #329: the instance w_reg holds no flop, so it is said (before #329
        # an instance object was not checked, #281).
        (
            "w_reg",
            [("w", "ca", "cb")],
            [
                "SDC set_false_path object 'w_reg' (c.sdc:4) names an instance with no "
                "flop; it waives nothing"
            ],
        ),
        # #328: the instance w_reg is not an array, so w_reg[0] names no
        # element of it: it is the register w (before #328 it was said as
        # matching no net). An array's element still wins, see
        # tests/test_sdc_register_forms.py.
        ("{w_reg[0]}", [], []),
    ],
)
def test_an_instance_of_that_name_wins(
    tmp_path: Path,
    fixtures_dir: Path,
    obj: str,
    listed: list[tuple[str, str, str]],
    said: list[str],
) -> None:
    """The cell w_reg is an instance: the object names it, not the flop w,
    so the w crossing stays listed."""
    payload, warnings = _built(
        tmp_path, fixtures_dir, "exact.sv", f"set_false_path -from [get_cells {obj}]\n"
    )
    assert _listed(payload) == listed
    assert warnings == said


def test_an_instance_pin_wins(tmp_path: Path, fixtures_dir: Path) -> None:
    """``get_pins w_reg/Q`` is a pin of the instance w_reg (which has none
    of that name): not the register w, said as before."""
    payload, warnings = _built(
        tmp_path, fixtures_dir, "exact.sv", "set_false_path -from [get_pins w_reg/Q]\n"
    )
    assert _listed(payload) == [("w", "ca", "cb")]
    assert warnings == [
        "SDC set_false_path object 'w_reg/Q' (c.sdc:4) matches no net; it waives nothing"
    ]


def _rdc(payload: dict[str, Any]) -> list[tuple[str, ...]]:
    return [tuple(e["reset_domains"]) for e in payload.get("rdc_crossings", [])]


@pytest.mark.parametrize(
    ("options", "rdc", "cdc"),
    [
        ("", [("cb", "cc")], [("r", "ca", "cb"), ("r", "ca", "cc")]),
        # The reset flops by cell: their reset is covered.
        ("-to [get_cells qb_reg]", [("cc",)], [("r", "ca", "cc")]),
        ("-from [get_cells r_reg]", [], []),
        ("-from [get_pins r_reg/Q] -to [get_cells qc_reg]", [("cb",)], [("r", "ca", "cb")]),
        # A data pin is not the reset: nothing is covered.
        ("-to [get_pins qb_reg/D]", [("cb", "cc")], [("r", "ca", "cb"), ("r", "ca", "cc")]),
        (
            "-from [get_pins r_reg/Q] -to [get_pins qc_reg/D]",
            [("cb", "cc")],
            [("r", "ca", "cb"), ("r", "ca", "cc")],
        ),
    ],
    ids=["none", "to-cell", "from-cell", "from-pin-to-cell", "to-d-pin", "from-pin-to-d-pin"],
)
def test_register_names_rdc(
    tmp_path: Path,
    fixtures_dir: Path,
    options: str,
    rdc: list[tuple[str, ...]],
    cdc: list[tuple[str, str, str]],
) -> None:
    sdc = f"set_false_path {options}\n" if options else ""
    payload, warnings = _built(tmp_path, fixtures_dir, "rdc.sv", sdc)
    assert _rdc(payload) == rdc
    assert _listed(payload) == cdc
    assert warnings == []


def test_rdc_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, _w = _built(tmp_path, fixtures_dir, "rdc.sv", "", "rdc.sdc")
    assert _rdc(payload) == [("cc",)]
    assert _listed(payload) == [("r", "ca", "cc")]


def _halves(payload: dict[str, Any]) -> list[str]:
    return [
        r["name"]
        for r in payload.get("unmatched_names", [])
        if r["source"] == "sdc_half_false_path"
    ]


def test_register_halves(tmp_path: Path, fixtures_dir: Path) -> None:
    """A ``-setup`` register false path alone waives nothing and is said
    (#307); a ``-hold`` one on the same crossing completes it."""
    payload, _w = _built(
        tmp_path, fixtures_dir, "regs.sv", "set_false_path -setup -to [get_cells qb_reg]\n"
    )
    assert _listed(payload) == sorted(_ALL)
    assert _halves(payload) == ["qb_reg"]
    payload, _w = _built(
        tmp_path / "both",
        fixtures_dir,
        "regs.sv",
        "set_false_path -setup -to [get_cells qb_reg]\n"
        "set_false_path -hold -from [get_clocks a] -to [get_pins qb_reg/D]\n",
    )
    assert _listed(payload) == sorted([_AC, _ZC, _QA])
    assert _halves(payload) == []


@pytest.mark.parametrize(
    ("query", "pattern", "role", "net"),
    [
        ("cells", "a_q_reg", "from", "a_q"),
        ("cells", "a_q_reg", "to", "a_q"),
        ("cells", "u0/u1/a_q_reg[3]", "to", "u0/u1/a_q"),
        ("cells", "mem_reg[1][2]", "from", "mem"),
        ("cells", "a_q_reg[*]", "from", "a_q"),
        ("cells", "x_reg_reg", "from", "x_reg"),
        ("pins", "a_q_reg/D", "to", "a_q"),
        ("pins", "u0/a_q_reg[0]/C", "from", "u0/a_q"),
        ("pins", "a_q_reg/CK", "from", "a_q"),
        ("pins", "a_q_reg/CP", "from", "a_q"),
        ("pins", "a_q_reg/CLK", "from", "a_q"),
        ("pins", "a_q_reg/Q", "from", "a_q"),
        ("pins", "a_q_reg/QN", "from", "a_q"),
        ("pins", "a_q_reg/D", "from", None),
        ("pins", "a_q_reg/Q", "to", None),
        ("pins", "a_q_reg", "to", None),
        ("cells", "a_q_reg", "through", None),
        ("nets", "a_q_reg", "to", None),
        ("cells", "a_q", "to", None),
        ("cells", "_reg", "to", None),
        ("cells", "a_q_reg[ab]", "to", None),
        # A glob stem is read since #328 (tests/test_sdc_register_forms.py).
        ("cells", "*_reg", "to", "*"),
    ],
)
def test_register_net(query: str, pattern: str, role: str, net: str | None) -> None:
    assert clocks.register_net(query, pattern, role) == net


@pytest.mark.parametrize(
    ("pattern", "path"),
    [
        ("a_q_reg", []),
        ("a_q_reg/D", []),
        ("u0/a_q_reg", ["u0"]),
        ("u0/u1/a_q_reg[3]/C", ["u0", "u1"]),
    ],
)
def test_register_object_path(pattern: str, path: list[str]) -> None:
    assert clocks.object_path(clocks.REGISTER_QUERY, pattern) == path


def _async(payload: dict[str, Any]) -> list[tuple[str, str, str]]:
    """The listed suspects flagged ``declared_async`` (#276), sorted."""
    return sorted(
        (e["signal_name"], e["driver_domain"], e["reader_domain"])
        for e in payload["cdc_suspects"]
        if not e.get("declared_safe") and e.get("declared_async")
    )


@pytest.mark.parametrize(
    ("options", "listed", "declared_async", "said"),
    [
        # Control: one-sided clocks cover every clock on the other side (#315).
        ("-from [get_clocks a]", _ALL, [_AB, _AC, _ZC], []),
        ("-to [get_clocks b]", _ALL, [_AB], []),
        # A register on the other side is something named: not widened.
        ("-from [get_clocks a] -to [get_cells qb_reg]", [_AC, _ZC, _QA], [], []),
        ("-from [get_cells a_q_reg] -to [get_clocks c]", [_AB, _ZC, _QA], [], []),
        ("-from [get_clocks a] -to [get_pins qc_reg/D]", [_AB, _QA], [], []),
        # Nor when the register name matches nothing: it is said instead.
        ("-from [get_clocks a] -to [get_cells nope_reg]", _ALL, [], ["nope_reg"]),
    ],
    ids=["from-clock", "to-clock", "to-cell", "from-cell", "to-pin", "to-nothing"],
)
def test_one_sided_clock_with_a_register_is_not_widened(
    tmp_path: Path,
    fixtures_dir: Path,
    options: str,
    listed: list[tuple[str, str, str]],
    declared_async: list[tuple[str, str, str]],
    said: list[str],
) -> None:
    """``-from clk -to [get_cells r_reg]`` names its capture, so the #315
    widening of a one-sided clock command (every clock on the missing
    side) does not apply: only the crossings into r are waived."""
    payload, _w = _built(tmp_path, fixtures_dir, "regs.sv", f"set_false_path {options}\n")
    assert _listed(payload) == sorted(listed)
    assert _async(payload) == sorted(declared_async)
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said
