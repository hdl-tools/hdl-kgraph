// Two copies of m that the analysis keeps apart, as their clocks are swapped;
// one of n's below each. Only m and n have a_q and div.
module n(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module m(input logic ca, cb, d, output logic q, nq, dq);
  logic a_q, div, r;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) r <= d;
  always_ff @(posedge ca) dq <= r;
  n s (.ca(ca), .cb(cb), .d(d), .q(nq));
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q, nq, dq);
  m u (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]), .nq(nq[0]), .dq(dq[0]));
  m v (.ca(cb), .cb(ca), .d(d[1]), .q(q[1]), .nq(nq[1]), .dq(dq[1]));
endmodule
