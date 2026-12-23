// #429: two levels and two copies: u/m/d and u/d both sit before the logic
// in m; v is the other copy, from its own register.
module leaf(input logic cb, d, output logic q);
  logic t;
  assign t = ~d;
  always_ff @(posedge cb) q <= t;
endmodule

module mid(input logic cb, d, output logic q);
  leaf m (.cb(cb), .d(d), .q(q));
endmodule

module top(input logic ca, cb, d0, d1, output logic q0, q1);
  logic x, y;
  always_ff @(posedge ca) x <= d0;
  always_ff @(posedge ca) y <= d1;
  mid u (.cb(cb), .d(x), .q(q0));
  mid v (.cb(cb), .d(y), .q(q1));
endmodule
