"""An inverter in front of or inside a synchronizer is no glitch logic (#606).

It has one input, which changes once per launch edge. Logic of several inputs
stays logic, several bits stay several bits, and an inverted net stays another
net for everything but this verdict.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_SV = "sync u (.c(cb), .d(~a_q), .q(q));"
_VHDL = "m <= not a when rising_edge(cb);\n  o <= m when rising_edge(cb);"
_FF = "always_ff @(posedge cb)"

_BEFORE, _CHAIN, _NONE = "logic_before_sync", "logic_in_chain", "no_synchronizer"
_MANY = "multi_bit_n_flop/2"


def _payload(root: Path) -> dict[str, Any]:
    """The clock summary, on which both builders and the database agree."""
    run_build(root)
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return payload


def _design(root: Path, fixtures_dir: Path, body: str, name: str = "top.sv") -> dict[str, Any]:
    root.mkdir(exist_ok=True)
    text = (fixtures_dir / "cdc_inverter" / name).read_text()
    old = _SV if name == "top.sv" else _VHDL
    assert text.count(old) == 1
    (root / name).write_text(text.replace(old, body))
    return _payload(root)


def _verdicts(payload: dict[str, Any]) -> list[str]:
    def verdict(entry: dict[str, Any]) -> str:
        sync = entry["synchronizer"]
        if sync is None:
            return str(entry["why"])
        assert sync["evidence"] == "structure"
        return f"{sync['kind']}/{sync['stages']}"

    return sorted(verdict(e) for e in payload["cdc_suspects"])


@pytest.mark.parametrize(
    "body",
    [
        _SV,
        "sync u (cb, !a_q, q);",
        "assign n = ~a_q; sync u (cb, n, q);",
        "assign n = !a_q; sync u (cb, n, q);",
        "assign n = ~(a_q); sync u (cb, n, q);",
        "assign n = ~~a_q; sync u (cb, n, q);",
        "assign n = !(~a_q); sync u (cb, n, q);",
        "logic n2; assign n = ~a_q; assign n2 = ~n; sync u (cb, n2, q);",
        "always_comb n = ~a_q; sync u (cb, n, q);",
        "wire n2 = ~a_q; sync u (cb, n2, q);",
        "not g (n, a_q); sync u (cb, n, q);",
        "not g (n, ~a_q); sync u (cb, n, q);",
        "buf g (n, ~a_q); sync u (cb, n, q);",
        "INVX1 g (a_q, n); sync u (cb, n, q);",
        "logic m; " + _FF + " begin m <= ~a_q; q <= m; end",
        "logic m; " + _FF + " begin m <= a_q; q <= ~m; end",
        "logic m; " + _FF + " begin m <= !a_q; q <= !m; end",
        "logic m; " + _FF + " m <= a_q; assign n = ~m; " + _FF + " q <= n;",
        "logic m; " + _FF + " begin n = ~a_q; m <= n; q <= m; end",
        "shift u (cb, ~a_q, q);",
        "elems u (cb, ~a_q, q);",
        # One bit of a bus, as the only one that crosses.
        "assign n = ~v[1]; sync u (cb, n, q);",
        "sync u (cb, ~v[1], q);",
        "assign n = !v[1]; sync u (cb, n, q);",
    ],
)
def test_an_inverter_is_no_glitch_logic(tmp_path: Path, fixtures_dir: Path, body: str) -> None:
    assert _verdicts(_design(tmp_path, fixtures_dir, body)) == ["n_flop/2"]


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # Combinational logic, inverted or not.
        ("assign n = ~a_q & b_q; sync u (cb, n, q);", [_BEFORE]),
        ("sync u (cb, ~(a_q & b_q), q);", [_BEFORE]),
        ("logic i; assign i = ~a_q; assign n = i | e; sync u (cb, n, q);", [_BEFORE]),
        ("assign n = ~|v; sync u (cb, n, q);", [_BEFORE]),
        ("assign n = !v; sync u (cb, n, q);", [_BEFORE]),
        ("assign n = !{a_q, b_q}; sync u (cb, n, q);", [_BEFORE]),
        ("assign n = !v[2:1]; sync u (cb, n, q);", [_BEFORE]),
        ("assign n = ~v[x]; sync u (cb, n, q);", [_BEFORE]),
        ("assign n = -a_q; sync u (cb, n, q);", [_BEFORE]),
        ("assign n = a_q ? 1'b0 : 1'b1; sync u (cb, n, q);", [_BEFORE]),
        ("always_comb if (e) n = ~a_q; else n = 1'b0; sync u (cb, n, q);", [_BEFORE]),
        ("typedef enum {A, B, C} t; t s; always_ff @(posedge ca) s <= t'(d);"
         " sync u (cb, !s, q);", [_BEFORE]),
        # Several bits stay several bits.
        ("logic [3:0] i; assign i = ~v; sync4 u (cb, i, w);", [_MANY]),
        ("sync u (cb, ~v[1], q); sync u2 (cb, ~v[2], p);", [_MANY]),
        # `v[2]` alone is judged as one bit (#570), as with a module of its own.
        ("sync u (cb, !v[1], q); sync u2 (cb, v[2], p);", [_MANY, "n_flop/2"]),
        # The gray code of a pointer is not looked for behind an inverter.
        ("sync4 u (cb, ~g_q, w);", [_MANY]),
        # No synchronizer to be in front of.
        ("assign n = ~a_q; " + _FF + " q <= n;", [_NONE]),
        ("logic sync_q; " + _FF + " sync_q <= ~a_q; assign q = sync_q;", [_NONE]),
        # The first stage feeds more than the next one.
        ("logic m; " + _FF + " begin m <= ~a_q; q <= m; end assign y = m & e;", [_CHAIN]),
        ("logic meta_q; " + _FF + " begin meta_q <= a_q; q <= meta_q; end"
         " assign n = ~meta_q; assign y = n & e;", [_CHAIN]),
        ("logic m; " + _FF + " begin m <= a_q; q <= ~m & e; end", [_CHAIN]),
        # One register that toggles or holds is no second stage.
        (_FF + " if (load) q <= a_q; else q <= ~q;", [_CHAIN]),
        ("assign n = ~q; " + _FF + " if (load) q <= a_q; else q <= n;", [_CHAIN]),
        ("INVX1 g (q, n); " + _FF + " if (load) q <= a_q; else q <= n;", [_CHAIN]),
        (_FF + " if (load) q <= ~a_q; else q <= q;", [_NONE]),
        (_FF + " if (load) w <= {3'b0, ~a_q}; else w <= w;", [_NONE]),
    ],
)  # fmt: skip
def test_what_stays_unsynchronized(
    tmp_path: Path, fixtures_dir: Path, body: str, expected: list[str]
) -> None:
    assert _verdicts(_design(tmp_path, fixtures_dir, body)) == expected


_CELLS = """
module pass (input logic d, output logic q);
  assign q = d;
