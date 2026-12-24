// #475: as base.sv, one level down.
module leaf(input logic ca, cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule
module mid(input logic ca, cb, input logic [1:0] d, output logic [1:0] q, r);
  logic [1:0] a_q, s;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) s <= a_q;
  assign r = s;
  leaf s_reg [1:0] (.ca(ca), .cb(cb), .d(a_q), .q(q));
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q, r);
  mid m (.ca(ca), .cb(cb), .d(d), .q(q), .r(r));
endmodule
