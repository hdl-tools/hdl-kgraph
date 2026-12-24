create_clock -name a -period 5 [get_ports ca]
create_clock -name k1 -period 10 [get_ports div]
create_clock -name k2 -period 10 div
create_generated_clock -name k3 -divide_by 2 -source [get_ports ca] {div}
create_clock -name virt -period 10
