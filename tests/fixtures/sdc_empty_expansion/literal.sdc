# #278: the expected reading, written out: a and b asynchronous.
create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 5 [get_ports cb]
create_clock -name c -period 5 [get_ports cc]
set_clock_groups -asynchronous -group a -group b
