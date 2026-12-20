create_clock -name in -period 10 [get_ports clk_in]
create_generated_clock -name c0 -source [get_pins u_mmcm/CLKIN1] -divide_by 1 [get_pins u_mmcm/CLKOUT0]
create_generated_clock -name c1 -source [get_ports clk_in] -divide_by 2 [get_pins u_nope/CLKOUT1]
set_clock_groups -asynchronous -group c0 -group c1
