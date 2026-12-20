# Generated clocks on the clock muxes of sdc_same_clock.sv (#250).
create_clock -name clk -period 10 [get_ports clk_i]

# The same clock as its source: read as [cdc] same_clock.
create_generated_clock -name mux_clk -source [get_ports clk_i] -divide_by 1 [get_pins u_mux/clk_o]
create_generated_clock -name cmux_clk -combinational -source [get_pins u_cmux/clk0_i] [get_pins u_cmux/clk_o]

# Another phase or another frequency: their own domains.
create_generated_clock -name inv_clk -source [get_ports clk_i] -divide_by 1 -invert [get_pins u_inv/clk_o]
create_generated_clock -name div_clk -source [get_ports clk_i] -divide_by 2 [get_pins u_div/clk_o]
