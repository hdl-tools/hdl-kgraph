create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -from [get_cells {U1:A_Q_REG}]
set_false_path -from [get_cells {u2:a_q_reg}]
