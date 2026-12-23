create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
create_clock -name z -period 3 [get_nets h/u_x_y_n]
set_false_path -through [get_nets h/u_x_y_n]
