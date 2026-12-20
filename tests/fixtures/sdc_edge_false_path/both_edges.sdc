# #297: a -rise_to and a -fall_to on x, in two commands: both edges, a waiver.
create_clock -name ca -period 10.0 [get_ports clk_a]
create_clock -name cb -period 7.0 [get_ports clk_b]
set_false_path -rise_to [get_ports x]
set_false_path -fall_to [get_ports x]
