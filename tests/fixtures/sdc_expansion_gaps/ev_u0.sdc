# #296: u0's clock only: the module-level edge is not promoted.
create_clock -name a0 -period 5 [get_nets u0/clk_out0]
