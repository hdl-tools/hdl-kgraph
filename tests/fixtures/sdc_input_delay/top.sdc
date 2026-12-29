create_clock -name CA -period 10 [get_ports clka]
create_clock -name CB -period 7 [get_ports clkb]
set_input_delay 1 -clock CB [get_ports {din_b sin_b}]
set_input_delay 1 -clock [get_clocks CB] [get_ports din_q]
set_input_delay 1 -clock NOPE [get_ports din_x]
# An output port: not launched
set_input_delay 1 -clock CB [get_ports ob]
