"""``get_cells {u_arr[*]}`` (and ``{gen_blk[*].u_sync}``) triggers #279
per-instance expansion when the instantiated module is shared with other
instances (#366).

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

_DIR = "sdc_array_wildcard"


def _built(
    root: Path, fixtures_dir: Path, sdc: str, sdc_name: str = "clocks.sdc"
) -> tuple[dict[str, Any], list[str]]:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / "shared.sv", root / "shared.sv")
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
    ("line", "waived", "listed"),
    [
        # Baseline: neither sync nor gsync expanded.
        ("", [], ["gsync", "sync"]),
        # #366: {u_arr[*]} expands sync so u_arr is waived and u_other stays listed.
        (
            "set_false_path -to [get_cells {u_arr[*]}]\n",
            ["sync@top.u_arr"],
            ["gsync", "sync@top.u_other"],
        ),
        # #366: {gen_blk[*].u_sync} expands gsync so gen_blk's u_sync is waived
        # and u_gother stays listed.
        (
            "set_false_path -to [get_cells {gen_blk[*].u_sync}]\n",
            ["gsync@top.gen_blk[*].u_sync"],  # top.u_sync before #393
            ["gsync@top.u_gother", "sync"],
        ),
        # Unchanged boundary rows (the bare array name: test_bare_array).
        (
            "set_false_path -to [get_cells {u_arr[*]/q_reg}]\n",
            ["sync@top.u_arr"],
            ["gsync", "sync@top.u_other"],
        ),
        (
            "set_false_path -to [get_cells {u_arr[1]}]\n",
            ["sync@top.u_arr[1]"],
            ["gsync", "sync@top.u_arr[0]", "sync@top.u_other"],
        ),
        (
            "set_false_path -to [get_cells u_other]\n",
            ["sync@top.u_other"],
            ["gsync", "sync@top.u_arr"],
        ),
        # Plain leaf glob still matches and expands sync.
        (
            "set_false_path -to [get_cells u_a*]\n",
            ["sync@top.u_arr"],
            ["gsync", "sync@top.u_other"],
        ),
    ],
    ids=[
        "none",
        "array-wildcard",
        "gen-loop-wildcard",
        "array-wildcard-reg",
        "array-element",
        "other-instance",
        "leaf-glob",
    ],
)
def test_wildcard_select_expands_shared_module(
    tmp_path: Path,
    fixtures_dir: Path,
    line: str,
    waived: list[str],
    listed: list[str],
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, line)
    assert _waived(payload) == waived
    assert _listed(payload) == listed
    assert payload.get("unmatched_names", []) == []
    assert warnings == []


def test_bare_array(tmp_path: Path, fixtures_dir: Path) -> None:
    """``get_cells u_arr`` names no element of the array (#427; before, it
    waived every element and expanded sync): nothing is waived, and the
    warning and entry suggest ``u_arr[*]``."""
    payload, warnings = _built(tmp_path, fixtures_dir, "set_false_path -to [get_cells u_arr]\n")
    assert _waived(payload) == []
    assert _listed(payload) == ["gsync", "sync"]
    assert payload["unmatched_names"] == [
        {
            "source": "set_false_path",
            "name": "u_arr",
            "file": "c.sdc",
            "line": 3,
            "indexed": "u_arr[*]",
        }
    ]
    assert warnings == [
        "SDC set_false_path object 'u_arr' (c.sdc:3) matches no net; it waives nothing; "
        "it names an instance array or generate loop without an index, which names no element: "
        "write {u_arr[*]} for every element"
    ]


def test_wildcard_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "", "wildcard.sdc")
    # gen_blk's copy reads its loop for every iteration (#393; top.u_sync before).
    assert _waived(payload) == ["gsync@top.gen_blk[*].u_sync", "sync@top.u_arr"]
    assert _listed(payload) == ["gsync@top.u_gother", "sync@top.u_other"]
    assert payload.get("unmatched_names", []) == []
    assert warnings == []
