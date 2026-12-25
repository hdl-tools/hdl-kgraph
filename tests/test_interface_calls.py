"""What a call or a clocking block of an interface or a module moves (#721).

``b.put(x)`` drove nothing, and ``b.get()``, ``u.f()`` and ``b.cb0.d`` read nothing, so
what crossed there was not listed.
"""

from __future__ import annotations

import json
import random
import re
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_IF = """interface bif(input logic ck);
  logic d;
  task put(input logic a); d <= a; endtask
  task twice(input logic a); put(a); endtask
  task take(output logic o); o = d; endtask
  task flush; d <= ~d; endtask
  function logic get(); return d; endfunction
  function logic gate(input logic k); return get() & k; endfunction
  clocking cb0 @(posedge ck); input d; inout e = d; endclocking
  modport m(import put, twice, take, flush, get, gate, clocking cb0, inout d);
endinterface
"""
_LEAF = """module leaf(input logic c, d);
  parameter K = 1;
  logic a_q; always_ff @(posedge c) a_q <= d;
  function logic f(); return a_q & K; endfunction
  task out(output logic o); o = a_q; endtask
  task set(input logic v); a_q <= v; endtask
  clocking cb0 @(posedge c); input a_q; endclocking
endmodule
"""
_BARE, _CHAIN, _BEFORE = "no_synchronizer", "logic_in_chain", "logic_before_sync"
_SYNC, _MANY = "n_flop", "multi_bit_n_flop"


def _payload(
    root: Path, files: dict[str, str], tops: tuple[str, ...] = ()
) -> tuple[list[tuple[str, str]], list[str]]:
    """``(net, verdict)`` per crossing, on which both builders and the database agree, and
    the warnings of the build."""
    root.mkdir(exist_ok=True)
    for name, text in files.items():
        (root / name).write_text(text)
    report = run_build(root)
    assert report.parse_error_count == 0
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return _rows(payload), report.warnings


def _rows(payload: dict[str, Any]) -> list[tuple[str, str]]:
    return sorted(
        (e["signal_name"], e["synchronizer"]["kind"] if e["synchronizer"] else e["why"])
        for e in payload["cdc_suspects"]
    )


def _top(body: str) -> str:
    return (
        "module top(input logic ca, cb, d, output logic s, t);\n"
        f"logic m; logic [1:0] w;\n{body}\nendmodule\n"
    )


@pytest.mark.parametrize("files", [1, 2], ids=["one_file", "two_files"])
@pytest.mark.parametrize("port", ["bif b", "bif.m b"])
@pytest.mark.parametrize("read", ["b.d", "b.get()", "b.cb0.d", "b.cb0.e", "b.gate(1'b1)", "take"])
@pytest.mark.parametrize(
    "write", ["b.d <= x", "b.put(x)", "b.twice(x)", "b.cb0.d <= x", "b.cb0.e <= x", "b.flush"]
)
def test_an_interface_port(tmp_path: Path, write: str, read: str, port: str, files: int) -> None:
    text = (
        f"module tx({port}, input logic ca, x); always_ff @(posedge ca) {write}; endmodule\n"
        f"module rx({port}, input logic cb, output logic q);\n"
        f"always_ff @(posedge cb) {'b.take(q)' if read == 'take' else f'q <= {read}'}; endmodule\n"
        "module top(input logic ca, cb, x, output logic q);\n"
        "bif i(.ck(cb)); tx t(.b(i), .*); rx r(.b(i), .*); endmodule\n"
    )
    held = {"a.sv": text, "b.sv": _IF} if files == 2 else {"a.sv": _IF + text}
    rows, warnings = _payload(tmp_path, held)
    assert rows == [("d", _CHAIN if "(" in read else _BARE)]
    assert not warnings


_BUS = "bif i(.ck(ca));\n"
_U = "leaf u(.c(ca), .d);\n"
_FF = "always_ff @(posedge cb) "


