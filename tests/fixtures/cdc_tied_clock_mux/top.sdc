create_clock -name C -period 10 [get_ports clk]
create_clock -name S -period 20 [get_ports scan_clk]
set_case_analysis 0 [get_ports scan_mode]
