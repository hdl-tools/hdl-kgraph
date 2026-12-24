// #585: a1_q, a2_q and a3_q launch the crossing at sub.x. get_ports x names
// the port of top; only its match with the port of sub waives anything.
module sub(input logic clk_b, x, output logic q);
  always_ff @(posedge clk_b) q <= x;
endmodule

module top(input logic ca, cb, x, d1, d2, d3, output logic q, q2);
  logic a1_q, a2_q, a3_q, m;
  always_ff @(posedge ca) a1_q <= d1;
  always_ff @(posedge ca) a2_q <= d2;
  always_ff @(posedge ca) a3_q <= d3;
  assign m = a1_q ^ a2_q ^ a3_q;
  sub u_sub (.clk_b(cb), .x(m), .q(q));
  always_ff @(posedge cb) q2 <= x;
endmodule
