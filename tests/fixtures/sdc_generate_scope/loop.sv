// #394: a named generate loop g of instances u beside the array u.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module top(input logic ca, cb, input logic [3:0] d, output logic [3:0] q);
  leaf u [1:0] (.ca(ca), .cb(cb), .d(d[1:0]), .q(q[1:0]));
  for (genvar i = 0; i < 2; i++) begin : g
    leaf u (.ca(ca), .cb(cb), .d(d[2+i]), .q(q[2+i]));
  end
endmodule
