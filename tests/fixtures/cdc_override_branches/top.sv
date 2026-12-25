// #760: the bit that an instance reads differs per `ifdef branch. Only the compile with X
// has the crossing from `ca`: the bit 0 is written there, the bit 1 on the clock of `u`.
module w #(parameter I = 1)(input logic c, input logic [1:0] d, output logic q);
  always_ff @(posedge c) q <= d[I];
endmodule

module top(input logic ca, cb, d0, output logic q);
  logic [1:0] v;
  always_ff @(posedge ca) v[0] <= d0;
  always_ff @(posedge cb) v[1] <= d0;
  w #(
`ifdef X
    .I(0)
`else
    .I(1)
`endif
  ) u (.c(cb), .d(v), .q(q));
endmodule
