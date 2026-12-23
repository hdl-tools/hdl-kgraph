// #429: src, analysed once for its two instances, launches u/q's net and
// the net z beside it: the crossing past z is not u's.
module src(input logic ca, d, output logic q);
  always_ff @(posedge ca) q <= d;
endmodule

module wrap(input logic ca, d, output logic q);
  src s (.ca(ca), .d(d), .q(q));
endmodule

module top(input logic ca, cb, d0, d1, output logic q0, q1);
  logic y, z, t0, t1;
  wrap u (.ca(ca), .d(d0), .q(y));
  src o (.ca(ca), .d(d1), .q(z));
  assign t0 = ~y;
  assign t1 = ~z;
  always_ff @(posedge cb) q0 <= t0;
  always_ff @(posedge cb) q1 <= t1;
endmodule
