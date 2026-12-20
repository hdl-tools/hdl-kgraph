create_clock -name ca -period 10 [get_ports clk_a]
create_clock -name cb -period 7 [get_ports clk_b]
set_false_path -from [get_clocks nosuch] -to [get_ports nosuch_port]
set_false_path -from [get_clocks ca] -to [get_clocks nosuch]
