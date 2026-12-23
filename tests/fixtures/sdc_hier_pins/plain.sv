// #391: q_reg in each leaf captures the unsynchronized a_q (ca -> cb) and
// drives the output port q; u/q is that port's pin on instance u.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule

module top(input logic ca, cb, d0, d1, output logic q0, q1);
  leaf u (.ca(ca), .cb(cb), .d(d0), .q(q0));
  leaf v (.ca(ca), .cb(cb), .d(d1), .q(q1));
endmodule
