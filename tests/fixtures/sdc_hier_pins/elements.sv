// #429: comb.sv's leaf as an instance array, in a generate loop and in two
// named generate blocks.
module leaf(input logic cb, d, output logic q);
  logic t;
  assign t = ~d;
  always_ff @(posedge cb) q <= t;
endmodule

module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q0, q1, q2);
  logic [1:0] x;
  always_ff @(posedge ca) x <= d;
  leaf u [1:0] (.cb(cb), .d(x), .q(q0));
  for (genvar i = 0; i < 2; i++) begin : g
    leaf w (.cb(cb), .d(x[i]), .q(q1[i]));
  end
  if (1) begin : g1
    leaf w (.cb(cb), .d(x[0]), .q(q2[0]));
  end
  if (1) begin : g2
    leaf w (.cb(cb), .d(x[1]), .q(q2[1]));
  end
endmodule
