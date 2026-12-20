# #296: every instance's clock: the module-level edge is promoted.
create_clock -name a0 -period 5 [get_nets u0/clk_out0]
create_clock -name b0 -period 7 [get_nets u1/clk_out0]
