create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -through [get_nets m_u_a_q]
set_false_path -through [get_nets {m:v_a_nosuch}]
