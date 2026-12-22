"""``get_ports`` objects of SDC timing exceptions and false paths that name
nothing (#281).

#271 reports an SDC clock whose ``get_ports`` object matches only
sub-module ports (a ``sdc_port`` entry). The same check, with the same
definition of top-level (a port of a configured top or of a unit nothing
instantiates) and the same ``declared_in`` / ``ambiguous`` rules, now covers
``set_false_path`` (``-from`` / ``-to`` / ``-through``) and net-tying
``set_case_analysis`` ``get_ports`` objects: the entry names the command in
``command``. The object is still applied, so suppression is unchanged.

A ``set_false_path`` object that names no net at all (a typo, a wrong
instance path, an expression actual on a black-box pin) now gets a
``set_false_path`` entry and a warning, as ``set_case_analysis`` does; a
black-box pin #282 resolves is not reported.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_object_ports"


def _build(
    root: Path,
    fixtures_dir: Path,
    sv: str,
    sdc: str,
    options: BuildOptions | None = None,
    sv_dir: str = _DIR,
    sdc_dir: str = _DIR,
) -> tuple[list[str], dict]:
    """Build *sv* with *sdc*; the SDC warnings and the stored clock payload,
    checked against the NetworkX oracle and the SQL fallback."""
    options = options or BuildOptions()
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / sv_dir / sv, root / "design.sv")
    shutil.copy(fixtures_dir / sdc_dir / sdc, root / "c.sdc")
    report = run_build(root, options=options)
    db = default_db_path(root)
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    graph, _f, _m = SqliteStore(db).load()
    assert payload == summary.clock_summary(graph, options.top or ())
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload  # NetworkX / SQL parity
    return [w for w in report.warnings if "SDC" in w], payload


def _listed(payload: dict) -> list[str]:
    return sorted(s["signal_name"] for s in payload.get("cdc_suspects", []))


def _suppressed(payload: dict) -> list[str]:
    return sorted(s["signal_name"] for s in payload.get("cdc_suppressed", []))


def test_false_path_on_a_sub_module_port_is_said_and_still_applied(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """The issue's example: ``-to [get_ports x]`` with no top port ``x``
    still suppresses the crossing on ``x``, and is now said."""
    _w, plain = _build(tmp_path / "plain", fixtures_dir, "sub_port.sv", "none.sdc")
    assert _listed(plain) == ["x"]
    warnings, payload = _build(tmp_path / "fp", fixtures_dir, "sub_port.sv", "fp_sub.sdc")
    assert _listed(payload) == []
    assert _suppressed(payload) == ["x"]
    assert payload["unmatched_names"] == [
        {
            "source": "sdc_port",
            "name": "x",
            "file": "c.sdc",
            "line": 3,
            "declared_in": ["sub"],
            "command": "set_false_path",
        }
    ]
    assert warnings == [
        "SDC set_false_path object 'x' (c.sdc:3): get_ports matches no top-level port, "
        "only a port of sub; the false path is applied to it"
    ]


def test_case_analysis_on_a_sub_module_port_is_said(tmp_path: Path, fixtures_dir: Path) -> None:
    """A net-tying ``set_case_analysis`` gets the same entry, ``command``
    naming it; the tie itself is as before."""
    warnings, payload = _build(tmp_path, fixtures_dir, "sub_port.sv", "case_sub.sdc")
    assert payload["unmatched_names"] == [
        {
            "source": "sdc_port",
            "name": "x",
            "file": "c.sdc",
            "line": 3,
            "declared_in": ["sub"],
            "command": "set_case_analysis",
        }
    ]
    assert warnings == [
        "SDC set_case_analysis object 'x' (c.sdc:3): get_ports matches no top-level port, "
        "only a port of sub; the case analysis is applied to it"
    ]


def test_a_top_level_port_or_a_clock_says_nothing(tmp_path: Path, fixtures_dir: Path) -> None:
    """``-from [get_ports d]`` (a port of top) and a clock-to-clock false
    path report nothing."""
    warnings, payload = _build(tmp_path, fixtures_dir, "sub_port.sv", "fp_top.sdc")
    assert warnings == []
    assert "unmatched_names" not in payload


def test_a_configured_top_counts_as_top_level(tmp_path: Path, fixtures_dir: Path) -> None:
    """With ``top = ["sub"]``, ``x`` is a top-level port (no ``sdc_port``);
    ``set_case_analysis`` says nothing, while a lone ``set_false_path -to``
    on the configured top's input port keeps the net reading and emits the
    #365 warning because ``sub`` is also instantiated by ``top``."""
    warnings, payload = _build(
        tmp_path / "case", fixtures_dir, "sub_port.sv", "case_sub.sdc", BuildOptions(top=["sub"])
    )
    assert warnings == []
    assert "unmatched_names" not in payload
    warnings, payload = _build(
        tmp_path / "fp", fixtures_dir, "sub_port.sv", "fp_sub.sdc", BuildOptions(top=["sub"])
    )
    assert _listed(payload) == []
    assert _suppressed(payload) == ["x"]
    assert payload["unmatched_names"] == [
        {
            "source": "sdc_port_direction",
            "name": "x",
            "file": "c.sdc",
            "line": 3,
            "role": "to",
            "applied": True,
            "declared_in": ["sub"],
        }
    ]
    assert warnings == [
        "SDC set_false_path -to object 'x' (c.sdc:3) matches an input port of "
        "configured top sub, which is also a sub-module; it is read as its net, "
        "waiving crossings on it"
    ]


