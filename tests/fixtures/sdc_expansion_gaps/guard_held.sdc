# #296: the same guard on a port that exists (ca): read, and btop expanded.
if {[llength [get_ports -quiet ca]] > 0} {
  create_clock -name a0 -period 5 [get_pins u0/u_mmcm/CLKOUT0]
}
