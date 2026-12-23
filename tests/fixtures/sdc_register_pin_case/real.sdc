# #437: a real pin d and the register pin d of one path, on real.sv / real.vhd.
create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -to [get_pins {u*/*_reg/d}]
set_false_path -to [get_pins u2/s_reg/d]
set_false_path -to [get_pins u1/s_reg/D]
