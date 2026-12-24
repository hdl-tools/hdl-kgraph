// #477: an instance u in two modules, each under a top-level module of its own.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module m1(input logic ca, cb, d, output logic q);
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module m2(input logic ca, cb, d, output logic q);
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module top(input logic ca, cb, d, output logic q);
  m1 x (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module top2(input logic cc, cd, d, output logic q);
  m2 y (.ca(cc), .cb(cd), .d(d), .q(q));
endmodule
