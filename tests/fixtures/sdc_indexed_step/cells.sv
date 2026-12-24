// #474: black-box cells (BB is not parsed), one with an escaped name.
module top(input logic ca, cb, d, output logic q);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge ca) b_q <= d;
  BB u_bb10 (.A(a_q));
  BB \u_bb1[0] (.A(b_q));
  always_ff @(posedge cb) q <= a_q ^ b_q;
endmodule
