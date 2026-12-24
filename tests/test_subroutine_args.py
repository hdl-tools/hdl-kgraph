"""Task and function arguments and `` `ifdef `` branches (#510).

With no defines, an argument of a skipped branch took a place in the argument
list, and gave its direction to the one behind it. A call then drove the wrong
nets, or none, and the crossing from the register it writes was not listed. An
argument now binds and inherits as in a compile without defines, as a port of an
instance does (#487, #488).
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import (
    SUBROUTINE_ARGS_META,
    SUBROUTINE_ARGS_READING,
    BuildOptions,
    default_db_path,
    run_build,
    run_update,
)
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_Defines = dict[str, str | None]
_NONE: _Defines = {}
_UNRELATED: _Defines = {"UNRELATED": ""}
_DBG: _Defines = {"DBG": ""}
_FILES = {
    "hidden": ["hidden.sv"],
    "same": ["same.sv"],
    "same_file": ["same_file.sv"],
    "hier": ["hier/pkg.sv", "hier/tops.sv"],
}
_LISTED, _SYNC = "no_synchronizer", ("n_flop", 2)
_REBUILT = "database predates task arguments bound per `ifdef branch"


def _graph(root: Path, defines: _Defines = _NONE, fallbacks: int = 0) -> Any:
    """Build *root*. *fallbacks*: files whose branches do not parse together."""
    report = run_build(root, options=BuildOptions(defines=defines))
    assert (report.parse_error_count, len(report.preproc_warnings)) == (0, fallbacks)
    graph, _files, _meta = SqliteStore(default_db_path(root)).load()
    return graph


def _verdicts(root: Path) -> dict[str, Any]:
    """``module -> (kind, stages)`` of its one crossing, or why it has none.
    Both summary builders must agree with the stored one."""
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    out: dict[str, Any] = {}
    for entry in payload["cdc_suspects"]:
        module = entry["signal_id"].rpartition(":")[2].partition(".")[0]
        assert module not in out
        sync = entry["synchronizer"]
        out[module] = (sync["kind"], sync["stages"]) if sync else entry["why"]
    return out


def _copy(fixtures_dir: Path, name: str, root: Path) -> None:
    for source in _FILES[name]:
        shutil.copy(fixtures_dir / "subroutine_args" / source, root)


@pytest.mark.parametrize("defines", [_NONE, _UNRELATED], ids=["no_defines", "defines"])
def test_a_call_drives_what_a_compile_without_defines_drives(
    tmp_path: Path, fixtures_dir: Path, defines: _Defines
) -> None:
    _copy(fixtures_dir, "hidden", tmp_path)
    _graph(tmp_path, defines)
    assert _verdicts(tmp_path) == dict.fromkeys(
        [
            "inherits_named",
            "inherits_ordered",
            "written_ordered",
            "old_style",
            "func",
            "void_func",
            "call_only",
            "call_pair",
        ],
        _LISTED,
    )


@pytest.mark.parametrize("defines", [_NONE, _UNRELATED], ids=["no_defines", "defines"])
def test_tasks_of_a_package_and_of_the_file(
    tmp_path: Path, fixtures_dir: Path, defines: _Defines
) -> None:
    """A synchronizer written as a task stays one with an argument of a skipped
    branch, so a normal compile's synchronizer is no false alarm."""
    _copy(fixtures_dir, "same_file", tmp_path)
    _graph(tmp_path, defines)
    calls = ["pkg_written", "pkg_inherits", "pkg_inherits_named", "pkg_plain", "unit_scope"]
    syncs = ["plain", "ordered", "named", "given", "uses", "import"]
    assert _verdicts(tmp_path) == {
        **dict.fromkeys(calls, _LISTED),
        **{f"sync_{name}": _SYNC for name in syncs},
    }


@pytest.mark.parametrize("defines", [_NONE, _UNRELATED], ids=["no_defines", "defines"])
def test_tasks_of_a_package_in_another_file(
    tmp_path: Path, fixtures_dir: Path, defines: _Defines
) -> None:
    _copy(fixtures_dir, "hier", tmp_path)
    _graph(tmp_path, defines)
    calls = ["pkg_written", "pkg_inherits", "pkg_inherits_named", "pkg_plain"]
    assert _verdicts(tmp_path) == {**dict.fromkeys(calls, _LISTED), "pkg_sync": _SYNC}


