create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -from [get_cells s_reg_0_]
set_case_analysis 0 [get_pins s_reg_1_/Q]
