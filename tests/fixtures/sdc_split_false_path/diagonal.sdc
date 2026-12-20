# #305: setup on rising data and hold on falling data leave setup/fall and
# hold/rise timed: a_q is still listed, and both commands are warned about.
create_clock -name ca -period 10 [get_ports clk_a]
create_clock -name cb -period 7 [get_ports clk_b]
set_false_path -setup -rise -through [get_nets a_q]
set_false_path -hold -fall -through [get_nets a_q]
