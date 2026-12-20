# case_analysis/case_scan.sv, with its set_case_analysis inside a Tcl loop
# over a variable (#264): evaluated, so it ties the net like case_scan.sdc.
create_clock -name tck -period 100 [get_ports tck]
create_clock -name clk -period 10 [get_ports clk]
set pins [list u_dft/scan_mode_o]
foreach x $pins { set_case_analysis 0 [get_pins $x] }
