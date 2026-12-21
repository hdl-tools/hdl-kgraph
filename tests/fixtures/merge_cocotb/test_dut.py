"""#341 fixture: a cocotb test whose DUT is resolved from the tops (or, with
none, from the filename: ``test_dut.py`` -> ``dut``)."""

import cocotb
from cocotb.triggers import RisingEdge


@cocotb.test()
async def test_en(dut):
    dut.en.value = 1
    await RisingEdge(dut.clk)
    assert dut.q.value == 1
