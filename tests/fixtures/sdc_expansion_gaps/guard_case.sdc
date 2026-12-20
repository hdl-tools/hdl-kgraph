# #296: a case analysis naming one instance under a guard that fails: not
# read, so cmux is not expanded either.
if {[llength [get_ports -quiet nosuch]] > 0} {
  set_case_analysis 0 [get_nets u0/sel]
}
