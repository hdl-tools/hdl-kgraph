# #437: any case, on sdc_vhdl_case/up.vhd.
create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set_false_path -from [get_clocks a] -to [get_pins U_X/Y_Z/Q_REG/d]
set_false_path -from [get_pins u_w/y_z/n_reg/Clk]
