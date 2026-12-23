// #478: the entity:instance name in generate blocks, of a unit called as a
// flattened path, and below another entity:instance.
module leaf(input logic ca, cb, d, output logic q);
  logic l_q;
  always_ff @(posedge ca) l_q <= d;
  always_ff @(posedge cb) q <= l_q;
endmodule
module c_leaf(input logic ca, cb, d, output logic q);
  logic l_q;
  always_ff @(posedge ca) l_q <= d;
  always_ff @(posedge cb) q <= l_q;
endmodule
module other(input logic ca, cb, d, output logic q);
  logic a, s;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) s <= a;
  assign q = s;
endmodule
module blk(input logic ca, cb, d, output logic [1:0] q);
  if (1) begin : g
    leaf s_reg (.ca(ca), .cb(cb), .d(d), .q(q[0]));
    other leaf (.ca(ca), .cb(cb), .d(d), .q(q[1]));
  end
endmodule
module apart(input logic ca, cb, d, output logic [1:0] q);
  leaf s_reg (.ca(ca), .cb(cb), .d(d), .q(q[0]));
  if (1) begin : g
    other leaf (.ca(ca), .cb(cb), .d(d), .q(q[1]));
  end
endmodule
module inner(input logic ca, cb, d, output logic [1:0] q);
  if (1) begin : g
    leaf s_reg (.ca(ca), .cb(cb), .d(d), .q(q[0]));
  end
  other leaf (.ca(ca), .cb(cb), .d(d), .q(q[1]));
endmodule
module clean(input logic ca, cb, d, output logic q);
  other leaf (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
// Holds a copy in of clean; top's in is an instance of inner.
module hold(input logic ca, cb, d, output logic q);
  clean in (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module top(input logic ca, cb, d, output logic [8:0] q);
  blk bk (.ca(ca), .cb(cb), .d(d), .q(q[1:0]));
  apart ap (.ca(ca), .cb(cb), .d(d), .q(q[3:2]));
  inner in (.ca(ca), .cb(cb), .d(d), .q(q[5:4]));
  clean c (.ca(ca), .cb(cb), .d(d), .q(q[6]));
  hold inner (.ca(ca), .cb(cb), .d(d), .q(q[7]));
  c_leaf s_reg (.ca(ca), .cb(cb), .d(d), .q(q[8]));
endmodule
