create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -through [get_nets {u_big:3:a_q}]
set_false_path -to [get_nets {w_arr:1:d}]
