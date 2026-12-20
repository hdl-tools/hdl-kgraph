# #295: the unguarded SDC each guarded one equals when its guard holds.
create_clock -name a -period 10 [get_ports ca]
create_clock -name b -period 10 [get_ports cb]
create_clock -name jtag -period 100 [get_ports tck]
set_clock_groups -asynchronous -group a -group b -group jtag
