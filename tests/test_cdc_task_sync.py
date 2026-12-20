"""CDC/RDC: a synchronizer written inside a task (#272).

A clocked process that calls a task declared in the same file (its module, a
package or ``$unit``) is walked as if the task's body were written at the
call, each formal renamed to the net bound to it, with #261's statement-order
rules. A call that cannot be inlined that way (a timing control, recursion or
any call in the body, an argument that is not a bare net, ...) keeps the
conservative ``logic`` facts it had, so a synchronizer behind it stays
reported. The fixtures live in ``fixtures/task_sync/`` so the shared fixture
corpus keeps its CDC list.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.graph.builder import build_graph
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "task_sync"


def _by_name(fixtures_dir: Path, *names: str) -> dict[str, clocks.CdcSuspect]:
    """Suspects by ``module.signal`` (one crossing each in these fixtures)."""
    irs = [
        SystemVerilogParser().parse(Path(name), (fixtures_dir / _DIR / name).read_text())
        for name in names
    ]
    out: dict[str, clocks.CdcSuspect] = {}
    for s in clocks.cdc_suspects(build_graph(irs)):
        key = s.signal_id.rsplit(":", 1)[-1]
        assert key not in out, f"one crossing per signal expected: {key}"
        out[key] = s
    return out


def _verdict(s: clocks.CdcSuspect) -> tuple[str, int | None] | str:
    if s.synchronizer is not None:
        return s.synchronizer.kind, s.synchronizer.stages
    assert s.unsynchronized is not None
    return s.unsynchronized.reason


def _payload(tmp_path: Path, files: dict[str, str]) -> dict[str, Any]:
    """The clock payload of *files*, checked NetworkX == SQL."""
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload


# -- the issue's table ----------------------------------------------------------


@pytest.mark.parametrize(
    ("module", "verdict"),
    [
        ("ts_nb", ("n_flop", 2)),  # task sync2(); m1 <= a; m2 <= m1;
        ("ts_rev", ("n_flop", 2)),  # task sync2(); m2 = m1; m1 = a;
        ("ts_bb", "logic_in_chain"),  # task sync2(); m1 = a; m2 = m1;
        ("ts_cp", "logic_in_chain"),  # task cp(); m1 = a;  then m2 <= m1;
        ("ts_fn", "logic_in_chain"),  # m1 = id(a); m2 <= m1;
        # Formals renamed to their actuals: named, positional, a package task,
        # an output set after the caller's nonblocking read.
        ("ts_args", ("n_flop", 2)),
        ("ts_pkgcall", ("n_flop", 2)),
        ("ts_out", ("n_flop", 2)),
        # Not inlined: the call keeps its conservative facts.
        ("ts_delay", "logic_in_chain"),
        ("ts_rec", "logic_in_chain"),
        ("ts_expr", "logic_in_chain"),
    ],
)
def test_table_rows(fixtures_dir: Path, module: str, verdict: tuple[str, int] | str) -> None:
    got = _by_name(fixtures_dir, "task_sync.sv")
    assert _verdict(got[f"{module}.a"]) == verdict


def test_reset_synchronizer_in_a_task(tmp_path: Path, fixtures_dir: Path) -> None:
    text = (fixtures_dir / _DIR / "task_sync_reset.sv").read_text()
    payload = _payload(tmp_path, {"task_sync_reset.sv": text})
    reported = {e["resets"][0].split(".")[0] for e in payload.get("rdc_crossings", [])}
    # Two nonblocking stages from the constant are a reset synchronizer; one
    # blocking stage is not.
    assert reported == {"tr_bb"}


# -- the parser's facts: a task call reads like its body written in place --------

_HEAD = (
    "module t(input logic clk, en, a, b, input logic [1:0] s, output logic q);\n"
    "  logic m1, m2, m3; logic [3:0] v;\n"
)


def _proc_attrs(text: str) -> dict[str, Any]:
    ir = SystemVerilogParser().parse(Path("t.sv"), text)
    (attrs,) = [n.attrs for n in ir.nodes if n.kind is NodeKind.PROCESS]
    return attrs


def _inline(body: str, sens: str = "@(posedge clk)") -> dict[str, Any]:
    return _proc_attrs(f"{_HEAD}  always {sens} begin {body} end\nendmodule\n")


def _called(task: str, body: str, sens: str = "@(posedge clk)") -> dict[str, Any]:
    return _proc_attrs(f"{_HEAD}  {task}\n  always {sens} begin {body} end\nendmodule\n")


_KEYS = ("assigns", "blocking", "cond_reads")


@pytest.mark.parametrize(
    ("task", "call", "inline"),
    [
        ("task k(); m1 <= a; m2 <= m1; endtask", "k();", "m1 <= a; m2 <= m1;"),
        ("task k; m2 = m1; m1 = a; endtask", "k;", "m2 = m1; m1 = a;"),
        ("task k(); m1 = a; m2 = m1; endtask", "k();", "m1 = a; m2 = m1;"),
        ("task k(); m1 = a; endtask", "k(); m2 <= m1;", "m1 = a; m2 <= m1;"),
        ("task k(); m1 = a; endtask", "m2 <= m1; k();", "m2 <= m1; m1 = a;"),
        # Conditions in the body are the caller's conditions.
        (
            "task k(); if (en) m1 = a; else m1 = b; endtask",
            "k(); m2 <= m1;",
            "if (en) m1 = a; else m1 = b; m2 <= m1;",
        ),
        (
            "task k(); case (s) 2'd0: m1 = a; default: m1 = b; endcase endtask",
            "k(); m2 <= m1;",
            "case (s) 2'd0: m1 = a; default: m1 = b; endcase m2 <= m1;",
        ),
        # Under a caller's condition.
        ("task k(); m1 = a; endtask", "if (en) k(); m2 <= m1;", "if (en) m1 = a; m2 <= m1;"),
        # Formals renamed to their actuals.
        (
            "task k(input logic i, inout logic x, inout logic y); y = x; x = i; endtask",
            "k(a, m1, m2);",
            "m2 = m1; m1 = a;",
        ),
        (
            "task k(input logic i, output logic o); o = i; endtask",
            "k(.o(m1), .i(a)); m2 <= m1;",
            "m1 = a; m2 <= m1;",
        ),
        (
            "task k(input logic i, input logic c, inout logic x); if (c) x = i; endtask",
            "k(a, en, m1); m2 <= m1;",
            "if (en) m1 = a; m2 <= m1;",
        ),
        # Called twice with different actuals.
        (
            "task k(input logic i, output logic o); o = i; endtask",
            "k(m1, m2); k(a, m1);",
            "m2 = m1; m1 = a;",
        ),
        # A select inside the body stays a select of the caller's net.
        ("task k(); v[0] <= a; m1 <= v[s]; endtask", "k();", "v[0] <= a; m1 <= v[s];"),
        # Logic is logic.
        ("task k(); m1 <= a & b; m2 <= m1; endtask", "k();", "m1 <= a & b; m2 <= m1;"),
    ],
)
def test_call_reads_like_its_body_in_place(task: str, call: str, inline: str) -> None:
    got = _called(task, call)
    want = _inline(inline)
    assert {k: got.get(k) for k in _KEYS} == {k: want.get(k) for k in _KEYS}


def test_package_task_in_the_same_file() -> None:
    text = (
        "package p;\n"
        "  task automatic k(input logic i, inout logic x, inout logic y); y = x; x = i;"
        " endtask\n"
        "endpackage\n"
        f"{_HEAD}  import p::*;\n  always @(posedge clk) k(a, m1, m2);\nendmodule\n"
    )
    got = _proc_attrs(text)
    want = _inline("m2 = m1; m1 = a;")
    assert {k: got.get(k) for k in _KEYS} == {k: want.get(k) for k in _KEYS}


_NOT_INLINED = [
    # A timing control, a wait, a jump, a disable, an event trigger.
    "task k(); m1 <= a; #1 m2 <= m1; endtask",
    "task k(); @(posedge clk) m1 <= a; m2 <= m1; endtask",
    "task k(); wait (en) m1 <= a; m2 <= m1; endtask",
    "task k(); m1 <= a; if (en) return; m2 <= m1; endtask",
    # A call in the body (could recurse, or have its own effects).
    "task automatic k(); m1 <= a; m2 <= m1; if (en) k(); endtask",
    "function logic f(input logic i); return i; endfunction\n"
    "  task k(); m1 <= f(a); m2 <= m1; endtask",
    # A task local that carries a value.
    "task k(); logic t; t = a; m1 <= t; m2 <= m1; endtask",
]


@pytest.mark.parametrize("task", _NOT_INLINED)
def test_not_inlined_keeps_the_call_facts(task: str) -> None:
    """The call stays ``logic`` of everything the task reads."""
    attrs = _called(task, "k();")
    assert attrs["assigns"]
    assert {op for _lhs, op, _d, _i in attrs["assigns"]} == {"logic"}
    assert "blocking" not in attrs


@pytest.mark.parametrize(
    ("task", "call"),
    [
        # An argument that is not a bare net.
        (
            "task k(input logic i, inout logic x, inout logic y); y = x; x = i; endtask",
            "k(a | b, m1, m2);",
        ),
        ("task k(input logic i, inout logic x); x = i; endtask", "k(a, v[0]);"),
        # A default argument (not every formal bound).
        ("task k(input logic i = 0, inout logic x); x = i; endtask", "k(, m1);"),
        # An input formal assigned; an output read or assigned nonblocking.
        ("task k(input logic i, inout logic x); i = b; x = i; endtask", "k(a, m1);"),
        ("task k(input logic i, output logic o); o = i; m2 = o; endtask", "k(a, m1);"),
        ("task k(input logic i, output logic o); o <= i; endtask", "k(a, m1);"),
        # One net bound to two formals the body writes, or also named freely.
        ("task k(inout logic x, inout logic y); y = x; x = a; endtask", "k(m1, m1);"),
        ("task k(inout logic x); x = m1; m1 = a; endtask", "k(m1);"),
        ("task k(input logic i, output logic o); o = a; m2 = i; endtask", "k(m1, m1);"),
    ],
)
def test_unsafe_bindings_keep_the_call_facts(task: str, call: str) -> None:
    attrs = _called(task, call)
    assert {op for _lhs, op, _d, _i in attrs["assigns"]} == {"logic"}
    assert "blocking" not in attrs


def test_package_task_touching_a_free_name_is_not_inlined() -> None:
    """A package task's free name is not the caller's net of that name."""
    text = (
        "package p;\n  logic m1;\n"
        "  task automatic k(input logic i, inout logic y); y = m1; m1 = i; endtask\n"
        "endpackage\n"
        f"{_HEAD}  import p::*;\n  always @(posedge clk) k(a, m2);\nendmodule\n"
    )
    attrs = _proc_attrs(text)
    assert {op for _lhs, op, _d, _i in attrs["assigns"]} == {"logic"}


def test_combinational_process_is_unchanged() -> None:
    """Only a clocked process inlines; a combinational call stays ``logic``."""
    attrs = _called("task k(); m1 = a; endtask", "k();", sens="@(*)")
    assert attrs["assigns"] == [["m1", "logic", ["a"], []]]
    assert "blocking" not in attrs


def test_dataflow_edges_are_unchanged() -> None:
    """The DRIVES/READS a call contributes do not depend on inlining."""
    ir = SystemVerilogParser().parse(
        Path("t.sv"),
        f"{_HEAD}  task k(); m1 <= a; m2 <= m1; endtask\n"
        "  always @(posedge clk) k();\n  always @(*) k();\nendmodule\n",
    )
    procs = [n.id for n in ir.nodes if n.kind is NodeKind.PROCESS]
    flows = [
        sorted(
            (r.edge_kind.value, r.target_name)
            for r in ir.unresolved_refs
            if r.src_id == p and r.edge_kind in (EdgeKind.DRIVES, EdgeKind.READS)
        )
        for p in procs
    ]
    assert len(flows) == 2 and flows[0] and flows[0] == flows[1]


@pytest.mark.parametrize(
    "names",
    [["task_sync.sv"], ["task_sync_reset.sv"], ["task_sync.sv", "task_sync_reset.sv"]],
    ids=lambda n: "+".join(n),
)
def test_sql_parity(tmp_path: Path, fixtures_dir: Path, names: list[str]) -> None:
    files = {n: (fixtures_dir / _DIR / n).read_text() for n in names}
    payload = _payload(tmp_path, files)
    assert payload["cdc_suspects"]
