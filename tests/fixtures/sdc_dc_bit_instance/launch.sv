// #475: as base.sv, the register and the array on the launching clock.
module leaf(input logic ca, cb, d, output logic q);
  always_ff @(posedge ca) q <= d;
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q, r);
  logic [1:0] s, w;
  always_ff @(posedge ca) s <= d;
  always_ff @(posedge cb) r <= s;
  leaf s_reg [1:0] (.ca(ca), .cb(cb), .d(d), .q(w));
  always_ff @(posedge cb) q <= w;
endmodule
