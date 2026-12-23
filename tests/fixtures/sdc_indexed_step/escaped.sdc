create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -to [get_cells {u1[0]}]
set_false_path -to [get_cells {g[0].u/q_reg}]
