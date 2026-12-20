# #278: the list is filled by `append`, which pass 1 does not follow. Read
# as empty, {*}$g turned the command into the bare form ("all clocks
# asynchronous"); it is now not read, with a warning.
create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 5 [get_ports cb]
create_clock -name c -period 5 [get_ports cc]
set g {}
append g "-group a -group b"
set_clock_groups -asynchronous {*}$g
