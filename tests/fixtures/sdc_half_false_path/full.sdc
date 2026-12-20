# #280: both flags of a pair make a full false path, as without either.
create_clock -name ca -period 10.0 [get_ports clk_a]
create_clock -name cb -period 7.0 [get_ports clk_b]
set_false_path -setup -hold -through [get_nets a_q]
set_false_path -rise -fall -to [get_nets b_q]
set_false_path -hold -setup -from [get_clocks ca] -to [get_clocks cb]
