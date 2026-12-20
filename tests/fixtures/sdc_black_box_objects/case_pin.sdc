create_clock -name ca -period 10 [get_ports clk_a]
create_clock -name cb -period 10 [get_ports clk_b]
set_case_analysis 0 [get_pins u_bb/Y]
