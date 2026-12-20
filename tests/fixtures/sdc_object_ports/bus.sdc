create_clock -name ca -period 10 [get_ports clk_a]
create_clock -name cb -period 7 [get_ports clk_b]
set_false_path -from [get_ports {sw[*]}]
set_false_path -from [get_ports sw[1]]
