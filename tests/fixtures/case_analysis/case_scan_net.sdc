# #222: the same control tied on the TCK register's own net (one process
# before the combiner), and an ambiguous bare port name (`d` is a port of
# ca_dft, ca_dbg and ca_top: only the top-level one is tied).
set_case_analysis 1 [get_nets u_dft/tap_scan]
set_case_analysis 0 [get_ports d]
