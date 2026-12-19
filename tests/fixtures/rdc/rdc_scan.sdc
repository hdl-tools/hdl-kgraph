# #225: scan mode is 0 in mission mode, so the DFT reset mux passes the
# synchronized functional reset only.
set_case_analysis 0 [get_pins u_tap/scan_mode_o]
