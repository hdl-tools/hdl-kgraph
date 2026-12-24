"""#629: user-defined primitives (UDPs) are followed as gates, flops and latches.

Nothing read a ``primitive``, so a net that one drives had no driver: a crossing
through it, or into a flop that is one, was not listed, with no warning.
"""

from __future__ import annotations

import json
import random
from itertools import product
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.graph.analysis import find_top_modules
from hdl_kgraph.graph.lint import run_checks
from hdl_kgraph.parser.primitives import Behaviour, behaviour_of
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import BuildReport, default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql, reset_summary_sql

_FF = (
    "primitive ff(q, d, ck); output q; reg q; input d, ck;\n"
    "table 0 (01):?:0; 1 (01):?:1; ? (10):?:-; * ?:?:-; endtable endprimitive\n"
)
_FR = (
    "primitive fr(q, d, ck, rn); output q; reg q; input d, ck, rn;\n"
    "table 0 r 1:?:0; 1 r 1:?:1; ? f 1:?:-; * ? 1:?:-; ? ? 0:?:0; ? ? r:?:-; endtable\n"
    "endprimitive\n"
)
_MX = "primitive mx(o, a, b); output o; input a, b;\ntable 0 0:0; 0 1:0; 1 0:0; 1 1:1; endtable endprimitive\n"  # noqa: E501
_BF = "primitive bf(output o, input a); table 0:0; 1:1; endtable endprimitive\n"
_IV = "primitive iv(output o, input a); table 0:1; 1:0; endtable endprimitive\n"
_LT = (
    "primitive lt(output reg q, input d, g);\n"
    "table 0 1:?:0; 1 1:?:1; ? 0:?:-; endtable endprimitive\n"
)
_ALL = _FF + _FR + _MX + _BF + _IV + _LT
_TOP = """
module top(input logic ca, cb, d, e, rn, input logic [1:0] dv, output logic q);
  logic a_q, m; logic [1:0] r_q; wire w, x, g; wire [1:0] wv;
  always_ff @(posedge ca) begin a_q <= d; r_q <= dv; end
  {body}
endmodule
"""


def _build(root: Path, files: dict[str, str]) -> tuple[Any, BuildReport]:
    for name, text in files.items():
        (root / name).write_text(text)
    (root / "c.sdc").write_text(
        "create_clock -name A -period 5 [get_ports ca]\n"
        "create_clock -name B -period 7 [get_ports cb]\n"
    )
    report = run_build(root)
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    with store._connect() as conn:
        assert clock_summary_sql(conn) == summary.clock_summary(graph)
        assert reset_summary_sql(conn) == summary.reset_summary(graph)
    return graph, report


def _crossings(graph: Any) -> list[tuple[Any, ...]]:
    return sorted(
        (
            e["signal_name"],
            e["driver_domain"],
            e["reader_domain"],
            (e["synchronizer"] or {}).get("kind") or e["why"],
            e["confidence"],
        )
        for e in summary.clock_summary(graph)["cdc_suspects"]
    )


def _attrs(graph: Any, node_id: str) -> dict[str, Any]:
    return dict(graph.nodes[node_id]["attrs"])


