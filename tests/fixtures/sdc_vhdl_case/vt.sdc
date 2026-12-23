# #423: a VHDL top over an SV leaf: the VHDL step in any case, the SV leaf as written.
create_clock -name a -period 5 [get_ports CA]
create_clock -name b -period 7 [get_ports CB]
set_false_path -through [get_nets U_X/Nq]
set_false_path -through [get_nets U_W/nq]
