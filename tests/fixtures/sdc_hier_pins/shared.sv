// #429: sync, analysed once for its two instances, holds the flop u/d
// reaches: the path from u/d stays in u, so it is u's.
module sync(input logic cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule

module wrap(input logic cb, d, output logic q);
  logic n;
  assign n = ~d;
  sync s (.cb(cb), .d(n), .q(q));
endmodule

module top(input logic ca, cb, d0, d1, output logic q0, q1);
  logic x;
  always_ff @(posedge ca) x <= d0;
  wrap u (.cb(cb), .d(x), .q(q0));
  sync o (.cb(cb), .d(d1), .q(q1));
endmodule
