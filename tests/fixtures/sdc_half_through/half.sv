// #523: a_q (ca) crosses into q (cb) past an inverter, on m; k_q past the
// instance u and an inverter, on n.
module inv(input logic d, output logic q);
  assign q = ~d;
endmodule

module top(input logic ca, cb, d, output logic q, y);
  logic a_q, k_q, m, k, n;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge ca) k_q <= d;
  assign m = ~a_q;
  inv u (.d(k_q), .q(k));
  assign n = ~k;
  always_ff @(posedge cb) q <= m;
  always_ff @(posedge cb) y <= n;
endmodule
