"""The width of a net with unpacked dimensions, `reg q [7:0]` (#509).

The multi-bit check read the packed range only, so eight bits sent through a
two-flop synchronizer passed as `n_flop`: synchronized, with no warning.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary, synchronizers
from hdl_kgraph.graph.synchronizers import many_elements
from hdl_kgraph.pipeline import (
    CDC_READING,
    CDC_READING_META,
    default_db_path,
    run_build,
    run_update,
)
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_UNSAFE = ("multi_bit_n_flop", 2)
_SAFE = ("n_flop", 2)


def _verdicts(root: Path) -> dict[str, Any]:
    """``module -> (kind, stages)`` of its one crossing, or the reason it has
    none, from the stored summary. Both builders must agree with it."""
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return _by_module(payload)


def _by_module(payload: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for entry in payload["cdc_suspects"]:
        module = entry["signal_id"].rpartition(":")[2].partition(".")[0]
        assert module not in out
        sync = entry["synchronizer"]
        out[module] = (sync["kind"], sync["stages"]) if sync else entry["why"]
    unsafe = sum(verdict != _SAFE for verdict in out.values())
    assert payload["unsynchronized_count"] == unsafe
    return out


def _copy(fixtures_dir: Path, name: str, root: Path) -> None:
    source = fixtures_dir / "unpacked_width" / name
    for path in source.iterdir() if source.is_dir() else [source]:
        shutil.copy(path, root)


def test_an_unpacked_array_is_multi_bit(tmp_path: Path, fixtures_dir: Path) -> None:
    _copy(fixtures_dir, "wide.sv", tmp_path)
    run_build(tmp_path)
    assert _verdicts(tmp_path) == dict.fromkeys(
        ["ansi_port", "internal", "sized", "parametric", "two_dims", "non_ansi", "per_element"],
        _UNSAFE,
    )


def test_an_array_into_a_synchronizer_module(tmp_path: Path, fixtures_dir: Path) -> None:
    _copy(fixtures_dir, "hier", tmp_path)
    run_build(tmp_path)
    assert _verdicts(tmp_path) == {"sync": _UNSAFE}


def test_what_stays(tmp_path: Path, fixtures_dir: Path) -> None:
    _copy(fixtures_dir, "same.sv", tmp_path)
    run_build(tmp_path)
    assert _verdicts(tmp_path) == {
        "packed_range": _UNSAFE,
        "packed_elements": _UNSAFE,
        "scalar": _SAFE,
        "one_element": _SAFE,
        "one_sized": _SAFE,
        "stage_array": _SAFE,
        "memory": "logic_in_chain",
        "wide_memory": "logic_in_chain",
    }


def test_one_constant_element_counts_as_the_whole_array(tmp_path: Path, fixtures_dir: Path) -> None:
    """A decision, not a finding: one bit crosses here, so both are false alarms.
    The width of the net counts for an array as for a packed vector (#509)."""
    _copy(fixtures_dir, "element.sv", tmp_path)
    run_build(tmp_path)
    assert _verdicts(tmp_path) == {"unpacked_element": _UNSAFE, "packed_bit": _UNSAFE}


@pytest.mark.parametrize(
    ("dims", "many"),
    [
        ("", False),
        ("[1]", False),
        ("[ 1 ]", False),
        ("[0:0]", False),
        ("[3:3][1]", False),
        ("[8]", True),
        ("[7:0]", True),
        ("[0:0][2]", True),
        # An unknown size counts as many, as it does for a packed range.
        ("[N]", True),
        ("[N-1:0]", True),
        ("[$]", True),
        ("[]", True),
        ("[string]", True),
        ("[SIZE[1]]", True),
    ],
)
def test_many_elements(dims: str, many: bool) -> None:
    assert many_elements(dims) is many


# -- update of a database built before ------------------------------------------------


def _build_before(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Build *root* as a version before #509 did: another tool, without the key."""
    with monkeypatch.context() as patched:
        patched.setattr(synchronizers, "many_elements", lambda dims: False)
        run_build(root)
    with closing(sqlite3.connect(default_db_path(root))) as conn, conn:
        conn.execute("DELETE FROM meta WHERE key = ?", (CDC_READING_META,))
        conn.execute(
            "UPDATE meta SET value = json_set(value, '$.tool', 'older') WHERE key = ?",
            ("summary_inputs",),
        )


def _stored(root: Path) -> dict[str, Any]:
    payload = SqliteStore(default_db_path(root)).load_summary("clock_domains")
    return _by_module(json.loads(payload or ""))


def test_update_does_not_keep_an_older_verdict(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No file changed, and the graph is right: only the summaries are computed
    again, once."""
    _copy(fixtures_dir, "hier", tmp_path)
    _build_before(tmp_path, monkeypatch)
    assert _stored(tmp_path) == {"sync": _SAFE}
    messages: list[str] = []
    report = run_update(tmp_path, progress=messages.append)
    assert (report.full_rebuild_reason, report.up_to_date, report.reparsed) == (None, False, {})
    assert "recomputing summaries (database predates the width of unpacked arrays)" in messages
    assert _verdicts(tmp_path) == {"sync": _UNSAFE}
    assert SqliteStore(default_db_path(tmp_path)).load_meta()[CDC_READING_META] == CDC_READING
    assert run_update(tmp_path).up_to_date


def test_an_edit_that_changes_no_row_does_not_keep_it_either(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Such an `update` keeps the summaries (#454), but not those of another
    version of the tool."""
    _copy(fixtures_dir, "hier", tmp_path)
    _build_before(tmp_path, monkeypatch)
    with (tmp_path / "top.sv").open("a") as f:
        f.write("// edited\n")
    report = run_update(tmp_path)
    assert (report.full_rebuild_reason, list(report.reparsed)) == (None, ["top.sv"])
    assert _verdicts(tmp_path) == {"sync": _UNSAFE}
    assert run_update(tmp_path).up_to_date


def test_a_database_the_change_does_not_concern_stays_up_to_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No array, one of a single element, and one of wide elements."""
    (tmp_path / "t.sv").write_text(
        "module t(input logic a, input logic b [0:0], input logic [7:0] c [0:3]);\nendmodule\n"
    )
    _build_before(tmp_path, monkeypatch)
    assert run_update(tmp_path).up_to_date
