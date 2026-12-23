# #437: a clock and a -source on an output pin, on sdc_register_output_pins/clock.sv.
create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
create_clock -name c -period 11 [get_ports cc]
create_clock -name e -period 13 [get_ports cd]
create_clock -name z -period 3 [get_pins p1/div_reg/q]
create_generated_clock -name g -source [get_pins p1/div_reg/q] -divide_by 2 [get_pins p1/a_q_reg/q]
create_generated_clock -name h -source [get_pins p2/div_reg/clk] -divide_by 2 [get_pins p2/div_reg/qn]
set_false_path -from [get_clocks z] -to [get_clocks b]
