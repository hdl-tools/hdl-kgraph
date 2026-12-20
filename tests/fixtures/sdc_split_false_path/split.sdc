# #305: false paths split per timing check or per transition, on the same
# objects, together cover both: they waive a_q like one plain false path.
create_clock -name ca -period 10 [get_ports clk_a]
create_clock -name cb -period 7 [get_ports clk_b]
set_false_path -setup -rise -through [get_nets a_q]
set_false_path -setup -fall -through [get_nets a_q]
set_false_path -hold -through [get_nets a_q]
