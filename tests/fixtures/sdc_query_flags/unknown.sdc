# #309: a query flag that changes what matches (-filter, -of_objects) makes
# the command not known: it is not read, and the build says so.
create_clock -name ca -period 10 [get_ports clk_a]
create_clock -period 7 [get_ports clk_b]
set_false_path -through [get_nets -quiet -filter {NAME =~ a_q}]
set_case_analysis 0 [get_ports -of_objects [get_nets d]]
