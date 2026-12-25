// #539: named parameter overrides in `ifdef branches. Without defines `u` has W = 1,
// each element of the array one bit of a_q.
module leaf #(parameter W = 1, parameter V = 0)(
  input logic ca, input logic [W-1:0] d, output logic q
);
  always_ff @(posedge ca) q <= ^d;
endmodule

module top(input logic ca, cb, input logic [3:0] x, output logic [3:0] y);
  logic [3:0] a_q;
  always_ff @(posedge cb) a_q <= x;
  leaf #(
`ifdef WIDE
    .W(4),
`else
    .W(1),
`endif
    .V(2)
  ) u [3:0] (.ca(ca), .d(a_q), .q(y));
endmodule
