# #283: the validation SoC's shape. The JTAG clock is created under a port
# guard, and its group is appended under `get_clocks -quiet` of it.
set period 10.0
create_clock -name a -period $period [get_ports ca]
create_clock -name b -period $period [get_ports cb]
if {[llength [get_ports -quiet tck]] > 0} {
  set jtag_period 100.0
  create_clock -name jtag -period $jtag_period [get_ports tck]
}
set g {}
foreach c {a b jtag} {
  if {[llength [get_clocks -quiet $c]] > 0} {
    lappend g -group [get_clocks $c]
  }
}
if {[llength $g] > 2} {
  set_clock_groups -asynchronous {*}$g
}
