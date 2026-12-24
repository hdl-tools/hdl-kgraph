create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
create_clock -name k -period 9 [get_nets p/dv]
create_generated_clock -name g -divide_by 1 -source [get_pins p/dv_reg/C] [get_nets u/p/dv]
set_case_analysis 0 [get_nets p/r]
set_false_path -from [get_cells p/r_reg]
set_clock_groups -asynchronous -group a -group k -group b
