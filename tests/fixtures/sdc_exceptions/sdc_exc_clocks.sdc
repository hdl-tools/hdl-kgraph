# #262: clocks defined on a pin of one instance of a multiply-instanced module.
create_clock -name a -period 10 [get_ports ca]
create_clock -name b -period 10 [get_pins u0/clk_b]
create_clock -name c -period 10 [get_pins u1/clk_b]
# a -> b is u0's crossing only (and top_q's, read on cb); u1 (a -> c) stays.
set_clock_groups -asynchronous -group a -group b
