// #429: the pins u/d and u/e are on one net; the logic in u reads both.
module leaf(input logic cb, d, e, output logic q);
  logic t;
  assign t = d ^ e;
  always_ff @(posedge cb) q <= t;
endmodule

module top(input logic ca, cb, d0, output logic q0);
  logic x;
  always_ff @(posedge ca) x <= d0;
  leaf u (.cb(cb), .d(x), .e(x), .q(q0));
endmodule
