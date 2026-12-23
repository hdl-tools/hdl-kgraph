# #412: one-step Quartus register paths, on sdc_register_output_pins/case.sv.
create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
create_clock -name c -period 11 [get_ports cc]
create_clock -name e -period 13 [get_ports cd]
set_false_path -from [get_cells {p1:a_q_reg}]
set_false_path -to [get_pins {p1:q_reg:D}]
set_false_path -through [get_pins {p1/a_q_reg:Q}]
set_case_analysis 0 [get_pins {p2:sel_reg/Q}]
