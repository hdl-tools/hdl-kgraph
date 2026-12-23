// #415: the vector s of top beside s_reg in every iteration of the loop g.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module top(input logic ca, cb, input logic [1:0] d, e, output logic [1:0] q, r);
  logic [1:0] a, s;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) s <= a;
  assign r = s;
  for (genvar i = 0; i < 2; i++) begin : g
    leaf s_reg (.ca(ca), .cb(cb), .d(e[i]), .q(q[i]));
  end
endmodule
