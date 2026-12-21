// #327: the combinational net m1 between a_q and the crossing net y is
// inside the instance u.
module sub(input logic a, e, output logic y);
  logic m1;
  assign m1 = ~a;
  assign y = m1 ^ e;
endmodule

module htop(input logic clk_a, clk_b, d, e, output logic q);
  logic a_q, y;
  always_ff @(posedge clk_a) a_q <= d;
  sub u (.a(a_q), .e(e), .y(y));
  always_ff @(posedge clk_b) q <= y;
endmodule
