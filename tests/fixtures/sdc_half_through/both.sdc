create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -setup -through [get_nets a_q]
set_false_path -hold -from [get_clocks a] -to [get_cells q_reg]
