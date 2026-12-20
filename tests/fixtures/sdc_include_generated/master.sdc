# #311: -master_clock picks the master; a cycle and an unknown source add nothing.
create_clock -name ca -period 10 [get_ports clk_a]
create_clock -name cb -period 7 [get_ports clk_b]
create_generated_clock -name cdiv -source [get_ports nosuch] -master_clock ca -divide_by 2 [get_nets div_clk]
create_generated_clock -name cdiv4 -source [get_ports clk_a] -master_clock nosuch -divide_by 4 [get_nets div4_clk]
set_clock_groups -asynchronous -group [get_clocks -include_generated_clocks ca] -group [get_clocks cb]
