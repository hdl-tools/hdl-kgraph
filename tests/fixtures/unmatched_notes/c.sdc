create_clock -name ca -period 10 [get_ports clk_a]
create_clock -name cb -period 7 [get_ports clk_b]
create_generated_clock -name cdiv -source [get_ports d] -divide_by 2 [get_nets div_clk]
set_clock_groups -asynchronous -group [get_clocks -include_generated_clocks ca] -group [get_clocks cb]
if {[llength [get_ports -quiet nope]] > 0} { set_false_path -to [get_ports q] }
if {[llength [get_ports -quiet clk_c]] == 0} { set_false_path -to [get_ports q2] }
