# #223: only the clock pin is constrained.
create_clock -name sys_clk -period 10.000 [get_ports clk_pin]
