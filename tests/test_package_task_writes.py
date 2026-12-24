"""Calls of tasks and functions of a package in another file (#576).

Such a call drove its output arguments only if a clocked process could inline the
task. Else the net it drives had no launching register, and the crossing was not
listed. The arguments of every task and function are known to the callers now, and
code of a skipped `` `ifdef `` branch does not keep a task from being inlined.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.parser.package_tasks import Formal, PackageTask, read_formals, stored_formals
from hdl_kgraph.parser.preprocessor import BranchTest, MacroTable, Preprocessor
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import BuildOptions, default_db_path, run_build, run_update
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_Defines = dict[str, str | None]
_ALL: list[_Defines] = [{}, {"UNRELATED": ""}, {"DBG": ""}]
_IDS = ["no_defines", "defines", "dbg"]
_NO_SYNC, _BEFORE, _LOGIC, _SYNC = (
    "no_synchronizer",
    "logic_before_sync",
    "logic_in_chain",
    "n_flop/2",
)


def _payload(root: Path) -> dict[str, Any]:
    """The clock summary of *root*: stored, by graph and by SQL, all the same."""
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return payload


def _build(root: Path, defines: _Defines | None = None) -> dict[str, Any]:
    report = run_build(root, options=BuildOptions(defines=defines or {}))
    assert (report.parse_error_count, report.preproc_warnings) == (0, [])
    return _payload(root)


def _crossings(payload: dict[str, Any]) -> dict[str, tuple[str, float]]:
    """``module.signal -> (synchronizer or why it has none, confidence)``."""
    out: dict[str, tuple[str, float]] = {}
    for entry in payload["cdc_suspects"]:
        sync = entry["synchronizer"]
        kind = f"{sync['kind']}/{sync['stages']}" if sync else entry["why"]
        out[entry["signal_id"].rpartition(":")[2]] = (kind, entry["confidence"])
    return out


_SKIPPED = ["return", "call", "delay", "nonblocking", "read_back", "variable"]
_LISTED = {
    **{f"in_skipped_{name}.m": (_NO_SYNC, 1.0) for name in _SKIPPED},
    **dict.fromkeys(["by_return.m", "by_expression.m", "by_name.m"], (_NO_SYNC, 1.0)),
    **dict.fromkeys(["by_function.m", "in_expression.m", "in_a_task.m"], (_NO_SYNC, 1.0)),
    **dict.fromkeys(["from_comb.m", "by_function_comb.m"], (_BEFORE, 1.0)),
    # Which package's task it is, is not known.
    "two_imports.m": (_NO_SYNC, 0.6),
}


@pytest.mark.parametrize("defines", _ALL, ids=_IDS)
@pytest.mark.parametrize("one_file", [False, True], ids=["two_files", "one_file"])
def test_crossings(tmp_path: Path, fixtures_dir: Path, defines: _Defines, one_file: bool) -> None:
    """They are those of the same code with the package in the caller's file."""
    texts = [
        (fixtures_dir / "package_task_writes" / name).read_text() for name in ("pkg.sv", "tops.sv")
    ]
    for name, text in (
        {"tops.sv": "".join(texts)}.items()
        if one_file
        else zip(("pkg.sv", "tops.sv"), texts, strict=True)
    ):
        (tmp_path / name).write_text(text)
    found = _crossings(_build(tmp_path, defines))
    dbg = "DBG" in defines
    syncs = {
        # A compile with the $display counts what it reads as a condition.
        "with_display.a_q": (_LOGIC if dbg else _SYNC, 1.0),
        "with_return.a_q": (_LOGIC if dbg else _SYNC, 1.0),
        "with_override.a_q": (_LOGIC if dbg or not defines else _SYNC, 1.0),
    }
    assert found == _LISTED | syncs


