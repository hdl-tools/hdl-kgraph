"""``unmatched_names`` follows :data:`clocks.UNMATCHED_SOURCES` order with
undecided false paths too (#322).

The ``sdc_undecided_false_path`` entries (#314) are found while the
crossings are matched, after :func:`clocks.unmatched_names` has ordered the
list: :func:`clocks.note_undecided` puts them in their place, after
``sdc_half_false_path`` and before ``sdc_generated_clock`` (#311), for the
CDC report and again for the RDC view, keeping the order within each
source. NetworkX == stored == SQL.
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
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_unmatched_order"

_GENERATED = {
    "source": "sdc_generated_clock",
    "name": "gdiv",
    "file": "c.sdc",
    "line": 4,
    "reason": "master_clock",
}


def _payloads(root: Path, fixtures_dir: Path, sv: str, sdc: str) -> list[dict[str, Any]]:
    """The NetworkX, stored and SQL clock payloads of *sv* with *sdc*."""
    shutil.copy(fixtures_dir / _DIR / sv, root / sv)
    shutil.copy(fixtures_dir / _DIR / sdc, root / "c.sdc")
    run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    stored = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    with SqliteStore(db)._connect() as conn:
        sql = clock_summary_sql(conn)
    return [summary.clock_summary(graph), stored, sql]


@pytest.mark.parametrize(
    ("sv", "sdc", "undecided", "rdc"),
    [
        ("undecided.sv", "c.sdc", "a qb", []),
        ("rdc.sv", "rdc.sdc", "r qb", [["cb"]]),
    ],
    ids=["cdc", "rdc"],
)
def test_undecided_before_generated_clock(
    tmp_path: Path,
    fixtures_dir: Path,
    sv: str,
    sdc: str,
    undecided: str,
    rdc: list[list[str]],
) -> None:
    """Both sources present: ``sdc_undecided_false_path`` comes first, in the
    NetworkX, stored and SQL payloads alike (the issue's repro, and a
    reset-domain crossing)."""
    expected = [
        {"source": "sdc_undecided_false_path", "name": undecided, "file": "c.sdc", "line": 3},
        _GENERATED,
    ]
    payloads = _payloads(tmp_path, fixtures_dir, sv, sdc)
    for payload in payloads:
        assert payload["unmatched_names"] == expected
        assert payload["unmatched_name_count"] == 2
        assert [e["reset_domains"] for e in payload.get("rdc_crossings", [])] == rdc
    assert payloads[0] == payloads[1] == payloads[2]
    sources = [r["source"] for r in payloads[0]["unmatched_names"]]
    assert sorted(sources, key=clocks.UNMATCHED_SOURCES.index) == sources


def test_generated_clock_alone_unchanged(tmp_path: Path, fixtures_dir: Path) -> None:
    """The nearest case: with the false path decided (it names no net the
    process drives besides ``qb``), only the generated clock is listed."""
    shutil.copy(fixtures_dir / _DIR / "c.sdc", tmp_path / "c.sdc")
    text = (fixtures_dir / _DIR / "undecided.sv").read_text()
    (tmp_path / "undecided.sv").write_text(
        text.replace("    qb2 <= d2;\n", "").replace(
            "always_ff @(posedge cb) begin",
            "always_comb qb2 = d2;\n  always_ff @(posedge cb) begin",
        )
    )
    run_build(tmp_path, options=BuildOptions())
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert payload["unmatched_names"] == [_GENERATED]


def _index(unmatched: list[dict[str, Any]]) -> clocks.CdcIndex:
    index = clocks.CdcIndex({}, {}, {}, {}, {})
    index.unmatched = unmatched
    index.false_path_notes = {
        "tc_b": ("b q", "c.sdc", 7),
        "tc_a": ("a q", "c.sdc", 3),
    }
    return index


def test_note_undecided_keeps_source_order_on_each_call() -> None:
    """Each call (the CDC report's, then the RDC view's) leaves the list in
    source order; the other sources keep their own order, the undecided
    entries are sorted."""
    half = {"source": "sdc_half_false_path", "name": "z", "file": "c.sdc", "line": 1}
    gen_b = {"source": "sdc_generated_clock", "name": "gb", "file": "c.sdc", "line": 9}
    gen_a = {"source": "sdc_generated_clock", "name": "ga", "file": "c.sdc", "line": 8}
    static = {"source": "static", "name": "s"}
    index = _index([static, half, gen_b, gen_a])
    clocks.note_undecided(index, {"tc_b"})
    entry_b = {"source": "sdc_undecided_false_path", "name": "b q", "file": "c.sdc", "line": 7}
    assert index.unmatched == [static, half, entry_b, gen_b, gen_a]
    clocks.note_undecided(index, {"tc_a", "tc_b"})
    entry_a = {"source": "sdc_undecided_false_path", "name": "a q", "file": "c.sdc", "line": 3}
    assert index.unmatched == [static, half, entry_a, entry_b, gen_b, gen_a]
    # Nothing new: the list is left as it is.
    before = list(index.unmatched)
    clocks.note_undecided(index, {"tc_a"})
    assert index.unmatched == before
