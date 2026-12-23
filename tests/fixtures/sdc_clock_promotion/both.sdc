create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
create_clock -name c -period 3 [get_nets g.u/div]
create_clock -name e -period 3 [get_nets v/div]
