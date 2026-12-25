"""`s++`, `s--` and a streaming target write their operand (#660).

They were not read as assignments, so a register written in no other way had
no driver and the crossing it launches was not listed, without a word. The
variable of a loop (`i++` in a `for`) is no such register: its process sets it
before it reads it (#750).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "increment_writes"

#: module -> the crossings (signal, launch, capture, synchronizer or reason).
_WRITES = {
    "post_inc": {("s", "ca", "cb", "no_synchronizer")},
    "pre_inc": {("s", "ca", "cb", "no_synchronizer")},
    "post_dec": {("s", "ca", "cb", "no_synchronizer")},
    "stream": {("s", "ca", "cb", "no_synchronizer")},
    "stream_parts": {
        ("s", "ca", "cb", "no_synchronizer"),
        ("t", "ca", "cb", "no_synchronizer"),
    },
    "stream_assign": {("s", "ca", "cb", "logic_before_sync")},
    "member": {("s", "ca", "cb", "no_synchronizer")},
    "element": {("s", "ca", "cb", "no_synchronizer")},
    "comb": {("s", "ca", "cb", "logic_before_sync")},
    "in_value": {("s", "ca", "cb", "no_synchronizer")},
    "in_condition": {("s", "ca", "cb", "no_synchronizer")},
    "in_task": {("s", "ca", "cb", "no_synchronizer")},
    "in_function": {("s", "ca", "cb", "no_synchronizer")},
    "in_package_task": {("s", "ca", "cb", "no_synchronizer")},
    "task_output": {("s", "ca", "cb", "no_synchronizer")},
    "beside_sync": {("s", "ca", "cb", "n_flop")},
}
_LOOPS = {
    "local_loop": {("s", "ca", "cb")},
    "module_loop": {("s", "ca", "cb")},
    "counter_in_loop": {("s", "ca", "cb")},
    "step_of_another": {("s", "ca", "cb")},
}


def _crossings(root: Path) -> dict[str, set[tuple[str, ...]]]:
    """What each module lists. Both builders must agree with the stored summary."""
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    out: dict[str, set[tuple[str, ...]]] = {}
    for entry in payload["cdc_suspects"]:
        module = entry["signal_id"].rpartition(":")[2].partition(".")[0]
        sync = entry["synchronizer"]
        out.setdefault(module, set()).add(
            (
                entry["signal_name"],
                entry["driver_domain"].rpartition(".")[2],
                entry["reader_domain"].rpartition(".")[2],
                sync["kind"] if sync else entry["why"],
            )
        )
    return out


def _build(fixtures_dir: Path, name: str, root: Path) -> None:
    shutil.copy(fixtures_dir / _DIR / name, root)
    run_build(root)


@pytest.fixture(scope="module")
def written(
    tmp_path_factory: pytest.TempPathFactory, fixtures_dir: Path
) -> dict[str, set[tuple[str, ...]]]:
    root = tmp_path_factory.mktemp("writes")
    _build(fixtures_dir, "writes.sv", root)
    return _crossings(root)


@pytest.mark.parametrize("module", _WRITES)
def test_a_register_that_is_only_stepped_or_streamed_into_launches(
    written: dict[str, set[tuple[str, ...]]], module: str
) -> None:
    assert written.get(module) == _WRITES[module]


def test_a_step_is_no_synchronizer_stage(written: dict[str, set[tuple[str, ...]]]) -> None:
    ((signal, launch, capture, verdict),) = written["read_behind"]
    assert (signal, launch, capture) == ("s", "ca", "cb")
    assert verdict != "n_flop"


def test_a_loop_variable_is_no_register(tmp_path: Path, fixtures_dir: Path) -> None:
    _build(fixtures_dir, "loops.sv", tmp_path)
    listed = {m: {row[:3] for row in rows} for m, rows in _crossings(tmp_path).items()}
    assert listed == _LOOPS
    graph = SqliteStore(default_db_path(tmp_path)).load()[0]
    driven = {
        graph.nodes[dst]["name"]
        for _src, dst, data in graph.edges(data=True)
        if data["kind"] is EdgeKind.DRIVES
    }
    assert driven == {"s", "y", "i", "j"}  # those of the module are written (#750)


@pytest.mark.parametrize(
    ("statement", "assigns", "reads"),
    [
        ("s++;", [["s", "logic", ["s"], []]], ["s"]),
        ("s[x]--;", [["s", "logic", ["s"], ["x"]]], ["s", "x"]),
        ("{<<{s}} <= x;", [["s", "logic", ["x"], []]], ["x"]),
        ("{{<<{s}}, q} <= x;", [["q", "logic", ["x"], []], ["s", "logic", ["x"], []]], ["x"]),
        ("{s, q} <= x;", [["q", "copy", ["x"], []], ["s", "copy", ["x"], []]], ["x"]),
        ("q <= s++;", [["q", "logic", ["s"], []], ["s", "logic", ["s"], []]], ["s"]),
        ("begin int n; n++; q <= x; end", [["q", "copy", ["x"], []]], ["x"]),
    ],
)
def test_what_the_process_records(
    tmp_path: Path, statement: str, assigns: list[list[object]], reads: list[str]
) -> None:
    (tmp_path / "t.sv").write_text(
        "module t(input logic ck, input logic [3:0] x, output logic [3:0] s, q);\n"
        f"  always_ff @(posedge ck) {statement}\nendmodule\n"
    )
    run_build(tmp_path)
    graph = SqliteStore(default_db_path(tmp_path)).load()[0]
    ((proc, data),) = ((n, d) for n, d in graph.nodes(data=True) if d["kind"] is NodeKind.PROCESS)
    assert data["attrs"]["assigns"] == assigns
    by_kind = {
        kind: sorted(
            graph.nodes[dst]["name"]
            for _src, dst, edge in graph.out_edges(proc, data=True)
            if edge["kind"] is kind
        )
        for kind in (EdgeKind.DRIVES, EdgeKind.READS)
    }
    assert by_kind[EdgeKind.DRIVES] == [fact[0] for fact in assigns]
    assert by_kind[EdgeKind.READS] == reads


def test_a_stepped_register_beside_a_hold_does_not_only_hold(tmp_path: Path) -> None:
    (tmp_path / "t.sv").write_text(
        "module t(input logic ck, e, output logic [3:0] s);\n"
        "  always_ff @(posedge ck) if (e) s++; else s <= s;\nendmodule\n"
    )
    run_build(tmp_path)
    graph = SqliteStore(default_db_path(tmp_path)).load()[0]
    (attrs,) = (d["attrs"] for _n, d in graph.nodes(data=True) if d["kind"] is NodeKind.PROCESS)
    assert "holds" not in attrs
