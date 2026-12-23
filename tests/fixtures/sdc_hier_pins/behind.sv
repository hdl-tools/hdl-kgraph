// #429: the path past u/d ends at a_q_reg (ca, the launch clock); the
// crossing t2 is launched by that flop, behind the pin, and leaves by no
// path through u/q either (q_reg captures it).
module leaf(input logic ca, cb, d, output logic q);
  logic t, a_q, t2;
  assign t = ~d;
  always_ff @(posedge ca) a_q <= t;
  assign t2 = ~a_q;
  always_ff @(posedge cb) q <= t2;
endmodule

module top(input logic ca, cb, d0, output logic q0);
  logic x;
  always_ff @(posedge ca) x <= d0;
  leaf u (.ca(ca), .cb(cb), .d(x), .q(q0));
endmodule
