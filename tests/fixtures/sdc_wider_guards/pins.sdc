# #295: existence of a pin by its instance path.
create_clock -name a -period 10 [get_ports ca]
create_clock -name b -period 10 [get_ports cb]
if {[sizeof_collection [get_pins -quiet u_j/tck]] > 0} {
  create_clock -name jtag -period 100 [get_ports tck]
  set_clock_groups -asynchronous -group a -group b -group jtag
}
