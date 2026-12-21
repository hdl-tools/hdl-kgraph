create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 5 [get_ports cb]
# #348: no flop-to-flop path passes through the output port qb: these waive
# nothing, not qb_reg -> y (the crossing launched behind the port).
set_false_path -from [get_clocks b] -through [get_ports qb] -to [get_clocks a]
set_false_path -through [get_ports qb] -to [get_pins y_reg/D]
# Alone too: a_q's own output port po waives nothing (not a_q -> qb_reg).
set_false_path -through [get_ports po]
# Unchanged: a -through input port is read as its net (on no crossing here).
set_false_path -through [get_ports d] -to [get_clocks b]