# -- the table -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("table", "inputs", "expected"),
    [
        ("0:0; 1:1;", 1, Behaviour("combinational", "copy", (1,))),
        ("0:0; 1:1; x:x;", 1, Behaviour("combinational", "copy", (1,))),
        ("0:1; 1:0;", 1, Behaviour("combinational", "invert", (1,))),
        ("?:0;", 1, Behaviour("combinational", "logic", (1,))),
        ("0:0;", 1, Behaviour("combinational", "logic", (1,))),
        ("0 ?:0; 1 ?:1;", 2, Behaviour("combinational", "logic", (1, 2))),
        ("0 (01):?:0; 1 (01):?:1; ? (10):?:-; * ?:?:-;", 2,
         Behaviour("flop", "copy", (1,), (2, "posedge"))),
        # No blanks between the entries, inverted, the clock first and falling.
        ("f0:?:1;f1:?:0;r?:?:-;?*:?:-;", 2, Behaviour("flop", "invert", (2,), (1, "negedge"))),
        ("0p:?:0; 1P:?:1; ?n:?:-; *?:?:-;", 2, Behaviour("flop", "copy", (1,), (2, "posedge"))),
        # A clear, and a set that goes before it.
        ("0r11:?:0; 1r11:?:1; ?f??:?:-; *b??:?:-; ???0:?:1; ??01:?:0; ?b*1:0:0; ?b1*:1:1;", 4,
         Behaviour("flop", "copy", (1,), (2, "posedge"), ((4, "negedge"), (3, "negedge")))),
        # An enable, and a supply without which nothing works (as of a power model).
        ("01r:?:0; 11r:?:1; ?0r:?:-; ??f:?:-; *??:?:-; ?*?:?:-;", 3,
         Behaviour("flop", "logic", (1, 2), (3, "posedge"))),
        ("0r1:?:0; 1r1:?:1; ?f1:?:-; *b1:?:-; ??0:?:x; ??*:?:x;", 3,
         Behaviour("flop", "copy", (1,), (2, "posedge"))),
        ("r01:?:0; r10:?:1; r11:0:1; r11:1:0; r00:?:-; f??:?:-; ?*?:?:-; ??*:?:-;", 3,
         Behaviour("flop", "logic", (2, 3), (1, "posedge"))),
        ("r0:?:0; r1:0:1; r1:1:0; f?:?:-; ?*:?:-;", 2,
         Behaviour("flop", "logic", (2,), (1, "posedge"))),
        # Two inputs that tell the state only together, and one that only sets it.
        ("r01:?:1; r10:?:0; f??:?:-; b*?:?:-; b?*:?:-;", 3,
         Behaviour("flop", "logic", (2, 3), (1, "posedge"))),
        ("r1?:?:1; f??:?:-; ?*?:?:-; ??0:?:0; b?r:?:-;", 3,
         Behaviour("flop", "logic", (2,), (1, "posedge"), ((3, "negedge"),))),
        ("r:0:1; r:1:0; f:?:-;", 1, Behaviour("unknown", "logic", (1,))),
        ("r1:0:1; r1:1:0; f1:?:-; ?0:?:0; br:?:-;", 2,
         Behaviour("flop", "logic", (), (1, "posedge"), ((2, "negedge"),))),
        ("0 1:?:0; 1 1:?:1; ? 0:?:-;", 2, Behaviour("latch", "copy", (1,), (2, "posedge"))),
        ("0 0 1:?:0; 1 0 1:?:1; * 1 1:?:-; ? r 1:?:-; ? ? 0:?:0; ? 1 r:?:-;", 3,
         Behaviour("latch", "copy", (1,), (2, "negedge"), ((3, "negedge"),))),
    ],
)  # fmt: skip
def test_a_table_is_read_by_what_it_does(table: str, inputs: int, expected: Behaviour) -> None:
    assert behaviour_of(table, inputs) == expected
    assert Behaviour.read(json.loads(json.dumps(expected.stored()))) == expected


@pytest.mark.parametrize(
    ("table", "inputs"),
    [
        ("1 0:?:1; 0 1:?:0; 0 0:?:-;", 2),  # set and clear, no clock
        ("0r?:?:0; 1r?:?:1; 0?r:?:0; 1?r:?:1; ?f?:?:-; ??f:?:-; *??:?:-;", 3),  # two clocks
        ("0r:?:0; 1r:?:1; 0f:?:0; 1f:?:1; *?:?:-;", 2),  # both edges
        ("0r:?:0; 1r:?:1; 1r:?:0; ?f:?:-; *?:?:-;", 2),  # contradicts itself
        ("0r:?:0; 1r:?:1; ?f:?:-; *0:?:-; *1:?:0;", 2),  # the data changes it as well
        ("0r?1:?:0; 1r?1:?:1; ??0?:?:0; ??1?:?:1;", 4),  # an asynchronous load
        ("0r:?:0; 1r:?:1; ?f:?:-; z?:?:-;", 2),  # not a table
        ("0 r:?:0; 1:?:1;", 2),
        ("0" * 11 + ":?:0;", 11),
    ],
)
def test_a_state_that_is_not_understood(table: str, inputs: int) -> None:
    every = tuple(range(1, inputs + 1))
    assert behaviour_of(table, inputs) == Behaviour("unknown", "logic", every)


