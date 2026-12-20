# #295: the `else` branch of a guarded `if` is read under the guard's
# negation.
create_clock -name a -period 10 [get_ports ca]
create_clock -name b -period 10 [get_ports cb]
if {[llength [get_ports -quiet jtck]] > 0} {
  set_false_path -to [get_ports jtck]
} else {
  create_clock -name jtag -period 100 [get_ports tck]
  set_clock_groups -asynchronous -group a -group b -group jtag
}
