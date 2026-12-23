# #423: the instance step and the leaf below a VHDL generate label (#352).
create_clock -name a -period 5 [get_ports CA]
create_clock -name b -period 7 [get_ports CB]
set_false_path -through [get_nets GEN_BLK(0)/U_S/N]
set_false_path -to [get_cells {GEN_BLK(1)/U_S}]
