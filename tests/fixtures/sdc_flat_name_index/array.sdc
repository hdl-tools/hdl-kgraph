create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -to [get_cells {m_u1[0]_q_reg}]
set_false_path -through [get_nets {m_u1[1]_a_q}]
