create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
create_clock -name k -period 9 [get_nets -hierarchical div]
set_clock_groups -asynchronous -group {a b} -group k
set_false_path -from [get_pins -hierarchical a_q_reg/Q]
