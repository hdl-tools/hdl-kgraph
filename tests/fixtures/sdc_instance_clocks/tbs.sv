// #279: btop under two testbenches, once each (u0 in tb_a, v0 in tb_b):
// never two copies in one elaboration, so a path naming u0 expands nothing.
module tb_a(input logic c, d, output logic q);
  btop u0(.clk_in(c), .d(d), .q(q));
endmodule

module tb_b(input logic c, d, output logic q);
  btop v0(.clk_in(c), .d(d), .q(q));
endmodule
