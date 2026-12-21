create_clock -name a -period 10 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
# #342: the output port r is no startpoint: the reset crossing stays listed.
set_false_path -from [get_ports r] -to [get_cells qb_reg]
