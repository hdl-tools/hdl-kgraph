create_clock -name a -period 5 [get_ports ca]
create_clock -name k -period 10 [get_nets p/div]
create_generated_clock -name g -divide_by 2 -source [get_ports ca] [get_pins p/div_reg/Q]
create_clock -name s -period 10 [get_nets s/dv]
set_clock_groups -asynchronous -group a -group {k s}
