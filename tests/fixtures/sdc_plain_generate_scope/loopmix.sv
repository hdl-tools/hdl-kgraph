// #401: an instance u in top beside a generate loop g of instances u.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module top(input logic ca, cb, input logic [2:0] d, output logic [2:0] q);
  leaf u (.ca(ca), .cb(cb), .d(d[2]), .q(q[2]));
  for (genvar i = 0; i < 2; i++) begin : g
    leaf u (.ca(ca), .cb(cb), .d(d[i]), .q(q[i]));
  end
endmodule
