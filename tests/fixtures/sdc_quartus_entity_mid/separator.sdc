create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_hierarchy_separator |
set_false_path -to [get_cells {leaf:p|q_reg}]
set_false_path -through [get_nets {m|leaf:p|a_q}]
