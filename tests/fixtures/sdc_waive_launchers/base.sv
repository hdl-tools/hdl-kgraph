// #517: a1_q and a2_q (ca) reach q (cb) through one XOR: one crossing.
module top(input logic ca, cb, d1, d2, output logic q);
  logic a1_q, a2_q, m;
  always_ff @(posedge ca) a1_q <= d1;
  always_ff @(posedge ca) a2_q <= d2;
  assign m = a1_q ^ a2_q;
  always_ff @(posedge cb) q <= m;
endmodule
