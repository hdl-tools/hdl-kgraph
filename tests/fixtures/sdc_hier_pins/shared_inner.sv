// #429: the inverter u/d reaches is in sync, analysed once for its two
// instances: the graph cannot tell u's copy from o.
module sync(input logic cb, d, output logic q);
  logic t;
  assign t = ~d;
  always_ff @(posedge cb) q <= t;
endmodule

module wrap(input logic cb, d, output logic q);
  sync s (.cb(cb), .d(d), .q(q));
endmodule

module top(input logic ca, cb, d0, d1, output logic q0, q1);
  logic x;
  always_ff @(posedge ca) x <= d0;
  wrap u (.cb(cb), .d(x), .q(q0));
  sync o (.cb(cb), .d(d1), .q(q1));
endmodule
