create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -through [get_nets GEN_0__u/a_q]
set_false_path -through [get_nets gen_1__u/a_q]
