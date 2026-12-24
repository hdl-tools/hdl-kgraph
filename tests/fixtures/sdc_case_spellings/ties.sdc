create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
set sels {p1/sel p2/sel_reg/Q}
set_case_analysis {0} $sels
set_case_analysis 0 "p1/gg.en"
set_case_analysis 1 [list psel]
set_case_analysis 0 {scan_mode}
