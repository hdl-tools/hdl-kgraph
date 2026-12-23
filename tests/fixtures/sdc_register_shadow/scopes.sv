// #415: register names under a path. mid holds a flop s and s_reg in a
// generate block; oth holds a flop s and s_reg in its own scope.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module mid(input logic ca, cb, d, e, output logic q, r);
  logic a, s;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) s <= a;
  assign r = s;
  if (1) begin : g
    leaf s_reg (.ca(ca), .cb(cb), .d(e), .q(q));
  end
endmodule
module oth(input logic ca, cb, d, e, output logic q, r);
  logic a, s;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) s <= a;
  assign r = s;
  leaf s_reg (.ca(ca), .cb(cb), .d(e), .q(q));
endmodule
module wrap(input logic ca, cb, d, e, output logic q, r);
  mid y (.ca(ca), .cb(cb), .d(d), .e(e), .q(q), .r(r));
endmodule
module top(input logic ca, cb, input logic [2:0] d, e, output logic [2:0] q, r);
  mid u (.ca(ca), .cb(cb), .d(d[0]), .e(e[0]), .q(q[0]), .r(r[0]));
  oth v (.ca(ca), .cb(cb), .d(d[1]), .e(e[1]), .q(q[1]), .r(r[1]));
  wrap w_x (.ca(ca), .cb(cb), .d(d[2]), .e(e[2]), .q(q[2]), .r(r[2]));
endmodule
