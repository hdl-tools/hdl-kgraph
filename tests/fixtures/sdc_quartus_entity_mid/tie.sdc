create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_case_analysis 0 [get_pins {leaf:p:sel_reg:Q}]
