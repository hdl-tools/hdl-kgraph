create_clock -name ca -period 10 [get_ports clk_a]
if {[llength [get_ports -quiet tck]] > 0} {
  create_clock -name tck -period 100 [get_ports tck]
}
