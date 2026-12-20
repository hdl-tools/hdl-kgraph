# #305 with #294/#303: a get_ports x false path split into -setup and -hold
# (sdc_submodule_port_waiver/design.sv) waives the crossing on u_sub.x only
# through the sub-module match, as one plain command does; each command is said.
create_clock -name ca -period 10 [get_ports clk_a]
create_clock -name cb -period 7 [get_ports clk_b]
set_false_path -setup -to [get_ports x]
set_false_path -hold -to [get_ports x]
