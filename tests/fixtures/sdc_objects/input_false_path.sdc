create_clock -name a -period 10 [get_ports ca]
create_clock -name b -period 10 [get_ports cb]
set_false_path -from [get_ports d]
