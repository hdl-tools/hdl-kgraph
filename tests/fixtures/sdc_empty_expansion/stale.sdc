# #278: a list pass 1 knows is changed by `regexp`, which it does not
# follow. The stale value (a and c) is not used: the command is not read.
create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 5 [get_ports cb]
create_clock -name c -period 5 [get_ports cc]
set g {-group a -group c}
regexp {(.*)} "-group a -group b" g
set_clock_groups -asynchronous {*}$g