@pytest.mark.parametrize(
    ("defines", "gone"),
    [
        (_NONE, set()),
        # The whole task and its call are of the skipped branch.
        (_UNRELATED, {"nested"}),
        # Two actuals for the three arguments with DBG, or q1 is an input.
        (_DBG, {"both_branches", "both_branches_first"}),
    ],
    ids=["no_defines", "defines", "debug"],
)
def test_what_stays(tmp_path: Path, fixtures_dir: Path, defines: _Defines, gone: set[str]) -> None:
    _copy(fixtures_dir, "same", tmp_path)
    # The two `both_branches` have no comma between theirs (#440).
    _graph(tmp_path, defines, fallbacks=0 if defines else 1)
    names = {
        "no_conditional",
        "written_named",
        "last",
        "in_both",
        "both_branches",
        "both_branches_first",
        "blank",
        "nested",
    }
    assert _verdicts(tmp_path) == dict.fromkeys(names - gone, _LISTED)


# -- what one call drives ------------------------------------------------------------------


def _driven(root: Path, formals: str, call: str, defines: _Defines = _NONE) -> set[str]:
    """What the process that calls ``task t(formals)`` as ``t(call)`` drives."""
    (root / "t.sv").write_text(
        "module m(input logic clk, input logic a, b, c, output logic x, y, z);\n"
        f"  task automatic t({formals});\n  endtask\n"
        f"  always_ff @(posedge clk) t({call});\nendmodule\n"
    )
    graph = _graph(root, defines)
    return {
        graph.nodes[v]["name"]
        for u, v, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.DRIVES and graph.nodes[u]["kind"] is NodeKind.PROCESS
    }


def _skipped(text: str, other: str = "") -> str:
    return f"\n`ifdef DBG\n{text}\n" + (f"`else\n{other}\n" if other else "") + "`endif\n"


@pytest.mark.parametrize(
    ("formals", "call", "driven"),
    [
        # An argument without a direction has that of the one before it in the
        # compile that reads it.
        ("input i, output o," + _skipped("input g,") + "p", "a, x, y", {"x", "y"}),
        ("output o," + _skipped("input g, h,") + "input i", "x, a", {"x"}),
        ("output o," + _skipped("input g,", "output k,") + "p", "x, y, z", {"x", "y", "z"}),
        # The first is an input, also when a skipped one is before it.
        (_skipped("output g,") + "i, output o", "a, x", {"x"}),
        # By position: an argument of the skipped branch has no place here.
        (_skipped("input g,") + "input i, output o", "a, x", {"x"}),
        ("output o, input i" + _skipped(", input g") + ", output p", "x, a, y", {"x", "y"}),
        # An actual of a skipped branch goes to the argument that branch gives it.
        (
            "output o," + _skipped("output g,") + "input i",
            "x," + _skipped("y,") + "a",
            {"x", "y"},
        ),
        # Both branches give the output actual: each compile drives one of them.
        ("input i, output o, input j", "a," + _skipped("x,", "y,") + "b", {"x", "y"}),
        # One too many drives nothing.
        ("output o", "x, y", {"x"}),
        # The same name in both branches, by name.
        (
            _skipped("input o,", "output o,") + "input i",
            ".o(x), .i(a)",
            {"x"},
        ),
        # Blanks keep their place.
        ("output o," + _skipped("input g,") + "output p, q", "x, , z", {"x", "z"}),
        # Position first, then names.
        ("output o," + _skipped("input g,") + "output p, input i", "x, .i(a), .p(y)", {"x", "y"}),
    ],
    ids=[
        "inherits",
        "inherits_none",
        "inherits_of_its_branch",
        "first_is_an_input",
        "skipped_first",
        "skipped_between",
        "skipped_in_both",
        "either_actual",
        "one_too_many",
        "named_per_branch",
        "blank",
        "position_then_name",
    ],
)
def test_what_a_call_drives(tmp_path: Path, formals: str, call: str, driven: set[str]) -> None:
    assert _driven(tmp_path, formals, call) == driven


@pytest.mark.parametrize(
    ("formals", "call"),
    [
        ("input i, output o," + _skipped("input g,") + "p", "a, x, y"),
        (_skipped("input g,") + "input i, output o", "a, x"),
        ("output o," + _skipped("input g,") + "output p, q", "x, , z"),
        ("output o," + _skipped("output g,") + "input i", "x," + _skipped("y,") + "a"),
    ],
)
def test_no_defines_drives_no_less_than_a_normal_compile(
    tmp_path: Path, formals: str, call: str
) -> None:
    assert _driven(tmp_path, formals, call) >= _driven(tmp_path, formals, call, _UNRELATED)


