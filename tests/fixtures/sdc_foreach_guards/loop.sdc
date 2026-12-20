create_clock -name ca -period 10 [get_ports clk_a]
create_clock -name cb -period 7 [get_ports clk_b]
foreach _x [get_nets -quiet a_q] { set_false_path -through $_x }
