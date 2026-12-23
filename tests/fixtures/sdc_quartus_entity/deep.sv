// #478: Quartus's entity:instance name below a path. mid holds instances s_reg
// and a_reg of the unit leaf beside an instance called leaf, which holds the
// flops s and a. clean holds an instance leaf only.
module leaf(input logic ca, cb, d, output logic q);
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
module mid(input logic ca, cb, d, output logic [2:0] q);
  leaf s_reg (.ca(ca), .cb(cb), .d(d), .q(q[0]));
  leaf a_reg (.ca(ca), .cb(cb), .d(d), .q(q[1]));
  other leaf (.ca(ca), .cb(cb), .d(d), .q(q[2]));
endmodule
module clean(input logic ca, cb, d, output logic q);
  other leaf (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module wrap(input logic ca, cb, d, output logic [3:0] q);
  mid m (.ca(ca), .cb(cb), .d(d), .q(q[2:0]));
  clean n (.ca(ca), .cb(cb), .d(d), .q(q[3]));
endmodule
module top(input logic ca, cb, d, output logic [3:0] q);
  wrap w (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
