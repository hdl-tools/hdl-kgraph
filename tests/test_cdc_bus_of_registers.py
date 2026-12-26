"""A bus whose bits are registers that share a name (#812).

The instances of a module have one node for its output, and the iterations of a generate loop
one for a net that the loop declares. So a bus that is made of them seemed to be the copy of
one register of one bit, and two flops on all of it read ``n_flop``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_CELLS = """module rg (input logic c, d, output logic q); always_ff @(posedge c) q <= d; endmodule
module two #(parameter W = 1) (input logic c, input logic [W-1:0] d, output logic [W-1:0] q);
  logic [W-1:0] m;
  always_ff @(posedge c) begin m <= d; q <= m; end
endmodule
"""
_TOP = """module top (input logic ca, cb, input logic [1:0] d, output logic [1:0] z);
  logic [1:0] w;
  @D
  @R
endmodule
"""
_NETS = (
    "logic x0, x1; rg r0 (.c(ca), .d(d[0]), .q(x0)); rg r1 (.c(ca), .d(d[1]), .q(x1));"
    " assign w[0] = x0; assign w[1] = x1;"
)
_CONCAT = "rg r0 (.c(ca), .d(d[0]), .q({w[0]})); rg r1 (.c(ca), .d(d[1]), .q({w[1]}));"
_SELECT = "rg r0 (.c(ca), .d(d[0]), .q(w[0])); rg r1 (.c(ca), .d(d[1]), .q(w[1]));"
_LOOP = "for (genvar i = 0; i < @N; i++) begin : g @ end"
_LOOP_NET = _LOOP.replace("@ ", "logic x; rg r (.c(ca), .d(d[i]), .q(x)); assign w[i] = x; ")
_LOOP_CONCAT = _LOOP.replace("@ ", "rg r (.c(ca), .d(d[i]), .q({w[i]})); ")
_LOOP_FLOP = _LOOP.replace("@ ", "logic p; always_ff @(posedge ca) p <= d[i]; assign w[i] = p; ")
_FLOPS = "logic [1:0] m; always_ff @(posedge cb) begin m <= w; z <= m; end"
_CELL = "two #(.W(2)) s (.c(cb), .d(w), .q(z));"
_EACH = "two s0 (.c(cb), .d(w[0]), .q(z[0])); two s1 (.c(cb), .d(w[1]), .q(z[1]));"
_ONE = "logic m; always_ff @(posedge cb) begin m <= w[1]; z[1] <= m; end"
_COPY = (
    "logic [1:0] y; assign y = w; logic m; always_ff @(posedge cb) begin m <= y[1]; z[1] <= m; end"
)

_LIB = "library ieee; use ieee.std_logic_1164.all;\n"
_VHDL_CELL = (
    _LIB
    + """entity rg is port (c, d : in std_logic; q : out std_logic); end entity;
architecture r of rg is begin
  process (c) begin if rising_edge(c) then q <= d; end if; end process;
end architecture;
"""
)
_VHDL_TOP = (
    _LIB
    + """entity top is port (ca, cb : in std_logic; d : in std_logic_vector(1 downto 0);
  z : out std_logic_vector(1 downto 0)); end entity;
architecture r of top is
  signal w, m : std_logic_vector(1 downto 0); signal x0, x1 : std_logic;
begin
  @D
  process (cb) begin if rising_edge(cb) then @R end if; end process;
