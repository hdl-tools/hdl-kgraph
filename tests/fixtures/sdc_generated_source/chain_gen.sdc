# #413: -source objects naming one element and one generate scope.
create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
create_clock -name z -period 3 [get_nets {u[1]/div g.u/div}]
create_generated_clock -name z1 -source [get_pins {u[1]/div_reg/Q}] -divide_by 2 [get_nets {u[1]/div2}]
create_generated_clock -name zg -source [get_nets {g:u:div}] -divide_by 2 [get_nets g.u/div2]
set_false_path -from [get_clocks -include_generated_clocks z] -to [get_clocks b]
