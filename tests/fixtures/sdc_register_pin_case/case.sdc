# #437: output and input pins, on sdc_register_output_pins/case.sv.
create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
create_clock -name c -period 11 [get_ports cc]
create_clock -name e -period 13 [get_ports cd]
set_case_analysis 0 [get_pins {p1:sel_reg:q}]
set_case_analysis 0 [get_pins p2/sel_reg/qn]
