"""A ``get_ports`` false-path object that matches a top-level port and
sub-module ports of the same name (#294): the waiver still applies to all of
them, but a crossing it waives only through a sub-module port is said.

``top`` (``design.sv``) feeds ``u_sub.x`` from ``clk_a`` data and reads its
own port ``x`` on ``clk_b``: one crossing, on ``u_sub.x``. In
``through_top.sv``, ``u_sub.x`` is bound to the top-level port ``x``.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_submodule_port_waiver"


def _build(
    root: Path, fixtures_dir: Path, sdc: str, sv: str = "design.sv"
) -> tuple[list[str], dict]:
    """Build *sv* with *sdc*; the SDC warnings and the stored clock payload,
    checked against the NetworkX oracle and the SQL fallback."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / sv, root / "design.sv")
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


_ENTRY = {
    "source": "sdc_port_waiver",
    "name": "x",
    "file": "c.sdc",
    "line": 3,
    "declared_in": ["sub"],
    "command": "set_false_path",
    "waived": ["x"],
    "waived_count": 1,
}


def test_the_crossing_is_listed_without_the_false_path(tmp_path: Path, fixtures_dir: Path) -> None:
    warnings, payload = _build(tmp_path, fixtures_dir, "none.sdc")
    assert warnings == []
    assert _listed(payload) == ["x"]
    assert "unmatched_names" not in payload


def test_a_waiver_only_through_a_sub_module_port_is_said(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """``get_ports x`` matches ``top.x`` and ``sub.x``: the crossing on
    ``u_sub.x`` is still waived, and said."""
    warnings, payload = _build(tmp_path, fixtures_dir, "sub.sdc")
    assert _listed(payload) == []
    assert _suppressed(payload) == ["x"]
    assert payload["unmatched_name_count"] == 1
    assert payload["unmatched_names"] == [_ENTRY]
    assert list(payload["unmatched_names"][0]) == list(_ENTRY)  # key order
    assert warnings == [
        "SDC set_false_path object 'x' (c.sdc:3): get_ports matches a top-level port "
        "and also a port of sub; only the sub-module match waives 1 crossing (x), "
        "not the top-level port (if intended, name it with get_pins <instance>/x)"
    ]
    out = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(tmp_path))])
    assert out.exit_code == 0, out.output
    assert (
        "note: waived only through a sub-module port, not the top-level port "
        "get_ports also matches: x (set_false_path, c.sdc:3; sub: 1 crossing(s), x)." in out.output
    )
    assert "matches no net" not in out.output


