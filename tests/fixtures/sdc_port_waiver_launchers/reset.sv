// #585: a1_q and a2_q both launch the reset at sub.x. get_ports x names
// the port of top; only its match with the port of sub waives anything.
module sub(input logic clk_b, d, x, output logic q);
  always_ff @(posedge clk_b or posedge x) if (x) q <= 0; else q <= d;
endmodule

module top(input logic ca, cb, x, d1, d2, output logic q, q2);
  logic a1_q, a2_q, m;
  always_ff @(posedge ca) a1_q <= d1;
  always_ff @(posedge ca) a2_q <= d2;
  assign m = a1_q ^ a2_q;
  sub u_sub (.clk_b(cb), .d(q2), .x(m), .q(q));
  always_ff @(posedge cb) q2 <= x;
endmodule
