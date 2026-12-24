// #515: a_q enters u by two pins: r1 is captured by d, r2 by e, r3 by either.
module leaf(input logic cb, d, e, output logic r1, r2, r3);
  always_ff @(posedge cb) r1 <= d;
  always_ff @(posedge cb) r2 <= e;
  always_ff @(posedge cb) r3 <= d ^ e;
endmodule

module top(input logic ca, cb, d, output logic q1, q2, q3);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  leaf u (.cb(cb), .d(a_q), .e(a_q), .r1(q1), .r2(q2), .r3(q3));
endmodule
