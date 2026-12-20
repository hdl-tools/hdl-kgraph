# case_analysis/case_scan.sv, with its set_case_analysis behind a condition
# on an object query (#264): a query has no value here, so the command is
# not evaluated, and the build says so.
create_clock -name tck -period 100 [get_ports tck]
create_clock -name clk -period 10 [get_ports clk]
set dft [get_cells -hierarchical -quiet -filter {NAME =~ *u_dft* && IS_SEQUENTIAL}]
if {[llength $dft] > 0} {
    set_case_analysis 0 [get_pins u_dft/scan_mode_o]
}
