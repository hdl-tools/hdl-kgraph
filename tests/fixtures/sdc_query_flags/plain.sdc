# #309: the queries of quiet.sdc without their flags.
create_clock -name ca -period 10 [get_ports clk_a]
create_clock -period 7 [get_ports clk_b]
set_false_path -through [get_nets a_q]
set_case_analysis 0 [get_ports d]
