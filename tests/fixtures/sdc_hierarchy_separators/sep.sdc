create_clock -name ca -period 10 [get_ports clk_a]
create_clock -name cb -period 7 [get_ports clk_b]
set_false_path -to [get_cells gen_blk:0:u_sync]
set_false_path -to [get_cells u_top:u_sync]
set_hierarchy_separator |
set_false_path -to [get_cells u_g|g_on|u_h]
set_false_path -to [get_pins u_top|u_sync|q_reg|D]
set_hierarchy_separator /
set_false_path -to [get_cells gen_if|u_gi]