# -- a package task's stored text (#284) ---------------------------------------------------


def _inline_sources(root: Path) -> dict[str, str | None]:
    graph, _files, _meta = SqliteStore(default_db_path(root)).load()
    return {
        data["name"]: data["attrs"].get("inline_source")
        for _id, data in graph.nodes(data=True)
        if data["kind"] is NodeKind.TASK
    }


def test_the_stored_text_says_which_arguments_are_conditional(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    _copy(fixtures_dir, "hier", tmp_path)
    _graph(tmp_path)
    texts = _inline_sources(tmp_path)
    marked = {name for name, text in texts.items() if (text or "").startswith("// hdl-kgraph ")}
    assert marked == {"written", "inherits", "sync2"}
    assert (texts["plain"] or "").startswith("task automatic plain (")
    # With a define the other branch is not read, so there is nothing to say.
    _graph(tmp_path, _UNRELATED)
    assert all((text or "").startswith("task ") for text in _inline_sources(tmp_path).values())


def test_an_include_guard_is_no_branch_of_an_argument(tmp_path: Path, fixtures_dir: Path) -> None:
    _copy(fixtures_dir, "hier", tmp_path)
    pkg = tmp_path / "pkg.sv"
    pkg.write_text(f"`ifndef PKG_SV\n`define PKG_SV\n{pkg.read_text()}`endif\n")
    _graph(tmp_path)
    texts = _inline_sources(tmp_path)
    assert (texts["plain"] or "").startswith("task automatic plain (")
    assert _verdicts(tmp_path)["pkg_written"] == _LISTED


# -- update of a database built before -----------------------------------------------------


def _forget_marker(root: Path) -> None:
    with closing(sqlite3.connect(default_db_path(root))) as conn, conn:
        conn.execute("DELETE FROM meta WHERE key = ?", (SUBROUTINE_ARGS_META,))


@pytest.mark.parametrize("name", ["hidden", "same_file", "hier"])
def test_update_of_an_older_database_rebuilds_once(
    tmp_path: Path, fixtures_dir: Path, name: str
) -> None:
    _copy(fixtures_dir, name, tmp_path)
    _graph(tmp_path)
    assert run_update(tmp_path).up_to_date
    _forget_marker(tmp_path)
    assert run_update(tmp_path).full_rebuild_reason == _REBUILT
    assert run_update(tmp_path).up_to_date


def test_a_macro_the_file_sets_itself_counts(tmp_path: Path) -> None:
    (tmp_path / "t.sv").write_text(
        "`define OFF\nmodule m;\n  task t(input a,\n`ifndef OFF\n  input b,\n`endif\n"
        "  output c);\n  endtask\nendmodule\n"
    )
    _graph(tmp_path)
    _forget_marker(tmp_path)
    assert run_update(tmp_path).full_rebuild_reason == _REBUILT


@pytest.mark.parametrize(
    ("text", "defines"),
    [
        ("module m;\n  task t(input a, output b);\n  endtask\nendmodule\n", _NONE),
        ("module m(input a,\n`ifdef DBG\n  input b,\n`endif\n  input c);\nendmodule\n", _NONE),
        ("module m;\n  task t(input a,\n`ifdef DBG\n  input b,\n`endif\n  output c);\n"
         "  endtask\nendmodule\n", _UNRELATED),
    ],
    ids=["no_conditional", "no_subroutine", "defines"],
)  # fmt: skip
def test_an_unaffected_older_database_stays_incremental(
    tmp_path: Path, text: str, defines: _Defines
) -> None:
    (tmp_path / "t.sv").write_text(text)
    _graph(tmp_path, defines)
    _forget_marker(tmp_path)
    options = BuildOptions(defines=defines)
    assert run_update(tmp_path, options=options).up_to_date
    with (tmp_path / "t.sv").open("a") as f:
        f.write("// edited\n")
    assert run_update(tmp_path, options=options).full_rebuild_reason is None
    meta = SqliteStore(default_db_path(tmp_path)).load_meta()
    assert meta[SUBROUTINE_ARGS_META] == SUBROUTINE_ARGS_READING
