"""A register, pin or net SDC path into a module that #180 already expands
from another parent still triggers #279 expansion along the path's own parent
(#367).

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

_DIR = "sdc_expansion_overlap"


def _built(
    root: Path, fixtures_dir: Path, sdc: str, sdc_name: str = "clocks.sdc"
) -> tuple[dict[str, Any], list[str]]:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / "overlap.sv", root / "overlap.sv")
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


def _ends(entries: list[dict[str, Any]]) -> list[str]:
    out = []
    for e in entries:
        module = str(e["reader_id"]).split("::process:")[1].split(".")[0]
        out.append("@".join([module, *e.get("instances", ())]))
    return sorted(out)


def _listed(payload: dict[str, Any]) -> list[str]:
    return _ends([e for e in payload["cdc_suspects"] if not e.get("declared_safe")])


def _waived(payload: dict[str, Any]) -> list[str]:
    return _ends(list(payload.get("cdc_suppressed", ())))


@pytest.mark.parametrize(
    ("line", "waived", "listed", "said"),
    [
        # Baseline: sync is expanded under other (#180), real copy serves mid.
        ("", [], ["sync@mid.u_sync"], []),
        # #367: register, register pin, port pin, and net paths under mid/u_top.
        (
            "set_false_path -to [get_cells u_top/u_sync/q_reg]\n",
            ["sync@top.u_top.u_sync"],
            ["sync@top.u_m.u_sync"],
            [],
        ),
        (
            "set_false_path -to [get_pins u_top/u_sync/q_reg/D]\n",
            ["sync@top.u_top.u_sync"],
            ["sync@top.u_m.u_sync"],
            [],
        ),
        (
            "set_false_path -to [get_pins u_top/u_sync/d]\n",
            ["sync@top.u_top.u_sync"],
            ["sync@top.u_m.u_sync"],
            [],
        ),
        (
            "set_false_path -to [get_nets u_top/u_sync/d]\n",
            ["sync@top.u_top.u_sync"],
            ["sync@top.u_m.u_sync"],
            [],
        ),
        # Unchanged boundary rows: instance objects and parent pin.
        (
            "set_false_path -to [get_cells u_top/u_sync]\n",
            ["sync@top.u_top.u_sync"],
            ["sync@top.u_m.u_sync"],
            [],
        ),
        (
            "set_false_path -to [get_cells u_top]\n",
            ["sync@top.u_top.u_sync"],
            ["sync@top.u_m.u_sync"],
            [],
        ),
        (
            "set_false_path -to [get_pins u_top/d]\n",
            ["sync@top.u_top.u_sync"],
            ["sync@top.u_m.u_sync"],
            [],
        ),
        # A path into other (already expanded by #180): no warning. The flop's net
        # is merged with sync's other outputs, so mid is told apart (#516).
        (
            "set_false_path -to [get_cells u_o0/u_os/q_reg]\n",
            [],
            ["sync@top.u_m.u_sync", "sync@top.u_top.u_sync"],
            [],
        ),
        # A missing parent path still matches no net and warns.
        (
            "set_false_path -to [get_cells u_nope/u_sync/q_reg]\n",
            [],
            ["sync@mid.u_sync"],
            ["u_nope/u_sync/q_reg"],
        ),
    ],
    ids=[
        "none",
        "register-cell",
        "register-d-pin",
        "port-pin",
        "net-path",
        "instance-path",
        "parent-instance",
        "parent-pin",
        "already-expanded-other",
        "missing-parent",
    ],
)
def test_register_and_pin_paths_with_other_parent_180_expansion(
    tmp_path: Path,
    fixtures_dir: Path,
    line: str,
    waived: list[str],
    listed: list[str],
    said: list[str],
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, line)
    assert _waived(payload) == waived
    assert _listed(payload) == listed
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said
    assert warnings == [
        f"SDC set_false_path object {name!r} (c.sdc:3) matches no net; it waives nothing"
        for name in said
    ]


def test_overlap_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "", "overlap.sdc")
    assert _waived(payload) == ["sync@top.u_top.u_sync"]
    assert _listed(payload) == ["sync@top.u_m.u_sync"]
    assert payload.get("unmatched_names", []) == []
    assert warnings == []
