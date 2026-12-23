# #423: a clock, a generated clock and a constant on VHDL nets named in any case.
create_clock -name a -period 5 [get_ports CA]
create_clock -name b -period 7 [get_ports CB]
create_clock -name z -period 3 [get_nets U_W/Y_Z/N]
create_generated_clock -name g -source [get_ports CA] -divide_by 2 [get_nets U_X/Y_Z/N]
set_clock_groups -asynchronous -group [get_clocks -include_generated_clocks a] -group b
set_case_analysis 0 [get_nets {U_X/Y_Z/N}]
