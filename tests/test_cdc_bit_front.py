"""What stands in front of a synchronizer, for the bit that it takes (#751).

``sy u (cb, w[0], q)`` is judged by what makes ``w[0]``: another bit of ``w`` may be on any
clock or behind logic.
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
    (root / "top.sv").write_text(
        f"{_SY}  always_ff @(posedge ca) w[0] <= d[0];\n  {_OTHER[other]}\n  {body}\nendmodule\n"
    )
    return _found(root, update)


def _found(root: Path, update: bool = False) -> list[str]:
    """What :func:`_verdicts` gives, for the sources in *root*."""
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
        "assign t[0] = w[0]; assign t[1] = t[0]; assign t[2] = t[1] ^ d[3]; "
        "sy u (cb, t[1], q[0]);",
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
    (tmp_path / "top.sv").write_text(
        f"{_TWO_BITS}  {body}\n"
        "  always_ff @(posedge cb) m <= w[1:0];\n  always_ff @(posedge cb) q <= m;\nendmodule\n"
    )
    assert _found(tmp_path) == [expected]


def test_update_gives_what_a_build_gives(tmp_path: Path) -> None:
    body = "sy u (cb, w[0], q[0]);"
    assert _verdicts(tmp_path, body, "cb") == ["n_flop"]
    for text, kind in (("w[0] & w[1]", "logic_before_sync"), ("w[0]", "n_flop")):
        found = _verdicts(tmp_path, body.replace("w[0]", text), "cb", update=True)
        assert set(found) == {kind}
