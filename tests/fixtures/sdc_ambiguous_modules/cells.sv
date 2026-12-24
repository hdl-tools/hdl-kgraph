// #521: a black-box cell in each p.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
  CELL u_bb (.A(a_q));
endmodule
module other(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
  CELL u_bb (.A(a_q));
endmodule
module wrap(input logic ca, cb, d, output logic q);
  other p (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module top(input logic ca, cb, cc, cd, d, output logic q, r);
  leaf p (.ca(ca), .cb(cb), .d(d), .q(q));
  wrap w (.ca(cc), .cb(cd), .d(d), .q(r));
endmodule
