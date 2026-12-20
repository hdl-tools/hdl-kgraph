# #283: the issue's shape.
create_clock -name a -period 10 [get_ports ca]
create_clock -name b -period 10 [get_ports cb]
if {[llength [get_ports -quiet tck]] > 0} {
  create_clock -name jtag -period 100 [get_ports tck]
}
