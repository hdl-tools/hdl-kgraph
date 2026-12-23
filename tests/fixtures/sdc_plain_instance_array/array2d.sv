// #427: a two-dimensional instance array u [1:0][1:0]: {u[*][*]/...}
// names every element, u/... none.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module top(input logic ca, cb, input logic [3:0] d, output logic [3:0] q);
  leaf u [1:0][1:0] (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
