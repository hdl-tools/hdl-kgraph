create_clock -name ca -period 10 [get_ports clk_a]
create_clock -name cb -period 7 [get_ports clk_b]
foreach _x [get_ports -quiet nosuch] { set_false_path -through [get_nets a_q] }
