create_clock -name a -period 10 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
create_clock -name c -period 5 [get_ports cc]
set_false_path -through [get_nets xa] -to [get_pins u_b/q_reg/D]
