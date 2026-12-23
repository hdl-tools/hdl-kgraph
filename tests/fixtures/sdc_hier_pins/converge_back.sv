// #429: x reaches the flop in u through u/d, and past an inverter u/e.
module leaf(input logic cb, d, e, output logic q);
  logic t;
  assign t = d ^ e;
  always_ff @(posedge cb) q <= t;
endmodule

module top(input logic ca, cb, d0, output logic q0);
  logic x, w;
  always_ff @(posedge ca) x <= d0;
  assign w = ~x;
  leaf u (.cb(cb), .d(x), .e(w), .q(q0));
endmodule
