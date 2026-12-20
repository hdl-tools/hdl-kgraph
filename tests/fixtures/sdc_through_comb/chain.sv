// #327: a_q (on clk_a) reaches the crossing net m2 through the assign m1,
// and c2 through the always_comb c1; q and q2 capture them on clk_b. d and
// e feed the same logic from outside (off a_q's paths); o is unrelated.
module top(input logic clk_a, clk_b, d, e, output logic q, q2, o);
  logic a_q, m1, m2, c1, c2;
  always_ff @(posedge clk_a) a_q <= d;
  assign m1 = ~a_q;
  assign m2 = m1 ^ d;
  always_ff @(posedge clk_b) q <= m2;
  always_comb c1 = a_q & e;
  always_comb begin
    c2 = c1 | d;
  end
  always_ff @(posedge clk_b) q2 <= c2;
  assign o = d & e;
endmodule