@pytest.mark.parametrize("files", [1, 2], ids=["one_file", "two_files"])
@pytest.mark.parametrize(
    ("body", "rows"),
    [
        # In the scope that has the instance.
        (_BUS + "always_ff @(posedge ca) i.put(d);" + _FF + "s <= i.get();", [("d", _CHAIN)]),
        (_BUS + "always_ff @(posedge ca) i.put(d);" + _FF + "s <= i.d;", [("d", _BARE)]),
        (
            _BUS + "always_ff @(posedge ca) i.put(d);" + _FF + "begin m <= i.d; s <= m; end",
            [("d", _SYNC)],
        ),
        (_BUS + "always_ff @(posedge ca) i.d <= d;" + _FF + "s <= i.cb0.d;", [("d", _BARE)]),
        # A task of a clocked process that only copies is walked as if written there.
        (_U + _FF + "begin u.out(m); s <= m; end", [("a_q", _BARE)]),
        (_U + _FF + "s <= u.cb0.a_q;", [("a_q", _BARE)]),
        # A function of a module, wherever an expression may stand.
        (_U + _FF + "s <= u.f();", [("a_q", _CHAIN)]),
        (_U + _FF + "s <= top.u.f();", [("a_q", _CHAIN)]),
        (_U + _FF + "s <= $root.top.u.f();", [("a_q", _CHAIN)]),
        (_U + _FF + "if (u.f()) s <= d;", [("a_q", _CHAIN)]),
        (_U + "assign m = u.f();" + _FF + "s <= m;", [("m", _BEFORE)]),
        (_U + "wire n = u.f();" + _FF + "s <= n;", [("n", _BEFORE)]),
        (_U + "leaf v(.c(cb), .d(u.f()));", [("d", _BEFORE)]),
        (
            _U + "function logic g(); return u.f(); endfunction " + _FF + "s <= g();",
            [("a_q", _CHAIN)],
        ),
        ("function logic g(); return m; endfunction always_ff @(posedge ca) m <= d;"
         + _FF + "s <= top.g();", [("m", _CHAIN)]),
        # Generate blocks and arrays.
        ("if (1) begin : g " + _U + "end " + _FF + "s <= g.u.f();", [("a_q", _CHAIN)]),
        ("if (1) begin : g " + _U + _FF + "s <= u.f(); end", [("a_q", _CHAIN)]),
        ("if (1) begin " + _U + _FF + "s <= u.f(); end", [("a_q", _CHAIN)]),
        (
            "for (genvar k = 0; k < 2; k++) begin : g " + _U + "end " + _FF + "s <= g[1].u.f();",
            [("a_q", _CHAIN)],
        ),
        ("leaf u[2](.c(ca), .d);" + _FF + "s <= u[1].f();", [("a_q", _CHAIN)]),
        # The innermost `u` is meant.
        (_U + "if (1) begin : g leaf u(.c(cb), .d); " + _FF + "s <= u.f(); end", []),
        # Nothing crosses.
        ("leaf u(.c(cb), .d);" + _FF + "s <= u.f();", []),
        (_U + _FF + "u.set(d);", []),
        (_U + _FF + "s <= u.none();", []),
    ],
)  # fmt: skip
def test_an_instance(tmp_path: Path, body: str, rows: list[tuple[str, str]], files: int) -> None:
    held = {"z.sv": _IF + _LEAF, "a.sv": _top(body)}
    if files == 1:
        held = {"a.sv": _IF + _LEAF + _top(body)}
    assert _payload(tmp_path, held) == (rows, [])


def test_a_call_through_a_call(tmp_path: Path) -> None:
    """A subroutine of a module that calls one of an instance in it, each in another file."""
    files = {
        "a.sv": _top("mid x(.c(ca), .d);" + _FF + "s <= x.g(); always_ff @(posedge cb) t <= 1;"),
        "l.sv": _LEAF,
        "m.sv": "module mid(input logic c, d); leaf u(.*);\n"
        "function logic g(); return u.f(); endfunction endmodule\n",
    }
    assert _payload(tmp_path, files) == ([("a_q", _CHAIN)], [])


def test_an_object_of_a_class_is_no_instance(tmp_path: Path) -> None:
    text = (
        "class cl; logic d; function logic get(); return d; endfunction endclass\n" + _IF
        + _top("cl i; logic q; always_ff @(posedge ca) q <= d;" + _FF + "s <= i.get();")
    )  # fmt: skip
    assert _payload(tmp_path, {"t.sv": text}) == ([], [])