def _simulated(rows: list[tuple[str, str, str]], i: int, old: str, new: str, state: str) -> str:
    """The output of a table by the letter of IEEE 1800 §29, ``!`` if two rows differ."""
    level = {"0": "0", "1": "1", "?": "01", "b": "01"}
    edge = {"r": ["01"], "f": ["10"], "*": ["01", "10"]}
    found: dict[bool, set[str]] = {False: set(), True: set()}
    for entries, before, output in rows:
        edges = [k for k, entry in enumerate(entries) if entry in edge]
        if (
            state in level[before]
            and all(new[k] in level[e] for k, e in enumerate(entries) if k not in edges)
            and (not edges or (edges == [i] and old[i] + new[i] in edge[entries[i]]))
        ):
            found[bool(edges)].add(state if output == "-" else output)
    outputs = found[False] or found[True] or {"x"}
    return "!" if len(outputs) > 1 else outputs.pop()


def test_random_tables_do_what_is_said_of_them() -> None:
    """What is called a flop or a latch acts as one at every change of an input."""
    rng = random.Random(629)
    seen = {"flop": 0, "latch": 0}
    good = [("0r?", "?", "0"), ("1r?", "?", "1"), ("?f?", "?", "-"), ("*??", "?", "-"),
            ("??0", "?", "0"), ("??r", "?", "-"), ("01?", "?", "0"), ("11?", "?", "1"),
            ("?0?", "?", "-"), ("1r1", "0", "1"), ("??*", "?", "x")]  # fmt: skip
    for _ in range(4000):
        rows = rng.sample(good, rng.randint(3, 8))
        if rng.random() < 0.3:
            entries, before, _output = rows.pop()
            rows.append((entries, before, rng.choice("01-x")))
        does = behaviour_of("".join(f"{e}:{s}:{o};" for e, s, o in rows), 3)
        if does.kind == "unknown" or does.clock is None:
            continue
        seen[does.kind] += 1
        clock, active = does.clock[0] - 1, "01"[does.clock[1] == "posedge"]
        states = {
            (new, state)
            for new in map("".join, product("01", repeat=3))
            for i in range(3)
            for state in "01"
            if {_simulated(rows, i, _flip(new, i), new, s) for s in "01"} == {state}
        }
        pending = list(states)
        while pending:
            old, state = pending.pop()
            for i in range(3):
                new = _flip(old, i)
                got = _simulated(rows, i, old, new, state)
                assert got != "!"
                if got == "x":
                    continue
                if (new, got) not in states:
                    states.add((new, got))
                    pending.append((new, got))
                if any(new[port - 1] == "01"[e == "posedge"] for port, e in does.resets):
                    continue
                takes = new[clock] == active and (does.kind == "latch" or i == clock)
                if not takes:
                    assert got == state, (rows, does)
                elif does.op != "logic":
                    data = new[does.data[0] - 1]
                    assert got == ("10"[int(data)] if does.op == "invert" else data)
    assert min(seen.values()) > 100


def _flip(levels: str, i: int) -> str:
    return levels[:i] + "10"[int(levels[i])] + levels[i + 1 :]


# -- the declaration ---------------------------------------------------------------


def test_the_declaration_is_a_node(fixtures_dir: Path) -> None:
    text = (fixtures_dir / "primitives" / "cells.v").read_text()
    ir = SystemVerilogParser().parse(Path("cells.v"), text + "extern primitive far(o, i);\n")
    nodes = {n.name: n for n in ir.nodes if n.kind is NodeKind.PRIMITIVE}
    assert sorted(nodes) == [
        "udp_buf", "udp_dff", "udp_inv", "udp_latch", "udp_mux2", "udp_unused",
    ]  # fmt: skip
    assert [tuple(p.values()) for p in nodes["udp_latch"].attrs["ports"]] == [
        ("q", "output"),
        ("d", "input"),
        ("g", "input"),
    ]
    assert nodes["udp_dff"].attrs["behaviour"] == {
        "kind": "flop",
        "op": "copy",
        "data": [1],
        "clock": [2, "posedge"],
        "resets": [[4, "negedge"], [3, "negedge"]],
    }
    assert (ir.parse_error_count, ir.warnings) == (0, [])


