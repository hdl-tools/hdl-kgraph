// A black box one level down: pleaf holds the PLL, and its two copies are in
// the generate blocks g1 and g2. Each copy synchronizes x (cb) into its own ck.
module pleaf(input logic ci, x, output logic q);
  logic ck, s;
  bbpll pll (.CI(ci), .CO(ck));
  always_ff @(posedge ck) begin s <= x; q <= s; end
endmodule
module top(input logic ca, cb, d, output logic q1, q2);
  logic x;
  always_ff @(posedge cb) x <= d;
  if (1) begin : g1
    pleaf u (.ci(ca), .x(x), .q(q1));
  end
  if (1) begin : g2
    pleaf u (.ci(cb), .x(x), .q(q2));
  end
endmodule
