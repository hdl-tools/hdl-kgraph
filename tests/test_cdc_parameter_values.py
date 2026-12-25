"""Instances that select different bits of a net by a parameter (#753).

`v[K]` used to count as all of `v` as soon as two instances gave `K` different values, so
the bits that no instance reads were listed as crossings.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql, reset_summary_sql

_MANY, _ONE = "multi_bit_n_flop", "n_flop"
_SYNC = (
    "module sync1(input logic c, d, output logic q); logic s;\n"
    "  always_ff @(posedge c) begin s <= d; q <= s; end\nendmodule\n"
)


def _payload(root: Path) -> dict[str, Any]:
    """The clock summary of the design in *root*. Both builders agree with the stored
    one."""
    assert run_build(root).parse_error_count == 0
    store = SqliteStore(default_db_path(root))
    graph = store.load()[0]
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
        assert reset_summary_sql(conn) == summary.reset_summary(graph)
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return payload


def _kinds(root: Path, launch: str = "ca") -> list[str]:
    return [
        (e["synchronizer"] or {"kind": e["why"]})["kind"]
        for e in _payload(root)["cdc_suspects"]
        if e["driver_domain"] == launch
    ]


def _design(root: Path, text: str) -> Path:
    (root / "top.sv").write_text(text)
    return root


def _top(
    instances: str,
    reader: str = "logic s; always_ff @(posedge cb) begin s <= w[K]; q <= s; end",
    head: str = "parameter int K = 0, parameter int J = 3",
    rest: str = "",
) -> str:
    """`w[1:0]` written on `ca`, `w[3:2]` on `cb`, and *instances* of a module `rx`."""
    return (
        f"{_SYNC}module rx #({head}) (input logic cb, input logic [3:0] w, output logic q);\n"
        f"  {reader}\nendmodule\n"
        "module top(input logic ca, cb, input logic [3:0] d, output logic [3:0] q);\n"
        "  logic [3:0] w;\n"
        "  always_ff @(posedge ca) w[1:0] <= d[1:0];\n"
        "  always_ff @(posedge cb) w[3:2] <= d[3:2];\n"
        f"  {instances}\n{rest}\nendmodule\n"
    )


def _two(first: str, second: str) -> str:
    return f"rx #({first}) u0 (cb, w, q[0]); rx #({second}) u1 (cb, w, q[1]);"


@pytest.mark.parametrize(
    ("values", "kinds"),
    [((2, 3), []), ((3, 3), []), ((1, 3), [_MANY]), ((0, 1), [_MANY]), ((1, 1), [_ONE])],
)
def test_the_fixture(
    tmp_path: Path, fixtures_dir: Path, values: tuple[int, int], kinds: list[str]
) -> None:
    shutil.copy(fixtures_dir / "cdc_parameter_values" / "top.sv", tmp_path)
    top = tmp_path / "top.sv"
    text = top.read_text()
    for place, value in zip((".K(2)", ".K(3)"), values, strict=True):
        text = text.replace(place, f".K({value} )")
    top.write_text(text)
    assert _kinds(tmp_path) == kinds


@pytest.mark.parametrize(
    "instances",
    [
        _two("2", "3"),
        _two(".K(2), .J(2)", ".K(3)"),
        _two(".K(3'd2)", ".K(3'd3)"),
        _two(".K(1 + 1)", ".K(3)"),
        _two(".K(2)", ".K(3)") + " rx #(.K(2)) u2 (cb, w, q[2]);",
    ],
)
def test_both_bits_are_of_the_clock_of_the_reader(tmp_path: Path, instances: str) -> None:
    assert _kinds(_design(tmp_path, _top(instances))) == []


@pytest.mark.parametrize(
    ("instances", "rest"),
    [
        (_two(".K(2)", ""), ""),  # the default is 0
        (_two(".K(2)", ".K(3)") + " rx u2 (cb, w, q[2]);", ""),
        (_two(".K(2)", ".K(d)"), ""),
        (_two(".K(2)", ".K(P)"), "  parameter P = 1;"),
        (_two(".K(2)", ".K(3)"), "  defparam u1.K = 1;"),
        (
            "for (genvar g = 0; g < 2; g++) begin : l rx #(.K(g)) u (cb, w, q[g]); end",
            "",
        ),
        ("\n`ifdef A\nrx #(.K(1)) u0 (cb, w, q[0]);\n`endif\nrx #(.K(3)) u1 (cb, w, q[1]);", ""),
        (
            "rx #(.K(3)) u0 (cb, w, q[0]); rx #(\n`ifdef A\n.K(2)\n`else\n.K(1)\n`endif\n) u1"
            " (cb, w, q[1]);",
            "",
        ),
    ],
)
def test_a_bit_of_the_other_clock_or_a_value_that_is_not_known(
    tmp_path: Path, instances: str, rest: str
) -> None:
    assert _kinds(_design(tmp_path, _top(instances, rest=rest))) == [_MANY]


@pytest.mark.parametrize(
    "reader",
    [
        "logic s; always_ff @(posedge cb) begin s <= w[K]; q <= s; end",
        "sync1 u(.c(cb), .d(w[K]), .q);",
        "logic t; assign t = w[K] & w[J]; always_ff @(posedge cb) q <= t;",
        "logic s; sync1 u(.c(cb), .d(w[K] & w[3]), .q);",
        "always_ff @(posedge cb) q <= w[K] | w[K + L];",
        "always_ff @(posedge cb) q <= ^w[K +: 1];",
        "always_ff @(posedge cb) q <= ^w[3 : K];",
        "logic [3:0] s; for (genvar g = 0; g < 1; g++) begin : l\n"
        "  sync1 u(.c(cb), .d(w[K + g]), .q(s[g])); end assign q = s[0];",
    ],
)
@pytest.mark.parametrize("low", [1, 2])
def test_forms_of_the_select(tmp_path: Path, reader: str, low: int) -> None:
    """Each with the bits 2 and 3, then with the bit 1 in one of the two instances."""
    head = "parameter int K = 0, parameter int J = 3, localparam L = 0"
    root = _design(tmp_path, _top(_two(f".K({low})", ".K(3)"), reader, head))
    assert bool(_kinds(root)) is (low == 1)


@pytest.mark.parametrize(
    ("write", "read", "kinds"),
    [
        ("K", "0", []),  # 1 and 2
        ("K - 1", "0", [_ONE]),  # 0 and 1
        ("K", "3", []),
        ("K", "K", [_MANY]),
    ],
)
def test_the_bits_that_a_parameter_writes(
    tmp_path: Path, write: str, read: str, kinds: list[str]
) -> None:
    text = (
        "module rx #(parameter int K = 0) (input logic ca, cb, d, output logic q);\n"
        "  logic [3:0] t; logic s;\n"
        f"  always_ff @(posedge ca) t[{write}] <= d;\n"
        "  always_ff @(posedge cb) begin t[0] <= d; t[3] <= d; end\n"
        f"  always_ff @(posedge cb) begin s <= t[{read}]; q <= s; end\nendmodule\n"
        "module top(input logic ca, cb, d, output logic [1:0] q);\n"
        "  rx #(1) u0 (ca, cb, d, q[0]); rx #(2) u1 (ca, cb, d, q[1]);\nendmodule\n"
    )
    assert _kinds(_design(tmp_path, text)) == kinds


@pytest.mark.parametrize(("own", "kind"), [(True, _ONE), (False, _MANY)])
def test_one_bit_of_each_instance_or_two_of_one_register(
    tmp_path: Path, own: bool, kind: str
) -> None:
    """`.d(v[K])`: of a register of the instance one bit crosses, whatever `K` is; of
    the one register above, each instance takes another bit."""
    clocks = "input logic ca, cb, input logic [3:0] d, output logic"
    ff = "logic [3:0] v; always_ff @(posedge ca) v <= d;"
    inner, outer = (ff, "") if own else ("", ff)
    port, given = ("d", "d") if own else ("v", "v")
    text = (
        f"{_SYNC}module w #(parameter int K = 0)"
        f" (input logic ca, cb, input logic [3:0] {port}, output logic o);\n"
        f"  {inner} sync1 u(.c(cb), .d(v[K]), .q(o));\nendmodule\n"
        f"module top({clocks} [1:0] o);\n  {outer}\n"
        f"  w #(1) u0(ca, cb, {given}, o[0]); w #(2) u1(ca, cb, {given}, o[1]);\nendmodule\n"
    )
    assert _kinds(_design(tmp_path, text)) == [kind]
