// #518: u captures u/d itself (q_reg, past an inverter) and also passes it on
// to y; v is on the same net and passes nothing of u's.
module leaf(input logic cb, d, output logic q, o);
  logic t;
  assign t = ~d;
  always_ff @(posedge cb) q <= t;
  assign o = ~d;
endmodule

module top(input logic ca, cb, d, output logic y, z, q0, q1);
  logic a_q, m, n, w, x;
  always_ff @(posedge ca) a_q <= d;
  leaf u (.cb(cb), .d(a_q), .q(q0), .o(m));
  leaf v (.cb(cb), .d(a_q), .q(q1), .o(n));
  assign w = ~m;
  assign x = ~n;
  always_ff @(posedge cb) y <= w;
  always_ff @(posedge cb) z <= x;
endmodule
