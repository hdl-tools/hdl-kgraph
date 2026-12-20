create_clock -name a -period 10 [get_ports ca]
create_clock -name b -period 10 [get_ports clk_b]
set_clock_groups -asynchronous -group a -group b
