// #427: an instance array u [1:0] in each iteration of a generate loop g:
// g[*].u/... names no element, {g[*].u[*]/...} every one.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module top(input logic ca, cb, input logic [3:0] d, output logic [3:0] q);
  for (genvar i = 0; i < 2; i++) begin : g
    leaf u [1:0] (.ca(ca), .cb(cb), .d(d[2*i+1:2*i]), .q(q[2*i+1:2*i]));
  end
endmodule
