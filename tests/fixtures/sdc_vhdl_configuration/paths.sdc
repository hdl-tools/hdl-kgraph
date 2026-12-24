create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -through [get_nets {m/u:a_q}]
set_false_path -from [get_cells k_v_a_q_reg]
set_false_path -from [get_cells {m/g[1].w/gb.g_q_reg}]
set_case_analysis 0 {k:u:a_q}
