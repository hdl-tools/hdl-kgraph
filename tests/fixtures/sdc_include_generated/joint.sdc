# #311 with #314: a joint false path whose -from clock adds its generated clocks.
set_false_path -from [get_clocks -include_generated_clocks ca] -through [get_nets g_q] -to [get_clocks cb]
