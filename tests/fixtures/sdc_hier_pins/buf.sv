// #429: x (ca) crosses into q_reg (cb) past the input pin u/d and a plain
// assign, so the crossing's own net is t, not the pin's.
module leaf(input logic cb, d, output logic q);
  logic t;
  assign t = d;
  always_ff @(posedge cb) q <= t;
endmodule

module top(input logic ca, cb, d0, output logic q0);
  logic x;
  always_ff @(posedge ca) x <= d0;
  leaf u (.cb(cb), .d(x), .q(q0));
endmodule
