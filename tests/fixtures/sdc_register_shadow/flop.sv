// #415: top's flop s (register cell s_reg) reads a (ca) on cb; the generate
// block g holds an instance that is also called s_reg, with its own crossing.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module top(input logic ca, cb, d, e, output logic q, r);
  logic a, s;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) s <= a;
  assign r = s;
  if (1) begin : g
    leaf s_reg (.ca(ca), .cb(cb), .d(e), .q(q));
  end
endmodule
