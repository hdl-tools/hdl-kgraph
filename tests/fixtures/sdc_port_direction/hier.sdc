create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 5 [get_ports cb]
# #347: alone, the top-level output port qb (and u_b's port qb on its net) is
# no startpoint: it waives nothing. side's port qb still waives s -> z (#294).
set_false_path -from [get_ports qb]
# Unchanged: a lone -to input port keeps the net reading.
set_false_path -to [get_ports d]
