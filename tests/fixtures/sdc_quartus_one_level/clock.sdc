# #412: a clock on p1:div_reg:Q, on sdc_register_output_pins/clock.sv.
create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
create_clock -name c -period 11 [get_ports cc]
create_clock -name e -period 13 [get_ports cd]
create_clock -name z -period 3 [get_pins {p1:div_reg:Q}]
set_false_path -from [get_clocks z] -to [get_clocks {b e}]
