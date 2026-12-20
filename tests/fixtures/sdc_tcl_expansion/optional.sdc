# #270: the shape of an in-use SoC SDC. Clock c exists only when its port
# does, which pass 1 cannot know, so its group may or may not be appended.
# The groups that are sure (a, b) are declared; c is left out and warned
# about, so its crossings stay listed.
create_clock -name a -period 10 [get_ports ca]
create_clock -name b -period 10 [get_ports cb]
if {[llength [get_ports -quiet cc]] > 0} {
    create_clock -name c -period 10 [get_ports cc]
}

set _async_groups {}
foreach _c {a b c} {
    if {[llength [get_clocks -quiet $_c]] > 0} {
        lappend _async_groups -group [get_clocks $_c]
    }
}
if {[llength $_async_groups] > 2} {
    set_clock_groups -name async_domains -asynchronous {*}$_async_groups
}
