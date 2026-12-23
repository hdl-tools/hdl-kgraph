# #413: a register's output pin as the -source object.
create_clock -name a -period 5 [get_ports ca]
create_generated_clock -name g -source [get_pins p1/div_reg/Q] -divide_by 1 [get_ports cg1]
