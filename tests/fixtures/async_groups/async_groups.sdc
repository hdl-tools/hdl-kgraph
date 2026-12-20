# #276: clk_a and clk_b asynchronous; one endpoint waiver.
create_clock -name clk_a -period 10.0 [get_ports clk_a]
create_clock -name clk_b -period 7.0 [get_ports clk_b]
set_clock_groups -asynchronous -group {clk_a} -group {clk_b}
set_false_path -to [get_nets waived_q]
