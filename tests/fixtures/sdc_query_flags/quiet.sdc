# #309: value-less query flags are not object names; this reads as plain.sdc.
create_clock -name ca -period 10 [get_ports -quiet clk_a]
create_clock -period 7 [get_ports -quiet clk_b]
set_false_path -through [get_nets -hierarchical -quiet a_q]
set_case_analysis 0 [get_ports -nocase -quiet d]
