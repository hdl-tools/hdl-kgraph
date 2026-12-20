# #254: unmatched_typo.sdc with the names fixed: every object matches a net.
create_clock -name clk_a -period 10 [get_ports clk_a]
create_clock -name clk_b -period 10 [get_ports clk_b]
set_case_analysis 0 [get_nets scan_mode]
create_generated_clock -name clk_g -source [get_ports clk_a] -divide_by 1 [get_pins u_buf/clk_o]
