// #479: a pin of a black-box cell (BB is not parsed) under an upper-case path.
module mid(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  BB U_BB (.A(a_q));
  always_ff @(posedge cb) q <= a_q;
endmodule
module top(input logic ca, cb, d, output logic q);
  mid M (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
