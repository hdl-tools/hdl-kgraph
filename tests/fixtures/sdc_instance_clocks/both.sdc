# #279: every instance constrained, by the black-box pin of each one.
create_clock -name a0 -period 5 [get_pins u0/u_mmcm/CLKOUT0]
create_clock -name a1 -period 7 [get_pins u0/u_mmcm/CLKOUT1]
set_clock_groups -asynchronous -group a0 -group a1
create_clock -name b0 -period 5 [get_pins u1/u_mmcm/CLKOUT0]
create_clock -name b1 -period 7 [get_pins u1/u_mmcm/CLKOUT1]
set_clock_groups -asynchronous -group b0 -group b1