def test_the_clock_of_a_clocking_block(tmp_path: Path) -> None:
    """``cb0`` samples at `cb`, but the process that reads ``cb0.a_q`` is one of `ca`."""
    body = (
        "logic a_q; clocking cb0 @(posedge cb); input a_q; endclocking\n"
        "always_ff @(posedge ca) begin a_q <= d; s <= cb0.a_q; end"
    )
    assert _payload(tmp_path, {"t.sv": _top(body)}) == ([], [])


@pytest.mark.parametrize(
    ("body", "read"),
    [
        ("input a_q;", "cb0.a_q"),
        ("input #1 a_q;", "cb0.a_q"),
        ("default input #1step; input x = a_q;", "cb0.x"),
        ("input x = w[1];", "cb0.x"),
    ],
)
def test_a_clocking_block_of_the_unit(tmp_path: Path, body: str, read: str) -> None:
    text = _top(
        "logic a_q; always_ff @(posedge ca) begin a_q <= d; w <= {2{d}}; end\n"
        f"clocking cb0 @(posedge cb); {body} endclocking\n" + _FF + f"s <= {read};"
    )
    rows, warnings = _payload(tmp_path, {"t.sv": text})
    assert rows == [("w" if "w[1]" in body else "a_q", _BARE)]
    assert not warnings


_CB_IF = """interface bif(input logic ck);
  logic d;
  clocking cb0 @(posedge ck); input d; endclocking
  clocking cb1 @(cb0); input d; endclocking
  clocking cb2 @(ck); input d; endclocking
  modport m(input d, ck, clocking cb0, cb1, cb2);
endinterface
"""


@pytest.mark.parametrize("files", [1, 2], ids=["one_file", "two_files"])
@pytest.mark.parametrize("port", ["bif b", "bif.m b"])
@pytest.mark.parametrize(
    ("process", "why"),
    [
        ("always_ff @(b.cb0) q <= b.d;", _BARE),
        ("always @b.cb0 q <= b.d;", _BARE),
        ("always @(b.cb0) q <= b.cb0.d;", _BARE),
        ("always @(b.cb1) q <= b.d;", _BARE),  # its event is the other block
        ("always @(b.cb0 iff !r) q <= b.d;", _BARE),
        ("always_ff @(b.cb0 or posedge r) if (r) q <= 0; else q <= b.d;", _BARE),
        ("logic n; always_ff @(b.cb0) begin n <= b.d; q <= n; end", _SYNC),
        ("if (1) begin : g always_ff @(b.cb0) q <= b.d; end", _BARE),
        ("always @(b.cb2) q <= b.d;", None),  # no edge, as in `always @(b.ck)`
        ("always @(b.d) q = b.d;", None),
    ],
)
def test_a_clocking_block_as_event(
    tmp_path: Path, process: str, why: str | None, port: str, files: int
) -> None:
    """The process that waits for ``b.cb0`` runs on the clock of that block."""
    text = (
        "module tx(bif b, input logic ca, x); always_ff @(posedge ca) b.d <= x; endmodule\n"
        f"module rx({port}, input logic r, output logic q);\n{process}\nendmodule\n"
        "module top(input logic ca, cb, r, x, output logic q);\n"
        "bif i(.ck(cb)); tx t(.b(i), .*); rx u(.b(i), .*); endmodule\n"
    )
    held = {"a.sv": text, "b.sv": _CB_IF} if files == 2 else {"a.sv": _CB_IF + text}
    assert _payload(tmp_path, held) == ([("d", why)] if why else [], [])


