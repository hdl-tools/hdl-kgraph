# #437: register pins in lower case, on inp.sv.
create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -from [get_clocks a] -to [get_pins {u/q_reg/[dD]}]
set_false_path -through [get_pins x_reg/q] -to [get_clocks b]
set_false_path -to [get_pins u/q_reg/sclr]
