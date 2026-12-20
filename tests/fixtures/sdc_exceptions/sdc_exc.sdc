# #262: endpoints in one instance of a multiply-instanced module.
create_clock -name a -period 10 [get_ports ca]
create_clock -name b -period 10 [get_ports cb]
create_clock -name c -period 10 [get_ports cc]
# u0 only: u1's crossing (ca -> cc) stays reported.
set_false_path -from [get_pins u0/src_q]
# A module instantiated once, and a top-level net: suppressed as before.
set_false_path -from [get_pins u2/once_q]
set_false_path -from [get_nets top_q]
# u3 only: xsame is expanded per instance for it (#279), u4 stays listed.
set_false_path -from [get_pins u3/same_q]
