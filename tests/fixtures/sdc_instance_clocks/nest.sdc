# #279: m0/u0 (btop twice under a unique parent) and p0/u0 (a parent twice).
create_clock -name a0 -period 5 [get_nets m0/u0/clk_out0]
create_clock -name a1 -period 7 [get_nets m0/u0/clk_out1]
create_clock -name p0 -period 5 [get_nets p0/u0/clk_out0]
create_clock -name p1 -period 7 [get_nets p0/u0/clk_out1]
set_clock_groups -asynchronous -group {a0 p0} -group {a1 p1}
