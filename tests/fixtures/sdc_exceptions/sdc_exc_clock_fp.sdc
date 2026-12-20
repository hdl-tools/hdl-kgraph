# #262: a clock-to-clock false path between clocks on per-instance pins.
create_clock -name a -period 10 [get_ports ca]
create_clock -name b -period 10 [get_pins u0/clk_b]
create_clock -name c -period 10 [get_pins u1/clk_b]
set_false_path -from [get_clocks a] -to [get_clocks b]
