create_clock -name a -period 10 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -from [get_clocks a] -through [get_pins a_q_reg/Q] -to [get_clocks b]
set_false_path -to [get_pins qr_reg/CE]
