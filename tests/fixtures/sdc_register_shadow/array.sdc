create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -to [get_pins {s_reg[0]/D}]
set_false_path -to [get_cells {g/s_reg[1]}]
