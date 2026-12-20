# Clocks on sdc_same_clock/sdc_same_clock.sv whose objects match no net (#264).
create_clock -name clk -period 10 [get_ports clk_i]
# A port typo: pass 2 drops the object, the clock is defined on nothing.
create_clock -name scan_clk -period 20 [get_ports scan_clk_typo]
# A dividing generated clock on an instance that does not exist: pass 2
# resolves the pin by its leaf name, so only the path check catches it.
create_generated_clock -name div_clk -source [get_ports clk_i] -divide_by 2 [get_pins u_nodiv/clk_o]
# The #250 same-clock form: named once, as before (sdc_same_clock).
create_generated_clock -name mux_clk -source [get_ports clk_i] -divide_by 1 [get_pins u_nomux/clk_o]
# These match: no warning.
create_generated_clock -name inv_clk -source [get_ports clk_i] -divide_by 1 -invert [get_pins u_inv/clk_o]
create_generated_clock -name real_div -source [get_ports clk_i] -divide_by 2 [get_pins u_div/clk_o]
