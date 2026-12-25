// #735: branches of a list that end without a comma, and not with a `)`.
module dst #(
`ifdef X
  parameter int W = 4
`else
  parameter W = 8, V = 1
`endif
) (
`ifdef X
  input logic t, input logic c
`else
  input wire c
`endif
  , input logic d, output logic q);
  always_ff @(posedge c) q <= d;
endmodule

module top (input logic c, ca, d0, output logic q);
  logic d;
  always_ff @(posedge c) d <= d0;
  dst #(
`ifdef X
    16
`else
    .W(32)
`endif
  ) z (
`ifdef X
    .c(ca), .q, .d
`else
    c, d, q
`endif
  );
endmodule
