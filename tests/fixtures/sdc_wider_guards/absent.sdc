# #295: an absence test. The JTAG clock is read while the design has no
# `jtck` port.
create_clock -name a -period 10 [get_ports ca]
create_clock -name b -period 10 [get_ports cb]
if {[llength [get_ports -quiet jtck]] == 0} {
  create_clock -name jtag -period 100 [get_ports tck]
  set_clock_groups -asynchronous -group a -group b -group jtag
}
