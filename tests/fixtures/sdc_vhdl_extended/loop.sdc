create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -through [get_pins {\G\[0].\U_BB\/\B\}]
set_false_path -through [get_pins {\G\[2].\U_BB\/\A\}]
