# #295: the clocks every SDC here has; no JTAG clock.
create_clock -name a -period 10 [get_ports ca]
create_clock -name b -period 10 [get_ports cb]
