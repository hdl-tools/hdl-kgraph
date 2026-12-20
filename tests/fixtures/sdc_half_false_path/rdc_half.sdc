# #280: the RDC view (rdc_sync/sdc_top.sv) ignores hold-only false paths too:
# clk_c -> clk_d is not declared asynchronous.
create_clock -name clk_a -period 10.0 [get_ports clk_a]
create_clock -name clk_b -period 7.0 [get_ports clk_b]
create_clock -name clk_c -period 10.0 [get_ports clk_c]
create_clock -name clk_d -period 7.0 [get_ports clk_d]
set_clock_groups -asynchronous -group {clk_a} -group {clk_b}
set_false_path -hold -from [get_clocks clk_c] -to [get_clocks clk_d]
