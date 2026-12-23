create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
# #424: -source objects whose path names no instance.
create_generated_clock -name g1 -source [get_nets nosuch/div] -divide_by 1 [get_ports cb]
create_generated_clock -name g2 -source [get_pins nosuch/div_reg/Q] -divide_by 2 [get_nets p2/div]
set_false_path -from [get_clocks -include_generated_clocks a] -to [get_clocks b]
