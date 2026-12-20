# #238: the RDC view applies set_clock_groups and set_false_path like the CDC
# report does (sdc_top.sv).
create_clock -name clk_a -period 10.0 [get_ports clk_a]
create_clock -name clk_b -period 7.0 [get_ports clk_b]
create_clock -name clk_c -period 10.0 [get_ports clk_c]
create_clock -name clk_d -period 7.0 [get_ports clk_d]
create_clock -name clk_e -period 10.0 [get_ports clk_e]
create_clock -name clk_f -period 7.0 [get_ports clk_f]
set_clock_groups -asynchronous -group {clk_a} -group {clk_b}
set_false_path -from [get_clocks clk_c] -to [get_clocks clk_d]
set_clock_groups -logically_exclusive -group {clk_e} -group {clk_f}
