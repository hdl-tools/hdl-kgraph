create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 5 [get_ports cb]
# #342: a -from output port is no path startpoint: it waives nothing.
set_false_path -from [get_ports qb] -to [get_clocks a]
# A -to input port is no path endpoint.
set_false_path -from [get_clocks a] -to [get_ports d]
# Named by its flop, the crossing out of qb_reg is waived.
set_false_path -from [get_pins qb_reg/Q] -to [get_clocks a]