@pytest.mark.parametrize(
    "header",
    [
        "ff(q, d, ck); output q; reg q; input d, ck;",
        "ff(q, d, ck); input ck; input d; output reg q; initial q = 1'b0;",
        "ff(output reg q, input d, ck);",
        "ff(output reg q = 1'b0, input d, input ck);",
        "ff((* p = 1 *) output reg q, (* k = v *) input d, (* z *) input ck);",
        "ff(q /* , no */, d, // , none\n ck); output q; reg q; input d, ck;",
    ],
)
def test_the_ports_in_their_order(header: str) -> None:
    table = " table // in table order\n 0 r:?:0; 1 r:?:1; ? f:?:-; * ?:?:-; endtable endprimitive"
    ir = SystemVerilogParser().parse(Path("t.v"), "primitive " + header + table)
    (node,) = (n for n in ir.nodes if n.kind is NodeKind.PRIMITIVE)
    assert [port["name"] for port in node.attrs["ports"]] == ["q", "d", "ck"]
    assert node.attrs["behaviour"]["clock"] == [2, "posedge"]


def test_a_table_per_branch(tmp_path: Path) -> None:
    text = _FF.replace("0 (01):?:0;", "`ifdef X\n0 (01):?:0;\n`else\n0 (01):?:1;\n`endif\n")
    graph, report = _build(tmp_path, {"t.sv": text})
    assert _attrs(graph, "t.sv::primitive:ff")["behaviour"]["kind"] == "unknown"
    assert [w for w in report.preproc_warnings if "primitive" in w] == [
        "t.sv:1: the clock of primitive ff cannot be told from its table; its output is "
        "followed as logic of all its inputs, its state is not"
    ]


# -- its instances --------------------------------------------------------------------

_CAPTURE = " always_ff @(posedge cb) q <= w;"
_SYNC = " always_ff @(posedge cb) begin m <= w; q <= m; end"


@pytest.mark.parametrize("apart", [False, True], ids=["one-file", "two-files"])
@pytest.mark.parametrize(
    ("body", "listed"),
    [
        ("mx u(w, a_q, e);" + _CAPTURE, ("w", "logic_before_sync")),
        ("mx (w, a_q, e);" + _CAPTURE, ("w", "logic_before_sync")),
        ("mx #1 u(w, a_q, e);" + _CAPTURE, ("w", "logic_before_sync")),
        ("mx (strong0, weak1) #(1, 2) u(w, a_q, e);" + _CAPTURE, ("w", "logic_before_sync")),
        ("mx u(x, a_q, e), v(w, x, e);" + _CAPTURE, ("w", "logic_before_sync")),
        ("mx u(wv[0], a_q, e); always_ff @(posedge cb) q <= wv[0];", ("wv", "logic_before_sync")),
        ("mx u(w, r_q[0], e);" + _CAPTURE, ("w", "logic_before_sync")),
        ("mx u[1:0](wv, r_q, {e, e}); always_ff @(posedge cb) q <= wv[1];",
         ("wv", "logic_before_sync")),
        ("mx u(w, , a_q);" + _CAPTURE, ("w", "logic_before_sync")),
        ("mx #1 u(w, , a_q);" + _CAPTURE, ("w", "logic_before_sync")),
        ("if (1) begin : g0 mx u(w, a_q, e); end" + _CAPTURE, ("w", "logic_before_sync")),
        ("mx u(w, a_q, e);" + _SYNC, ("w", "logic_before_sync")),
        ("bf u(w, a_q);" + _SYNC, ("w", "n_flop")),
        ("iv u(w, a_q);" + _SYNC, ("w", "n_flop")),
        ("bf u(w, a_q & e);" + _SYNC, ("w", "logic_before_sync")),
        ("ff u(w, a_q, cb); assign q = w;", ("a_q", "no_synchronizer")),
        ("ff u(w, a_q, cb), v(x, w, cb); assign q = x;", ("a_q", "n_flop")),
        ("ff u(w, a_q, ~cb); assign q = w;", ("a_q", "no_synchronizer")),
        ("ff u(w, d, ca);" + _CAPTURE, ("w", "no_synchronizer")),
        ("ff u(w, d, ca);" + _SYNC, ("w", "n_flop")),
        ("mx c(g, cb, e); always_ff @(posedge g) q <= a_q;", ("a_q", "no_synchronizer")),
    ],
)  # fmt: skip
def test_a_crossing_through_a_primitive_is_listed(
    tmp_path: Path, body: str, listed: tuple[str, str], apart: bool
) -> None:
    top = _TOP.replace("{body}", body)
    graph, _report = _build(tmp_path, {"u.v": _ALL, "t.sv": top} if apart else {"t.sv": _ALL + top})
    assert [(name, why) for name, _a, _b, why, _c in _crossings(graph)] == [listed]


