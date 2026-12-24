create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
create_clock -name x -period 9 [get_nets {gg.ck[1]}]
set_false_path -through [get_nets {gg.v[1]}]
