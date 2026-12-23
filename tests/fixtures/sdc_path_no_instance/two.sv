// #424: leaf's a_q launched on ca, read on cb; two copies u1 and u2, no
// instance g or nosuch. The top-level port q shares the name of leaf's q.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q);
  leaf u1 (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  leaf u2 (.ca(ca), .cb(cb), .d(d[1]), .q(q[1]));
endmodule