@pytest.mark.parametrize(
    ("instance", "by_hand"),
    [
        ("mx u({x}, a_q, r_q[1]);", "xor u({x}, a_q, r_q[1]);"),
        ("mx u(x, a_q, e ? r_q[0] : d);", "xor u(x, a_q, e ? r_q[0] : d);"),
        ("bf u(x, a_q);", "buf u(x, a_q);"),
        ("bf u(x, ~a_q);", "buf u(x, ~a_q);"),
        ("iv u(x, a_q);", "not u(x, a_q);"),
        ("iv u(x, r_q[e]);", "not u(x, r_q[e]);"),
        ("ff u(x, a_q, cb);", "always @(posedge cb) x <= a_q;"),
        ("ff u(x, ~x, cb);", "always @(posedge cb) x <= ~x;"),
        ("ff u(wv[1], r_q[0] ^ d, ~cb);", "always @(negedge cb) wv[1] <= r_q[0] ^ d;"),
        ("fr u(x, a_q, cb, m);", "always @(posedge cb or negedge m) if (!m) x <= 0;"
         " else x <= a_q;"),
        ("fr u(x, a_q, cb, ~m);", "always @(posedge cb or posedge m) if (m) x <= 0;"
         " else x <= a_q;"),
        ("lt u(x, a_q, cb);", "always_latch if (cb) x = a_q;"),
    ],
)  # fmt: skip
def test_an_instance_is_as_the_same_code_by_hand(
    tmp_path: Path, instance: str, by_hand: str
) -> None:
    rest = "\n always_ff @(posedge cb or negedge rn) if (!rn) m <= 0; else m <= x ^ wv[1];"
    seen = []
    for name, line in (("udp", instance), ("hand", by_hand)):
        (tmp_path / name).mkdir()
        text = _ALL + _TOP.replace("{body}", line + rest)
        graph, _report = _build(tmp_path / name, {"t.sv": text})
        at = text[: text.index(line)].count("\n") + 1
        (process,) = (
            n
            for n, d in graph.nodes(data=True)
            if d["kind"] is NodeKind.PROCESS and d["line_span"][0] == at
        )
        attrs = _attrs(graph, process)
        for key in ("style", "gate", "primitive", "instance", "select_drops"):
            attrs.pop(key, None)
        edges = sorted(
            (d["kind"].value, v, d["confidence"], d["attrs"].get("edge") or "")
            for _u, v, d in graph.out_edges(process, data=True)
        )
        rdc = len(summary.clock_summary(graph).get("rdc_suspects", []))
        seen.append((attrs, edges, _crossings(graph), rdc))
    assert seen[0] == seen[1]


def test_no_net_is_shared_by_the_instances(tmp_path: Path) -> None:
    """The instances of one primitive have different clocks and data."""
    body = "ff u(w, a_q, ca), v(x, d, cb); always_ff @(posedge ca) q <= w;"
    graph, _report = _build(tmp_path, {"t.sv": _ALL + _TOP.replace("{body}", body)})
    assert _crossings(graph) == []
    kinds = [d["kind"] for _u, _v, d in graph.out_edges("t.sv::instance:top.u", data=True)]
    assert kinds == [EdgeKind.INSTANTIATES]


