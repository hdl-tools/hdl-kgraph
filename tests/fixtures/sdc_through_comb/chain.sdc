create_clock -name ca -period 10 [get_ports clk_a]
create_clock -name cb -period 7 [get_ports clk_b]
set_false_path -from [get_clocks ca] -through [get_nets m1] -to [get_clocks cb]
set_false_path -through [get_nets d]
