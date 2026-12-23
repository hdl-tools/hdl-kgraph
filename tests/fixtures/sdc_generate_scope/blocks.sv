// #394: #393's design A without the plain instance v: two if blocks g1 and
// g2, each with an instance u, and nothing else instantiating leaf.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q);
  if (1) begin : g1
    leaf u (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  end
  if (1) begin : g2
    leaf u (.ca(ca), .cb(cb), .d(d[1]), .q(q[1]));
  end
endmodule