def test_false_path_on_a_per_instance_port_names_nothing(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """``sub`` is analysed per instance: ``get_ports x`` names neither copy,
    so both crossings stay listed and the entry says ``ambiguous``. It is
    not also a ``set_false_path`` entry."""
    warnings, payload = _build(tmp_path, fixtures_dir, "sub_port_two.sv", "fp_sub.sdc")
    assert _listed(payload) == ["a_q", "a_q"]
    assert payload["unmatched_names"] == [
        {
            "source": "sdc_port",
            "name": "x",
            "file": "c.sdc",
            "line": 3,
            "declared_in": ["sub"],
            "ambiguous": True,
            "command": "set_false_path",
        }
    ]
    assert warnings == [
        "SDC set_false_path object 'x' (c.sdc:3): get_ports matches no top-level port, "
        "only a port of sub in several instances; it names none of them "
        "(name one with get_pins <instance>/x)"
    ]


def test_a_false_path_that_names_no_net_is_warned(tmp_path: Path, fixtures_dir: Path) -> None:
    """A port typo and a wrong instance path waive nothing: each is a
    ``set_false_path`` entry with its file and line. ``u_sub/x`` names the
    sub-module pin and still waives the crossing."""
    warnings, payload = _build(tmp_path, fixtures_dir, "sub_port.sv", "fp_typo.sdc")
    assert _suppressed(payload) == ["x"]
    assert payload["unmatched_names"] == [
        {"source": "set_false_path", "name": "nosuch", "file": "c.sdc", "line": 3},
        {"source": "set_false_path", "name": "u_nope/x", "file": "c.sdc", "line": 4},
    ]
    assert warnings == [
        "SDC set_false_path object 'nosuch' (c.sdc:3) matches no net; it waives nothing",
        "SDC set_false_path object 'u_nope/x' (c.sdc:4) matches no net; it waives nothing",
    ]


def test_a_black_box_pin_false_path(tmp_path: Path, fixtures_dir: Path) -> None:
    """#282's gap: a black-box pin bound to a net is not reported; one bound
    to an expression names nothing and is."""
    bb = "sdc_black_box_objects"
    warnings, payload = _build(
        tmp_path / "ok", fixtures_dir, "through.sv", "through.sdc", sv_dir=bb, sdc_dir=bb
    )
    assert warnings == []
    assert "unmatched_names" not in payload
    warnings, payload = _build(
        tmp_path / "expr", fixtures_dir, "through_expr.sv", "through.sdc", sv_dir=bb, sdc_dir=bb
    )
    assert payload["unmatched_names"] == [
        {"source": "set_false_path", "name": "u_bb/A", "file": "c.sdc", "line": 3}
    ]
    assert warnings == [
        "SDC set_false_path object 'u_bb/A' (c.sdc:3) matches no net; it waives nothing"
    ]


def test_query_cdc_notes_name_the_command(tmp_path: Path, fixtures_dir: Path) -> None:
    """``query cdc`` prints the false-path port entry on the ``get_ports``
    note line, naming the command, and a false-path miss on the other."""
    _build(tmp_path / "port", fixtures_dir, "sub_port.sv", "fp_sub.sdc")
    out = CliRunner().invoke(
        main, ["query", "cdc", "--db", str(default_db_path(tmp_path / "port"))]
    )
    assert out.exit_code == 0, out.output
    assert (
        "note: get_ports matches no top-level port: x (set_false_path, c.sdc:3; applied to sub)."
        in out.output
    )
    _build(tmp_path / "typo", fixtures_dir, "sub_port.sv", "fp_typo.sdc")
    out = CliRunner().invoke(
        main, ["query", "cdc", "--db", str(default_db_path(tmp_path / "typo"))]
    )
    assert out.exit_code == 0, out.output
    assert (
        "note: matches no net, so it ties or merges nothing: nosuch (set_false_path, c.sdc:3), "
        "u_nope/x (set_false_path, c.sdc:4)." in out.output
    )


def test_false_path_misses_skips_clocks_cells_and_said_ports() -> None:
    """Only net objects are checked, and instances (#329); a ``sdc_port``
    decl is skipped."""

    class _Objects:
        def roots(
            self, net: str, _query: str, _pattern: str, _via: tuple[str, ...] = ()
        ) -> set[str]:
            return {net} if net != "dead" else set()

        def processes(self, _insts: set[str]) -> tuple[frozenset[str], frozenset[str]]:
            return frozenset({"proc:u"}), frozenset()

    rows = [
        (
            "fp",
            {"set_type": "false_path", "from": ["ck", "cell", "p"], "to": ["dead", "gone"]},
            "c.sdc",
            1,
        ),
        ("mc", {"set_type": "multicycle_path", "to": ["gone"]}, "c.sdc", 2),
    ]
    edges = [
        ("fp", "clocks", "ck", "clock:ck", clocks.NodeKind.CLOCK, ()),
        ("fp", "cells", "cell", "inst:u", clocks.NodeKind.INSTANCE, ()),
        ("fp", "ports", "p", "port:p", clocks.NodeKind.PORT, ()),
        ("fp", "pins", "dead", "dead", clocks.NodeKind.SIGNAL, ()),
    ]
    objects = _Objects()
    flops = {"proc:u"}
    misses = clocks.false_path_misses(rows, edges, objects, clocked=flops)  # type: ignore[arg-type]
    assert misses == [
        ("set_false_path", "dead", "c.sdc", 1),
        ("set_false_path", "gone", "c.sdc", 1),
    ]
    skip = {("set_false_path", "dead", "c.sdc", 1)}
    assert clocks.false_path_misses(
        rows,
        edges,
        objects,  # type: ignore[arg-type]
        skip=skip,
        clocked=flops,
    ) == [("set_false_path", "gone", "c.sdc", 1)]
    # An instance with no clocked process under it waives nothing (#329).
    assert clocks.false_path_misses(rows, edges, objects) == [  # type: ignore[arg-type]
        ("get_cells", "cell", "c.sdc", 1),
        ("set_false_path", "dead", "c.sdc", 1),
        ("set_false_path", "gone", "c.sdc", 1),
    ]


def test_a_bus_bit_select_names_the_bus_port(tmp_path: Path, fixtures_dir: Path) -> None:
    """``get_ports {sw[*]}`` / ``get_ports sw[1]`` (a Vivado XDC naming the
    bits of a bus) resolve to the port ``sw``, as ``get_pins`` drops a bit
    select: no ``set_false_path`` entry, and the false path has its port."""
    warnings, payload = _build(tmp_path, fixtures_dir, "bus.sv", "bus.sdc")
    assert warnings == []
    assert "unmatched_names" not in payload
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    assert sorted(
        (d["attrs"]["pattern"], v.split("::")[-1])
        for u, v, d in graph.edges(data=True)
        if d["kind"] is clocks.EdgeKind.CONSTRAINS and "false_path" in u
    ) == [("sw[*]", "port:btop.sw"), ("sw[1]", "port:btop.sw")]
