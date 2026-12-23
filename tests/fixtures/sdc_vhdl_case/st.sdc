# #423: an SV top over a VHDL leaf: the SV step as written, the VHDL leaf in any case.
create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -through [get_nets u_x/N]
set_false_path -from [get_cells U_W/N_REG]
