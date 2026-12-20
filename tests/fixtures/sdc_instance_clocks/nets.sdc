# #279: the clocks named by their nets, every instance constrained.
create_clock -name a0 -period 5 [get_nets u0/clk_out0]
create_clock -name a1 -period 7 [get_nets u0/clk_out1]
create_clock -name b0 -period 5 [get_nets u1/clk_out0]
create_clock -name b1 -period 7 [get_nets u1/clk_out1]
set_clock_groups -asynchronous -group {a0 b0} -group {a1 b1}
