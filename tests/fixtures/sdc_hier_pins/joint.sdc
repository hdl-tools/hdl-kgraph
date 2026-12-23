create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -from [get_clocks a] -to [get_pins u/q]
set_false_path -from [get_pins v/d] -to [get_clocks b]
