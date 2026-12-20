# #311: the RDC view (rdc_sync/sdc_top.sv) reads the generated clocks of a
# group too: gen_b (on clk_b) joins clk_c's group, so u_grp's clk_a -> clk_b
# reset crossing is declared asynchronous.
create_clock -name clk_a -period 10.0 [get_ports clk_a]
create_clock -name clk_c -period 10.0 [get_ports clk_c]
create_generated_clock -name gen_b -source [get_ports clk_c] -divide_by 2 [get_ports clk_b]
set_clock_groups -asynchronous -group [get_clocks -include_generated_clocks clk_c] -group [get_clocks clk_a]
