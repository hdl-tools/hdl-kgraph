// #515: a_q is captured in u, in v and in the parent, all on the net of u/d.
module leaf(input logic cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule

module top(input logic ca, cb, d, output logic q1, q2, q3);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  leaf u (.cb(cb), .d(a_q), .q(q1));
  leaf v (.cb(cb), .d(a_q), .q(q2));
  always_ff @(posedge cb) q3 <= a_q;
endmodule
