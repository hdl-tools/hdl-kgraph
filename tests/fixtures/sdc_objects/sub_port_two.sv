// #271: as sub_port.sv, with psub instantiated twice on two clocks.
module psub(input logic clk_a, clk_b, d, output logic q);
  logic src_q;
  always_ff @(posedge clk_a) src_q <= d;
  always_ff @(posedge clk_b) q <= src_q;
endmodule
module ptop(input logic ca, cb, cc, d, output logic q0, q1);
  psub u0(.clk_a(ca), .clk_b(cb), .d(d), .q(q0));
  psub u1(.clk_a(ca), .clk_b(cc), .d(d), .q(q1));
endmodule
