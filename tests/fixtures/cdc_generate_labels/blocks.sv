// #393 design A: two if-generate blocks hold an instance u each, beside v.
// Both copies read top.u before; now top.g1.u and top.g2.u.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module top(input logic ca, cb, input logic [2:0] d, output logic [2:0] q);
  if (1) begin : g1
    leaf u (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  end
  if (1) begin : g2
    leaf u (.ca(ca), .cb(cb), .d(d[1]), .q(q[1]));
  end
  leaf v (.ca(ca), .cb(cb), .d(d[2]), .q(q[2]));
endmodule
