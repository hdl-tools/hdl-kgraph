# #413: -source objects with no index name no element of u [1:0].
create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
create_clock -name z -period 3 [get_nets {u[1]/div}]
create_generated_clock -name g1 -source [get_nets u/div] -divide_by 1 [get_ports cb]
create_generated_clock -name g2 -source [get_nets u/div] -divide_by 2 [get_nets {u[1]/div2}]
set_false_path -from [get_clocks -include_generated_clocks z] -to [get_clocks b]
