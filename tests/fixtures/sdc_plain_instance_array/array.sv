// #427: an instance array u [1:0]. A plain path u/... names no element (a
// timing tool names them u[0], u[1] or u:0, u:1); {u[*]/...} names both.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q);
  leaf u [1:0] (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
