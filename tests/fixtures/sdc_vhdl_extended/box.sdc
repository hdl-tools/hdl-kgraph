create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -through [get_pins {U_X/U_BB/\A\}]
set_case_analysis 0 [get_pins {U_X/U_BB/\B\}]
