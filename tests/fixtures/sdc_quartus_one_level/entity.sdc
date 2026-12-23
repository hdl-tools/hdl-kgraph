create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -to [get_cells {leaf:s_reg}]
set_false_path -from [get_cells {leaf:a_reg}]
