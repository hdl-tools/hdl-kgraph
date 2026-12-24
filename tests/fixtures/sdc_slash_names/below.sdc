create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -to [get_cells {s/g[0].m/u1/q_reg}]
set_false_path -to [get_cells {s/m/u2}]
