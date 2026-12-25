create_clock -name a -period 10 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -from [get_cells {w_reg[0] w_reg[1] w_reg[2] w_reg[3]}]
set_false_path -from [get_cells {v_reg[1]}]
