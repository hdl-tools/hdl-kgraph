# #413: the u of block g and cg2 are one clock.
create_clock -name a -period 5 [get_ports ca]
create_generated_clock -name g -source [get_nets g.u/div] -divide_by 1 [get_ports cg2]
