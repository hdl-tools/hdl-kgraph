create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 5 [get_ports cb]
# Output I/O exceptions: they end at the port, not at the flop behind it.
set_false_path -from [get_clocks a] -to [get_ports qb]
set_false_path -through [get_nets a_q] -to [get_ports qb]
# A flop by its pin: the crossing launched from qb_reg is waived.
set_false_path -from [get_pins qb_reg/Q] -to [get_clocks a]
