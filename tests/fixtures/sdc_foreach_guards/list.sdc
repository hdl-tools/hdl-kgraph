create_clock -name ca -period 10 [get_ports clk_a]
create_clock -name cb -period 7 [get_ports clk_b]
set L {}
foreach n {a_q nosuch} { foreach _x [get_nets -quiet $n] { lappend L $_x } }
if {[llength $L] > 0} { set_false_path -through $L }
