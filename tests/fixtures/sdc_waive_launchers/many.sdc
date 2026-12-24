create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -from [get_cells {r0_q_reg r1_q_reg r2_q_reg r3_q_reg r4_q_reg r5_q_reg}]
