create_clock -name a -period 10 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
create_clock -name c -period 5 [get_ports cc]
set_false_path -from [get_cells u0/s_q_reg]
