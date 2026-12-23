create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
# #424: g holds u only, and x names nothing.
set_false_path -to [get_cells g/s_reg/q_reg]
set_false_path -through [get_nets g/nosuch/a_q]
set_false_path -to [get_cells x/u/q_reg]
set_false_path -to [get_cells g/u/nosuch_reg]
