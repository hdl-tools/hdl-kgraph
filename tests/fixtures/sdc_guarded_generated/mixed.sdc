create_clock -name ca -period 10 [get_ports clk_a]
create_clock -name cb -period 7 [get_ports clk_b]
create_generated_clock -name cdiv -source [get_ports clk_a] -divide_by 2 [get_nets div_clk]
set g {}
if {[llength [get_ports -quiet nope]] > 0} { lappend g -group [get_clocks -include_generated_clocks cb] }
set_clock_groups -asynchronous -group [get_clocks cb] {*}$g -group [get_clocks -include_generated_clocks ca]
