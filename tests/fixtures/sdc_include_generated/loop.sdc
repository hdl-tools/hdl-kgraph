# #311: two generated clocks sourced from each other never reach a create_clock.
create_clock -name ca -period 10 [get_ports clk_a]
create_clock -name cb -period 7 [get_ports clk_b]
create_generated_clock -name cdiv -source [get_nets div4_clk] -divide_by 2 [get_nets div_clk]
create_generated_clock -name cdiv4 -source [get_nets div_clk] -divide_by 2 [get_nets div4_clk]
set_clock_groups -asynchronous -group [get_clocks -include_generated_clocks ca cdiv] -group [get_clocks cb]
