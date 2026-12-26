"""One bit of a bus that instances drive bit by bit (#811).

With ``rg u1 (.c(ca), .d(d), .q(w[1]));`` a synchronizer on ``w[1]`` read
``multi_bit_n_flop``: the width was that of the bus, not of what crosses. More than one bit
of it stays a bus, together or through a synchronizer each (#570).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_CELLS = """module ra (input logic c, d, output logic q); always_ff @(posedge c) q <= d; endmodule
module rb (input logic c, d, output logic q); always_ff @(posedge c) q <= d; endmodule
module bufx (input logic a, output logic y); assign y = a; endmodule
module sync #(parameter W = 1) (input logic c, input logic [W-1:0] d, output logic [W-1:0] q);
  logic [W-1:0] m;
  always_ff @(posedge c) begin m <= d; q <= m; end
endmodule
"""
_TOP = """module top (input logic ca, cb, input logic [1:0] d, output logic [3:0] z);
  logic [1:0] w, a;
  always_ff @(posedge ca) a <= d;
  @D
  @R
endmodule
"""
_INSTANCES = "ra u0 (.c(ca), .d(d[0]), .q(w[0])); ra u1 (.c(ca), .d(d[1]), .q(w[1]));"
_MODULES = "ra u0 (.c(ca), .d(d[0]), .q(w[0])); rb u1 (.c(ca), .d(d[1]), .q(w[1]));"
_MIXED = "assign w[0] = a[0]; ra u1 (.c(ca), .d(d[1]), .q(w[1]));"
_BUFFERS = "bufx u0 (.a(a[0]), .y(w[0])); bufx u1 (.a(a[1]), .y(w[1]));"
_LOOP = "for (genvar i = 0; i < 2; i++) begin : g ra u (.c(ca), .d(d[i]), .q(w[i])); end"
_REGISTERS = (
    "logic p0, p1; always_ff @(posedge ca) p0 <= d[0]; always_ff @(posedge ca) p1 <= d[1];"
    " assign w[0] = p0; assign w[1] = p1;"
)


def _flops(bit: int, value: str = "") -> str:
    value = value or f"w[{bit}]"
    return (
        f"logic m{bit}; always_ff @(posedge cb) begin m{bit} <= {value}; z[{bit}] <= m{bit}; end "
    )


def _cell(bit: int) -> str:
    return f"sync s{bit} (.c(cb), .d(w[{bit}]), .q(z[{bit}])); "


def _check(root: Path) -> set[str]:
    store = SqliteStore(default_db_path(root))
    payload = summary.clock_summary(store.load()[0])
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return {
        (row["synchronizer"] or {}).get("kind") or row["why"] for row in payload["cdc_suspects"]
    }


def _verdicts(root: Path, drivers: str, readers: str) -> set[str]:
    (root / "top.sv").write_text(_CELLS + _TOP.replace("@D", drivers).replace("@R", readers))
    assert not run_build(root).parse_error_count
    return _check(root)


_DRIVERS = pytest.mark.parametrize(
    "drivers",
    [_INSTANCES, _MODULES, _MIXED, _LOOP],
    ids=["instances", "modules", "mixed", "loop"],
)


@_DRIVERS
@pytest.mark.parametrize(
    "readers",
    [
        _flops(1),
        _cell(1),
        "logic x; assign x = w[1]; " + _flops(1, "x"),
        "logic [1:0] x; assign x = w; " + _flops(1, "x[1]"),
        # The other bit stays on the launching clock.
        _flops(1) + "always_ff @(posedge ca) z[0] <= w[0];",
        # Twice the same bit.
        _flops(1) + "sync s (.c(cb), .d(w[1]), .q(z[0]));",
    ],
    ids=["flops", "cell", "net", "copy", "other_clock", "twice"],
)
def test_one_bit_is_no_bus(tmp_path: Path, drivers: str, readers: str) -> None:
    assert _verdicts(tmp_path, drivers, readers) == {"n_flop"}


def test_one_bit_through_a_buffer_cell(tmp_path: Path) -> None:
    assert _verdicts(tmp_path, _BUFFERS, _flops(1)) == {"n_flop"}
    assert _verdicts(tmp_path, _BUFFERS, _flops(0) + _flops(1)) == {"multi_bit_n_flop"}


@pytest.mark.parametrize("drivers", [_INSTANCES, _MODULES, _LOOP], ids=["inst", "mod", "loop"])
@pytest.mark.parametrize(
    "readers",
    [
        "logic [1:0] m; always_ff @(posedge cb) begin m <= w; z[1:0] <= m; end",
        "sync #(.W(2)) s (.c(cb), .d(w), .q(z[1:0]));",
        _flops(0) + _flops(1),
        _cell(0) + _cell(1),
        _cell(0) + _flops(1),
        "for (genvar k = 0; k < 2; k++) begin : r sync s (.c(cb), .d(w[k]), .q(z[k])); end",
        "sync s [1:0] (.c(cb), .d(w), .q(z[1:0]));",
        "logic [1:0] x; assign x = w; " + _flops(0, "x[0]") + _flops(1),
    ],
    ids=["whole", "wide_cell", "flops", "cells", "both", "loop_of_cells", "array", "copy"],
)
def test_more_bits_are_a_bus(tmp_path: Path, drivers: str, readers: str) -> None:
    assert _verdicts(tmp_path, drivers, readers) == {"multi_bit_n_flop"}


def test_a_run_time_index_is_no_known_bit(tmp_path: Path) -> None:
    assert _verdicts(tmp_path, _INSTANCES, _flops(1, "w[z[3]]")) == {"logic_in_chain"}


def test_registers_of_one_bit_on_a_bus(tmp_path: Path) -> None:
    """A synchronizer with a width read them as a bus, flops in place did not."""
    assert _verdicts(tmp_path, _REGISTERS, _cell(1)) == {"n_flop"}
    assert _verdicts(tmp_path, _REGISTERS, _cell(0) + _cell(1)) == {"multi_bit_n_flop"}


def test_a_module_with_two_instances(tmp_path: Path) -> None:
    """Each has a bus of its own."""
    wrap = (
        "module wrap (input logic ca, cb, input logic [1:0] d, output logic [7:0] z);\n"
        + "".join(
            f"  top t{i} (.ca(ca), .cb(cb), .d(d), .z(z[{4 * i + 3}:{4 * i}]));\n" for i in range(2)
        )
    )
    for readers, kind in ((_cell(1), "n_flop"), (_cell(0) + _cell(1), "multi_bit_n_flop")):
        text = _CELLS + _TOP.replace("@D", _INSTANCES).replace("@R", readers)
        (tmp_path / "top.sv").write_text(text + wrap + "endmodule\n")
        assert not run_build(tmp_path).parse_error_count
        assert _check(tmp_path) == {kind}


def test_update_when_another_bit_follows(tmp_path: Path) -> None:
    """The reader of the other bit comes and goes in a file of its own."""
    (tmp_path / "cells.sv").write_text(_CELLS)
    other = (
        "module other #(parameter W = 1) (input logic cb, input logic [W-1:0] d,"
        " output logic [W-1:0] q);\n  logic [W-1:0] m;\n  @\nendmodule\n"
    )
    stages = "always_ff @(posedge cb) begin m <= d; q <= m; end"
    readers = _cell(1) + "other o (.cb(cb), .d(w[0]), .q(z[0]));"
    (tmp_path / "top.sv").write_text(_TOP.replace("@D", _INSTANCES).replace("@R", readers))
    (tmp_path / "other.sv").write_text(other.replace("@", "assign q = '0;"))
    run_build(tmp_path)
    assert _check(tmp_path) == {"n_flop"}
    for text, kind in ((stages, "multi_bit_n_flop"), ("assign q = '0;", "n_flop")):
        (tmp_path / "other.sv").write_text(other.replace("@", text))
        run_update(tmp_path)
        assert _check(tmp_path) == {kind}
