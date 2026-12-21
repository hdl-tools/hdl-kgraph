create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 5 [get_ports cb]
# #368: a lone dropped get_ports match in [list ...] must not drop a
# same-name get_nets object in the same option.
set_false_path -from [list [get_ports qb] [get_nets qb]]
set_false_path -through [list [get_ports qb] [get_nets qb]]
