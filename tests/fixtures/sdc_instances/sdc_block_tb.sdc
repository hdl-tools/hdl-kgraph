# #223: the chip's clock; the block testbench is not constrained.
create_clock -name chip_clk -period 10.000 [get_ports clk]