@pytest.mark.parametrize("files", [1, 2], ids=["one_file", "two_files"])
@pytest.mark.parametrize(
    ("body", "rows"),
    [
        (_BUS + "always_ff @(posedge cb) i.d <= d; always @(i.cb0) s <= i.d;", [("d", _BARE)]),
        (_BUS + "always_ff @(posedge cb) i.d <= d; always @(top.i.cb0) s <= i.d;", [("d", _BARE)]),
        (_BUS + "always_ff @(posedge ca) i.d <= d; always @(i.cb0) s <= i.d;", []),
        (_BUS + "always @(i.cb0) m <= d; always_ff @(posedge cb) s <= m;", [("m", _BARE)]),
        (
            "clocking lc @(posedge cb); endclocking always_ff @(posedge ca) m <= d;\n"
            "always @(lc) s <= m;",
            [("m", _BARE)],
        ),
        (
            "default clocking lc @(posedge cb); endclocking always_ff @(posedge ca) m <= d;\n"
            "always @lc s <= m;",
            [("m", _BARE)],
        ),
        (
            _BUS + "clocking lc @(i.cb0); endclocking always_ff @(posedge cb) m <= d;\n"
            "always @(lc) s <= m;",
            [("m", _BARE)],
        ),
        (
            "clocking lc @(posedge ca); endclocking always_ff @(posedge ca) m <= d;\n"
            "always @(lc) s <= m;",
            [],
        ),
    ],
)
def test_the_clocking_block_of_an_instance_as_event(
    tmp_path: Path, body: str, rows: list[tuple[str, str]], files: int
) -> None:
    held = {"z.sv": _CB_IF, "a.sv": _top(body)}
    if files == 1:
        held = {"a.sv": _CB_IF + _top(body)}
    assert _payload(tmp_path, held) == (rows, [])


_FAR = (
    "a call, or a wait for a clocking block, through several instances, upwards or through a "
    "port of type `interface` is not followed; a crossing through it is not listed"
)
_ABSENT = "is not in the build: a crossing through it is not listed"


@pytest.mark.parametrize(
    ("text", "warning"),
    [
        (
            _LEAF + "module mid(input logic c, d); leaf u(.*); endmodule\n"
            + _top("mid x(.c(ca), .d);" + _FF + "s <= x.u.f();"),
            f"t.sv: `x.u.f()` in `top`: {_FAR}",
        ),
        (
            "module ch(input logic c); logic r; always_ff @(posedge c) r <= top.g(); endmodule\n"
            + _top("always_ff @(posedge ca) m <= d; function logic g(); return m; endfunction\n"
                   "ch x(.c(cb));"),
            f"t.sv: `top.g()` in `ch`: {_FAR}",
        ),
        (
            _IF + "module ch(interface b, input logic c); logic r;\n"
            "always_ff @(posedge c) r <= b.get(); endmodule\n"
            + _top(_BUS + "always_ff @(posedge ca) i.d <= d; ch x(.b(i), .c(cb));"),
            f"t.sv: `b.get()` in `ch`: {_FAR}",
        ),
        (
            _IF + "module mid(input logic c); bif i(.ck(c)); endmodule\n"
            + _top("mid x(.c(cb)); always_ff @(posedge ca) m <= d; always @(x.i.cb0) s <= m;"),
            f"t.sv: `x.i.cb0` in `top`: {_FAR}",
        ),
        (
            _IF + "module ch(interface b, input logic d); logic r;\n"
            "always_ff @(b.cb0) r <= d; endmodule\n"
            + _top(_BUS + "always_ff @(posedge cb) m <= d; ch x(.b(i), .d(m));"),
            f"t.sv: `b.cb0` in `ch`: {_FAR}",
        ),
        (
            "module rx(nob b, input logic d); logic r; always_ff @(b.cb0) r <= d; endmodule\n"
            + _top("nob i(.ck(ca)); always_ff @(posedge cb) m <= d; rx x(.b(i), .d(m));"),
            f"`nob` (of `b.cb0` in `rx`) {_ABSENT}",
        ),
        (
            "module tx(nob b, input logic c, d); always_ff @(posedge c) b.d <= d; endmodule\n"
            + _top("nob i(.ck(ca)); tx x(.b(i), .c(ca), .d);"),
            f"`nob` (of `b.d` in `tx`) {_ABSENT}",
        ),
        (  # through another port
            "module tx(nob b, input logic c, d); always_ff @(posedge c) b.d <= d; endmodule\n"
            "module mid(nob b, input logic c, d); tx x(.*); endmodule\n"
            + _top("nob i(.ck(ca)); mid x(.b(i), .c(ca), .d);"),
            f"`nob` (of `b.d` in `tx`) {_ABSENT}",
        ),
        (
            "module tx(nob b, input logic c, d); always_ff @(posedge c) b.put(d); endmodule\n"
            + _top("nob i(.ck(ca)); tx x(.b(i), .c(ca), .d);"),
            f"`nob` (of `b.put()` in `tx`) {_ABSENT}",
        ),
        (_top("bb u(.c(ca), .d);" + _FF + "s <= u.f();"), f"`bb` (of `u.f()` in `top`) {_ABSENT}"),
        (  # a struct of a package that is not in the build may look the same
            "module tx(req_t b, input logic c); always_ff @(posedge c) $display(b.d); endmodule\n"
            + _top("tx x(.b(w), .c(ca));"),
            None,
        ),
    ],
)  # fmt: skip
def test_what_is_not_followed_is_said(tmp_path: Path, text: str, warning: str | None) -> None:
    rows, warnings = _payload(tmp_path, {"t.sv": text})
    assert rows == []
    assert warnings == ([warning] if warning else [])


