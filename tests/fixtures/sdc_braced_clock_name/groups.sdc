create_clock -name {clk_a} -period 5 [get_ports ca]
create_clock -name "b\[0\]" -period 7 [get_ports cb]
create_generated_clock -name {d[1]} -master_clock {clk_a} -source [get_ports ca] -divide_by 2 [get_nets div]
set_clock_groups -asynchronous -group {clk_a {d[1]}} -group [get_clocks {b[0]}]
