"""Tasks and functions that several `` `ifdef `` branches declare (#575).

With no defines, a call to such a name meant the first declaration in the text, or
none, so the crossing through the one a compile without defines has was not listed.
It now means that one, and at 0.6 those of the other compiles too.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.parser.preprocessor import BranchTest, MacroTable, Preprocessor
from hdl_kgraph.parser.systemverilog import SystemVerilogParser, _ways
from hdl_kgraph.pipeline import BuildOptions, default_db_path, run_build, run_update
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_Defines = dict[str, str | None]
_NONE: _Defines = {}
_UNRELATED: _Defines = {"UNRELATED": ""}
_FPGA: _Defines = {"FPGA": ""}
_HIER = ["hier/pkg.sv", "hier/tops.sv"]
_NO_SYNC, _LOGIC, _SYNC = "no_synchronizer", "logic_in_chain", "n_flop/2"


def _payload(root: Path) -> dict[str, Any]:
    """The clock summary of *root*: stored, by graph and by SQL, all the same."""
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return payload


def _build(root: Path, defines: _Defines = _NONE) -> dict[str, Any]:
    report = run_build(root, options=BuildOptions(defines=defines))
    assert (report.parse_error_count, report.preproc_warnings) == (0, [])
    return _payload(root)


def _crossings(payload: dict[str, Any]) -> dict[str, tuple[str, float]]:
    """``module.signal -> (synchronizer or why it has none, confidence)``."""
    out: dict[str, tuple[str, float]] = {}
    for entry in payload["cdc_suspects"]:
        name = entry["signal_id"].rpartition(":")[2]
        assert name not in out
        sync = entry["synchronizer"]
        kind = f"{sync['kind']}/{sync['stages']}" if sync else entry["why"]
        out[name] = (kind, entry["confidence"])
    return out


def _of(
    root: Path, fixtures_dir: Path, names: list[str], defines: _Defines = _NONE
) -> dict[str, tuple[str, float]]:
    for name in names:
        shutil.copy(fixtures_dir / "subroutine_branches" / name, root)
    return _crossings(_build(root, defines))


#: Per file: the crossings of a compile without defines.
_COMPILED = {
    "same.sv": {
        "skipped_first.m": _NO_SYNC,
        "selected_first.m": _NO_SYNC,
        "other_arguments.m": _NO_SYNC,
        "reads.a_q": _LOGIC,
        "reads_ifndef.a_q": _LOGIC,
        "nested.m": _NO_SYNC,
        "in_assigns.w0": "logic_before_sync",
        "in_assigns.w1": "logic_before_sync",
        "chain.m": _NO_SYNC,
        "sync.a_q": _SYNC,
    },
    "unit.sv": dict.fromkeys(
        ["of_unit.m", "of_unit_other.m", "of_near_package.m", "of_near_scope.m"], _NO_SYNC
    ),
    "hier": {
        **dict.fromkeys(
            ["far_import.m", "far_scope.m", "far_bodies.m", "far_either.m", "far_or_own.m"],
            _NO_SYNC,
        ),
        "far_sync.a_q": _SYNC,
    },
}


@pytest.mark.parametrize("defines", [_NONE, _UNRELATED], ids=["no_defines", "defines"])
@pytest.mark.parametrize("name", list(_COMPILED))
def test_the_declaration_that_is_compiled(
    tmp_path: Path, fixtures_dir: Path, name: str, defines: _Defines
) -> None:
    files = _HIER if name == "hier" else [name]
    found = _of(tmp_path, fixtures_dir, files, defines)
    assert found == {signal: (kind, 1.0) for signal, kind in _COMPILED[name].items()}


@pytest.mark.parametrize(
    ("defines", "confidence"), [(_NONE, 0.6), (_UNRELATED, None), (_FPGA, 1.0)]
)
def test_the_declaration_of_a_skipped_branch(
    tmp_path: Path, fixtures_dir: Path, defines: _Defines, confidence: float | None
) -> None:
    """Its crossings are listed at 0.6, as those of other code of such a branch.
    A name that one branch only declares needs that branch, so it counts in full."""
    names = ["drives.m", "drives_argument.m", "nested_skipped.m", "swaps.a_q"]
    expected = {name: (_NO_SYNC, confidence) for name in names if confidence}
    if confidence:
        expected["reads_skipped.w"] = ("logic_before_sync", confidence)
        expected["only_one.m"] = (_NO_SYNC, 1.0)
    assert _of(tmp_path, fixtures_dir, ["skipped.sv"], defines) == expected


@pytest.mark.parametrize("name", list(_COMPILED))
def test_with_the_define_only_its_branch_counts(
    tmp_path: Path, fixtures_dir: Path, name: str
) -> None:
    files = _HIER if name == "hier" else [name]
    found = _of(tmp_path, fixtures_dir, files, _FPGA)
    assert (
        found
        == {
            "same.sv": {"sync.a_q": (_SYNC, 1.0)},
            "unit.sv": {"of_unit.m": (_NO_SYNC, 1.0)},
            "hier": {"far_bodies.m": (_NO_SYNC, 1.0), "far_sync.a_q": (_SYNC, 1.0)},
        }[name]
    )


@pytest.mark.parametrize(
    ("defines", "resets"),
    [
        (_NONE, {"by_task", "by_function", "by_task_skipped"}),
        (_UNRELATED, {"by_task", "by_function"}),
        (_FPGA, {"by_task_skipped"}),
    ],
    ids=["no_defines", "defines", "fpga"],
)
def test_reset_crossings(
    tmp_path: Path, fixtures_dir: Path, defines: _Defines, resets: set[str]
) -> None:
    shutil.copy(fixtures_dir / "subroutine_branches" / "resets.sv", tmp_path)
    rows = _build(tmp_path, defines)["rdc_crossings"]
    assert {row["resets"][0].partition(".")[0] for row in rows} == resets
    assert all(row["launch_domains"] == ["ca"] for row in rows)


# -- what one call moves -------------------------------------------------------------------


def _edges(text: str) -> dict[str, dict[str, float]]:
    """What the last process of *text* ``drives`` and ``reads``: name -> confidence."""
    pp = Preprocessor(base=Path("/"), macros=MacroTable(), branch_mode="both")
    out = pp.preprocess(Path("/t.sv"), text)
    ir = SystemVerilogParser().parse(Path("t.sv"), out.text, line_map=out.line_map)
    assert ir.parse_error_count == 0
    last = [n.id for n in ir.nodes if n.kind is NodeKind.PROCESS][-1]
    found: dict[str, dict[str, float]] = {"drives": {}, "reads": {}}
    for ref in ir.unresolved_refs:
        if ref.src_id == last and ref.edge_kind in (EdgeKind.DRIVES, EdgeKind.READS):
            found[ref.edge_kind.value.lower()][ref.target_name] = ref.confidence
    return found


def _branches(*declarations: tuple[str, str]) -> str:
    """An `` `ifdef `` chain: ``(macro, code)`` each, "" for the `` `else ``."""
    out = ""
    for at, (macro, code) in enumerate(declarations):
        word = "`else" if not macro else f"`{'elsif' if at else 'ifdef'} {macro}"
        out += f"{word}\n{code}\n"
    return out + "`endif\n"


def _module(declared: str, call: str) -> str:
    return (
        f"module top(input logic ck, a, b, c, output logic x, y, z);\n{declared}"
        f"  always_ff @(posedge ck) begin\n{call}\n  end\nendmodule\n"
    )


def _task(body: str, formals: str = "") -> str:
    return f"task t({formals}); {body} endtask"


def test_a_call_moves_what_each_declaration_does() -> None:
    declared = _branches(("X", _task("x <= a;")), ("Y", _task("y <= b;")), ("", _task("z <= c;")))
    assert _edges(_module(declared, "t();")) == {
        "drives": {"z": 1.0, "x": 0.6, "y": 0.6},
        "reads": {"c": 1.0, "a": 0.6, "b": 0.6},
    }


def test_what_both_declarations_do_counts_in_full() -> None:
    declared = _branches(("X", _task("x <= a; y <= b;")), ("", _task("x <= a;")))
    assert _edges(_module(declared, "t();")) == {
        "drives": {"x": 1.0, "y": 0.6},
        "reads": {"a": 1.0, "b": 0.6},
    }


def test_arguments_go_by_the_declaration() -> None:
    declared = _branches(
        ("X", _task("o = i;", "input logic i, output logic o")),
        ("", _task("o = i;", "output logic o, input logic i")),
    )
    assert _edges(_module(declared, "t(x, y);")) == {
        "drives": {"x": 1.0, "y": 0.6},
        "reads": {"y": 1.0, "x": 0.6},
    }


def test_an_inout_of_one_declaration_is_read() -> None:
    declared = _branches(
        ("X", _task("o = o ^ i;", "inout logic o, input logic i")),
        ("", _task("o = i;", "output logic o, input logic i")),
    )
    found = _edges(_module(declared, "t(x, a);"))
    assert found == {"drives": {"x": 1.0}, "reads": {"a": 1.0, "x": 0.6}}


def test_a_nested_inout_is_read_by_the_caller() -> None:
    declared = "  task bump(inout logic v); v = ~v; endtask\n  task outer(); bump(x); endtask\n"
    found = _edges(_module(declared, "outer();"))
    assert found == {"drives": {"x": 1.0}, "reads": {"x": 1.0}}


@pytest.mark.parametrize(
    ("call", "drives"),
    [
        # A call in a branch means the declaration of that branch, and no other.
        (_branches(("X", "t();")), {"x": 0.6}),
        (_branches(("X", ""), ("", "t();")), {"z": 1.0}),
        # A branch on something else leaves both.
        (_branches(("OTHER", "t();")), {"z": 0.6, "x": 0.6}),
    ],
    ids=["same", "else", "other"],
)
def test_a_call_in_a_branch(call: str, drives: dict[str, float]) -> None:
    declared = _branches(("X", _task("x <= a;")), ("", _task("z <= c;")))
    assert _edges(_module(declared, call))["drives"] == drives


def test_arguments_of_a_call_go_with_the_branch_that_gives_them() -> None:
    declared = _branches(
        ("X", _task("o = i;", "input logic i, output logic o")),
        ("", _task("o = i;", "output logic o, input logic i")),
    )
    call = "t(" + _branches(("X", "a,"), ("", "x,")) + "y);"
    assert _edges(_module(declared, call))["drives"] == {"x": 1.0, "y": 0.6}


def test_a_declaration_of_the_file_where_the_module_has_none() -> None:
    declared = _branches(("X", _task("x <= a;")))
    text = "task t(); endtask\n" + _module(declared, "t();")
    assert _edges(text)["drives"] == {"x": 0.6}


def test_two_that_no_branch_tells_apart() -> None:
    """In a module the first one counts, at file scope each at 0.6 (#576)."""
    twice = _task("x <= a;") + "\n" + _task("y <= b;") + "\n"
    assert _edges(_module(twice, "t();"))["drives"] == {"x": 1.0}
    formals = "output logic o, input logic i"
    twice = f"{_task('o = i;', formals)}\n{_task('o = ~i;', formals)}\n"
    assert _edges(twice + _module("", "t(x, a);"))["drives"] == {"x": 0.6}
    # With X there is one only.
    twice = _branches(("X", _task("o = i;", formals)), ("", twice))
    assert _edges(twice + _module("", "t(x, a);"))["drives"] == {"x": 0.6}


def test_the_facts_are_those_of_each_declaration() -> None:
    """A task that inlines is walked per declaration, one that does not is logic."""

    def assigns(other: str) -> list[Any]:
        declared = _branches(("X", _task(other)), ("", _task("x = a;")))
        pp = Preprocessor(base=Path("/"), macros=MacroTable(), branch_mode="both")
        out = pp.preprocess(Path("/t.sv"), _module(declared, "t(); y <= x;"))
        ir = SystemVerilogParser().parse(Path("t.sv"), out.text, line_map=out.line_map)
        found: list[Any] = [n for n in ir.nodes if n.kind is NodeKind.PROCESS][-1].attrs["assigns"]
        return found

    assert assigns("x = b;") == [
        ["x", "copy", ["a"], []],
        ["x", "copy", ["b"], []],
        ["y", "copy", ["a", "b"], []],
    ]
    # `x` may still be the register that another process reads.
    assert assigns("") == [["x", "copy", ["a"], []], ["y", "copy", ["a", "x"], []]]
    assert assigns("x = b; return;") == [
        ["x", "copy", ["a"], []],
        ["x", "logic", ["b"], []],
        ["y", "copy", ["a", "x"], []],
    ]


# -- which compiles are looked at ----------------------------------------------------------


def _test(name: str, holds: bool = True) -> BranchTest:
    return BranchTest(name, holds, False)


def test_ways_take_every_combination_up_to_the_limit() -> None:
    assert _ways((), []) == [()]
    assert _ways((), [(), ()]) == [()]
    # What the call's own branch decides is no choice.
    assert _ways((_test("X"),), [(_test("X"),), (_test("X", False),)]) == [()]
    found = _ways((), [(_test("X"),), (_test("Y", False),)])
    held = [sorted(t.condition for t in way if t.holds) for way in found]
    assert held == [[], [], ["Y"], ["X"], ["X", "Y"]]
    assert len(_ways((), [(_test(f"C{n}"),) for n in range(6)])) == 1 + 2**6


def test_ways_past_the_limit_still_reach_each_branch() -> None:
    chain = [tuple([*(_test(f"C{k}", False) for k in range(n)), _test(f"C{n}")]) for n in range(9)]
    found = _ways((), chain)
    assert len(found) == 1 + 9 + 9
    assert set(chain) <= set(found)
    declared = _branches(
        *((f"C{n}", _task(f"v[{n}] <= a; w{n} <= b;")) for n in range(9)), ("", _task("x <= a;"))
    )
    wires = "logic [8:0] v; logic " + ", ".join(f"w{n}" for n in range(9)) + ";\n"
    drives = _edges(_module(wires + declared, "t();"))["drives"]
    assert drives == {"x": 1.0, "v": 0.6, **{f"w{n}": 0.6 for n in range(9)}}


# -- package tasks of another file ---------------------------------------------------------


def _tasks(root: Path) -> dict[tuple[str, bool], Any]:
    graph, _files, _meta = SqliteStore(default_db_path(root)).load()
    return {
        (data["name"], bool(data["attrs"].get("conditional"))): data["attrs"].get("branches")
        for _id, data in graph.nodes(data=True)
        if data["kind"] is NodeKind.TASK
    }


def test_the_branches_of_a_package_task_are_stored(tmp_path: Path, fixtures_dir: Path) -> None:
    _of(tmp_path, fixtures_dir, _HIER)
    stored = _tasks(tmp_path)
    assert stored["load", True] == [["FPGA", True, False]]
    assert stored["load", False] == [["FPGA", False, False]]
    assert stored["put", False] is None
    _build(tmp_path, _FPGA)
    assert set(_tasks(tmp_path).values()) == {None}


@pytest.mark.parametrize("guard", [False, True])
def test_one_package_per_file_and_define(tmp_path: Path, guard: bool) -> None:
    """The branch may be around the package, each in a file of its own."""
    formals = {"ifdef": "input logic i, output logic o", "ifndef": "output logic o, input logic i"}
    for word, given in formals.items():
        text = f"`{word} FPGA\npackage pk;\n{_task('o = i;', given)}\nendpackage\n`endif\n"
        if guard:
            text = f"`ifndef G_{word}\n`define G_{word}\n{text}`endif\n"
        (tmp_path / f"{word}.sv").write_text(text)
    (tmp_path / "top.sv").write_text(
        "module top(input logic ca, cb, d, output logic q);\n  import pk::*;\n  logic m;\n"
        "  always_ff @(posedge ca) t(m, d);\n  always_ff @(posedge cb) q <= m;\nendmodule\n"
    )
    assert _crossings(_build(tmp_path)) == {"top.m": (_NO_SYNC, 1.0)}
    assert _crossings(_build(tmp_path, _UNRELATED)) == {"top.m": (_NO_SYNC, 1.0)}
    assert _crossings(_build(tmp_path, _FPGA)) == {}


def test_two_packages_of_one_name_stay_ambiguous(tmp_path: Path) -> None:
    """No `ifdef tells the two files apart; a copy of the same text is no other."""
    formals = "output logic o, input logic i"
    for name in ("a.sv", "b.sv"):
        (tmp_path / name).write_text(f"package pk;\n{_task('o = i;', formals)}\nendpackage\n")
    (tmp_path / "top.sv").write_text(
        "module top(input logic ca, cb, d, output logic q);\n  import pk::*;\n  logic m;\n"
        "  always_ff @(posedge ca) t(m, d);\n  always_ff @(posedge cb) q <= m;\nendmodule\n"
    )
    assert _crossings(_build(tmp_path)) == {"top.m": (_NO_SYNC, 1.0)}
    (tmp_path / "b.sv").write_text(f"package pk;\n{_task('o = ~i;', formals)}\nendpackage\n")
    run_update(tmp_path)
    assert _crossings(_payload(tmp_path)) == {"top.m": (_NO_SYNC, 0.6)}