def _design(rng: random.Random, calls: bool) -> str:
    """Modules that write and read three nets of an interface on two clocks, at random
    depths; with *calls* some by its subroutines and clocking block."""
    nets = ["q0", "q1", "q2"]
    subs = "".join(
        f"task put_{n}(input logic a); {n} <= a; endtask task do_{n}(input logic a); put_{n}(a);"
        f" endtask function logic get_{n}(); return {n}; endfunction "
        for n in nets
    )
    lines = [
        f"interface bif(input logic ck); logic q0, q1, q2; {subs}"
        "clocking cb @(posedge ck); inout q0, q1, q2; endclocking endinterface"
    ]
    count = rng.randint(2, 4)
    how = random.Random(rng.random())
    for at in reversed(range(count)):
        bus = "b" if at else "i"
        body = "" if at else " bif i(.ck(c0));\n"
        for _ in range(rng.randint(0, 2)):
            net, clock = rng.choice(nets), rng.randint(0, 1)
            write = how.choice(
                [f"{bus}.put_{net}(d)", f"{bus}.do_{net}(d)", f"{bus}.cb.{net} <= d"]
            )
            write = write if calls else f"{bus}.{net} <= d"
            body += f" always_ff @(posedge c{clock}) {write};\n"
        for number in range(rng.randint(0, 2)):
            net, clock = rng.choice(nets), rng.randint(0, 1)
            read = (
                how.choice([f"{bus}.get_{net}()", f"{bus}.cb.{net}"]) if calls else f"{bus}.{net}"
            )
            body += f" logic r{number}; always_ff @(posedge c{clock}) r{number} <= {read};\n"
        for below in range(at + 1, count):
            for number in range(rng.randint(0, 2)):
                one = rng.randint(0, 1)
                body += (
                    f" m{below} u{number}_{below}(.c0(c{one}), .c1(c{1 - one}), .d, .b({bus}));\n"
                )
        port = ", bif b" if at else ""
        lines.append(f"module m{at}(input logic c0, c1, d{port});\n{body}endmodule")
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize("seed", range(20))
def test_calls_and_nets_give_the_same_crossings(tmp_path: Path, seed: int) -> None:
    found = []
    for calls in (False, True):
        root = tmp_path / str(calls)
        text = _design(random.Random(seed), calls)
        head, body = text.split("endinterface\n")
        files = {"a.sv": body, "z.sv": head + "endinterface\n"}
        rows, warnings = _payload(root, files if seed % 2 else {"t.sv": text})
        assert not warnings
        # One of a module that nothing instantiates is called as it is read: ``b.cb.q1``.
        found.append(sorted(net.rpartition(".")[2] for net, _why in rows))
    assert re.search(r"\.(put|get|do|cb)", _design(random.Random(seed), True)) or not found[0]
    assert found[0] == found[1]


def test_the_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    folder = fixtures_dir / "interface_calls"
    files = {path.name: path.read_text() for path in sorted(folder.iterdir())}
    rows, warnings = _payload(tmp_path, files)
    assert rows == [("a_q", _CHAIN), ("d", _CHAIN), ("d", _BARE), ("m", _BARE), ("r", _BARE)]
    assert sorted(w.partition("`:")[0].partition(" (of")[0] for w in warnings) == [
        "`nob`",
        "design.sv: `y.v.f()` in `top",
    ]
