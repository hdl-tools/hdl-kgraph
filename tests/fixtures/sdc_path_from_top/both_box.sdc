create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -through [get_pins p/u_bb/A]
set_false_path -through [get_pins {b/u*/u_bb/A}]
