create_clock -name A -period 5 [get_ports ca]
create_clock -name B -period 7 [get_ports cb]
set_false_path -from [get_cells u1/a_reg]
