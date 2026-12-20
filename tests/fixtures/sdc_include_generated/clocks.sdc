# #311: a chain of generated clocks; the groups are in another file.
create_clock -name ca -period 10 [get_ports clk_a]
create_clock -name cb -period 7 [get_ports clk_b]
create_generated_clock -name cdiv -source [get_ports clk_a] -divide_by 2 [get_nets div_clk]
create_generated_clock -name cdiv4 -source [get_nets div_clk] -divide_by 2 [get_nets div4_clk]
