create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
create_generated_clock -name z -source [get_ports ca] -divide_by 2 [get_pins div_reg/Q]
set_false_path -from [get_clocks z] -to [get_clocks b]
