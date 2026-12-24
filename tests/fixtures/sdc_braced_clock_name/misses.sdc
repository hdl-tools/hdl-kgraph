create_clock -name {clk_a} -period 5 [get_ports ca]
create_clock -name {clk_b} -period 7 [get_ports cb]
set_clock_groups -asynchronous -group [get_clocks clk_a] -group [get_clocks clk_x]
set_clock_groups -logically_exclusive -group clk_a -group {clk_*}