end architecture;
"""
)
_VHDL_SELECT = """r0 : entity work.rg port map (c => ca, d => d(0), q => w(0));
  r1 : entity work.rg port map (c => ca, d => d(1), q => w(1));"""
_VHDL_NETS = """r0 : entity work.rg port map (c => ca, d => d(0), q => x0);
  r1 : entity work.rg port map (c => ca, d => d(1), q => x1);
  w(0) <= x0; w(1) <= x1;"""
_VHDL_LOOP = """g : for i in 0 to 1 generate
    r : entity work.rg port map (c => ca, d => d(i), q => w(i));
  end generate;"""


def _check(root: Path) -> set[str]:
    store = SqliteStore(default_db_path(root))
    payload = summary.clock_summary(store.load()[0])
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return {
        (row["synchronizer"] or {}).get("kind") or row["why"] for row in payload["cdc_suspects"]
    }


def _verdicts(
    root: Path, drivers: str, readers: str, times: int = 2, cells: str = _CELLS
) -> set[str]:
    top = _TOP.replace("@D", drivers.replace("@N", str(times))).replace("@R", readers)
    (root / "top.sv").write_text(cells + top)
    assert not run_build(root).parse_error_count
    return _check(root)


@pytest.mark.parametrize("readers", [_FLOPS, _CELL], ids=["flops", "cell"])
@pytest.mark.parametrize(
    ("drivers", "kind"),
    [
        (_NETS, "logic_before_sync"),
        (_CONCAT, "logic_before_sync"),
        (_LOOP_NET, "multi_bit_n_flop"),
        (_LOOP_CONCAT, "multi_bit_n_flop"),
        (_LOOP_FLOP, "multi_bit_n_flop"),
    ],
    ids=["nets", "concat", "loop_net", "loop_concat", "loop_flop"],
)
def test_the_whole_bus(tmp_path: Path, drivers: str, kind: str, readers: str) -> None:
    assert _verdicts(tmp_path, drivers, readers) == {kind}


@pytest.mark.parametrize("drivers", [_LOOP_NET, _LOOP_CONCAT, _LOOP_FLOP], ids=["net", "cat", "p"])
def test_a_synchronizer_per_bit(tmp_path: Path, drivers: str) -> None:
    assert _verdicts(tmp_path, drivers, _EACH) == {"multi_bit_n_flop"}


@pytest.mark.parametrize("readers", [_ONE, _COPY], ids=["select", "copy"])
@pytest.mark.parametrize(
    "drivers",
    [_NETS, _CONCAT, _LOOP_NET, _LOOP_CONCAT, _LOOP_FLOP],
    ids=["nets", "concat", "loop_net", "loop_concat", "loop_flop"],
)
def test_one_bit_of_it(tmp_path: Path, drivers: str, readers: str) -> None:
    assert _verdicts(tmp_path, drivers, readers) == {"n_flop"}


@pytest.mark.parametrize("drivers", [_LOOP_NET, _LOOP_FLOP], ids=["net", "flop"])
def test_a_loop_with_one_iteration(tmp_path: Path, drivers: str) -> None:
    assert _verdicts(tmp_path, drivers, _FLOPS, times=1) == {"n_flop"}


@pytest.mark.parametrize(
    "drivers",
    [
        "logic a; always_ff @(posedge ca) a <= d[0]; assign w[0] = a; assign w[1] = a;",
        "logic a; always_ff @(posedge ca) a <= d[0]; " + _LOOP.replace("@ ", "assign w[i] = a; "),
        "logic a; rg r (.c(ca), .d(d[0]), .q(a)); assign w = {2{a}};",
    ],
    ids=["assigns", "loop", "replication"],
)
def test_one_register_for_all_bits(tmp_path: Path, drivers: str) -> None:
    assert _verdicts(tmp_path, drivers, _FLOPS) == {"n_flop"}


@pytest.mark.parametrize("drivers", [_LOOP_NET, _LOOP_FLOP], ids=["net", "flop"])
def test_iterations_that_are_not_known(tmp_path: Path, drivers: str) -> None:
    drivers = "localparam N = $bits(unknown_t); " + drivers.replace("@N", "N")
    assert _verdicts(tmp_path, drivers, _FLOPS) == {"multi_bit_n_flop"}


@pytest.mark.parametrize(
    ("drivers", "whole"),
    [
        (_VHDL_SELECT, "logic_before_sync"),
        (_VHDL_NETS, "logic_before_sync"),
        (_VHDL_LOOP, "multi_bit_n_flop"),
    ],
    ids=["select", "nets", "loop"],
)
def test_vhdl(tmp_path: Path, drivers: str, whole: str) -> None:
    for load, kind in (("m <= w; z <= m;", whole), ("m(1) <= w(1); z(1) <= m(1);", "n_flop")):
        top = _VHDL_TOP.replace("@D", drivers).replace("@R", load)
        (tmp_path / "top.vhd").write_text(_VHDL_CELL + top)
        assert not run_build(tmp_path).parse_error_count
        assert _check(tmp_path) == {kind}


def test_a_net_with_the_name_of_the_loop_variable(tmp_path: Path) -> None:
    """``i`` in ``w[i]`` on a port was taken for the net ``i`` of any module, so nothing
    that ``i`` is a name of was known to be read as one bit."""
    cells = _CELLS.replace(
        "output logic q); always_ff @(posedge c) q <= d;",
        "output logic q);\n  logic i; always_ff @(posedge c) i <= d; assign q = i;",
    )
    loop = _LOOP.replace("@ ", "rg r (.c(ca), .d(d[i]), .q(w[i])); ")
    assert _verdicts(tmp_path, loop, _ONE, cells=cells) == {"n_flop"}
    assert _verdicts(tmp_path, loop, _FLOPS, cells=cells) == {"multi_bit_n_flop"}


def test_update_when_the_second_instance_comes(tmp_path: Path) -> None:
    (tmp_path / "cells.sv").write_text(_CELLS)
    top = _TOP.replace("@R", _FLOPS)
    one = _NETS.replace("rg r1 (.c(ca), .d(d[1]), .q(x1));", "assign x1 = 1'b0;")
    (tmp_path / "top.sv").write_text(top.replace("@D", one))
    run_build(tmp_path)
    assert _check(tmp_path) == {"n_flop"}
    for drivers, kind in ((_NETS, "logic_before_sync"), (one, "n_flop")):
        (tmp_path / "top.sv").write_text(top.replace("@D", drivers))
        run_update(tmp_path)
        assert _check(tmp_path) == {kind}
