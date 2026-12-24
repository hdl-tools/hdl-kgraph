// #522: a_q (ca) crosses into q (cb) past the inout pin u/d and an inverter;
// v is on the same net.
module io(inout wire d, input logic cb, output logic q);
  logic t;
  assign t = ~d;
  always_ff @(posedge cb) q <= t;
endmodule

module top(input logic ca, cb, i, output logic q0, q1);
  logic a_q;
  wire n;
  always_ff @(posedge ca) a_q <= i;
  assign n = a_q;
  io u (.d(n), .cb(cb), .q(q0));
  io v (.d(n), .cb(cb), .q(q1));
endmodule
