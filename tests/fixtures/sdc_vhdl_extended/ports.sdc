create_clock -name a -period 5 [get_ports {\CA\}]
create_clock -name b -period 7 [get_ports {\Ca\}]
if {[llength [get_cells -quiet \u_x\]] > 0} { set_false_path -through [get_nets {\U_X\/\N\ }] }
set_case_analysis 0 [get_ports {\sel\}]
