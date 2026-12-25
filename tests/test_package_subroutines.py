"""Variables of packages and of ``$unit`` in the body of a subroutine (#704).

A task of a module that says a bare ``v`` of an imported package, and a function of the
package that returns it, hid the crossing through ``v`` with no warning.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import BuildOptions, default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_NONE, _CHAIN, _LOGIC = "no_synchronizer", "logic_in_chain", "logic_before_sync"
_PK = """package pk;
  logic v;
  localparam K = 1;
  function logic g(); return v; endfunction
  function logic h(); return g() & K; endfunction
  task put(input logic x); v <= x; endtask
  task get(output logic x); x = v; endtask
  function logic arg(input logic v); return v; endfunction
  function logic local_v(); logic v; v = 1; return v; endfunction
  function logic k(); return K; endfunction
endpackage
"""
_PUT = "always_ff @(posedge ca) v <= d;\n"
_GET = "always_ff @(posedge cb) q <= %s;\n"


def _top(body: str, header: str = "import pk::*;") -> str:
    return f"module top(input logic ca, cb, d, output logic q);\n{header}\n{body}\nendmodule\n"


def _build(root: Path, files: dict[str, str]) -> tuple[Any, list[tuple[str, str]], list[str]]:
    """The graph, ``(net, verdict)`` per crossing, on which both builders and the
    database agree, and the warnings."""
    for name, text in files.items():
        (root / name).write_text(text)
    report = run_build(root, options=BuildOptions())
    assert report.parse_error_count == 0
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    rows = sorted(
        (e["signal_name"], e["synchronizer"]["kind"] if e["synchronizer"] else e["why"])
        for e in payload["cdc_suspects"]
    )
    return graph, rows, report.warnings


_CASES = {
    "task_reads": (_PUT + "task t; q <= v; endtask always_ff @(posedge cb) t();", ("v", _NONE)),
    "task_writes": (
        "task t; v <= d; endtask always_ff @(posedge ca) t();\n" + _GET % "v",
        ("v", _NONE),
    ),
    "function_reads": (
        _PUT + "function f(); return v; endfunction\n" + _GET % "f()",
        ("v", _CHAIN),
    ),
    "package_function": (_PUT + _GET % "pk::g()", ("v", _CHAIN)),
    "package_function_imported": (_PUT + _GET % "g()", ("v", _CHAIN)),
    "package_function_calls_another": (_PUT + _GET % "pk::h()", ("v", _CHAIN)),
    "package_task_writes": ("always_ff @(posedge ca) pk::put(d);\n" + _GET % "v", ("v", _NONE)),
    "package_task_reads": (
        _PUT + "logic t; always_ff @(posedge cb) begin pk::get(t); q <= t; end",
        ("v", _CHAIN),
    ),
    "own_function_calls_the_package": (
        _PUT + "function f(); return pk::g(); endfunction\n" + _GET % "f()",
        ("v", _CHAIN),
    ),
    "condition": (_PUT + "always_ff @(posedge cb) if (pk::g()) q <= d;", ("v", _CHAIN)),
    "assign": (_PUT + "wire w; assign w = pk::g();\n" + _GET % "w", ("w", _LOGIC)),
    "declaration": (_PUT + "wire w = pk::g();\n" + _GET % "w", ("w", _LOGIC)),
    "port": (_PUT + "sink u(.c(cb), .x(pk::g()), .q(q));", ("x", _LOGIC)),
    "port_own_function": (
        _PUT + "function f(); return v & K; endfunction sink u(.c(cb), .x(f()), .q(q));",
        ("x", _LOGIC),
    ),
    # A name of the subroutine's own, and a constant, are no variable of the package.
    "argument": (_PUT + _GET % "pk::arg(d)", None),
    "local": (_PUT + _GET % "pk::local_v()", None),
    "constant": (_PUT + _GET % "pk::k()", None),
    "own_argument": (_PUT + "function f(input v); return v; endfunction\n" + _GET % "f(d)", None),
    "own_local": (
        _PUT + "function f(); logic v; v = 1; return v; endfunction\n" + _GET % "f()",
        None,
    ),
    "own_loop_variable": (
        _PUT
        + "logic [3:0] a; function f(); f = 0; foreach (a[v]) f ^= a[v]; endfunction\n"
        + _GET % "f()",
        None,
    ),
    "own_constant": (_PUT + "function f(); return K; endfunction\n" + _GET % "f()", None),
}
_SINK = "module sink(input logic c, x, output logic q); always_ff @(posedge c) q <= x; endmodule\n"


@pytest.mark.parametrize("files", [1, 2])
@pytest.mark.parametrize(("body", "row"), _CASES.values(), ids=list(_CASES))
def test_a_variable_of_the_package(
    tmp_path: Path, files: int, body: str, row: tuple[str, str] | None
) -> None:
    text = _SINK + _top(body)
    given = {"t.sv": _PK + text} if files == 1 else {"a.sv": text, "pk.sv": _PK}
    graph, rows, warnings = _build(tmp_path, given)
    assert rows == ([] if row is None else [row])
    assert not warnings
    assert not [n for n, d in graph.nodes(data=True) if d["attrs"].get("undeclared")]


@pytest.mark.parametrize(
    ("body", "row"),
    [
        ("task t; q <= u; endtask always_ff @(posedge cb) t();", ("u", _NONE)),
        (_GET % "uf()", ("u", _CHAIN)),
        ("function f(input u); return u; endfunction\n" + _GET % "f(d)", None),
        # A signal of the module of that name hides the other.
        ("logic u2; task t; q <= u2; endtask always_ff @(posedge cb) t();", None),
    ],
)
def test_a_variable_of_the_file(tmp_path: Path, body: str, row: tuple[str, str] | None) -> None:
    text = "logic u, u2;\nfunction logic uf(); return u; endfunction\n" + _top(
        "always_ff @(posedge ca) begin u <= d; $unit::u2 <= d; end\n" + body, ""
    )
    assert _build(tmp_path, {"t.sv": text})[1] == ([] if row is None else [row])


_F = "function automatic logic f(input logic a); import pk::*; return a & v; endfunction "
_O = "task automatic o(output logic x); import pk::*; x = v; endtask "
_FF_Q = "always_ff @(posedge cb) q <= w;"
_INSIDE = {
    "assign": (True, _F + "wire w; assign w = f(d); " + _FF_Q),
    "declaration": (True, _F + "wire w = f(d); " + _FF_Q),
    "one_name": (True, _F.replace("pk::*", "pk::v") + "wire w = f(d); " + _FF_Q),
    "always_comb": (True, _F + "logic w; always_comb w = f(d); " + _FF_Q),
    "port": (True, _F + "sink u(cb, f(d), q);"),
    "gate": (True, _F + "wire w; and u(w, d, f(d)); " + _FF_Q),
    "condition": (True, _F + "always_ff @(posedge cb) if (f(d)) q <= d;"),
    "through_another": (
        True,
        _F + "function automatic logic h(input logic a); return f(a); endfunction "
        "wire w = h(d); " + _FF_Q,
    ),
    "output": (True, _O + "logic w; always_comb o(w); " + _FF_Q),
    "output_of_a_flop": (True, _O + "always_ff @(posedge cb) o(q);"),
    "in_a_begin": (
        True,
        "function automatic logic f(input logic a); begin import pk::*; f = a & v; end "
        "endfunction wire w = f(d); " + _FF_Q,
    ),
    "in_a_process": (True, "always_ff @(posedge cb) begin import pk::*; q <= v; end"),
    # The import is nearer than the net of the module.
    "before_the_unit": (True, "logic v; assign v = d; " + _F + "wire w = f(d); " + _FF_Q),
    "not_imported": (
        False,
        "logic v; assign v = d; function automatic logic f(input logic a); return a & v; "
        "endfunction wire w = f(d); " + _FF_Q,
    ),
    "local": (
        False,
        "function automatic logic f(input logic a); import pk::*; logic v; v = a; return v; "
        "endfunction wire w = f(d); " + _FF_Q,
    ),
    "argument": (
        False,
        "function automatic logic f(input logic v); import pk::*; return v; endfunction "
        "wire w = f(d); " + _FF_Q,
    ),
    "constant": (
        False,
        "function automatic logic f(input logic a); import pk::*; return a & K; endfunction "
        "wire w = f(d); " + _FF_Q,
    ),
}


@pytest.mark.parametrize("files", ["one", "before", "after"])
@pytest.mark.parametrize("case", list(_INSIDE))
def test_an_import_in_the_subroutine(tmp_path: Path, case: str, files: str) -> None:
    """The body may import the package itself, and the module does not."""
    crosses, body = _INSIDE[case]
    package = "package pk; logic v; parameter K = 1; endpackage\n"
    top = _top("always_ff @(posedge ca) pk::v <= d;\n" + body, "") + _SINK
    names = {"before": ("a.sv", "t.sv"), "after": ("z.sv", "t.sv")}
    _graph, rows, warnings = _build(
        tmp_path,
        dict(zip(names[files], (package, top), strict=True))
        if files in names
        else {"t.sv": package + top},
    )
    assert len(rows) == crosses  # `pk::v` has the only flop on `ca`
    assert not warnings


@pytest.mark.parametrize("name", ["pk::*", "pk::v"])
def test_a_task_with_an_import_writes_the_variable(tmp_path: Path, name: str) -> None:
    text = _top(
        f"task automatic t(input logic x); import {name}; v <= x; endtask\n"
        "always_ff @(posedge ca) t(d);\nwire w = pk::v; " + _FF_Q,
        "",
    )
    _graph, rows, _warnings = _build(
        tmp_path, {"pk.sv": "package pk; logic v; endpackage", "t.sv": text}
    )
    assert rows == [("w", _NONE)]


@pytest.mark.parametrize(
    "gate",
    ["buf b(w, f(d));", "and b(w, d, f(d));", "bufif1 b(w, d, f(d));", "nmos b(w, f(d), d);"],
)
def test_a_function_called_in_the_input_of_a_gate(tmp_path: Path, gate: str) -> None:
    """Also one that reads a net of the module itself."""
    text = _top(
        "logic n; always_ff @(posedge ca) n <= d;\n"
        "function automatic logic f(input logic a); return a & n; endfunction\n"
        f"wire w; {gate} {_FF_Q}",
        "",
    )
    _graph, rows, _warnings = _build(tmp_path, {"t.sv": text})
    assert [name for name, _why in rows] == ["w"]


def test_the_innermost_scope_decides(tmp_path: Path) -> None:
    """``v`` in the package is its own, not that of the module that calls."""
    body = "logic v; always_ff @(posedge ca) v <= d;\n" + _GET % "pk::g()"
    assert _build(tmp_path, {"t.sv": _PK + _top(body, "")})[1] == []
    both = body + "always_ff @(posedge ca) pk::v <= d;\n"
    assert _build(tmp_path, {"t.sv": _PK + _top(both, "")})[1] == [("v", _CHAIN)]


@pytest.mark.parametrize("how", ["o::*", "o::z"])
def test_a_package_that_imports(tmp_path: Path, how: str) -> None:
    files = {
        "o.sv": "package o; logic z; endpackage\n",
        "pk.sv": f"package pk; import {how}; function logic g(); return z; endfunction"
        " endpackage\n",
        "a.sv": _top("always_ff @(posedge ca) o::z <= d;\n" + _GET % "pk::g()", ""),
    }
    assert _build(tmp_path, files)[1] == [("z", _CHAIN)]


def test_a_call_through_three_files(tmp_path: Path) -> None:
    files = {
        "o.sv": "package o; logic z; function logic g(); return z; endfunction endpackage\n",
        "pk.sv": "package pk; function logic h(); return o::g(); endfunction endpackage\n",
        "a.sv": _top("always_ff @(posedge ca) o::z <= d;\n" + _GET % "pk::h()", ""),
    }
    assert _build(tmp_path, files)[1] == [("z", _CHAIN)]


def test_two_subroutines_that_call_each_other(tmp_path: Path) -> None:
    text = (
        "package pk; logic v;\n"
        "function logic a(int n); return n ? b(n - 1) : v; endfunction\n"
        "function logic b(int n); return n ? a(n - 1) : 1'b0; endfunction\nendpackage\n"
    )
    assert _build(tmp_path, {"t.sv": text + _top(_PUT + _GET % "b(3)")})[1] == [("v", _CHAIN)]


def test_a_package_that_is_not_in_the_build(tmp_path: Path) -> None:
    """As in a process: a bare name is an undeclared net, `pk::v` is warned about."""
    _graph, rows, _warnings = _build(
        tmp_path, {"t.sv": _top(_PUT + "task t; q <= v; endtask always_ff @(posedge cb) t();")}
    )
    assert rows == [("v", _NONE)]
    _graph, rows, warnings = _build(
        tmp_path,
        {"t.sv": _top("task t; q <= pk::v; endtask always_ff @(posedge cb) t();", "")},
    )
    assert rows == []
    assert [w for w in warnings if "package 'pk' (of `pk::v`) is not in the build" in w]


def test_what_the_branches_of_an_ifdef_read(tmp_path: Path) -> None:
    text = (
        "package pk; logic v;\n`ifdef X\nfunction logic g(); return v; endfunction\n`else\n"
        "function logic g(); return 1'b0; endfunction\n`endif\nendpackage\n"
    )
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
    top = _top(_PUT + _GET % "pk::g()")
    one = _build(tmp_path / "one", {"t.sv": text + top})
    two = _build(tmp_path / "two", {"pk.sv": text, "a.sv": top})
    assert one[1] == two[1] == [("v", _CHAIN)]
    for graph in (one[0], two[0]):
        (edge,) = [
            d
            for u, v, d in graph.edges(data=True)
            if d["kind"].value == "reads" and "always@" in u and "pk::v" in v
        ]
        assert edge["confidence"] <= 0.6


def test_what_a_package_keeps_for_other_files(tmp_path: Path) -> None:
    graph, _rows, _warnings = _build(tmp_path, {"pk.sv": _PK})
    held = {
        d["name"]: d["attrs"].get("shared_use")
        for _n, d in graph.nodes(data=True)
        if d["kind"] in (NodeKind.FUNCTION, NodeKind.TASK)
    }
    reads = {"reads": ["pk::v"], "sure_reads": ["pk::v"]}
    assert held["g"] == held["h"] == held["get"] == reads
    assert held["put"] == {"writes": ["pk::v"], "sure_writes": ["pk::v"]}
    assert held["arg"] is held["local_v"] is held["k"] is None


def test_the_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    files = {f.name: f.read_text() for f in (fixtures_dir / "package_subroutines").iterdir()}
    _graph, rows, warnings = _build(tmp_path, files)
    assert rows == sorted(
        [
            ("v", _NONE),
            ("u", _NONE),
            ("v", _CHAIN),
            ("z", _CHAIN),
            ("w", _NONE),
            ("seen", _LOGIC),
            ("gated", _LOGIC),
            ("x", _LOGIC),
        ]
    )
    assert not warnings
