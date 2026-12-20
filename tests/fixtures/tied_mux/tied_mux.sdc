# #236: the scan-mode bit is 0 in mission mode.
create_clock -name tck -period 100 [get_ports tck]
create_clock -name clk -period 10 [get_ports clk]
create_clock -name aclk -period 7 [get_ports aclk]
set_case_analysis 0 [get_pins u_dft/scan_mode_o]
