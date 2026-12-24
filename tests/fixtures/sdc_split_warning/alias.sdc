create_clock -name ca -period 10 [get_ports clk_a]
create_clock -name cb -period 7 [get_ports clk_b]
set_false_path -rise -through [get_nets a_q]
set_false_path -fall -through [get_nets u_sub/x]
