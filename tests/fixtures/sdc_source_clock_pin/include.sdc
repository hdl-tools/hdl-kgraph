create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
create_generated_clock -name dv -divide_by 2 -source [get_pins p/div_reg/clk] [get_pins p/div_reg/Q]
set_false_path -from [get_clocks -include_generated_clocks a] -to [get_clocks a]
