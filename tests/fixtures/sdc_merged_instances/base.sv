// #516: s1 -> u and s2 -> v. src and dst are analysed once, so x and y are
// one net through dst.d and src.q unless a false path has them told apart.
module src(input logic ca, d, output logic q);
  always_ff @(posedge ca) q <= d;
endmodule

module dst(input logic cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule

module top(input logic ca, cb, d1, d2, output logic q1, q2);
  logic x, y;
  src s1 (.ca(ca), .d(d1), .q(x));
  src s2 (.ca(ca), .d(d2), .q(y));
  dst u (.cb(cb), .d(x), .q(q1));
  dst v (.cb(cb), .d(y), .q(q2));
endmodule
