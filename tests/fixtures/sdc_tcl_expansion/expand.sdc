# #270: the -group arguments come from a list built with lappend in a loop
# and are spliced in with {*}.
create_clock -name a -period 10 [get_ports ca]
create_clock -name b -period 10 [get_ports cb]
create_clock -name c -period 10 [get_ports cc]

set _groups {}
foreach _c {a b} {
    lappend _groups -group [get_clocks $_c]
}
set_clock_groups -name ab -asynchronous {*}$_groups
