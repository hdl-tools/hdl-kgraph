# #412: a register of one step as the -source object, on
# sdc_generated_source/gen.sv.
create_clock -name a -period 5 [get_ports ca]
create_generated_clock -name g -source [get_pins {p1:div_reg:Q}] -divide_by 1 [get_ports cg1]
