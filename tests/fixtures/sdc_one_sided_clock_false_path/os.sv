// #315: a_q (launched on ca) crosses into cb twice, once unsynchronized
// (q) and once through a two-flop synchronizer (s1 -> s2); b_q (launched on
// cb) crosses back into ca (p), unsynchronized. A one-sided clock false path
// (-from a or -to b alone) covers only the crossings in its direction.
module top(input logic ca, cb, d, e, output logic q, s2, p);
  logic a_q, s1, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
  always_ff @(posedge cb) begin s1 <= a_q; s2 <= s1; end
  always_ff @(posedge cb) b_q <= e;
  always_ff @(posedge ca) p <= b_q;
endmodule
