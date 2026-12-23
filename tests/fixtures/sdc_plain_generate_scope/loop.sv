// #401: a generate loop g of instances u, and no u in top: a plain path
// u/... names no instance; g[0].u names the first iteration.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q);
  for (genvar i = 0; i < 2; i++) begin : g
    leaf u (.ca(ca), .cb(cb), .d(d[i]), .q(q[i]));
  end
endmodule
