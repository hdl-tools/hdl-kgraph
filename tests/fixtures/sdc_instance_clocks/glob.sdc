# #279: one glob names every instance: applied without an expansion.
create_clock -name a0 -period 5 [get_nets u*/clk_out0]
create_clock -name a1 -period 7 [get_nets u*/clk_out1]
set_clock_groups -asynchronous -group a0 -group a1