@pytest.mark.parametrize("defines", _ALL, ids=_IDS)
def test_reset_crossings(tmp_path: Path, fixtures_dir: Path, defines: _Defines) -> None:
    for name in ("pkg.sv", "resets.sv"):
        shutil.copy(fixtures_dir / "package_task_writes" / name, tmp_path)
    rows = _build(tmp_path, defines)["rdc_crossings"]
    names = ["by_comb", "by_expression", "by_return", "by_skipped_return"]
    assert sorted(row["resets"][0] for row in rows) == [f"rst_{name}.m" for name in names]
    assert all(row["launch_domains"] == ["ca"] for row in rows)


def _package(body: str, kind: str = "task") -> dict[str, dict[str, Any]]:
    pp = Preprocessor(base=Path("/"), macros=MacroTable(), branch_mode="both")
    out = pp.preprocess(Path("/p.sv"), f"package pk;\n{body}\nendpackage\n")
    ir = SystemVerilogParser().parse(Path("p.sv"), out.text, line_map=out.line_map)
    assert ir.parse_error_count == 0
    kinds = (NodeKind.TASK, NodeKind.FUNCTION)
    return {n.name: n.attrs for n in ir.nodes if n.kind in kinds}


def test_the_facts_of_a_declaration() -> None:
    attrs = _package(
        "task t(output logic o, input logic i, en);\n  o = i;\n"
        "`ifdef DBG\n  o <= en;\n  return;\n`endif\nendtask\n"
        "`ifdef DBG\nfunction void f(inout logic x\n`ifdef W\n, input logic y\n`endif\n);\n"
        "endfunction\n`endif"
    )
    assert attrs["t"]["arguments"] == [["o", "output"], ["i", "input"], ["en", "input"]]
    # The text is without the code of DBG, which is told by what it moves.
    assert "return" not in attrs["t"]["inline_source"]
    assert "en;" not in attrs["t"]["inline_source"]
    assert attrs["t"]["skipped_code"] == [[["o"], ["en"]]]
    task = PackageTask.of(attrs["f"])
    assert task.formals[0] == Formal("x", "inout")
    assert task.formals[1].branches[-1].condition == "W"
    assert (task.text, task.moves, task.branches[0].condition) == ("", True, "DBG")
    # Both directions of the stored form.
    formals = [Formal("a", "ref"), Formal("b", "input", True, (BranchTest("W", True, False),))]
    assert read_formals(json.loads(json.dumps(stored_formals(formals)))) == formals


def test_code_that_every_compile_has_still_keeps_a_task_from_inlining() -> None:
    skipped = "`ifdef DBG\n  return;\n`endif\n"
    ports = "(output logic o, input logic i)"
    assert "inline_source" in _package(f"task t{ports};\n  o = i;\n{skipped}endtask")["t"]
    for body in ("  return;\n", "`ifndef DBG\n  return;\n`endif\n", "  #1;\n"):
        assert (
            "inline_source"
            not in _package(f"task t{ports};\n  o = i;\n{body}{skipped}endtask")["t"]
        )


def test_a_pure_function_needs_no_second_parse(tmp_path: Path) -> None:
    """A call that only reads its arguments is what a call of an unknown name is."""
    (tmp_path / "p.sv").write_text(
        "package pk;\n  function logic inv(input logic i);\n    return ~i;\n  endfunction\n"
        "endpackage\n"
    )
    (tmp_path / "t.sv").write_text(
        "module t(input logic ck, d, output logic q);\n"
        "  always_ff @(posedge ck) q <= pk::inv(d);\nendmodule\n"
    )
    parsed: list[str] = []
    parse = SystemVerilogParser.parse

    def counted(self: SystemVerilogParser, path: Path, *args: Any, **kwargs: Any) -> Any:
        parsed.append(path.name)
        return parse(self, path, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(SystemVerilogParser, "parse", counted)
        run_build(tmp_path)
        assert sorted(parsed) == ["p.sv", "t.sv"]
        text = (tmp_path / "p.sv").read_text()
        # With an output argument the caller has to know which one it is.
        (tmp_path / "p.sv").write_text(
            text.replace("input logic i", "input logic i, output logic o")
        )
        parsed.clear()
        assert run_update(tmp_path).reparsed["t.sv"] == "calls package task pk.inv"
        assert parsed.count("t.sv") == 2
