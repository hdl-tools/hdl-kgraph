# #279: u0 constrained only: u1's crossing stays listed without the mark.
create_clock -name a0 -period 5 [get_pins u0/u_mmcm/CLKOUT0]
create_clock -name a1 -period 7 [get_pins u0/u_mmcm/CLKOUT1]
set_clock_groups -asynchronous -group a0 -group a1
