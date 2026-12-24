// A flattening tool keeps the path of an instance as its name: \m/u1[0] is the
// element u1[0] of m, and \m/u2 the instance u2.  m and u2 name other instances too.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module wrap(input logic ca, cb, d, output logic q);
  leaf u2 (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module top(input logic ca, cb, input logic [6:0] d, output logic [6:0] q);
  leaf \m/u1[0] (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  leaf \m/u2 (.ca(ca), .cb(cb), .d(d[1]), .q(q[1]));
  leaf \m/n/u2 (.ca(ca), .cb(cb), .d(d[2]), .q(q[2]));
  leaf \g[0].m/s_reg (.ca(ca), .cb(cb), .d(d[3]), .q(q[3]));
  leaf \m/arr [1:0] (.ca(ca), .cb(cb), .d(d[5:4]), .q(q[5:4]));
  leaf m (.ca(ca), .cb(cb), .d(d[6]), .q(q[6]));
  wrap w (.ca(ca), .cb(cb), .d(d[6]), .q());
endmodule
