# #305: a clock-to-clock false path split into -rise and -fall declares the
# clocks asynchronous like one plain command: the unsynchronized crossing
# stays listed with declared_async, the synchronized one is suppressed.
create_clock -name ca -period 10 [get_ports clk_a]
create_clock -name cb -period 7 [get_ports clk_b]
set_false_path -rise -from [get_clocks ca] -to [get_clocks cb]
set_false_path -fall -from [get_clocks ca] -to [get_clocks cb]
