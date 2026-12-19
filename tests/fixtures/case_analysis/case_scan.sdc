# #222: the scan-mode output of the DFT controller is 0 in mission mode.
create_clock -name tck -period 100 [get_ports tck]
create_clock -name clk -period 10 [get_ports clk]
set_case_analysis 0 [get_pins u_dft/scan_mode_o]
