# #412: u is a copy under m1 and one under m2, on sdc_generated_source/nested.sv.
create_clock -name a -period 5 [get_ports ca]
set_false_path -from [get_cells {u:*_reg}]
set_false_path -from [get_cells {u:a_q_reg}]
