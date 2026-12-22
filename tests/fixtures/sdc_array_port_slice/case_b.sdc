create_clock -name ca -period 10 [get_ports clk_a]
create_clock -name cb -period 7 [get_ports clk_b]
set_false_path -to [get_cells {u_arr[1]/q_reg}]
set_false_path -to [get_cells {u_shared[1]/q_reg}]
