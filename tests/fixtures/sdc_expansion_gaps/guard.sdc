# #296: a clock naming one instance under a guard that fails (no port
# nosuch): not read, so btop is not expanded either.
if {[llength [get_ports -quiet nosuch]] > 0} {
  create_clock -name a0 -period 5 [get_pins u0/u_mmcm/CLKOUT0]
}
