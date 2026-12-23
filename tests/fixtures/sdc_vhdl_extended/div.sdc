create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
create_generated_clock -name g -divide_by 1 -source [get_nets {U_X/\div\}] [get_nets {U_X/\Div\}]
create_generated_clock -name h -divide_by 1 -source [get_nets {U_X/\DIV\}] [get_nets {U_X/\div\}]
