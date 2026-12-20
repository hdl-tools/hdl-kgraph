# #305: the RDC view (rdc_sync/sdc_top.sv) reads split clock false paths the
# same way: -setup and -hold on clk_c -> clk_d declare it asynchronous.
create_clock -name clk_a -period 10.0 [get_ports clk_a]
create_clock -name clk_b -period 7.0 [get_ports clk_b]
create_clock -name clk_c -period 10.0 [get_ports clk_c]
create_clock -name clk_d -period 7.0 [get_ports clk_d]
set_clock_groups -asynchronous -group {clk_a} -group {clk_b}
set_false_path -setup -from [get_clocks clk_c] -to [get_clocks clk_d]
set_false_path -hold -from [get_clocks clk_c] -to [get_clocks clk_d]