def test_the_cells_of_a_library(tmp_path: Path, fixtures_dir: Path) -> None:
    texts = {p.name: p.read_text() for p in (fixtures_dir / "primitives").iterdir()}
    graph, report = _build(tmp_path, texts)
    assert (report.parse_error_count, report.unresolved_count) == (0, 0)
    assert not [w for w in report.warnings + report.preproc_warnings if "primitive" in w]
    assert [(name, why) for name, _a, _b, why, _c in _crossings(graph)] == [
        ("Y", "logic_before_sync"),
        ("c_q", "n_flop"),
        ("copied", "n_flop"),
        ("inverted", "n_flop"),
    ]
    # A primitive is no module, used or not.
    assert [graph.nodes[n]["name"] for n in find_top_modules(graph)] == ["top"]
    assert not [f for f in run_checks(graph) if "udp_" in f.name + (f.unit or "") + f.message]


# -- what a name stands for ------------------------------------------------------------


def test_an_undeclared_primitive_is_a_black_box(tmp_path: Path) -> None:
    body = "far u(w, a_q, e); far (x, w, e);" + _CAPTURE
    graph, _report = _build(tmp_path, {"t.sv": _TOP.replace("{body}", body)})
    assert _crossings(graph) == []
    assert graph.nodes["unresolved:module:far"]["attrs"]["unresolved"]
    assert "t.sv::instance:top.far@5" in graph


def test_a_module_of_the_same_name(tmp_path: Path) -> None:
    """In the file of the instance the module counts; elsewhere both may be meant."""
    module = "module mx(output o, input a, b); assign o = a; endmodule\n"
    top = _TOP.replace("{body}", "mx u(w, a_q, e);" + _SYNC)
    graph, _report = _build(tmp_path, {"u.v": _MX, "t.sv": module + top})
    assert "t.sv::process:top.u" not in graph
    assert [(name, why) for name, _a, _b, why, _c in _crossings(graph)] == [("o", "n_flop")]

    graph, _report = _build(tmp_path, {"m.v": module, "t.sv": top})
    drives = graph.get_edge_data("t.sv::process:top.u", "t.sv::signal:top.w")
    assert [d["confidence"] for d in drives.values()] == [0.6]
    assert any(d["kind"] is EdgeKind.CONNECTS for _u, _v, d in graph.out_edges(data=True))
    assert _crossings(graph)


def test_primitives_that_differ(tmp_path: Path) -> None:
    text = _TOP.replace("{body}", "ff u(w, a_q, cb);" + _CAPTURE)
    other = _FF.replace("(01)", "@").replace("(10)", "(01)").replace("@", "(10)")
    graph, report = _build(tmp_path, {"a.v": _FF, "b.v": other, "t.sv": text})
    assert [w for w in report.warnings if "primitive" in w] == [
        "primitive ff is not declared alike everywhere (a.v, b.v); an instance that may be of "
        "either is followed as logic of all its inputs"
    ]
    assert [(name, why) for name, _a, _b, why, _c in _crossings(graph)] == [
        ("w", "logic_before_sync")
    ]
    (tmp_path / "b.v").write_text(_FF)  # alike
    graph, report = _build(tmp_path, {})
    assert not [w for w in report.warnings if "primitive" in w]
    assert _attrs(graph, "t.sv::process:top.u")["sensitivity"]


@pytest.mark.parametrize(
    ("connections", "listed"),
    [
        ("w,\n`ifdef X\n a_q,\n`else\n d,\n`endif\n e", ["w"]),
        ("w,\n`ifdef X\n d,\n`else\n a_q,\n`endif\n e", ["w"]),
        ("w,\n`ifdef X\n a_q\n`else\n d\n`endif\n , e", ["w"]),
        ("w,\n`ifdef X\n d\n`else\n e\n`endif\n , e", []),
    ],
)
def test_connections_per_branch(tmp_path: Path, connections: str, listed: list[str]) -> None:
    body = f"mx u({connections});{_CAPTURE}"
    graph, _report = _build(tmp_path, {"t.sv": _ALL + _TOP.replace("{body}", body)})
    assert [c[0] for c in _crossings(graph)] == listed
