# #297: -rise_to names x for its rising edge only: no waiver.
create_clock -name ca -period 10.0 [get_ports clk_a]
create_clock -name cb -period 7.0 [get_ports clk_b]
set_false_path -rise_to [get_ports x]
