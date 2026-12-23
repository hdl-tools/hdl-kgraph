# #423: VHDL names written in another case than pass 1's lowercase.
create_clock -name a -period 5 [get_ports CA]
create_clock -name b -period 7 [get_ports Cb]
set_false_path -through [get_nets U_X/Y_Z/N]
set_false_path -from [get_cells U_W/Y_Z/N_REG]
set_false_path -from [get_ports D0]
set_false_path -to [get_cells {U_*}]
# No VHDL net of that name: still warned about.
set_false_path -through [get_nets U_X/Y_Z/NOPE]
