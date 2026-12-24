"""#325: a ``-include_generated_clocks`` object counts only when it is read.

A ``set_clock_groups -group [get_clocks -include_generated_clocks ca]``
whose guard fails (#283) is not read, but #311 still counted the flag as
present: the generated-clock chains were resolved and an unknown one gave
an ``sdc_generated_clock`` warning and ``unmatched_names`` entry about a
flag nothing read. ``clocks.includes_generated`` (shared by both builders)
now counts only the objects of the active groups of an active command.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_guarded_generated"

_GUARD_WARNING = (
    "SDC guard get_ports -quiet 'nope' (c.sdc:5) matches no top-level port; "
    "the SDC commands under it are not read"
)
_GUARD_ENTRY = {
    "source": "sdc_guard",
    "name": "nope",
    "query": "ports",
    "file": "c.sdc",
    "line": 5,
}


def _payload(root: Path, fixtures_dir: Path, sdc: str) -> tuple[dict[str, Any], list[str]]:
    root.mkdir()
    (root / "top.sv").write_text((fixtures_dir / _DIR / "top.sv").read_text())
    (root / "c.sdc").write_text(sdc)
    report = run_build(root)
    db = default_db_path(root)
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    g, _f, _m = SqliteStore(db).load()
    assert summary.clock_summary(g) == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, list(report.warnings)


def _sdc(fixtures_dir: Path, name: str) -> str:
    return (fixtures_dir / _DIR / name).read_text()


def _listed(payload: dict[str, Any]) -> dict[str, bool]:
    return {s["signal_name"]: bool(s.get("declared_async")) for s in payload["cdc_suspects"]}


def test_the_issue_repro(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings = _payload(tmp_path / "r", fixtures_dir, _sdc(fixtures_dir, "off.sdc"))
    # The only flagged object is in the group the guard turns off: no
    # generated-clock warning, no sdc_generated_clock entry. That the -source
    # names no net is said for itself (#533).
    assert warnings == [
        "SDC generated clock 'cdiv' -source object 'clk_x' (c.sdc:3) matches no net",
        _GUARD_WARNING,
    ]
    source = {"source": "sdc_clock_source", "name": "clk_x", "clock": "cdiv"}
    assert payload["unmatched_names"] == [{**source, "file": "c.sdc", "line": 3}, _GUARD_ENTRY]
    assert _listed(payload) == {"a_q": True, "g_q": False}


def test_the_same_as_without_the_flag(tmp_path: Path, fixtures_dir: Path) -> None:
    # The issue's control: the flag removed from the guarded-off group.
    off = _sdc(fixtures_dir, "off.sdc")
    plain = off.replace("-include_generated_clocks ", "")
    assert plain != off
    flagged, flagged_warnings = _payload(tmp_path / "f", fixtures_dir, off)
    control, control_warnings = _payload(tmp_path / "c", fixtures_dir, plain)
    assert flagged == control
    assert flagged_warnings == control_warnings


def test_a_holding_guard_still_warns(tmp_path: Path, fixtures_dir: Path) -> None:
    # The same group, guarded by a port that exists: it is read, so the
    # unknown chain of cdiv is said.
    payload, warnings = _payload(tmp_path / "h", fixtures_dir, _sdc(fixtures_dir, "on.sdc"))
    assert warnings == [
        "SDC generated clock 'cdiv' (c.sdc:3): its -source objects carry no clock; "
        "get_clocks -include_generated_clocks does not add it"
    ]
    assert payload["unmatched_names"] == [
        {
            "source": "sdc_generated_clock",
            "name": "cdiv",
            "file": "c.sdc",
            "line": 3,
            "reason": "source",
        }
    ]


def test_an_active_flagged_group_beside_one_turned_off(tmp_path: Path, fixtures_dir: Path) -> None:
    # -group cb, a flagged group turned off, then a flagged -group ca that
    # is read: cdiv, generated from ca, still joins ca's group.
    payload, warnings = _payload(tmp_path / "m", fixtures_dir, _sdc(fixtures_dir, "mixed.sdc"))
    assert warnings == [_GUARD_WARNING]
    assert payload["unmatched_names"] == [_GUARD_ENTRY]
    assert _listed(payload) == {"a_q": True, "g_q": True}


def test_includes_generated_reads_only_active_objects() -> None:
    def off(
        nodes: frozenset[str] = frozenset(), groups: frozenset[int] = frozenset()
    ) -> clocks.SdcInactive:
        return clocks.SdcInactive(nodes, {"t": groups})

    groups = {
        "set_type": "clock_groups",
        "groups": [["cb"], ["ca"], ["cc"]],
        "include_generated_clocks": [[], [], ["cc"]],
    }
    assert clocks.includes_generated("t", groups)
    assert not clocks.includes_generated("t", groups, off(groups=frozenset({2})))
    assert clocks.includes_generated("t", groups, off(groups=frozenset({0})))
    assert not clocks.includes_generated("t", groups, off(nodes=frozenset({"t"})))
    false_path = {"set_type": "false_path", "include_generated_clocks": [["from", "ca"]]}
    assert clocks.includes_generated("p", false_path)
    assert not clocks.includes_generated("p", false_path, off(nodes=frozenset({"p"})))
    assert not clocks.includes_generated("p", {"set_type": "false_path"})
