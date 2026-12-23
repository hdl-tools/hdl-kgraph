create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_case_analysis 0 [get_pins {u[1]/sel_reg/Q}]
set_case_analysis 0 [get_pins gl_1__v_sel_reg/Q]
