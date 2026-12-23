create_clock -name ca -period 10 [get_nets clk]
set_false_path -through [get_nets q]
