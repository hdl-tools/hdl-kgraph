# #297 on sdc_half_false_path/hfp.sv: a_q is named through both edges (a
# waiver), b_q through its rising edge only (none). The clocks are named
# only by -rise_from: no clock-level declaration, so no declared_async.
create_clock -name ca -period 10.0 [get_ports clk_a]
create_clock -name cb -period 7.0 [get_ports clk_b]
set_false_path -rise_through [get_nets a_q]
set_false_path -fall_through [get_nets a_q]
set_false_path -rise_to [get_nets b_q]
set_false_path -rise_from [get_clocks ca] -to [get_clocks cb]
