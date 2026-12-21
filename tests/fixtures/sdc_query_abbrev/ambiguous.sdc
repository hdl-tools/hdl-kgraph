# #326: get_nets -h is a prefix of both -hierarchical and -hsc: not known.
create_clock -name ca -period 10 [get_ports clk_a]
create_clock -name cb -period 7 [get_ports clk_b]
set_false_path -through [get_nets -h a_q]
