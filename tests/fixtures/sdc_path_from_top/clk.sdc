create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
create_clock -name k -period 9 [get_nets p/dv]
create_generated_clock -name g -divide_by 2 -source [get_pins p/ck] [get_nets p/dv]
set_case_analysis 0 [get_nets p/s]
set_clock_groups -asynchronous -group {a k g} -group b
