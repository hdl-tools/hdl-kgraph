# #254: a mistyped tie (the net is scan_mode) and a generated clock whose
# -source names no net (the port is clk_a).
create_clock -name clk_a -period 10 [get_ports clk_a]
create_clock -name clk_b -period 10 [get_ports clk_b]
set_case_analysis 0 [get_nets scan_mod]
create_generated_clock -name clk_g -source [get_ports clk_q] -divide_by 1 [get_pins u_buf/clk_o]
