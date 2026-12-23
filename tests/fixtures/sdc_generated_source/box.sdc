# #413, #416: the output pin of the black-box divider in block g.
create_clock -name a -period 5 [get_ports ca]
create_generated_clock -name g -source [get_pins g/u_bb/O] -divide_by 1 [get_ports cg2]
