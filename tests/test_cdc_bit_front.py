"""What stands in front of a synchronizer, for the bit that it takes (#751).

``sy u (cb, w[0], q)`` is judged by what makes ``w[0]``: another bit of ``w`` may be on any
clock or behind logic. A bus of which one bit crosses is no bus (#752).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_SY = """module sy (input logic c, d, output logic q);
  logic m;
  always_ff @(posedge c) begin m <= d; q <= m; end
endmodule
module top (input logic ca, cb, input logic [3:0] d, output logic [1:0] q);
  logic [1:0] w;
  logic [3:0] t;
"""
#: ``w[1]`` on the clock of the synchronizer, on its launch clock, and behind logic.
_OTHER = {
    "cb": "always_ff @(posedge cb) w[1] <= d[1];",
    "ca": "always_ff @(posedge ca) w[1] <= d[1];",
    "logic": "assign w[1] = d[1] ^ d[2];",
}


def _verdicts(root: Path, body: str, other: str = "cb", update: bool = False) -> list[str]:
    """The kind of each synchronizer that is found, or why there is none."""
    text = f"  always_ff @(posedge ca) w[0] <= d[0];\n  {_OTHER[other]}\n  {body}\nendmodule\n"
    return _build(root, _SY + text, update)


def _build(root: Path, text: str, update: bool = False) -> list[str]:
    (root / "top.sv").write_text(text)
    (run_update if update else run_build)(root)
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert json.dumps(clock_summary_sql(conn)) == json.dumps(payload)
    return [
        row["synchronizer"]["kind"] if row["synchronizer"] else row["why"]
        for row in payload["cdc_suspects"]
    ]


@pytest.mark.parametrize("other", _OTHER)
@pytest.mark.parametrize(
    "body",
    [
        "sy u (cb, w[0], q[0]);",
        "sy u (.c(cb), .d(w[0:0]), .q(q[0]));",
        "assign t[0] = w[0]; assign t[1] = w[1]; sy u (cb, t[0], q[0]);",
        "assign t[0] = w[0]; assign t[1] = w[1] ^ w[0]; sy u (cb, t[0], q[0]);",
        "assign t[1:0] = {w[0], w[1]}; sy u (cb, t[1], q[0]);",
        "always_comb begin t[0] = w[0]; t[1] = w[1]; end sy u (cb, t[0], q[0]);",
        "assign t[0] = w[0]; assign t[1] = t[0]; assign t[2] = t[1] ^ d[3]; sy u (cb, t[1], q[0]);",
        "logic m; assign t[0] = w[0]; assign t[1] = w[1]; "
        "always_ff @(posedge cb) begin m <= t[0]; q[0] <= m; end",
    ],
)
def test_another_bit_is_not_in_front(tmp_path: Path, body: str, other: str) -> None:
    assert _verdicts(tmp_path, body, other) == ["n_flop"]


@pytest.mark.parametrize("other", _OTHER)
@pytest.mark.parametrize(
    "body",
    [
        "sy u (cb, w[0] & w[1], q[0]);",
        "assign t[0] = w[0] & d[3]; assign t[1] = w[1]; sy u (cb, t[0], q[0]);",
        "assign t[0] = w[0] ^ d[3]; assign t[1] = t[0]; sy u (cb, t[1], q[0]);",
        "always_comb begin t[0] = w[0] ^ d[3]; t[1] = w[1]; end sy u (cb, t[0], q[0]);",
        "assign t[0] = d[3] ? w[0] : w[1]; sy u (cb, t[0], q[0]);",
        # A second way asks for the bit of ``t`` that is behind logic.
        "logic x; assign t[0] = w[0]; assign t[1] = w[0] ^ d[3]; assign x = d[2] ? t[0] : t[1]; "
        "sy u (cb, x, q[0]);",
        "assign t[d[3]] = w[0]; assign t[1] = w[1] ^ w[0]; sy u (cb, t[1], q[0]);",
    ],
)
def test_logic_in_front_of_the_bit(tmp_path: Path, body: str, other: str) -> None:
    found = _verdicts(tmp_path, body, other)
    assert found and set(found) == {"logic_before_sync"}


_BUS = """module sy (input logic c, d, output logic q);
  logic m;
  always_ff @(posedge c) begin m <= d; q <= m; end
endmodule
module rx (input logic c, input logic [1:0] v, output logic q);
  logic s;
  always_ff @(posedge c) begin s <= v[0]; q <= s; end
endmodule
module two (input logic c, input logic [1:0] v, output logic q);
  logic [1:0] m, s;
  always_ff @(posedge c) begin m <= v; s <= m; end
  assign q = s[0];
endmodule
module top (input logic ca, cb, input logic [3:0] d, output logic [1:0] q);
  parameter W = 1;
  logic [3:0] w;
  logic t, m;
  logic [1:0] x, y, z;
  logic [1:0][1:0] n;
  always_ff @(posedge ca) w <= d;
  always_ff @(posedge ca) n <= d;
"""
_SPY = """module spy (input logic c);
  logic s;
  always_ff @(posedge c) s <= top.w[3];
