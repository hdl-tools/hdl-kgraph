# #413: u/div names top's u, not the u of block g, so g.u on cg2 stays listed.
create_clock -name a -period 5 [get_ports ca]
create_generated_clock -name g -source [get_nets u/div] -divide_by 1 [get_ports cg2]
