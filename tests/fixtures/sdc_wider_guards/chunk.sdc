# #295: a comparison only the guarded chunk decides. `[llength $g] > 2`
# holds exactly when the JTAG clock exists.
create_clock -name a -period 10 [get_ports ca]
create_clock -name b -period 10 [get_ports cb]
if {[llength [get_ports -quiet tck]] > 0} {
  create_clock -name jtag -period 100 [get_ports tck]
}
set g {a b}
if {[llength [get_clocks -quiet jtag]] > 0} {
  lappend g jtag
}
if {[llength $g] > 2} {
  set_clock_groups -asynchronous -group a -group b -group jtag
}
