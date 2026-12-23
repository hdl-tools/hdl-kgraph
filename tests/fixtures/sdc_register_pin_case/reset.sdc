# #437: reset pins, on sdc_register_names/rdc.sv.
create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
create_clock -name c -period 11 [get_ports cc]
set_false_path -to [get_pins qb_reg/clrn]
set_false_path -from [get_clocks a] -to [get_pins qc_reg/aclr]
