// #429: x feeds the pin u/d, the other copy v, an inverter in the parent
// (w), and the feed-through f; only u's flop is captured past u/d.
module leaf(input logic cb, d, output logic q);
  logic t;
  assign t = ~d;
  always_ff @(posedge cb) q <= t;
endmodule

module feed(input logic d, output logic q);
  assign q = ~d;
endmodule

module top(input logic ca, cb, d0, output logic q0, q1, q2, q3);
  logic x, w, m, n;
  always_ff @(posedge ca) x <= d0;
  leaf u (.cb(cb), .d(x), .q(q0));
  leaf v (.cb(cb), .d(x), .q(q1));
  assign w = ~x;
  always_ff @(posedge cb) q2 <= w;
  feed f (.d(x), .q(m));
  assign n = ~m;
  always_ff @(posedge cb) q3 <= n;
endmodule
