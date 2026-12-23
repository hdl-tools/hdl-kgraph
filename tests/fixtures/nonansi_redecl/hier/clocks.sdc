create_clock -name ca -period 10 [get_ports clk_a]
create_clock -name cb -period 10 [get_ports clk_b]
set_false_path -through [get_nets u_child/q]
