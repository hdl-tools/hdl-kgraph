"""SDC object names (#298): a bracket that is not a bus bit select is a glob
character class, and a ``get_clocks`` false-path object that names no clock
is said as such.

``top`` drives ``x``, ``xa`` and ``xb`` from ``clk_a``; ``sub`` reads them on
``clk_b``: three unsynchronized crossings, each waived by a false path on its
net.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import builder, clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_object_names"


def _build(root: Path, fixtures_dir: Path, sdc: str) -> tuple[list[str], dict]:
    """Build ``names.sv`` with *sdc*; the SDC warnings and the stored clock
    payload, checked against the NetworkX oracle and the SQL fallback."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / "names.sv", root / "design.sv")
    shutil.copy(fixtures_dir / _DIR / sdc, root / "c.sdc")
    report = run_build(root)
    db = default_db_path(root)
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    graph, _f, _m = SqliteStore(db).load()
    assert payload == summary.clock_summary(graph, ())
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload  # NetworkX / SQL parity
    return [w for w in report.warnings if "SDC" in w], payload


def _listed(payload: dict) -> list[str]:
    return sorted(s["signal_name"] for s in payload.get("cdc_suspects", []))


def _suppressed(payload: dict) -> list[str]:
    return sorted(s["signal_name"] for s in payload.get("cdc_suppressed", []))


@pytest.mark.parametrize(
    ("name", "dropped"),
    [
        ("led[3]", "led"),
        ("sw[*]", "sw"),
        ("bus[7:0]", "bus"),
        ("bus[ 7 : 0 ]", "bus"),
        ("mem[1][2]", "mem"),
        ("x[ab]", "x[ab]"),
        ("x[0-3]", "x[0-3]"),
        ("x[!a]", "x[!a]"),
        ("x[1]_q", "x[1]_q"),
        ("[3]", "[3]"),
        ("plain", "plain"),
    ],
)
def test_drop_bit_select(name: str, dropped: str) -> None:
    """Only a trailing bit, ``*`` or ``N:M`` range is a bit select."""
    assert clocks.drop_bit_select(name) == dropped
    assert builder._port_name(name) == dropped
    assert builder._pin_leaf(f"u_sub/{name}") == dropped
    assert clocks.static_leaf(f"u_sub/{name}")[0] == dropped


def test_a_character_class_is_a_glob_not_a_bit_select(tmp_path: Path, fixtures_dir: Path) -> None:
    """``get_ports {x[ab]}`` matches ``xa`` / ``xb``, not the port ``x``
    (#298; #281 read it as ``x``); so does ``get_pins {u_sub/x[ab]}``."""
    _w, plain = _build(tmp_path / "none", fixtures_dir, "none.sdc")
    assert _listed(plain) == ["x", "xa", "xb"]
    for sdc in ("class.sdc", "pins.sdc"):
        warnings, payload = _build(tmp_path / sdc, fixtures_dir, sdc)
        assert warnings == []
        assert "unmatched_names" not in payload
        assert _listed(payload) == ["x"]
        assert _suppressed(payload) == ["xa", "xb"]


def test_a_character_class_that_matches_nothing_is_warned(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """``get_ports {x[cd]}`` names no port: warned, nothing waived."""
    warnings, payload = _build(tmp_path, fixtures_dir, "nomatch.sdc")
    assert _listed(payload) == ["x", "xa", "xb"]
    assert payload["unmatched_names"] == [
        {"source": "set_false_path", "name": "x[cd]", "file": "c.sdc", "line": 3}
    ]
    assert warnings == [
        "SDC set_false_path object 'x[cd]' (c.sdc:3) matches no net; it waives nothing"
    ]


def test_bit_selects_still_name_the_bus_port(tmp_path: Path, fixtures_dir: Path) -> None:
    """``x[0]``, ``xa[1:0]`` and ``xb[*]`` name the ports ``x``, ``xa``, ``xb``."""
    warnings, payload = _build(tmp_path, fixtures_dir, "bits.sdc")
    assert warnings == []
    assert "unmatched_names" not in payload
    assert _listed(payload) == []
    assert _suppressed(payload) == ["x", "xa", "xb"]


def test_a_get_clocks_object_that_names_no_clock(tmp_path: Path, fixtures_dir: Path) -> None:
    """A ``get_clocks`` false-path object naming an undefined clock is a
    ``set_false_path`` entry with ``query: "clocks"``, said as naming no
    clock; a ``get_ports`` miss on the same line still matches no net, and a
    defined clock (``ca``) says nothing."""
    warnings, payload = _build(tmp_path, fixtures_dir, "clock.sdc")
    assert _listed(payload) == ["x", "xa", "xb"]
    assert payload["unmatched_names"] == [
        {
            "source": "set_false_path",
            "name": "nosuch",
            "file": "c.sdc",
            "line": 3,
            "query": "clocks",
        },
        {
            "source": "set_false_path",
            "name": "nosuch",
            "file": "c.sdc",
            "line": 4,
            "query": "clocks",
        },
        {"source": "set_false_path", "name": "nosuch_port", "file": "c.sdc", "line": 3},
    ]
    assert warnings == [
        "SDC set_false_path object 'nosuch' (c.sdc:3) names no clock; it waives nothing",
        "SDC set_false_path object 'nosuch' (c.sdc:4) names no clock; it waives nothing",
        "SDC set_false_path object 'nosuch_port' (c.sdc:3) matches no net; it waives nothing",
    ]
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    stored = {
        data["line_span"][0]: data["attrs"].get("clock_objects")
        for _n, data in graph.nodes(data=True)
        if data["kind"] is clocks.NodeKind.TIMING_CONSTRAINT
    }
    assert stored == {3: ["nosuch"], 4: ["ca", "nosuch"]}
    out = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(tmp_path))])
    assert out.exit_code == 0, out.output
    assert (
        "note: matches no net, so it ties or merges nothing: "
        "nosuch (set_false_path, c.sdc:3, get_clocks names no clock), "
        "nosuch (set_false_path, c.sdc:4, get_clocks names no clock), "
        "nosuch_port (set_false_path, c.sdc:3)." in out.output
    )


def test_false_path_misses_marks_get_clocks_objects() -> None:
    """A missed pattern listed in ``clock_objects`` is a ``get_clocks`` decl;
    one without it (an older IR) stays a ``set_false_path`` decl."""

    class _Objects:
        def roots(self, net: str, _query: str, _pattern: str) -> set[str]:
            return {net}

    rows = [
        ("fp", {"set_type": "false_path", "from": ["nc"], "clock_objects": ["nc"]}, "c.sdc", 1),
        ("old", {"set_type": "false_path", "from": ["nc"]}, "c.sdc", 2),
    ]
    misses = clocks.false_path_misses(rows, [], _Objects())  # type: ignore[arg-type]
    assert misses == [("get_clocks", "nc", "c.sdc", 1), ("set_false_path", "nc", "c.sdc", 2)]
    rows_ = clocks.unmatched_names([], [], set(), [], [], [], path_misses=misses)
    assert rows_ == [
        {"source": "set_false_path", "name": "nc", "file": "c.sdc", "line": 1, "query": "clocks"},
        {"source": "set_false_path", "name": "nc", "file": "c.sdc", "line": 2},
    ]
