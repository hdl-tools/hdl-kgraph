create_clock -name {clk_a} -period 5 [get_ports ca]
create_clock -name {b[0]} -period 7 [get_ports cb]
set_false_path -from [get_clocks "clk_a"] -through [get_nets a_q] -to [get_clocks b\[0\]]