def test_another_false_path_on_the_crossing_says_nothing(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """A ``get_pins u_sub/x`` false path waives the crossing too: the
    sub-module match is not its only waiver."""
    warnings, payload = _build(tmp_path, fixtures_dir, "pins.sdc")
    assert warnings == []
    assert "unmatched_names" not in payload
    assert _suppressed(payload) == ["x"]


def test_a_waiver_through_the_top_level_port_says_nothing(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """``u_sub.x`` is bound to the top-level port ``x``: the top-level match
    waives the crossing as well."""
    _w, plain = _build(tmp_path / "none", fixtures_dir, "none.sdc", "through_top.sv")
    assert _listed(plain) == ["x"]
    warnings, payload = _build(tmp_path / "sub", fixtures_dir, "sub.sdc", "through_top.sv")
    assert warnings == []
    assert "unmatched_names" not in payload
    assert _suppressed(payload) == ["x"]


def test_port_waivers_caps_the_signals() -> None:
    """``waived`` lists at most :data:`clocks.MAX_DECLARED_IN` signals, with
    ``waived_signal_count`` past that; ``waived_count`` counts crossings."""

    class _Objects:
        def roots(self, net: str, _query: str, _pattern: str) -> set[str]:
            return {"n0", "n1", "n2", "n3", "n4", "n5"} if net == "p_sub" else set()

    decl = ("set_false_path", "x", "c.sdc", 3)
    mixed = {decl: [("fp", "p_sub", "sub"), ("fp", "p_other", "other")]}
    waived = [(f"n{i}", f"s{i}") for i in range(6)] + [("n0", "s0"), ("zz", "zz")]
    found = clocks.port_waivers(mixed, _Objects(), waived)  # type: ignore[arg-type]
    assert found == {decl: (["sub"], [f"s{i}" for i in range(6)], 7)}
    rows = clocks.unmatched_names([], [], set(), [], [], [], port_waivers=found)
    assert rows == [
        {
            "source": "sdc_port_waiver",
            "name": "x",
            "file": "c.sdc",
            "line": 3,
            "declared_in": ["sub"],
            "command": "set_false_path",
            "waived": [f"s{i}" for i in range(5)],
            "waived_signal_count": 6,
            "waived_count": 7,
        }
    ]
    assert clocks.unmatched_lines({"unmatched_names": rows}) == [
        "SDC set_false_path object 'x' (c.sdc:3): get_ports matches a top-level port "
        "and also a port of sub; only the sub-module match waives 7 crossings "
        "(s0, s1, s2, s3, s4, +1 more), not the top-level port "
        "(if intended, name it with get_pins <instance>/x)"
    ]
    assert clocks.port_waivers(mixed, _Objects(), []) == {}  # type: ignore[arg-type]


def test_a_sub_module_port_bound_to_the_top_level_port_says_nothing(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """``tb`` binds its port ``x`` to ``dut.x``, and ``dut`` binds that to
    ``sub.x``: those matches carry the top-level port, as a testbench
    wrapper's do into the design top, so nothing is said. ``board``'s ``dut`` is
    analysed on its own (#584): its row names the net bound there."""
    _w, plain = _build(tmp_path / "none", fixtures_dir, "none.sdc", "wrapped.sv")
    assert _listed(plain) == ["x"]
    warnings, payload = _build(tmp_path / "sub", fixtures_dir, "sub.sdc", "wrapped.sv")
    assert warnings == []
    assert "unmatched_names" not in payload
    assert _suppressed(payload) == ["a_q"]


def test_mixed_port_objects_follows_bindings_from_the_top() -> None:
    """A sub-module port counts as top-level only when an instance in a unit
    whose own matched port counts binds that port to it."""

    class _H:
        def declarers(self, ids: list[str]) -> dict[str, list[str]]:
            return {i: [i.split(".")[0]] for i in ids if "." in i}

        def kinds(self, ids: list[str]) -> dict[str, str]:
            return {i: "module" for i in ids}

        def instances_of(self, units: list[str]) -> dict[str, list[str]]:
            return {u: [] if u == "tb" else ["x"] for u in units}

    rows = [("fp", {"set_type": "false_path", "to": ["x"]}, "c.sdc", 3)]
    edges = [
        ("fp", "ports", "x", port, clocks.NodeKind.PORT, ()) for port in ("tb.x", "dut.x", "sub.x")
    ]
    decl = ("set_false_path", "x", "c.sdc", 3)

    def mixed(binds: list[clocks.PortBinding]) -> clocks.MixedPorts:
        return clocks.mixed_port_objects(
            rows,
            edges,
            lambda: _H(),  # type: ignore[arg-type,return-value]
            lambda n: n.split(".")[-1],
            (),
            lambda ports: [b for b in binds if b[1] in set(ports)],
        )

    assert mixed([]) == {decl: [("fp", "dut.x", "dut"), ("fp", "sub.x", "sub")]}
    # sub.x first in the list: reached once dut.x is.
    chain = [("dut.u_sub", "sub.x", "x"), ("tb.u_dut", "dut.x", "x")]
    assert mixed(chain) == {}
    assert mixed([("dut.u_sub", "sub.x", "x"), ("tb.u_dut", "dut.x", "a_q")]) == {
        decl: [("fp", "dut.x", "dut"), ("fp", "sub.x", "sub")]
    }
    assert mixed([("tb.u_dut", "dut.x", "x")]) == {decl: [("fp", "sub.x", "sub")]}
    assert clocks.binding_expr({"expr_text": " x ", "port_name": "y"}) == "x"
    assert clocks.binding_expr({"port_name": "y", "wildcard": True}) == "y"
