// #515: a_q feeds an inverter in u, one in the other copy v and one in the
// parent: only the crossing in u passes the pin u/d.
module leaf(input logic cb, d, output logic q);
  logic t;
  assign t = ~d;
  always_ff @(posedge cb) q <= t;
endmodule

module top(input logic ca, cb, d, output logic q1, q2, q3);
  logic a_q, n;
  always_ff @(posedge ca) a_q <= d;
  leaf u (.cb(cb), .d(a_q), .q(q1));
  leaf v (.cb(cb), .d(a_q), .q(q2));
  assign n = ~a_q;
  always_ff @(posedge cb) q3 <= n;
endmodule
