# #280: each false path covers one check (or one transition) only: the other
# is still timed, so no crossing is waived or declared asynchronous.
create_clock -name ca -period 10.0 [get_ports clk_a]
create_clock -name cb -period 7.0 [get_ports clk_b]
set_false_path -hold -through [get_nets a_q]
set_false_path -setup -to [get_nets b_q]
set_false_path -rise -through [get_nets c_q]
set_false_path -hold -from [get_clocks ca] -to [get_clocks cb]
