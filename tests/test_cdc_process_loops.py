"""Bits that a loop in a process, or a constant, gives to a net (#797, #798).

``a_q`` is written on ``ca``, ``b_q`` on ``cb``, and a flop on ``cb`` reads one bit of ``m``:
it crosses only if that bit is made of ``a_q``. The variable of a loop in a process, or of a
generate loop with a step, counted as not known, and a constant as something that the graph
does not know, so that each of these flops had a row.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.parser.loop_heads import stepped
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql


def _design(body: str, read: str = "m[5]", more: str = "") -> str:
    return (
        "module top(input logic ca, cb, en, input logic [7:0] d, output logic z);\n"
        "  logic [7:0] m, a_q, b_q; logic r;\n"
        "  always_ff @(posedge ca) a_q <= d;\n  always_ff @(posedge cb) b_q <= d;\n"
        f"  {body}\n  always_ff @(posedge cb) r <= {read};\n  assign z = r;\nendmodule\n{more}"
    )


def _rows(root: Path) -> list[dict[str, Any]]:
    """The crossings; both builders and the database agree on them."""
    store = SqliteStore(default_db_path(root))
    payload: dict[str, Any] = summary.clock_summary(store.load()[0])
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    rows: list[dict[str, Any]] = payload["cdc_suspects"]
    return rows


def _crosses(root: Path, *design: str, **more: str) -> bool:
    root.mkdir(exist_ok=True)
    (root / "top.sv").write_text(_design(*design, **more))
    assert not run_build(root).parse_error_count
    return bool(_rows(root))


_HALVES = "begin m[i] = a_q[i]; m[i+4] = b_q[i]; end"
_PAIRS = "begin m[i] = a_q[i]; m[i+1] = b_q[i]; end"
_LOOPS = {
    "up": (f"for (int i = 0; i < 4; i++) {_HALVES}", "00001111"),
    "up to": (f"for (int i = 0; i <= 3; i += 1) {_HALVES}", "00001111"),
    "down": (f"for (int i = 3; i >= 0; i--) {_HALVES}", "00001111"),
    "down past": (f"for (int i = 3; i > -1; i = i - 1) {_HALVES}", "00001111"),
    "unsigned": (f"for (int unsigned i = 0; i < 4; ++i) {_HALVES}", "00001111"),
    "step": (f"for (int i = 0; i < 8; i += 2) {_PAIRS}", "01010101"),
    "step written out": (f"for (int i = 0; i < 8; i = i + 2) {_PAIRS}", "01010101"),
    "step down": (f"for (int i = 6; i >= 0; i -= 2) {_PAIRS}", "01010101"),
    "two of one name": (
        "for (int i = 0; i < 4; i++) m[i] = a_q[i]; for (int i = 4; i < 8; i++) m[i] = b_q[i];",
        "00001111",
    ),
    "first a value for all": (f"m = '0; for (int i = 0; i < 2; i++) {_HALVES}", "00000011"),
    "parts": (
        "for (int i = 0; i < 2; i++) begin m[2*i+:2] = a_q[2*i+:2]; m[4+2*i+:2] = b_q[1:0]; end",
        "00001111",
    ),
    "nested": (
        "for (int i = 0; i < 2; i++) for (int j = 0; j < 4; j++)"
        " if (i == 0) m[j] = a_q[j]; else m[4+j] = b_q[j];",
        "00001111",
    ),
    "foreach": ("foreach (m[i]) m[i] = i < 4 ? a_q[i] : b_q[i];", "11111111"),
    "foreach of one net": ("foreach (m[i]) m[i] = b_q[i];", "00000000"),
}


@pytest.mark.parametrize("name", _LOOPS)
def test_a_loop_gives_each_bit_its_own_source(tmp_path: Path, name: str) -> None:
    loop, bits = _LOOPS[name]
    found = "".join(
        str(int(_crosses(tmp_path, f"always_comb begin {loop} end", f"m[{bit}]")))
        for bit in range(7, -1, -1)
    )
    assert found == bits


@pytest.mark.parametrize(
    "loop",
    [
        "for (genvar i = 0; i < 8; i += 2) begin : g"
        " assign m[i] = a_q[i]; assign m[i+1] = b_q[i]; end",
        "for (genvar i = 6; i >= 0; i = i - 2) begin : g"
        " always_comb begin m[i] = a_q[i]; m[i+1] = b_q[i]; end end",
        "for (genvar i = 0; i < 8; i += 2) begin : g"
        " one u(.clk(ca), .q(m[i])); one v(.clk(cb), .q(m[i+1])); end",
        "localparam int W = 2; for (genvar i = 0; i < 4 * W; i += W) begin : g"
        " assign m[i+:W] = {b_q[i], a_q[i]}; end",
    ],
    ids=["assign", "always_comb", "instance", "parameter"],
)
def test_a_generate_loop_with_a_step(tmp_path: Path, loop: str) -> None:
    more = "module one(input clk, output logic q); always_ff @(posedge clk) q <= ~q;\nendmodule\n"
    assert not _crosses(tmp_path, loop, "m[5]", more=more)
    assert _crosses(tmp_path, loop, "m[4]", more=more)


def test_flops_in_a_generate_loop_with_a_step_are_synchronizers(tmp_path: Path) -> None:
    """The index ``6-g`` takes another bit in each iteration (#773)."""
    (tmp_path / "top.sv").write_text(
        "module top(input logic ca, cb, input logic [7:0] d, output logic [7:0] z);\n"
        "  logic [7:0] q, m, o; always_ff @(posedge ca) q <= d; assign z = o;\n"
        "  for (genvar g = 0; g < 8; g += 2) begin : l\n"
        "    always_ff @(posedge cb) begin m[g] <= q[6-g]; o[g] <= m[g]; end\n  end\nendmodule\n"
    )
    run_build(tmp_path)
    (row,) = _rows(tmp_path)
    assert row["synchronizer"]["kind"] == "multi_bit_n_flop"


@pytest.mark.parametrize(
    "body",
    [
        "always_comb for (int i = 0; i < d; i++) begin m[i] = a_q[i]; m[i+4] = b_q[i]; end",
        "always_comb for (int i = 0; i < 4; i++) begin m[i] = a_q[i]; m[i+4] = b_q[i];"
        " if (en) i = i + 1; end",
        "logic t; always_comb for (int i = 0; i < 4; i++) begin t = a_q[i]; m[i+4] = t;"
        " m[i] = b_q[i]; end",
        "always_comb begin m[0] = a_q[0]; for (int i = 1; i < 8; i++) m[i] = m[i-1] ^ b_q[i]; end",
        "always_comb for (int i = 0; i < 8; i++) if (a_q[i]) m[i] = b_q[i]; else m[i] = 1'b0;",
        "int i; always_comb begin for (i = 0; i < 4; i++) m[i] = b_q[i]; m[i+1] = a_q[i]; end",
        "logic i; always_ff @(posedge ca) i <= d[0];"
        " always_comb begin foreach (m[i]) m[i] = b_q[i]; m[5] = i; end",
        "always_comb begin m = a_q; for (int i = 0; i < 4 && en; i++) m[i] = b_q[i]; end",
    ],
    ids=[
        "bound that is a signal",
        "body writes the variable",
        "through a variable",
        "chain",
        "condition",
        "index behind the loop",
        "net named like the variable",
        "condition in the header",
    ],
)
def test_a_bit_that_does_cross_stays(tmp_path: Path, body: str) -> None:
    assert _crosses(tmp_path, body)


def test_the_loops_of_flops(tmp_path: Path) -> None:
    """The process that writes the bits, and the one that reads them."""
    flops = (
        "always_ff @(posedge ca) for (int i = 0; i < 4; i++) m[i] <= a_q[i];"
        " always_ff @(posedge cb) for (int i = 4; i < 8; i++) m[i] <= b_q[i];"
    )
    assert _crosses(tmp_path, flops, "m[3]")
    assert not _crosses(tmp_path, flops, "m[4]")
    for first in (3, 4):
        loop = f"0; for (int k = {first}; k < 8; k++) if (m[k]) r <= 1"
        reader = f"always_ff @(posedge cb) begin s <= {loop}; end".replace("r <= 1", "s <= 1")
        assert _crosses(tmp_path, f"logic s; {flops} {reader}", "s") is (first == 3)


_CONSTANTS = {
    "assign": "assign m = {a_q[6:0], 1'b0};",
    "always_comb": "always_comb m = {a_q[6:0], 1'b1};",
    "bit by bit": "assign m[7:1] = a_q[6:0]; assign m[0] = 1'b0;",
    "bit by bit in a process": "always_comb begin m[7:1] = a_q[6:0]; m[0] = 1'b0; end",
    "a value for all first": "always_comb begin m = '0; if (en) m[7:1] = a_q[6:0]; end",
    "replication": "assign m = {a_q[4:0], {3{1'b0}}};",
    "port": "same u(.x({a_q[6:0], 1'b0}), .q(m));",
    "inside a module": "shift u(.x(a_q), .q(m));",
}
_MODULES = (
    "module same(input logic [7:0] x, output logic [7:0] q); assign q = x; endmodule\n"
    "module shift(input logic [7:0] x, output logic [7:0] q);"
    " assign q = {x[6:0], 1'b0}; endmodule\n"
)


@pytest.mark.parametrize("name", _CONSTANTS)
def test_a_constant_bit_crosses_nothing(tmp_path: Path, name: str) -> None:
    assert not _crosses(tmp_path, _CONSTANTS[name], "m[0]", more=_MODULES)
    assert _crosses(tmp_path, _CONSTANTS[name], "m[3]", more=_MODULES)
    assert _crosses(tmp_path, _CONSTANTS[name], "^m", more=_MODULES)


@pytest.mark.parametrize(
    "body",
    [
        "assign m[7:1] = a_q[6:0];",
        "hole u(); assign m = {a_q[6:0], u.q};",
        "function automatic logic f(); return a_q[0]; endfunction"
        " always_comb begin m[7:1] = b_q[6:0]; m[0] = f(); end",
        "always_comb begin m[7:1] = a_q[6:0]; m[0] = pk::f(); end",
        "always_comb begin m[7:1] = b_q[6:0]; if (a_q[0]) m[0] = 1'b1; else m[0] = 1'b0; end",
    ],
    ids=["nothing", "a net of an instance", "function", "unknown function", "condition"],
)
def test_a_bit_that_is_not_known_keeps_its_row(tmp_path: Path, body: str) -> None:
    assert _crosses(tmp_path, body, "m[0]", more="module hole; logic q; endmodule\n")


def test_update_tells_the_bits_apart(tmp_path: Path) -> None:
    assert _crosses(tmp_path, f"always_comb for (int i = 0; i < 4; i++) {_HALVES}", "m[3]")
    (tmp_path / "top.sv").write_text(
        _design(f"always_comb for (int i = 0; i < 4; i++) {_HALVES}", "m[5]")
    )
    run_update(tmp_path)
    assert not _rows(tmp_path)


@pytest.mark.parametrize(
    ("head", "read"),
    [
        ("for (int i = 0; i < 8; i += 2)", ("i", ["0", "<", "8", "+", "2"])),
        ("for (logic [3:0] i = N-1; i >= 0; i = i - W)", ("i", ["N-1", ">=", "0", "-", "W"])),
        ("for (i /* x */ = 0; i < 2*N; ++i)", ("i", ["0", "<", "2*N", "+", "1"])),
        ("for (int i = 0; i < 4; i--)", None),
        ("for (int i = 0; i < 4 && en; i++)", None),
        ("for (int i = 0; i != 4; i++)", None),
        ("for (int i = 9; i > 0; i = i - 2 + 1)", None),
        ("for (int i = 1; i < 9; i = i << 1)", None),
        ("for (int i = 0, j = 0; i < 4; i++, j++)", None),
    ],
)
def test_the_header_of_a_loop(head: str, read: object) -> None:
    assert stepped(head) == read
