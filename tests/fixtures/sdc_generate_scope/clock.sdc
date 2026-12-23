create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
create_clock -name z -period 3 [get_nets g.u/div]
set_false_path -from [get_clocks z] -to [get_clocks b]