endmodule
module isync (input logic c, d, output logic q);
  logic m, n;
  assign n = ~d;
  always_ff @(posedge c) begin
    m <= n;
    q <= m;
  end
endmodule
module wsync #(parameter W = 1) (input logic c, input logic [W-1:0] d, output logic [W-1:0] q);
  logic [W-1:0] m;
  always_ff @(posedge c) begin
    m <= d;
    q <= m;
  end
endmodule
"""


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # One bit of a register through a select on a port (#224).
        ("isync u (.c(cb), .d(v[1]), .q(q));", {"n_flop/2"}),
        ("pass b1 (.d(v[1]), .q(p)); sync u (cb, ~p, q);", {"n_flop/2"}),
        ("wsync u (cb, ~a_q, q);", {"n_flop/2"}),
        # Two bits, whose nets one buffer module's ports stand for.
        (
            "pass b1 (.d(v[1]), .q(p)); pass b2 (.d(v[2]), .q(y));"
            " wsync #(2) u (cb, {y, ~p}, w[1:0]);",
            {_MANY},
        ),
        ("pass b1 (.d(v[1]), .q(p)); wsync #(2) u (cb, {v[2], ~p}, w[1:0]);", {_MANY}),
        # `d` may be several bits, so `!d` may be a reduction.
        ("wsync #(2) u (cb, !v[2:1], w[1:0]);", {_BEFORE}),
    ],
)
def test_the_bits_behind_a_port_select(
    tmp_path: Path, fixtures_dir: Path, body: str, expected: set[str]
) -> None:
    (tmp_path / "cells.sv").write_text(_CELLS)
    assert set(_verdicts(_design(tmp_path, fixtures_dir, body))) == expected


def test_a_latch_in_front_of_the_inverter_is_named(tmp_path: Path, fixtures_dir: Path) -> None:
    body = "logic l; always_latch if (!ca) l = a_q; sync u (cb, ~l, q);"
    [entry] = _design(tmp_path, fixtures_dir, body)["cdc_suspects"]
    assert entry["why"] == _BEFORE
    assert entry["via"].startswith("top.always")


def test_an_inverted_request_is_no_handshake(tmp_path: Path, fixtures_dir: Path) -> None:
    """The polarity of the request counts: the data stays unsynchronized."""
    body = "logic r1, r2; " + _FF + " begin r1 <= %s; r2 <= %s; if (r2) w <= v; end"
    plain = _design(tmp_path / "a", fixtures_dir, body % ("a_q", "r1"))
    assert _verdicts(plain) == ["handshake/None", "n_flop/2"]
    for k, forms in enumerate((("~a_q", "r1"), ("a_q", "~r1"))):
        payload = _design(tmp_path / str(k), fixtures_dir, body % forms)
        assert _verdicts(payload) == ["n_flop/2", _NONE]


@pytest.mark.parametrize("reset", ["a_q", "~a_q", "!a_q"])
def test_a_reset_by_an_inverted_register_is_listed(
    tmp_path: Path, fixtures_dir: Path, reset: str
) -> None:
    body = f"assign n = {reset}; {_FF[:-1]} or negedge n) if (!n) q <= 0; else q <= d;"
    payload = _design(tmp_path, fixtures_dir, body)
    assert _verdicts(payload) == [_NONE]
    [reset_crossing] = payload["rdc_crossings"]
    assert (reset_crossing["why"], reset_crossing["launch_domains"]) == (_NONE, ["ca"])


def test_an_inverted_stage_makes_no_reset_synchronizer(tmp_path: Path, fixtures_dir: Path) -> None:
    """`~s1` carries no deassertion of the reset: RDC reads it as logic."""
    chain = (
        "logic s1, s2; always_ff @(posedge cb or negedge a_q)"
        " if (!a_q) begin s1 <= 0; s2 <= 0; end else begin s1 <= 1; s2 <= %s; end"
        " always_ff @(posedge cb or negedge s2) if (!s2) q <= 0; else q <= d;"
    )
    plain = _design(tmp_path / "a", fixtures_dir, chain % "s1")
    inverted = _design(tmp_path / "b", fixtures_dir, chain % "~s1")
    assert plain.get("rdc_count", 0) == 0
    assert inverted["rdc_count"] == 1


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (_VHDL, ["n_flop/2"]),
        (_VHDL.replace("not a", "not (a)"), ["n_flop/2"]),
        (_VHDL.replace("not a", "a").replace("o <= m", "o <= not m"), ["n_flop/2"]),
        (_VHDL.replace("not a", "'0' when e = '1' else not a"), ["n_flop/2"]),
        (_VHDL.replace("not a", "not a and b"), [_CHAIN, _CHAIN]),
        (_VHDL.replace("not a", "not (a and b)"), [_CHAIN, _CHAIN]),
        (
            _VHDL.replace("m <= not a", "w <= not v").replace("o <= m", "z <= w"),
            [_MANY],
        ),
        (
            "m <= a when rising_edge(cb) and load = '1' else not m when rising_edge(cb);",
            [_CHAIN],
        ),
    ],
)
def test_vhdl(tmp_path: Path, fixtures_dir: Path, body: str, expected: list[str]) -> None:
    assert _verdicts(_design(tmp_path, fixtures_dir, body, "top.vhd")) == expected


@pytest.mark.parametrize(
    ("expr", "op"),
    [
        ("a", "copy"),
        ("{a, b}", "copy"),
        ("~a", "invert"),
        ("~ ( a )", "invert"),
        ("{~a, b}", "invert"),
        ("{2{~a}}", "invert"),
        ("~a[1]", "invert"),
        ("!a", "not"),
        ("!(~a)", "not"),
        ("-a", "logic"),
        ("&a", "logic"),
        ("~&a", "logic"),
        ("~a ^ b", "logic"),
        ("~(a ^ b)", "logic"),
        ("~f(a)", "logic"),
        ("1'(~a)", "logic"),
    ],
)
def test_the_recorded_op(expr: str, op: str) -> None:
    text = (
        "module m(input logic [3:0] a, b, output logic [3:0] y);\n"
        "function logic f(input logic z); return z; endfunction\n"
        f"assign y = {expr};\nendmodule\n"
    )
    ir = SystemVerilogParser().parse(Path("m.sv"), text)
    [proc] = [n for n in ir.nodes if n.kind is NodeKind.PROCESS]
    assert [fact[1] for fact in proc.attrs["assigns"]] == [op]
