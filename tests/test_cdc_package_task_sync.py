"""CDC: a synchronizer written in a package task of another file (#284).

#272 inlines a task a clocked process calls only when the same file declares
it. A package task called as ``pkg::t()`` or by a name an ``import`` brings in
is now inlined too, with the same rules, when the package is in another file:
pass 1 keeps the text of each package task whose body could be inlined
(``inline_source``), and the pipeline re-parses a caller that looked such a
task up (``task_calls``) once every file is parsed. The fixtures live in
``fixtures/package_task_sync/`` so the shared fixture corpus keeps its CDC
list.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "package_task_sync"
_ALL = ("sync_pkg.sv", "qualified.sv", "wildcard.sv", "explicit.sv", "refused.sv")


def _build(tmp_path: Path, fixtures_dir: Path, names: tuple[str, ...]) -> dict[str, Any]:
    for name in names:
        shutil.copy(fixtures_dir / _DIR / name, tmp_path / name)
    run_build(tmp_path)
    return _payload(tmp_path)


def _payload(root: Path) -> dict[str, Any]:
    """The stored clock payload, checked == NetworkX == SQL."""
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    return payload


def _verdicts(payload: dict[str, Any]) -> dict[str, str]:
    """``module -> n_flop/2 | why`` for each reader process."""
    out: dict[str, str] = {}
    for entry in payload.get("cdc_suspects", []):
        module = entry["reader_id"].split(":process:")[1].split(".")[0]
        sync = entry.get("synchronizer")
        out[module] = f"{sync['kind']}/{sync['stages']}" if sync else entry["why"]
    return out


def test_package_tasks_of_another_file(tmp_path: Path, fixtures_dir: Path) -> None:
    assert _verdicts(_build(tmp_path, fixtures_dir, _ALL)) == {
        "pt_qualified": "n_flop/2",  # sync_pkg::sync2(...)
        "pt_wildcard": "n_flop/2",  # import sync_pkg::*; sync2(...)
        "pt_explicit": "n_flop/2",  # import sync_pkg::sync2; formals by name
        # Not inlined: the call keeps its conservative facts.
        "pt_logic": "logic_in_chain",  # logic between the stages
        "pt_wait": "logic_in_chain",  # a timing control in the body
        "pt_ambiguous": "logic_in_chain",  # two wildcard packages declare it
        "pt_select": "logic_in_chain",  # an argument is not a bare net
    }


def test_without_the_package_file(tmp_path: Path, fixtures_dir: Path) -> None:
    """The callers alone stay conservative (the issue's main behaviour)."""
    verdicts = _verdicts(_build(tmp_path, fixtures_dir, _ALL[1:]))
    assert set(verdicts.values()) == {"logic_in_chain"}


def test_package_in_the_callers_file(tmp_path: Path, fixtures_dir: Path) -> None:
    """``pkg::t()`` of a package in the same file needs no other file."""
    assert _verdicts(_build(tmp_path, fixtures_dir, ("same_file.sv",))) == {
        "pt_same_file": "n_flop/2"
    }


def _process(text: str, extern: dict[str, str] | None = None) -> dict[str, Any]:
    ir = SystemVerilogParser().parse(Path("t.sv"), text, extern_tasks=extern)
    procs = [n.attrs for n in ir.nodes if n.kind is NodeKind.PROCESS]
    return procs[-1]


_KEYS = ("assigns", "blocking", "cond_reads")


def test_facts_equal_the_same_file_task(fixtures_dir: Path) -> None:
    """Inlining another file's package task gives the facts of the same task
    declared in the caller's module (#272)."""
    pkg = SystemVerilogParser().parse(
        Path("sync_pkg.sv"), (fixtures_dir / _DIR / "sync_pkg.sv").read_text()
    )
    extern = {
        n.qualified_name: n.attrs["inline_source"]
        for n in pkg.nodes
        if n.kind is NodeKind.TASK and "inline_source" in n.attrs
    }
    assert sorted(extern) == ["other_pkg.sync2", "sync_pkg.sync2", "sync_pkg.sync2_logic"]
    caller = (fixtures_dir / _DIR / "qualified.sv").read_text()
    across = _process(caller, extern)
    assert across["task_calls"] == ["sync_pkg.sync2"]
    local = _process(
        caller.replace("sync_pkg::sync2", "sync2").replace(
            "logic a_q, s1, s2;",
            "logic a_q, s1, s2;\n" + extern["sync_pkg.sync2"],
        )
    )
    assert {k: across.get(k) for k in _KEYS} == {k: local.get(k) for k in _KEYS}
    # Without the index the call is unknown: its arguments are condition reads.
    alone = _process(caller)
    assert alone["task_calls"] == ["sync_pkg.sync2"]
    assert alone["cond_reads"] == ["a_q", "s1", "s2"]


def test_class_method_calls_stay_out(fixtures_dir: Path) -> None:
    text = (
        "module m(input logic clk, a); logic s1, s2;\n"
        "  always_ff @(posedge clk) obj.sync2(a, s1, s2);\nendmodule\n"
    )
    attrs = _process(text, {"obj.sync2": "task sync2(input d); endtask"})
    assert "task_calls" not in attrs


def test_combinational_process_records_its_calls(fixtures_dir: Path) -> None:
    """A task drives a net from `always_comb`, too (#576)."""
    text = (
        "module m(input logic a); logic s1, s2;\n"
        "  always_comb sync_pkg::sync2(a, s1, s2);\nendmodule\n"
    )
    assert _process(text)["task_calls"] == ["sync_pkg.sync2"]


# -- update == build -----------------------------------------------------------


def _set_task(root: Path, body: str) -> None:
    (root / "sync_pkg.sv").write_text(
        "package sync_pkg;\n"
        "  task automatic sync2(input logic d, input logic en, ref logic s1, ref logic s2);\n"
        f"    {body}\n  endtask\nendpackage\n"
    )


_CALLER = """\
module pt_top(input logic clk_a, input logic clk_b, input logic d, input logic en,
              output logic q);
  import sync_pkg::*;
  logic a_q, s1, s2;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) begin
    sync2(a_q, en, s1, s2);
    q <= s2;
  end
endmodule
"""
_GOOD = "s2 = s1; s1 = d;"
_LOGIC = "s2 = s1 & en; s1 = d;"


def _edit_good_to_logic(root: Path) -> None:
    _set_task(root, _LOGIC)


def _edit_logic_to_good(root: Path) -> None:
    _set_task(root, _GOOD)


def _edit_remove_package(root: Path) -> None:
    (root / "sync_pkg.sv").unlink()


def _edit_caller(root: Path) -> None:
    (root / "top.sv").write_text(_CALLER.replace("q <= s2;", "q <= s2; // edited"))


def _edit_touch_package(root: Path) -> None:
    (root / "sync_pkg.sv").write_text((root / "sync_pkg.sv").read_text() + "// touched\n")


@pytest.mark.parametrize("bounded", [False, True], ids=["inmem", "bounded"])
@pytest.mark.parametrize(
    ("start", "edit", "verdict", "caller"),
    [
        (_GOOD, _edit_good_to_logic, "logic_in_chain", "calls package task sync_pkg.sync2"),
        (_LOGIC, _edit_logic_to_good, "n_flop/2", "calls package task sync_pkg.sync2"),
        # The package file is added, or removed.
        (None, _edit_logic_to_good, "n_flop/2", "calls package task sync_pkg.sync2"),
        (_GOOD, _edit_remove_package, "logic_in_chain", "calls package task sync_pkg.sync2"),
        (_GOOD, _edit_caller, "n_flop/2", "changed"),  # the package file is clean
        # The task's text is unchanged: its caller is not re-parsed.
        (_GOOD, _edit_touch_package, "n_flop/2", None),
    ],
    ids=["to-logic", "to-good", "add-package", "remove-package", "edit-caller", "touch"],
)
def test_update_matches_build(
    tmp_path: Path,
    start: str | None,
    edit: Any,
    verdict: str,
    caller: str | None,
    bounded: bool,
) -> None:
    """Editing the package task (away from its callers) then ``update`` gives
    what a fresh ``build`` gives, without a full rebuild."""
    (tmp_path / "top.sv").write_text(_CALLER)
    if start is not None:
        _set_task(tmp_path, start)
    run_build(tmp_path)
    edit(tmp_path)
    report = run_update(tmp_path, options=BuildOptions(bounded_link=bounded))
    assert report.full_rebuild_reason is None
    assert report.reparsed.get("top.sv") == caller
    incremental = _payload(tmp_path)
    graph = SqliteStore(default_db_path(tmp_path)).load()[0]
    inc_nodes = sorted(
        (n, json.dumps(d["attrs"], sort_keys=True)) for n, d in graph.nodes(data=True)
    )
    run_build(tmp_path)
    assert incremental == _payload(tmp_path)
    graph = SqliteStore(default_db_path(tmp_path)).load()[0]
    assert inc_nodes == sorted(
        (n, json.dumps(d["attrs"], sort_keys=True)) for n, d in graph.nodes(data=True)
    )
    assert _verdicts(incremental) == {"pt_top": verdict}