endmodule
"""
_T = " always_ff @(posedge cb) begin m <= t; q[0] <= m; end"


@pytest.mark.parametrize(
    ("body", "kind"),
    [
        ("assign t = w[1];" + _T, "n_flop"),
        ("assign t = w[1:1];" + _T, "n_flop"),
        ("assign x = w[2:1]; assign t = x[0];" + _T, "n_flop"),
        ("assign t = n[1][0];" + _T, "n_flop"),
        ("always_ff @(posedge cb) begin m <= x[0]; q[0] <= m; end assign x = w[3:2];", "n_flop"),
        ("rx u (cb, w[2:1], q[0]);", "n_flop"),
        # Not followed: an expression on a port, and what the graph does not see read.
        ("rx u (cb, {w[2], w[0]}, q[0]);", "multi_bit_n_flop"),
        ("rx u (cb, w[2:1], q[0]); nobox v (.c(cb), .d(w[3]));", "multi_bit_n_flop"),
        ("rx u (cb, w[2:1], q[0]); sy v (.c(cb), .no_such(w[3]));", "multi_bit_n_flop"),
        ("rx u (cb, w[2:1], q[0]); logic k; assign k = w[1]; always_ff @(posedge k) q[1] <= d[0];",
         "multi_bit_n_flop"),
        # Another bit as a clock is no data of cb, as with `sy u (cb, w[1], q[0]);`.
        ("rx u (cb, w[2:1], q[0]); always_ff @(posedge w[3]) q[1] <= d[0];", "n_flop"),
        ("rx u0 (cb, w[2:1], q[0]); sy u1 (cb, w[1], q[1]);", "n_flop"),
        ("rx u0 (cb, w[2:1], q[0]); sy u1 (cb, w[2], q[1]);", "multi_bit_n_flop"),
        ("rx u0 (cb, w[2:1], q[0]); rx u1 (cb, w[3:2], q[1]);", "multi_bit_n_flop"),
        ("two u (cb, w[2:1], q[0]);", "multi_bit_n_flop"),
        ("two u (cb, {w[1], w[1]}, q[0]);", "n_flop"),
        ("sy u [1:0] (cb, w[2:1], q);", "multi_bit_n_flop"),
        ("sy u [1:0] (cb, w[1], q);", "n_flop"),
        ("assign x = w[2:1]; always_ff @(posedge cb) begin y <= x; z <= y; end "
         "assign q = z;", "multi_bit_n_flop"),
        ("sy u (cb, w[d[1:0]], q[0]);", "logic_before_sync"),
    ],
)  # fmt: skip
def test_one_bit_of_a_bus(tmp_path: Path, body: str, kind: str) -> None:
    """``rx`` takes ``v[0]`` only, so of ``w[2:1]`` one bit crosses (#752)."""
    found = _build(tmp_path, f"{_BUS}  {body}\nendmodule\n")
    assert found and set(found) == {kind}


def test_a_hierarchical_reference_may_read_another_bit(tmp_path: Path) -> None:
    body = "rx u (cb, w[2:1], q[0]); spy v (cb);"
    found = _build(tmp_path, f"{_SPY}{_BUS}  {body}\nendmodule\n")
    assert sorted(found) == ["multi_bit_n_flop", "no_synchronizer"]


def test_two_bits_that_cross_are_a_bus(tmp_path: Path) -> None:
    body = "sy u0 (cb, w[0], q[0]); sy u1 (cb, w[1], q[1]);"
    assert set(_verdicts(tmp_path, body, "ca")) == {"multi_bit_n_flop"}
    assert _verdicts(tmp_path, body, "cb") == ["n_flop"]


_TWO_BITS = """module buf1 (input logic x, output logic y);
  assign y = ~x;
endmodule
module top (input logic ca, cb, d, output logic [1:0] q);
  logic a, b, c;
  logic [1:0] m, e, f, g, h;
  logic [2:0] w;
  always_ff @(posedge ca) begin a <= d; end
  always_ff @(posedge ca) begin b <= d; end
  always_ff @(posedge cb) c <= d;
  assign w[2] = c;
  assign w[0] = a;
"""


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("assign w[1] = a;", "n_flop"),
        ("buf1 u (.x(a), .y(w[1]));", "n_flop"),
        ("assign w[1] = b;", "logic_before_sync"),
        # Through a module, and from farther away than is looked at: no weaker verdict.
        ("buf1 u (.x(b), .y(w[1]));", "logic_before_sync"),
        (
            "assign e[1] = b; assign f[1] = e[1]; assign g[1] = f[1]; assign h[1] = g[1]; "
            "assign w[1] = h[1];",
            "logic_before_sync",
        ),
    ],
)
def test_a_second_register_on_the_other_bit_that_is_taken(
    tmp_path: Path, body: str, expected: str
) -> None:
    readers = "always_ff @(posedge cb) m <= w[1:0]; always_ff @(posedge cb) q <= m;"
    assert _build(tmp_path, f"{_TWO_BITS}  {body}\n  {readers}\nendmodule\n") == [expected]


def test_update_gives_what_a_build_gives(tmp_path: Path) -> None:
    body = "sy u (cb, w[0], q[0]);"
    assert _verdicts(tmp_path, body, "cb") == ["n_flop"]
    for text, kind in (("w[0] & w[1]", "logic_before_sync"), ("w[0]", "n_flop")):
        found = _verdicts(tmp_path, body.replace("w[0]", text), "cb", update=True)
        assert set(found) == {kind}
