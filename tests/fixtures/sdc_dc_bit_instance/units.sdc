create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -to [get_cells {u*/s_reg_0_}]
set_false_path -to [get_cells u2/s_reg_1_]
