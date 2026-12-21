create_clock -name a -period 10 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
# #348: the reset crossing r_reg -> qb_reg is on the net r, not through the
# output port r: it stays listed, joint or alone.
set_false_path -through [get_ports r] -to [get_cells qb_reg]
set_false_path -through [get_ports r]
