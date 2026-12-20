# #295: existence of a net by its instance path.
create_clock -name a -period 10 [get_ports ca]
create_clock -name b -period 10 [get_ports cb]
if {[llength [get_nets -quiet u_j/s1]] > 0} {
  create_clock -name jtag -period 100 [get_ports tck]
  set_clock_groups -asynchronous -group a -group b -group jtag
}
